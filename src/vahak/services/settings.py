"""instance_settings: instance-wide values with no org_id."""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from vahak.ids import utcnow
from vahak.models import InstanceSetting

DEPLOYMENT_MODE = "deployment_mode"
DEFAULT_ORG_ID = "default_org_id"
MAX_LOSS_RETRIES = "max_loss_retries"  # null means unlimited
TRUSTED_PROXIES = "trusted_proxies"
ALLOW_PRIVATE_STORAGE = "allow_private_storage_endpoints"
PILOT_PUBLIC_KEY = "pilot_public_key"
COMMERCIAL_LICENSE = "commercial_license"

DEFAULTS: dict[str, Any] = {
    MAX_LOSS_RETRIES: 3,
    TRUSTED_PROXIES: [],
    ALLOW_PRIVATE_STORAGE: False,
    PILOT_PUBLIC_KEY: None,
    COMMERCIAL_LICENSE: None,
}


async def get(session: AsyncSession, key: str) -> Any:
    row = await session.get(InstanceSetting, key)
    return DEFAULTS.get(key) if row is None else row.value


async def put(session: AsyncSession, key: str, value: Any) -> None:
    row = await session.get(InstanceSetting, key)
    if row is None:
        session.add(InstanceSetting(key=key, value=value, updated_at=utcnow()))
    else:
        row.value, row.updated_at = value, utcnow()
