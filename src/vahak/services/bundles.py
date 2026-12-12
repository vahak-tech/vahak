"""Signed script bundles. The server stores them; only the pilot's key makes one runnable."""

import base64
import hashlib
import os
from datetime import timezone
from pathlib import Path
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from vahak.api.errors import ApiError
from vahak.config import Config
from vahak.ids import utcnow
from vahak.models import Bundle, Source
from vahak.services import settings
from vahak.services.access import owned
from vahak_protocol.errors import ErrorCode
from vahak_protocol.sandbox import BundleRef, BundleSignature, key_fingerprint, signing_payload

MAX_BUNDLE = 20_000_000


def path_for(config: Config, sha256: str) -> Path:
    return config.data_dir / "bundles" / f"{sha256}.zip"


def _refuse(message: str) -> ApiError:
    return ApiError(ErrorCode.invalid_request, message)


def check_signature(data: bytes, envelope_text: str, public_key: str | None, org_id: UUID):
    """The same checks a Vahan makes, so a bundle no Vahan would run is refused here."""
    if not public_key:
        raise _refuse("No pilot key is installed. Run `vahak keys generate` first.")
    try:
        envelope = BundleSignature.model_validate_json(envelope_text)
    except (ValidationError, ValueError):
        raise _refuse("The signature file is not readable.") from None
    claims = envelope.claims
    if envelope.key_fingerprint != key_fingerprint(public_key):
        raise _refuse("The bundle is signed with a different key than this server's pilot key.")
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key)).verify(
            base64.b64decode(envelope.signature), signing_payload(claims)
        )
    except (InvalidSignature, ValueError):
        raise _refuse("The signature does not match the bundle's claims.") from None
    if claims.sha256 != hashlib.sha256(data).hexdigest():
        raise _refuse("The signature is for a different archive.")
    if str(claims.org_id) != str(org_id):
        raise _refuse("The signature is for another organisation.")
    expires = (
        claims.expires_at.replace(tzinfo=timezone.utc)
        if claims.expires_at.tzinfo is None
        else claims.expires_at
    )
    if expires <= utcnow():
        raise _refuse("The bundle signature has expired.")
    return envelope


async def add(
    session: AsyncSession,
    config: Config,
    org_id: UUID,
    user_id: UUID | None,
    name: str,
    data: bytes,
    envelope_text: str,
) -> Bundle:
    if not data or len(data) > MAX_BUNDLE:
        raise _refuse("A bundle is between 1 byte and 20 MB.")
    public_key = await settings.get(session, settings.PILOT_PUBLIC_KEY)
    envelope = check_signature(data, envelope_text, public_key, org_id)
    digest = envelope.claims.sha256
    existing = await session.scalar(owned(Bundle, org_id).where(Bundle.sha256 == digest))
    if existing is not None:
        return existing
    target = path_for(config, digest)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        output.write(data)
    row = Bundle(
        org_id=org_id,
        name=name.strip()[:200] or envelope.claims.manifest.entrypoint,
        version=envelope.claims.version,
        sha256=digest,
        size_bytes=len(data),
        manifest=envelope.claims.manifest.model_dump(mode="json"),
        signature=envelope_text,
        signing_key_fingerprint=envelope.key_fingerprint,
        created_by_user_id=user_id,
    )
    session.add(row)
    await session.flush()
    return row


def view(row: Bundle) -> dict:
    return {
        "id": str(row.id),
        "name": row.name,
        "version": row.version,
        "sha256": row.sha256,
        "size_bytes": row.size_bytes,
        "manifest": row.manifest,
        "signing_key_fingerprint": row.signing_key_fingerprint,
        "expires_at": _expiry(row),
        "created_at": row.created_at.isoformat(),
    }


def link_source(source: Source, bundle: Bundle, params: dict) -> None:
    """Attach a signed bundle ref and parameter map onto a source."""
    ref = BundleRef(
        bundle_id=bundle.id,
        sha256=bundle.sha256,
        version=bundle.version,
        entrypoint=bundle.manifest["entrypoint"],
        params=params,
    )
    source.instruction = ref.model_dump(mode="json")
    source.instruction_version = bundle.version


def _expiry(row: Bundle):
    try:
        return BundleSignature.model_validate_json(row.signature).claims.expires_at.isoformat()
    except (ValidationError, ValueError):
        return None
