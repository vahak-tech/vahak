"""Settings from the environment. Values in instance_settings live in services.settings."""

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

SELF_HOSTED = "self_hosted"
MANAGED = "managed"


@dataclass(frozen=True)
class Config:
    data_dir: Path
    mode: str = SELF_HOSTED
    # The address browsers use, for the Origin check. Unset: the Host header is used.
    public_url: str | None = None
    heartbeat_interval_s: int = 15
    ping_interval_s: int = 20
    reaper_interval_s: float = 30.0
    feed_recheck_s: float = 30.0
    offline_after_s: int = 45
    lost_after_s: int = 300
    allow_insecure_cookies: bool = False

    @property
    def database_path(self) -> Path:
        return self.data_dir / "vahak.db"

    @property
    def database_url(self) -> str:
        return f"sqlite+aiosqlite:///{self.database_path}"

    @property
    def secret_key_path(self) -> Path:
        return self.data_dir / "secret.key"

    @property
    def bundles_dir(self) -> Path:
        return self.data_dir / "bundles"

    @property
    def exports_dir(self) -> Path:
        return self.data_dir / "exports"

    @classmethod
    def from_env(cls) -> "Config":
        mode = os.environ.get("VAHAK_MODE", SELF_HOSTED)
        if mode not in (SELF_HOSTED, MANAGED):
            raise ValueError(f"VAHAK_MODE must be {SELF_HOSTED} or {MANAGED}")
        public_url = os.environ.get("VAHAK_PUBLIC_URL") or None
        raw_insecure = os.environ.get("VAHAK_ALLOW_INSECURE_COOKIES", "").strip().lower()
        insecure = raw_insecure in ("1", "true", "yes")
        if not insecure and public_url:
            parts = urlsplit(public_url)
            if parts.scheme == "http" and parts.hostname not in ("localhost", "127.0.0.1", "::1"):
                insecure = True
        return cls(
            data_dir=Path(os.environ.get("VAHAK_DATA_DIR", "vahak-data")).resolve(),
            mode=mode,
            public_url=public_url,
            allow_insecure_cookies=insecure,
        )
