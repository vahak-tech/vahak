"""Minimal 5-field UTC POSIX cron parser and next-run calculator (no extra dependencies)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

ALIASES = {
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
}


def _parse_field(
    raw: str, minimum: int, maximum: int, *, sunday_seven: bool = False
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
            start, end = int(lo_raw), int(hi_raw)
        else:
            val = int(base)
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

    def next_after(self, after: datetime) -> datetime:
        utc = after.astimezone(timezone.utc)
        cur = utc.replace(second=0, microsecond=0) + timedelta(minutes=1)
        limit = cur + timedelta(days=366 * 4)
        while cur <= limit:
            if cur.month not in self.months or not self.matches_day(cur):
                cur = (cur + timedelta(days=1)).replace(hour=0, minute=0)
                continue
            if cur.hour not in self.hours:
                cur = (cur + timedelta(hours=1)).replace(minute=0)
                continue
            if cur.minute not in self.minutes:
                cur += timedelta(minutes=1)
                continue
            return cur
        raise ValueError("cron expression does not match any date within 4 years")


def parse_cron(expr: str) -> CronSpec:
    normalized = ALIASES.get(expr.strip().lower(), expr.strip())
    parts = normalized.split()
    if len(parts) != 5:
        raise ValueError("cron expression must have 5 fields (min hour dom month dow) or @alias")
    minutes, _ = _parse_field(parts[0], 0, 59)
    hours, _ = _parse_field(parts[1], 0, 23)
    doms, dom_any = _parse_field(parts[2], 1, 31)
    months, _ = _parse_field(parts[3], 1, 12)
    dows, dow_any = _parse_field(parts[4], 0, 7, sunday_seven=True)
    return CronSpec(minutes, hours, doms, months, dows, dom_any, dow_any)


def validate_cron(expr: str, now: datetime) -> str:
    clean = expr.strip()
    spec = parse_cron(clean)
    spec.next_after(now)
    return clean


def next_cron_time(expr: str, after: datetime) -> datetime:
    return parse_cron(expr).next_after(after)
