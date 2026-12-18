"""What one running server holds."""

import asyncio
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
    schedule_wake: asyncio.Event = field(default_factory=asyncio.Event)
    s3_transport: Any = None
    alert_transport: Any = None
    seed_transport: Any = None
    nudge_transport: Any = None

    def wake_scheduler(self) -> None:
        self.schedule_wake.set()

    @classmethod
    def open(cls, config: Config) -> "AppState":
        return cls(
            config=config,
            db=Database.from_config(config),
            keys=Keys(load_master_key(config.secret_key_path)),
        )
