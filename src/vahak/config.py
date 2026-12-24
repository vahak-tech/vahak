"""Settings from the environment. Values in instance_settings live in services.settings."""

import importlib.util
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def _default_postgres_driver() -> str:
    if importlib.util.find_spec("psycopg") is not None:
        return "psycopg"
    if importlib.util.find_spec("asyncpg") is not None:
        return "asyncpg"
    return "psycopg"


def normalize_database_url(raw: str) -> str:
    """Normalize user-facing DB URLs (`postgres://`, `libsql://`, `sqlite:///`) for SQLAlchemy."""
    cleaned = raw.strip()
    if cleaned.startswith("postgres://"):
        cleaned = "postgresql://" + cleaned[len("postgres://") :]
    if cleaned.startswith("postgresql://"):
        return f"postgresql+{_default_postgres_driver()}://{cleaned[len('postgresql://') :]}"
    if cleaned.startswith("libsql://"):
        return f"sqlite+libsql://{cleaned[len('libsql://') :]}"
    if cleaned.startswith("rqlite://"):
        return f"sqlite+rqlite://{cleaned[len('rqlite://') :]}"
    if cleaned.startswith("sqlite:///"):
        return f"sqlite+aiosqlite:///{cleaned[len('sqlite:///') :]}"
    return cleaned


def database_backend_kind(url: str) -> str:
    """Classify a SQLAlchemy URL as `sqlite`, `remote_sqlite`, or `postgresql`."""
    scheme = urlsplit(url).scheme.lower()
    if scheme.startswith("postgresql"):
        return "postgresql"
    if (
        scheme in ("libsql", "rqlite")
        or "+" in scheme
        and scheme.split("+", 1)[1]
        in (
            "libsql",
            "aiolibsql",
            "rqlite",
        )
    ):
        return "remote_sqlite"
    if scheme.startswith("sqlite") and urlsplit(url).netloc not in ("", "localhost"):
        return "remote_sqlite"
    return "sqlite"


def redact_database_url(url: str) -> str:
    """Mask passwords and auth tokens before printing or logging a database URL."""
    parts = urlsplit(url)
    netloc = parts.netloc
    if "@" in netloc:
        userinfo, host = netloc.rsplit("@", 1)
        if ":" in userinfo:
            user, _ = userinfo.split(":", 1)
            userinfo = f"{user}:***"
        else:
            userinfo = "***"
        netloc = f"{userinfo}@{host}"
    query = parts.query
    if query:
        filtered = []
        for k, v in parse_qsl(query, keep_blank_values=True):
            if k.lower() in ("authtoken", "auth_token", "token", "password"):
                filtered.append((k, "***"))
            else:
                filtered.append((k, v))
        query = urlencode(filtered)
    return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))


@dataclass(frozen=True)
class Config:
    data_dir: Path
    # The address browsers use, for the Origin check. Unset: the Host header is used.
    public_url: str | None = None
    heartbeat_interval_s: int = 15
    ping_interval_s: int = 20
    reaper_interval_s: float = 30.0
    feed_recheck_s: float = 30.0
    offline_after_s: int = 45
    lost_after_s: int = 300
    allow_insecure_cookies: bool = False
    # Optional external DB (PostgreSQL or remote SQLite e.g. Turso). Unset: local SQLite.
    database_url_override: str | None = None
    database_auth_token: str | None = None
    database_pool_size: int = 5
    database_max_overflow: int = 10
    database_ssl_mode: str | None = None
    # Public demo controls and documentation CTA target.
    demo_mode: bool = False
    lock_pairing: bool = False
    demo_login_email: str | None = None
    docs_url: str = "https://vahak.tech/docs/"
    # Optional base URL of a running `vahak serve` instance for local CLI/MCP nudges.
    server_url: str | None = None
    # Loopback bind URL populated by `vahak serve` so local tools can discover its port.
    listen_url: str | None = None
    # Overridable only in Python (tests), never via environment variables.
    license_public_key: str | None = None

    @property
    def database_path(self) -> Path:
        return self.data_dir / "vahak.db"

    @property
    def database_url(self) -> str:
        if self.database_url_override:
            return normalize_database_url(self.database_url_override)
        return f"sqlite+aiosqlite:///{self.database_path}"

    @property
    def database_backend(self) -> str:
        return database_backend_kind(self.database_url)

    @property
    def is_local_sqlite(self) -> bool:
        if self.database_backend != "sqlite":
            return False
        path = urlsplit(self.database_url).path
        return path not in ("", "/:memory:", ":memory:")

    @property
    def secret_key_path(self) -> Path:
        return self.data_dir / "secret.key"

    @property
    def bundles_dir(self) -> Path:
        return self.data_dir / "bundles"

    @property
    def exports_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def server_url_path(self) -> Path:
        return self.data_dir / "server.url"

    @classmethod
    def from_env(cls) -> "Config":
        public_url = os.environ.get("VAHAK_PUBLIC_URL") or None
        raw_insecure = os.environ.get("VAHAK_ALLOW_INSECURE_COOKIES", "").strip().lower()
        insecure = raw_insecure in ("1", "true", "yes")
        if not insecure and public_url:
            parts = urlsplit(public_url)
            if parts.scheme == "http" and parts.hostname not in ("localhost", "127.0.0.1", "::1"):
                insecure = True
        db_url = os.environ.get("VAHAK_DATABASE_URL", "").strip() or None
        auth_token = os.environ.get("VAHAK_DATABASE_AUTH_TOKEN", "").strip() or None
        ssl_mode = os.environ.get("VAHAK_DATABASE_SSL_MODE", "").strip() or None
        pool_size = int(os.environ.get("VAHAK_DATABASE_POOL_SIZE", "5"))
        max_overflow = int(os.environ.get("VAHAK_DATABASE_MAX_OVERFLOW", "10"))
        demo_mode = os.environ.get("VAHAK_DEMO", "").strip().lower() in ("1", "true", "yes")
        lock_pairing = os.environ.get("VAHAK_LOCK_PAIRING", "").strip().lower() in (
            "1",
            "true",
            "yes",
        )
        demo_login_email = os.environ.get("VAHAK_DEMO_LOGIN_EMAIL", "").strip().lower() or None
        docs_url = os.environ.get("VAHAK_DOCS_URL", "").strip() or "https://vahak.tech/docs/"
        server_url = os.environ.get("VAHAK_SERVER_URL", "").strip() or None
        return cls(
            data_dir=Path(os.environ.get("VAHAK_DATA_DIR", "vahak-data")).resolve(),
            public_url=public_url,
            allow_insecure_cookies=insecure,
            database_url_override=db_url,
            database_auth_token=auth_token,
            database_pool_size=max(1, pool_size),
            database_max_overflow=max(0, max_overflow),
            database_ssl_mode=ssl_mode,
            demo_mode=demo_mode,
            lock_pairing=lock_pairing,
            demo_login_email=demo_login_email,
            docs_url=docs_url,
            server_url=server_url,
        )
