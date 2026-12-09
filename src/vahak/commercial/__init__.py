"""Vahak commercial licensing package."""

from vahak.commercial import schedules
from vahak.commercial.api import router
from vahak.commercial.guard import SeatLimitError, ensure_seat_available, require_feature
from vahak.commercial.models import Edition, Entitlements, FeatureFlags, LicenseClaims, LicenseState
from vahak.commercial.store import current_entitlements, install_license, remove_license

__all__ = [
    "Edition",
    "Entitlements",
    "FeatureFlags",
    "LicenseClaims",
    "LicenseState",
    "SeatLimitError",
    "current_entitlements",
    "ensure_seat_available",
    "install_license",
    "remove_license",
    "require_feature",
    "router",
    "schedules",
]
