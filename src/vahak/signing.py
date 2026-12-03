"""The pilot's signing key and the bundles it signs. Used by `vahak keys` and `vahak bundle`."""

import base64
import hashlib
import io
import os
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import select

from vahak.config import Config
from vahak.db import Database
from vahak.models import User
from vahak.services import bundles, settings, trail
from vahak_protocol.sandbox import (
    BundleManifest,
    BundleSignature,
    BundleSignatureClaims,
    key_fingerprint,
    signing_payload,
)


class SigningError(RuntimeError):
    pass


def default_key_path(config: Config) -> Path:
    return config.data_dir / "pilot.key"


def _public_b64(private: Ed25519PrivateKey) -> str:
    raw = private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return base64.b64encode(raw).decode("ascii")


def load_private(path: Path) -> Ed25519PrivateKey:
    try:
        return Ed25519PrivateKey.from_private_bytes(base64.b64decode(path.read_text().strip()))
    except (OSError, ValueError) as problem:
        raise SigningError(f"Cannot read the signing key {path}: {problem}") from None


async def generate(config: Config, path: Path) -> str:
    """Write a new private key (mode 0600), install its public half, return the fingerprint."""
    if path.exists():
        raise SigningError(f"{path} already exists. Keep it, or move it away first.")
    private = Ed25519PrivateKey.generate()
    raw = private.private_bytes(
        serialization.Encoding.Raw,
        serialization.PrivateFormat.Raw,
        serialization.NoEncryption(),
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as output:
        output.write(base64.b64encode(raw).decode("ascii") + "\n")
    await install(config, _public_b64(private))
    return key_fingerprint(_public_b64(private))


async def install(config: Config, public_key: str) -> str:
    fingerprint = key_fingerprint(public_key)  # raises on a key of the wrong shape
    db = Database(config.database_url)
    try:
        async with db.write() as session:
            org_id = UUID(await settings.get(session, settings.DEFAULT_ORG_ID))
            await settings.put(session, settings.PILOT_PUBLIC_KEY, public_key)
            trail.record(session, org_id, "pilot_key_installed", fingerprint=fingerprint)
    finally:
        await db.dispose()
    return fingerprint


async def show_public(config: Config) -> tuple[str, str] | None:
    db = Database(config.database_url)
    try:
        async with db.read() as session:
            key = await settings.get(session, settings.PILOT_PUBLIC_KEY)
    finally:
        await db.dispose()
    return (key, key_fingerprint(key)) if key else None


async def default_org(config: Config) -> UUID:
    db = Database(config.database_url)
    try:
        async with db.read() as session:
            return UUID(await settings.get(session, settings.DEFAULT_ORG_ID))
    finally:
        await db.dispose()


def pack(folder: Path) -> tuple[bytes, BundleManifest]:
    """Zip a folder that holds a manifest.json. The manifest stays inside the archive too."""
    manifest_file = folder / "manifest.json"
    try:
        manifest = BundleManifest.model_validate_json(manifest_file.read_text())
    except (OSError, ValueError) as problem:
        raise SigningError(f"{manifest_file} is missing or invalid: {problem}") from None
    if not (folder / manifest.entrypoint).is_file():
        raise SigningError(f"The entrypoint {manifest.entrypoint} is not in {folder}.")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for file in sorted(p for p in folder.rglob("*") if p.is_file() and not p.is_symlink()):
            if "__pycache__" in file.parts:
                continue
            info = zipfile.ZipInfo(file.relative_to(folder).as_posix(), (2000, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, file.read_bytes())
    return buffer.getvalue(), manifest


def sign(
    data: bytes,
    manifest: BundleManifest,
    key: Ed25519PrivateKey,
    org_id: UUID,
    version: int,
    days: int,
) -> str:
    claims = BundleSignatureClaims(
        sha256=hashlib.sha256(data).hexdigest(),
        manifest=manifest,
        version=version,
        org_id=org_id,
        expires_at=datetime.now(timezone.utc) + timedelta(days=days),
    )
    envelope = BundleSignature(
        claims=claims,
        signature=base64.b64encode(key.sign(signing_payload(claims))).decode("ascii"),
        key_fingerprint=key_fingerprint(_public_b64(key)),
    )
    return envelope.model_dump_json()


async def add_bundle(config: Config, name: str, data: bytes, envelope: str) -> dict:
    db = Database(config.database_url)
    try:
        async with db.write() as session:
            org_id = UUID(await settings.get(session, settings.DEFAULT_ORG_ID))
            user_id = await session.scalar(select(User.id).where(User.org_id == org_id).limit(1))
            row = await bundles.add(session, config, org_id, user_id, name, data, envelope)
            trail.record(
                session,
                org_id,
                "bundle_added",
                object_type="bundle",
                object_id=row.id,
                sha256=row.sha256,
            )
            return bundles.view(row)
    finally:
        await db.dispose()
