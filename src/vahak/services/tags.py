"""Tag normalization and device-to-target scheduling helpers."""

from __future__ import annotations

import re
from collections.abc import Iterable

_TAG_RE = re.compile(r"^[a-z0-9][a-z0-9._:-]{0,63}$")
FANOUT_MODES = ("any_one", "per_tag")


def normalize_tags(raw: Iterable[str] | None, *, max_tags: int = 20) -> list[str]:
    """Return lowercase deduplicated tags matching the worker tag grammar."""
    if not raw:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            raise ValueError("Tags must be strings.")
        tag = item.strip().lower()
        if not tag or not _TAG_RE.match(tag):
            raise ValueError(
                f"Invalid tag {item!r}. Use 1-64 characters from a-z, 0-9, '.', '_', ':', '-'."
            )
        if tag not in seen:
            seen.add(tag)
            out.append(tag)
    if len(out) > max_tags:
        raise ValueError(f"At most {max_tags} tags are supported.")
    return out


def normalize_fanout_mode(mode: str | None) -> str:
    """Validate and default job/source fanout_mode."""
    if mode is None:
        return "any_one"
    if mode not in FANOUT_MODES:
        raise ValueError("fanout_mode must be 'any_one' or 'per_tag'.")
    return mode


def device_matches_target(
    device_tags: Iterable[str] | None,
    required_tag: str | None,
    job_target_tags: Iterable[str] | None = None,
    fanout_mode: str = "any_one",
) -> bool:
    """Return True if a device with ``device_tags`` is eligible to run this target."""
    dev_set = {str(t).strip().lower() for t in (device_tags or ()) if str(t).strip()}
    req = (required_tag or "").strip().lower()
    if req:
        return req in dev_set
    if fanout_mode == "any_one":
        allowed = {str(t).strip().lower() for t in (job_target_tags or ()) if str(t).strip()}
        if allowed:
            return bool(dev_set & allowed)
    return True
