"""Timezone- and DST-aware 5-field POSIX cron parser and quiet-window helpers."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ALIASES = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}

MONTH_NAMES = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

DOW_NAMES = {
    "sun": 0,
    "mon": 1,
    "tue": 2,
    "wed": 3,
    "thu": 4,
    "fri": 5,
    "sat": 6,
}

_OFFSET_RE = re.compile(r"^(?:UTC)?([+-])(\d{2}):(\d{2})$", re.IGNORECASE)
_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def resolve_timezone(name: str | tzinfo | None) -> tzinfo:
    """Resolve an IANA name, UTC/Z, or fixed UTC±HH:MM offset into a tzinfo."""
    if isinstance(name, tzinfo):
        return name
    clean = (name or "UTC").strip()
    if clean.upper() in ("UTC", "Z"):
        return timezone.utc
    m = _OFFSET_RE.match(clean)
    if m:
        sign = 1 if m.group(1) == "+" else -1
        hours, mins = int(m.group(2)), int(m.group(3))
        if hours > 23 or mins > 59:
            raise ValueError(f"Invalid UTC offset timezone: {clean}")
        return timezone(sign * timedelta(hours=hours, minutes=mins), name=clean.upper())
    try:
        return ZoneInfo(clean)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(
            f"Unknown timezone '{clean}'. Use an IANA name like 'America/New_York' or 'UTC'."
        ) from exc


def parse_hhmm(raw: str) -> tuple[int, int]:
    clean = raw.strip()
    m = _HHMM_RE.match(clean)
    if not m:
        raise ValueError(f"Time must be HH:MM (24-hour), got '{raw}'.")
    return int(m.group(1)), int(m.group(2))


def normalize_quiet_window(start: str | None, end: str | None) -> tuple[str | None, str | None]:
    clean_start = start.strip() if start and start.strip() else None
    clean_end = end.strip() if end and end.strip() else None
    if (clean_start is None) != (clean_end is None):
        raise ValueError("Specify both quiet_window_start and quiet_window_end, or neither.")
    if clean_start is None or clean_end is None:
        return None, None
    s_hm = parse_hhmm(clean_start)
    e_hm = parse_hhmm(clean_end)
    if s_hm == e_hm:
        raise ValueError("quiet_window_start and quiet_window_end cannot be the same time.")
    return f"{s_hm[0]:02d}:{s_hm[1]:02d}", f"{e_hm[0]:02d}:{e_hm[1]:02d}"


def is_in_quiet_window(
    utc_dt: datetime, tz: str | tzinfo, start_hhmm: str | None, end_hhmm: str | None
) -> bool:
    if not start_hhmm or not end_hhmm:
        return False
    tzinfo_obj = resolve_timezone(tz)
    aware = (
        utc_dt.replace(tzinfo=timezone.utc)
        if utc_dt.tzinfo is None
        else utc_dt.astimezone(timezone.utc)
    )
    local = aware.astimezone(tzinfo_obj)
    sh, sm = parse_hhmm(start_hhmm)
    eh, em = parse_hhmm(end_hhmm)
    cur_m = local.hour * 60 + local.minute
    start_m = sh * 60 + sm
    end_m = eh * 60 + em
    if start_m < end_m:
        return start_m <= cur_m < end_m
    return cur_m >= start_m or cur_m < end_m


def defer_past_quiet_window(
    utc_dt: datetime, tz: str | tzinfo, start_hhmm: str, end_hhmm: str
) -> datetime:
    """Shift a UTC instant inside a quiet window forward to the local window end (in UTC)."""
    tzinfo_obj = resolve_timezone(tz)
    aware = (
        utc_dt.replace(tzinfo=timezone.utc)
        if utc_dt.tzinfo is None
        else utc_dt.astimezone(timezone.utc)
    )
    local = aware.astimezone(tzinfo_obj)
    sh, sm = parse_hhmm(start_hhmm)
    eh, em = parse_hhmm(end_hhmm)
    cur_m = local.hour * 60 + local.minute
    start_m = sh * 60 + sm
    end_m = eh * 60 + em
    end_date = local.date()
    if start_m > end_m and cur_m >= start_m:
        end_date = end_date + timedelta(days=1)
    wall_end = datetime(end_date.year, end_date.month, end_date.day, eh, em)
    candidate = wall_end.replace(tzinfo=tzinfo_obj, fold=0).astimezone(timezone.utc)
    # Guard spring-forward gap where HH:MM might fall inside a skipped hour.
    if candidate <= aware:
        candidate = aware + timedelta(minutes=1)
    return candidate


def deterministic_jitter_seconds(schedule_id: UUID, slot_at: datetime, max_jitter_s: int) -> int:
    if max_jitter_s <= 0:
        return 0
    digest = hashlib.sha256(f"{schedule_id}:{slot_at.isoformat()}".encode()).digest()
    return int.from_bytes(digest[:4], "big") % (max_jitter_s + 1)


def _parse_token(raw: str, names: dict[str, int] | None) -> int:
    clean = raw.strip().lower()
    if names and clean in names:
        return names[clean]
    return int(clean)


def _parse_field(
    raw: str,
    minimum: int,
    maximum: int,
    *,
    sunday_seven: bool = False,
    names: dict[str, int] | None = None,
) -> tuple[set[int], bool]:
    text = raw.strip()
    if not text:
        raise ValueError("empty cron field")
    wildcard = text == "*"
    out: set[int] = set()
    for part in text.split(","):
        if "/" in part:
            base, step_raw = part.split("/", 1)
            step = int(step_raw)
            if step <= 0:
                raise ValueError("cron step must be >= 1")
        else:
            base, step = part, 1

        if base == "*":
            start, end = minimum, maximum
        elif "-" in base:
            lo_raw, hi_raw = base.split("-", 1)
            start, end = _parse_token(lo_raw, names), _parse_token(hi_raw, names)
        else:
            val = _parse_token(base, names)
            if sunday_seven and val == 7:
                val = 0
            if not (minimum <= val <= maximum):
                raise ValueError(f"cron value {val} out of range {minimum}..{maximum}")
            if step > 1:
                raise ValueError("step requires a range or '*'")
            out.add(val)
            continue

        if not (minimum <= start <= end <= maximum):
            raise ValueError(f"cron range {start}-{end} out of bounds {minimum}..{maximum}")
        for val in range(start, end + 1, step):
            out.add(0 if (sunday_seven and val == 7) else val)
    return out, wildcard


@dataclass(frozen=True)
class CronSpec:
    minutes: set[int]
    hours: set[int]
    doms: set[int]
    months: set[int]
    dows: set[int]
    dom_any: bool
    dow_any: bool

    def matches_day(self, dt: datetime) -> bool:
        if dt.month not in self.months:
            return False
        dom_ok = dt.day in self.doms
        cron_dow = (dt.weekday() + 1) % 7
        dow_ok = cron_dow in self.dows
        if not self.dom_any and not self.dow_any:
            return dom_ok or dow_ok
        return dom_ok and dow_ok

    def next_after(self, after: datetime, tz: str | tzinfo = "UTC") -> datetime:
        """Compute the next UTC occurrence strictly after `after`, honoring wall-clock DST rules."""
        tzinfo_obj = resolve_timezone(tz)
        after_utc = (
            after.replace(tzinfo=timezone.utc)
            if after.tzinfo is None
            else after.astimezone(timezone.utc)
        )
        local_after = after_utc.astimezone(tzinfo_obj)
        wall = local_after.replace(tzinfo=None, second=0, microsecond=0) + timedelta(minutes=1)
        limit = wall + timedelta(days=366 * 4)

        while wall <= limit:
            if wall.month not in self.months or not self.matches_day(wall):
                wall = (wall + timedelta(days=1)).replace(hour=0, minute=0)
                continue
            if wall.hour not in self.hours:
                wall = (wall + timedelta(hours=1)).replace(minute=0)
                continue
            if wall.minute not in self.minutes:
                wall += timedelta(minutes=1)
                continue

            cand_local = wall.replace(tzinfo=tzinfo_obj, fold=0)
            cand_utc = cand_local.astimezone(timezone.utc)
            # Skip spring-forward nonexistent wall times (roundtrip shifts the hour/minute).
            if cand_utc.astimezone(tzinfo_obj).replace(tzinfo=None) != wall:
                wall += timedelta(minutes=1)
                continue
            # Skip fall-back duplicate occurrence if fold=0 already passed.
            if cand_utc <= after_utc:
                wall += timedelta(minutes=1)
                continue
            return cand_utc
        raise ValueError("cron expression does not match any date within 4 years")


def parse_cron(expr: str) -> CronSpec:
    normalized = ALIASES.get(expr.strip().lower(), expr.strip())
    parts = normalized.split()
    if len(parts) != 5:
        raise ValueError("cron expression must have 5 fields (min hour dom month dow) or @alias")
    minutes, _ = _parse_field(parts[0], 0, 59)
    hours, _ = _parse_field(parts[1], 0, 23)
    doms, dom_any = _parse_field(parts[2], 1, 31)
    months, _ = _parse_field(parts[3], 1, 12, names=MONTH_NAMES)
    dows, dow_any = _parse_field(parts[4], 0, 7, sunday_seven=True, names=DOW_NAMES)
    return CronSpec(minutes, hours, doms, months, dows, dom_any, dow_any)


def validate_cron(expr: str, now: datetime, tz: str | tzinfo = "UTC") -> str:
    clean = expr.strip()
    spec = parse_cron(clean)
    spec.next_after(now, tz=tz)
    return clean


def next_cron_time(expr: str, after: datetime, tz: str | tzinfo = "UTC") -> datetime:
    return parse_cron(expr).next_after(after, tz=tz)
