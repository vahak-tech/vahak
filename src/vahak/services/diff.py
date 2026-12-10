"""Multi-artifact unpacking and server-side diff helpers."""

from __future__ import annotations

import difflib
import io
import json
import zipfile
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from vahak.models import Page
from vahak.services import storage
from vahak.services.access import get_owned
from vahak.state import AppState

_MAX_DIFF_BYTES = 2_000_000


def unpack_page_artifacts(raw: bytes) -> dict[str, bytes] | None:
    """Return ``{filename: bytes}`` when ``raw`` is a multi-artifact ZIP archive."""
    if not raw.startswith(b"PK\x03\x04"):
        return None
    try:
        with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
            names = [n for n in zf.namelist() if not n.endswith("/")]
            if not names:
                return None
            return {n: zf.read(n) for n in sorted(names)}
    except (zipfile.BadZipFile, ValueError):
        return None


def extract_primary_content(raw: bytes) -> tuple[bytes, str, list[str]]:
    """Return ``(primary_bytes, primary_name, all_artifact_names)`` for stored page bytes."""
    artifacts = unpack_page_artifacts(raw)
    if artifacts is None:
        return raw, "result", []
    names = sorted(artifacts)
    for preferred in ("result.json", "content.md", "document.md"):
        if preferred in artifacts:
            return artifacts[preferred], preferred, names
    for name in names:
        if name.endswith((".json", ".md", ".txt", ".html")):
            return artifacts[name], name, names
    first = names[0]
    return artifacts[first], first, names


def _flatten_dict(obj: Any, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(obj, dict):
        for key in sorted(obj):
            full = f"{prefix}.{key}" if prefix else str(key)
            val = obj[key]
            if isinstance(val, dict) and val:
                out.update(_flatten_dict(val, full))
            else:
                out[full] = val
    elif prefix:
        out[prefix] = obj
    else:
        out["$"] = obj
    return out


def compute_json_diff(old_val: Any, new_val: Any, *, max_changes: int = 100) -> dict[str, Any]:
    """Compute structured key-level delta between two parsed JSON values."""
    if not isinstance(old_val, dict) or not isinstance(new_val, dict):
        changed = old_val != new_val
        modified = [{"key": "$", "old": old_val, "new": new_val}] if changed else []
        return {
            "added": [],
            "removed": [],
            "modified": modified,
            "total_changes": len(modified),
        }

    old_flat = _flatten_dict(old_val)
    new_flat = _flatten_dict(new_val)
    added: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []
    for key in sorted(set(old_flat) | set(new_flat)):
        in_old = key in old_flat
        in_new = key in new_flat
        if not in_old and in_new:
            if len(added) + len(removed) + len(modified) < max_changes:
                added.append({"key": key, "new": new_flat[key]})
        elif in_old and not in_new:
            if len(added) + len(removed) + len(modified) < max_changes:
                removed.append({"key": key, "old": old_flat[key]})
        elif old_flat[key] != new_flat[key]:
            if len(added) + len(removed) + len(modified) < max_changes:
                modified.append({"key": key, "old": old_flat[key], "new": new_flat[key]})
    total = (
        len([k for k in new_flat if k not in old_flat])
        + len([k for k in old_flat if k not in new_flat])
        + len([k for k in old_flat if k in new_flat and old_flat[k] != new_flat[k]])
    )
    return {"added": added, "removed": removed, "modified": modified, "total_changes": total}


def format_json_delta_summary(diff: dict[str, Any], *, limit: int = 3) -> str:
    """Render a compact single-line summary suitable for alerts and webhooks."""
    parts: list[str] = []
    for item in diff.get("modified", []):
        parts.append(f"{item['key']}: {item['old']!r} -> {item['new']!r}")
    for item in diff.get("added", []):
        parts.append(f"+{item['key']}={item['new']!r}")
    for item in diff.get("removed", []):
        parts.append(f"-{item['key']}")
    if not parts:
        return ""
    shown = parts[:limit]
    extra = len(parts) - len(shown)
    suffix = f" (+{extra} more)" if extra > 0 else ""
    return "; ".join(shown) + suffix


def _parse_text_and_json(raw: bytes) -> tuple[str | None, Any | None, list[str]]:
    primary, _name, artifacts = extract_primary_content(raw[:_MAX_DIFF_BYTES])
    try:
        text = primary.decode("utf-8")
    except UnicodeDecodeError:
        return None, None, artifacts
    try:
        parsed = json.loads(text)
    except ValueError:
        return text, None, artifacts
    pretty = json.dumps(parsed, indent=2, sort_keys=True, ensure_ascii=False)
    return pretty, parsed, artifacts


async def compute_page_diff(
    session: AsyncSession,
    state: AppState,
    *,
    org_id: UUID,
    page_id: UUID,
    context: int = 3,
    current_bytes: bytes | None = None,
    previous_bytes: bytes | None = None,
) -> dict[str, Any]:
    """Compute structured text + JSON diff between ``page_id`` and its ``previous_page_id``."""
    page = await get_owned(session, Page, org_id, page_id)
    base: dict[str, Any] = {
        "page_id": str(page.id),
        "url": page.url,
        "required_tag": page.required_tag or None,
        "changed": page.changed,
        "content_hash": page.content_hash,
        "previous_hash": page.previous_hash,
        "previous_page_id": str(page.previous_page_id) if page.previous_page_id else None,
        "has_previous": page.previous_page_id is not None,
    }
    if page.previous_page_id is None:
        return {**base, "mode": "none", "hunks": [], "json_diff": None}

    prev_page = await get_owned(session, Page, org_id, page.previous_page_id)
    curr_raw = (
        current_bytes
        if current_bytes is not None
        else await storage.load_offloaded_bytes(session, state, page)
    )
    prev_raw = (
        previous_bytes
        if previous_bytes is not None
        else await storage.load_offloaded_bytes(session, state, prev_page)
    )
    if curr_raw is None or prev_raw is None:
        return {
            **base,
            "mode": "unavailable",
            "available_current": curr_raw is not None,
            "available_previous": prev_raw is not None,
            "hunks": [],
            "json_diff": None,
        }

    curr_text, curr_json, curr_artifacts = _parse_text_and_json(curr_raw)
    prev_text, prev_json, prev_artifacts = _parse_text_and_json(prev_raw)
    if curr_text is None or prev_text is None:
        return {
            **base,
            "mode": "binary",
            "artifacts": curr_artifacts,
            "previous_artifacts": prev_artifacts,
            "hunks": [],
            "json_diff": None,
        }

    diff_lines = list(
        difflib.unified_diff(
            prev_text.splitlines(),
            curr_text.splitlines(),
            fromfile=f"previous ({prev_page.fetched_at.isoformat()})",
            tofile=f"current ({page.fetched_at.isoformat()})",
            n=context,
            lineterm="",
        )
    )
    added_lines = sum(1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++"))
    removed_lines = sum(1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---"))
    json_diff = (
        compute_json_diff(prev_json, curr_json)
        if curr_json is not None and prev_json is not None
        else None
    )
    mode = "json" if json_diff is not None else "text"
    return {
        **base,
        "mode": mode,
        "artifacts": curr_artifacts,
        "previous_artifacts": prev_artifacts,
        "added_lines": added_lines,
        "removed_lines": removed_lines,
        "hunks": diff_lines[:2000],
        "truncated": len(diff_lines) > 2000,
        "json_diff": json_diff,
        "delta_summary": format_json_delta_summary(json_diff) if json_diff else None,
    }
