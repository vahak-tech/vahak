"""What one running server holds."""

from dataclasses import dataclass, field
from typing import Any

from vahak.auth.keys import Keys, load_master_key
from vahak.auth.limits import Limits
from vahak.config import Config
from vahak.db import Database
from vahak.services.hub import Hub
from vahak.services.rate_limits import RateMemory


@dataclass
class AppState:
    config: Config
    db: Database
    keys: Keys
    hub: Hub = field(default_factory=Hub)
    memory: RateMemory = field(default_factory=RateMemory)
    limits: Limits = field(default_factory=Limits)
    s3_transport: Any = None
    alert_transport: Any = None

    @classmethod
    def open(cls, config: Config) -> "AppState":
        return cls(
            config=config,
            db=Database(config.database_url),
            keys=Keys(load_master_key(config.secret_key_path)),
        )
