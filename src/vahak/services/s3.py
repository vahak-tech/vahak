"""Minimal AWS SigV4 S3 client over httpx with SSRF protection for endpoints."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import socket
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

_ALGORITHM = "AWS4-HMAC-SHA256"


class S3Error(RuntimeError):
    """Raised when an S3 request fails or returns a non-success status."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class EndpointBlockedError(ValueError):
    """Raised when a storage endpoint violates SSRF or URL safety rules."""


@dataclass(frozen=True)
class S3Credentials:
    endpoint_url: str
    region: str
    bucket: str
    access_key_id: str
    secret_access_key: str
    prefix: str = ""


def _is_forbidden_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_endpoint_url(
    endpoint_url: str,
    *,
    allow_private: bool = False,
    resolve_dns: bool = True,
) -> str:
    """Validate an S3-compatible endpoint URL and guard against SSRF targets."""
    raw = endpoint_url.strip().rstrip("/")
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https"):
        raise EndpointBlockedError("Storage endpoint must use http or https.")
    if parts.username or parts.password:
        raise EndpointBlockedError("Storage endpoint must not embed credentials.")
    if not parts.hostname:
        raise EndpointBlockedError("Storage endpoint must include a hostname.")
    if parts.query or parts.fragment:
        raise EndpointBlockedError("Storage endpoint must not include a query or fragment.")

    host = parts.hostname.lower().rstrip(".")
    if not allow_private:
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
            raise EndpointBlockedError("Private storage endpoints are disabled.")
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is not None:
            if _is_forbidden_ip(ip):
                raise EndpointBlockedError("Private storage endpoints are disabled.")
        elif resolve_dns:
            try:
                infos = socket.getaddrinfo(
                    host, parts.port or (443 if parts.scheme == "https" else 80)
                )
            except socket.gaierror as exc:
                raise EndpointBlockedError(f"Could not resolve storage host {host}: {exc}") from exc
            for _, _, _, _, sockaddr in infos:
                addr = ipaddress.ip_address(sockaddr[0].split("%", 1)[0])
                if _is_forbidden_ip(addr):
                    raise EndpointBlockedError("Private storage endpoints are disabled.")
    return raw


def build_object_key(prefix: str, *parts: str) -> str:
    cleaned = [p.strip("/") for p in (prefix, *parts) if p and p.strip("/")]
    return "/".join(cleaned)


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _signing_key(secret: str, date_stamp: str, region: str, service: str = "s3") -> bytes:
    k_date = _hmac_sha256(("AWS4" + secret).encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    return _hmac_sha256(k_service, "aws4_request")


def _encode_uri_path(path: str) -> str:
    if not path:
        return "/"
    return "/" + "/".join(quote(seg, safe="-_.~") for seg in path.lstrip("/").split("/"))


def _sign_headers(
    method: str,
    url: str,
    *,
    creds: S3Credentials,
    payload: bytes = b"",
    extra_headers: dict[str, str] | None = None,
    now: datetime | None = None,
) -> dict[str, str]:
    now = now or datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")

    parts = urlsplit(url)
    payload_hash = hashlib.sha256(payload).hexdigest()

    headers_lower: dict[str, str] = {
        "host": parts.netloc,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    for k, v in (extra_headers or {}).items():
        headers_lower[k.lower()] = v.strip()

    sorted_names = sorted(headers_lower.keys())
    canonical_headers = "".join(f"{name}:{headers_lower[name]}\n" for name in sorted_names)
    signed_headers = ";".join(sorted_names)
    canonical_uri = _encode_uri_path(parts.path)
    canonical_request = "\n".join(
        [
            method.upper(),
            canonical_uri,
            parts.query,
            canonical_headers,
            signed_headers,
            payload_hash,
        ]
    )

    scope = f"{date_stamp}/{creds.region}/s3/aws4_request"
    string_to_sign = "\n".join(
        [
            _ALGORITHM,
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    signature = hmac.new(
        _signing_key(creds.secret_access_key, date_stamp, creds.region),
        string_to_sign.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    out = {k: v for k, v in (extra_headers or {}).items()}
    out["x-amz-date"] = amz_date
    out["x-amz-content-sha256"] = payload_hash
    out["Authorization"] = (
        f"{_ALGORITHM} Credential={creds.access_key_id}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return out


def _object_url(creds: S3Credentials, key: str = "") -> str:
    base = creds.endpoint_url.rstrip("/")
    bucket = quote(creds.bucket.strip("/"), safe="-_.~")
    clean_key = key.lstrip("/")
    if not clean_key:
        return f"{base}/{bucket}"
    encoded_key = "/".join(quote(seg, safe="-_.~") for seg in clean_key.split("/"))
    return f"{base}/{bucket}/{encoded_key}"


async def _request(
    method: str,
    creds: S3Credentials,
    *,
    key: str = "",
    payload: bytes = b"",
    extra_headers: dict[str, str] | None = None,
    allow_private: bool = False,
    transport: Any = None,
) -> httpx.Response:
    validate_endpoint_url(
        creds.endpoint_url,
        allow_private=allow_private,
        resolve_dns=(transport is None),
    )
    url = _object_url(creds, key)
    headers = _sign_headers(
        method,
        url,
        creds=creds,
        payload=payload,
        extra_headers=extra_headers,
    )
    async with httpx.AsyncClient(
        transport=transport,
        timeout=30.0,
        follow_redirects=False,
    ) as client:
        try:
            response = await client.request(
                method, url, headers=headers, content=payload if payload else None
            )
        except httpx.HTTPError as exc:
            raise S3Error(f"S3 {method} failed: {exc}") from exc
    if response.status_code >= 400:
        detail = response.text.strip()[:200] if response.text else ""
        raise S3Error(
            f"S3 {method} {response.status_code}: {detail}"
            if detail
            else f"S3 {method} {response.status_code}",
            status_code=response.status_code,
        )
    return response


async def head_bucket(
    creds: S3Credentials,
    *,
    allow_private: bool = False,
    transport: Any = None,
) -> None:
    await _request(
        "HEAD",
        creds,
        allow_private=allow_private,
        transport=transport,
    )


async def put_object(
    creds: S3Credentials,
    key: str,
    data: bytes,
    *,
    content_type: str = "application/octet-stream",
    allow_private: bool = False,
    transport: Any = None,
) -> None:
    await _request(
        "PUT",
        creds,
        key=key,
        payload=data,
        extra_headers={"Content-Type": content_type},
        allow_private=allow_private,
        transport=transport,
    )


async def get_object(
    creds: S3Credentials,
    key: str,
    *,
    allow_private: bool = False,
    transport: Any = None,
) -> bytes:
    response = await _request(
        "GET",
        creds,
        key=key,
        allow_private=allow_private,
        transport=transport,
    )
    return response.content


async def delete_object(
    creds: S3Credentials,
    key: str,
    *,
    allow_private: bool = False,
    transport: Any = None,
) -> None:
    await _request(
        "DELETE",
        creds,
        key=key,
        allow_private=allow_private,
        transport=transport,
    )
