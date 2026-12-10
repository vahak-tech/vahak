"""Offline Ed25519 license signing and verification with an embedded vendor public key."""

from __future__ import annotations

import base64
import json

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import ValidationError

from vahak.commercial.models import LicenseClaims

TOKEN_PREFIX = "vhk_lic_"
# Embedded Vahak Vendor Ed25519 public key (raw 32 bytes, base64-encoded).
# Derived from ssh-ed25519 production key; never configurable via environment variables.
VENDOR_PUBLIC_KEY = "BG0BU2munnU3Gp1WDd1ufhs5ETc9H4AXIucCnzoVmoE="


class LicenseError(ValueError):
    """Raised when a license token is malformed, untrusted, or violates tier rules."""


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(text: str) -> bytes:
    padded = text + ("=" * (-len(text) % 4))
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def canonical_payload(claims: LicenseClaims) -> bytes:
    """Canonical ASCII JSON representation signed by the vendor private key."""
    return json.dumps(
        claims.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii")


def sign_license(private_key: Ed25519PrivateKey, claims: LicenseClaims) -> str:
    """Create a signed `vhk_lic_...` token (used by tests and external vendor signer)."""
    payload = canonical_payload(claims)
    signature = private_key.sign(payload)
    return f"{TOKEN_PREFIX}{_b64url_encode(payload)}.{_b64url_encode(signature)}"


def verify_license(token: str, public_key_b64: str | None = None) -> LicenseClaims:
    """Verify Ed25519 signature and strict tier constraints; raise LicenseError on failure."""
    raw_token = token.strip()
    if not raw_token.startswith(TOKEN_PREFIX):
        raise LicenseError("Invalid license token prefix.")
    body = raw_token[len(TOKEN_PREFIX) :]
    if body.count(".") != 1:
        raise LicenseError("Malformed license token structure.")
    payload_b64, sig_b64 = body.split(".", 1)
    if not payload_b64 or not sig_b64:
        raise LicenseError("Malformed license token segments.")

    try:
        payload_bytes = _b64url_decode(payload_b64)
        sig_bytes = _b64url_decode(sig_b64)
        key_bytes = base64.b64decode(public_key_b64 or VENDOR_PUBLIC_KEY, validate=True)
        if len(key_bytes) != 32:
            raise ValueError("Invalid vendor public key length.")
        Ed25519PublicKey.from_public_bytes(key_bytes).verify(sig_bytes, payload_bytes)
    except (InvalidSignature, ValueError) as exc:
        raise LicenseError(f"License signature verification failed: {exc}") from None

    try:
        return LicenseClaims.model_validate_json(payload_bytes)
    except (ValidationError, ValueError) as exc:
        raise LicenseError(f"Invalid license claims: {exc}") from None
