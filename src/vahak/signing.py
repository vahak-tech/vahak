"""The pilot's signing key and the bundles it signs. Used by `vahak keys` and `vahak bundle`."""

import base64
import hashlib
import io
import os
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from sqlalchemy import func, select

from vahak.config import Config
from vahak.db import Database
from vahak.models import Bundle, Device, User
from vahak.services import bundles, commands, settings, trail
from vahak.services.access import owned
from vahak_protocol.common import CommandType
from vahak_protocol.events import RotatePilotKeyPayload
from vahak_protocol.sandbox import (
    BundleManifest,
    BundleSignature,
    BundleSignatureClaims,
    key_fingerprint,
    pilot_key_rotation_payload,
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
    db = Database.from_config(config)
    try:
        async with db.write() as session:
            org_id = UUID(await settings.get(session, settings.DEFAULT_ORG_ID))
            await settings.put(session, settings.PILOT_PUBLIC_KEY, public_key)
            trail.record(session, org_id, "pilot_key_installed", fingerprint=fingerprint)
    finally:
        await db.dispose()
    return fingerprint


async def show_public(config: Config) -> tuple[str, str] | None:
    db = Database.from_config(config)
    try:
        async with db.read() as session:
            key = await settings.get(session, settings.PILOT_PUBLIC_KEY)
    finally:
        await db.dispose()
    return (key, key_fingerprint(key)) if key else None


def sign_key_rotation(
    old_key: Ed25519PrivateKey,
    new_public_key: str,
    org_id: UUID,
    issued_at: datetime | None = None,
) -> tuple[str, datetime]:
    """Sign a replacement pilot public key with the current private key."""
    key_fingerprint(new_public_key)
    at = (issued_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    signature = old_key.sign(pilot_key_rotation_payload(org_id, new_public_key, at))
    return base64.b64encode(signature).decode("ascii"), at


def verify_key_rotation(
    current_public_key: str,
    org_id: UUID,
    new_public_key: str,
    signature: str,
    issued_at: datetime,
) -> str:
    """Verify a rotation signature against the currently pinned public key."""
    try:
        new_fp = key_fingerprint(new_public_key)
        current_raw = base64.b64decode(current_public_key, validate=True)
        sig_raw = base64.b64decode(signature, validate=True)
        payload = pilot_key_rotation_payload(
            org_id, new_public_key, issued_at.astimezone(timezone.utc)
        )
        Ed25519PublicKey.from_public_bytes(current_raw).verify(sig_raw, payload)
    except (InvalidSignature, ValueError) as problem:
        raise SigningError(f"Invalid key rotation signature: {problem}") from None
    return new_fp


async def apply_key_rotation(
    session,
    org_id: UUID,
    new_public_key: str,
    signature: str,
    issued_at: datetime,
    *,
    user_id: UUID | None = None,
):
    """Verify and install a replacement pilot key, queueing rotation commands to paired devices."""
    current_key = await settings.get(session, settings.PILOT_PUBLIC_KEY)
    if not current_key:
        raise SigningError("No pilot public key is installed yet.")
    new_fp = verify_key_rotation(current_key, org_id, new_public_key, signature, issued_at)
    old_fp = key_fingerprint(current_key)
    await settings.put(session, settings.PILOT_PUBLIC_KEY, new_public_key)
    payload = RotatePilotKeyPayload(
        new_public_key=new_public_key,
        signature=signature,
        issued_at=issued_at.astimezone(timezone.utc),
    ).model_dump(mode="json")
    device_rows = list(
        await session.scalars(owned(Device, org_id).where(Device.status == "paired"))
    )
    cmd_rows = [
        commands.create(
            session, org_id, dev.id, CommandType.rotate_pilot_key.value, payload, user_id
        )
        for dev in device_rows
    ]
    trail.record(
        session,
        org_id,
        "pilot_key_rotated",
        actor_type="user" if user_id else "cli",
        actor_id=user_id,
        old_fingerprint=old_fp,
        new_fingerprint=new_fp,
        commands_queued=len(cmd_rows),
    )
    return new_fp, cmd_rows


async def rotate_key(
    config: Config,
    old_key_path: Path,
    *,
    new_public_key: str | None = None,
    new_key_out: Path | None = None,
) -> tuple[str, int]:
    """Rotate the installed pilot key, signed by old_key_path, queueing device updates."""
    if (new_public_key is None) == (new_key_out is None):
        raise SigningError("Provide either --new-public or --new-key-out.")
    old_private = load_private(old_key_path)
    new_private: Ed25519PrivateKey | None = None
    if new_key_out is not None:
        if new_key_out.exists():
            raise SigningError(f"{new_key_out} already exists. Keep it, or move it away first.")
        new_private = Ed25519PrivateKey.generate()
        target_public = _public_b64(new_private)
    else:
        assert new_public_key is not None
        key_fingerprint(new_public_key)
        target_public = new_public_key

    db = Database.from_config(config)
    try:
        async with db.write() as session:
            org_id = UUID(await settings.get(session, settings.DEFAULT_ORG_ID))
            current_key = await settings.get(session, settings.PILOT_PUBLIC_KEY)
            if not current_key:
                raise SigningError("No pilot public key is installed yet.")
            if current_key != _public_b64(old_private):
                raise SigningError("The old private key does not match the installed public key.")
            signature, issued_at = sign_key_rotation(old_private, target_public, org_id)
            if new_key_out is not None and new_private is not None:
                raw = new_private.private_bytes(
                    serialization.Encoding.Raw,
                    serialization.PrivateFormat.Raw,
                    serialization.NoEncryption(),
                )
                new_key_out.parent.mkdir(parents=True, exist_ok=True)
                descriptor = os.open(new_key_out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(descriptor, "w") as output:
                    output.write(base64.b64encode(raw).decode("ascii") + "\n")
            new_fp, cmd_rows = await apply_key_rotation(
                session, org_id, target_public, signature, issued_at
            )
            return new_fp, len(cmd_rows)
    finally:
        await db.dispose()


async def default_org(config: Config) -> UUID:
    db = Database.from_config(config)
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
    db = Database.from_config(config)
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


async def next_bundle_version(config: Config, name: str) -> int:
    """Return the next integer version for bundles sharing ``name``."""
    db = Database.from_config(config)
    try:
        async with db.read() as session:
            org_id = UUID(await settings.get(session, settings.DEFAULT_ORG_ID))
            current = await session.scalar(
                select(func.max(Bundle.version)).where(
                    Bundle.org_id == org_id,
                    Bundle.name == name,
                )
            )
            return int(current or 0) + 1
    finally:
        await db.dispose()
