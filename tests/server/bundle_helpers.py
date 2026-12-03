"""Bundle signing helpers for server tests, independent of vahan."""

import base64
import hashlib
import io
import zipfile
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from vahak_protocol.sandbox import (
    BundleLimits,
    BundleManifest,
    BundleSignature,
    BundleSignatureClaims,
    key_fingerprint,
    signing_payload,
)

ORG = uuid4()


class Pilot:
    def __init__(self) -> None:
        self.private = Ed25519PrivateKey.generate()
        raw = self.private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        self.public = base64.b64encode(raw).decode()
        self.fingerprint = key_fingerprint(self.public)

    def sign(self, data: bytes, manifest: BundleManifest, *, org=ORG, version=1, expires=None):
        claims = BundleSignatureClaims(
            sha256=hashlib.sha256(data).hexdigest(),
            manifest=manifest,
            version=version,
            org_id=org,
            expires_at=expires or datetime.now(timezone.utc) + timedelta(days=30),
        )
        signature = base64.b64encode(self.private.sign(signing_payload(claims))).decode()
        return BundleSignature(
            claims=claims, signature=signature, key_fingerprint=self.fingerprint
        ).model_dump_json()


def manifest(**changes) -> BundleManifest:
    base = dict(
        entrypoint="script.py",
        python_version="3.12",
        limits=BundleLimits(memory_mb=256, cpus=1, pids=64, timeout_s=60, output_bytes=1_000_000),
    )
    return BundleManifest(**{**base, **changes})


def bundle(files: dict[str, str | bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()
