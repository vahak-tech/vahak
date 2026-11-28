from datetime import datetime, timezone
from uuid import UUID

from uuid6 import uuid7


def new_id() -> UUID:
    return UUID(int=uuid7().int)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
