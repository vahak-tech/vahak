"""SSRF-safe XML Sitemap / RSS / Atom seed importer."""

from __future__ import annotations

import ipaddress
import socket
import xml.etree.ElementTree as ET
from urllib.parse import urljoin, urlsplit

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from vahak.api.errors import ApiError
from vahak.services import settings
from vahak.services.jobs import check_url
from vahak.state import AppState
from vahak_protocol.errors import ErrorCode

MAX_XML_BYTES = 2_000_000
MAX_CHILD_SITEMAPS = 5


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _normalize_candidate(raw: str, *, base_url: str | None) -> str | None:
    cleaned = raw.strip()
    if not cleaned:
        return None
    if base_url and cleaned.startswith("/"):
        cleaned = urljoin(base_url, cleaned)
    try:
        return check_url(cleaned)
    except (ValueError, UnicodeError):
        return None


def parse_seed_xml(
    raw_xml: str,
    *,
    base_url: str | None = None,
    filter_contains: str = "",
    limit: int = 500,
) -> tuple[list[str], list[str], str]:
    """Parse `<urlset>`, `<sitemapindex>`, `<rss>`, or `<feed>` XML into URLs and sitemaps."""
    if "<!entity" in raw_xml[:4096].lower():
        raise ApiError(ErrorCode.invalid_request, "XML entity declarations are not permitted.")
    try:
        root = ET.fromstring(raw_xml)
    except ET.ParseError as exc:
        raise ApiError(ErrorCode.invalid_request, f"Invalid XML: {exc}") from None

    root_tag = _local_tag(root.tag)
    urls: list[str] = []
    child_sitemaps: list[str] = []
    needle = filter_contains.strip().lower()

    if root_tag == "sitemapindex":
        kind = "sitemapindex"
        for elem in root:
            if _local_tag(elem.tag) != "sitemap":
                continue
            for child in elem:
                if _local_tag(child.tag) == "loc" and child.text:
                    norm = _normalize_candidate(child.text, base_url=base_url)
                    if norm:
                        child_sitemaps.append(norm)
    elif root_tag == "urlset":
        kind = "sitemap"
        for elem in root:
            if _local_tag(elem.tag) != "url":
                continue
            for child in elem:
                if _local_tag(child.tag) == "loc" and child.text:
                    norm = _normalize_candidate(child.text, base_url=base_url)
                    if norm and (not needle or needle in norm.lower()):
                        urls.append(norm)
    elif root_tag == "rss":
        kind = "rss"
        for elem in root.iter():
            if _local_tag(elem.tag) != "item":
                continue
            for child in elem:
                if _local_tag(child.tag) == "link" and child.text:
                    norm = _normalize_candidate(child.text, base_url=base_url)
                    if norm and (not needle or needle in norm.lower()):
                        urls.append(norm)
                    break
    elif root_tag == "feed":
        kind = "atom"
        for elem in root.iter():
            if _local_tag(elem.tag) != "entry":
                continue
            for child in elem:
                if _local_tag(child.tag) != "link":
                    continue
                rel = (child.attrib.get("rel") or "alternate").lower()
                if rel != "alternate":
                    continue
                candidate = child.attrib.get("href") or child.text or ""
                norm = _normalize_candidate(candidate, base_url=base_url)
                if norm and (not needle or needle in norm.lower()):
                    urls.append(norm)
                break
    else:
        raise ApiError(
            ErrorCode.invalid_request,
            f"Unsupported root XML element <{root_tag}>. "
            "Expected urlset, sitemapindex, rss, or feed.",
        )

    deduped_urls = list(dict.fromkeys(urls))[:limit]
    deduped_sitemaps = list(dict.fromkeys(child_sitemaps))[:MAX_CHILD_SITEMAPS]
    return deduped_urls, deduped_sitemaps, kind


def _validate_seed_url(raw_url: str, *, allow_private: bool, state: AppState) -> str:
    try:
        cleaned = check_url(raw_url)
    except (ValueError, UnicodeError) as exc:
        raise ApiError(ErrorCode.invalid_request, f"Invalid URL: {exc}") from None
    parsed = urlsplit(cleaned)
    host = parsed.hostname or ""
    if allow_private or state.seed_transport is not None:
        return cleaned
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
    except OSError:
        raise ApiError(ErrorCode.invalid_request, f"Could not resolve host '{host}'.") from None
    for info in infos:
        addr = ipaddress.ip_address(info[4][0].split("%")[0])
        if (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_reserved
            or addr.is_multicast
        ):
            raise ApiError(
                ErrorCode.invalid_request,
                f"Seed URL host '{host}' resolves to a private or reserved address.",
            )
    return cleaned


async def _fetch_xml(url: str, state: AppState) -> str:
    kwargs: dict = {"timeout": 10.0, "follow_redirects": True}
    if state.seed_transport is not None:
        kwargs["transport"] = state.seed_transport
    try:
        async with httpx.AsyncClient(**kwargs) as client:
            resp = await client.get(url, headers={"Accept": "application/xml, text/xml, */*"})
    except httpx.HTTPError as exc:
        raise ApiError(ErrorCode.unavailable, f"Failed to fetch seed feed: {exc}") from None
    if resp.status_code >= 400:
        raise ApiError(
            ErrorCode.unavailable,
            f"Seed feed returned HTTP {resp.status_code}.",
        )
    if len(resp.content) > MAX_XML_BYTES:
        raise ApiError(ErrorCode.payload_too_large, "Seed feed XML exceeds 2 MB limit.")
    return resp.text


async def discover_seeds(
    session: AsyncSession,
    state: AppState,
    *,
    url: str | None = None,
    xml: str | None = None,
    filter_contains: str = "",
    limit: int = 500,
) -> dict:
    if bool(url) == bool(xml):
        raise ApiError(ErrorCode.invalid_request, "Provide either url or xml.")
    if xml is not None:
        urls, child_sitemaps, kind = parse_seed_xml(
            xml, filter_contains=filter_contains, limit=limit
        )
        return {
            "kind": kind,
            "urls": urls if urls else child_sitemaps,
            "total": len(urls) if urls else len(child_sitemaps),
        }

    assert url is not None
    allow_private = bool(await settings.get(session, settings.ALLOW_PRIVATE_STORAGE))
    clean_url = _validate_seed_url(url, allow_private=allow_private, state=state)
    body = await _fetch_xml(clean_url, state)
    urls, child_sitemaps, kind = parse_seed_xml(
        body, base_url=clean_url, filter_contains=filter_contains, limit=limit
    )
    if kind == "sitemapindex" and child_sitemaps and not urls:
        collected: list[str] = []
        for child_url in child_sitemaps:
            try:
                safe_child = _validate_seed_url(child_url, allow_private=allow_private, state=state)
                child_body = await _fetch_xml(safe_child, state)
                child_urls, _, _ = parse_seed_xml(
                    child_body,
                    base_url=safe_child,
                    filter_contains=filter_contains,
                    limit=limit - len(collected),
                )
                collected.extend(child_urls)
                if len(collected) >= limit:
                    break
            except ApiError:
                continue
        urls = list(dict.fromkeys(collected))[:limit]

    return {"kind": kind, "urls": urls, "total": len(urls)}
