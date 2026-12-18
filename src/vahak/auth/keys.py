"""The master key and the purpose keys derived from it with HKDF.

The key lives outside the database, so a leaked database alone cannot be used to
guess pairing codes.
"""

import base64
import hashlib
import hmac
import os
import secrets
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


def _derive(master: bytes, purpose: str) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=f"vahak/{purpose}".encode()
    ).derive(master)


class Keys:
    def __init__(self, master: bytes) -> None:
        if len(master) < 32:
            raise ValueError("the master key must be at least 32 bytes")
        self._pairing = _derive(master, "pairing-code")
        self._csrf = _derive(master, "csrf")
        self._storage = AESGCM(_derive(master, "storage-secrets"))
        self._nudge = _derive(master, "internal-nudge")

    def pairing_code_hash(self, code: str) -> str:
        return hmac.new(self._pairing, code.encode(), hashlib.sha256).hexdigest()

    def csrf_token(self, session_token: str) -> str:
        """Bound to one session, so no extra column is needed."""
        return hmac.new(self._csrf, session_token.encode(), hashlib.sha256).hexdigest()

    def internal_nudge_token(self) -> str:
        """Shared local auth token derived from the master key for `vahak mcp` -> `vahak serve`."""
        return hmac.new(self._nudge, b"vahak-internal-nudge", hashlib.sha256).hexdigest()

    def encrypt_secret(self, plaintext: str) -> str:
        nonce = secrets.token_bytes(12)
        ciphertext = self._storage.encrypt(nonce, plaintext.encode("utf-8"), None)
        return base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")

    def decrypt_secret(self, token: str) -> str:
        raw = base64.urlsafe_b64decode(token.encode("ascii"))
        nonce, ciphertext = raw[:12], raw[12:]
        return self._storage.decrypt(nonce, ciphertext, None).decode("utf-8")


def sha256_hex(value: str) -> str:
    """For 256-bit random values (session ids, device tokens), where a fast hash is enough."""
    return hashlib.sha256(value.encode()).hexdigest()


def _decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text.strip())


def load_master_key(path: Path) -> bytes:
    """VAHAK_SECRET_KEY wins; otherwise the file written by ``vahak migrate``."""
    value = os.environ.get("VAHAK_SECRET_KEY")
    if value:
        return _decode(value)
    if not path.exists():
        raise RuntimeError("No master key. Run `vahak migrate` or set VAHAK_SECRET_KEY.")
    return _decode(path.read_text())


def ensure_master_key(path: Path) -> bool:
    """Create the key file, readable only by this user. True if it was created."""
    if os.environ.get("VAHAK_SECRET_KEY") or path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        handle.write(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode() + "\n")
    return True
