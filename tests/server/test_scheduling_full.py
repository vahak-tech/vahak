"""Comprehensive tests for full commercial scheduling (Pro+ feature)."""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import json
from datetime import datetime, timedelta, timezone, tzinfo
from uuid import UUID, uuid4

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import select
from typer.testing import CliRunner

from vahak.cli import app as cli_app
from vahak.commercial import schedules
from vahak.commercial.keys import sign_license
from vahak.commercial.models import LicenseClaims
from vahak.commercial.schedules import cron
from vahak.config import Config
from vahak.ids import utcnow
from vahak.models import Bundle, Source
from vahak.tasks import reaper


class _SyntheticDstTz(tzinfo):
    """Deterministic DST timezone for cross-platform spring/fall-back tests.

    Transitions inside 2026-06-01 (UTC):
    - Spring forward at 06:00 UTC (wall clock jumps 02:00 -> 03:00, offset -4 -> -3).
    - Fall back on 2026-11-01 at 06:00 UTC (wall clock 02:00 -> 01:00, offset -3 -> -4).
    """

    SPRING_UTC = datetime(2026, 6, 1, 6, 0, tzinfo=timezone.utc)
    FALL_UTC = datetime(2026, 11, 1, 6, 0, tzinfo=timezone.utc)

    def _is_dst_utc(self, utc_dt: datetime) -> bool:
        naive_utc = utc_dt.replace(tzinfo=None)
        return (
            self.SPRING_UTC.replace(tzinfo=None)
            <= naive_utc
            < self.FALL_UTC.replace(tzinfo=None)
        )

    def utcoffset(self, dt: datetime | None) -> timedelta:
        if dt is None:
            return timedelta(hours=-4)
        return timedelta(hours=-3) if self.dst(dt) else timedelta(hours=-4)

    def dst(self, dt: datetime | None) -> timedelta:
        if dt is None:
            return timedelta(0)
        wall = dt.replace(tzinfo=None)
        if datetime(2026, 6, 1, 2, 0) <= wall < datetime(2026, 11, 1, 1, 0):
            return timedelta(hours=1)
        if datetime(2026, 11, 1, 1, 0) <= wall < datetime(2026, 11, 1, 2, 0):
            return timedelta(hours=1) if dt.fold == 0 else timedelta(0)
        return timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        return "SDT" if self.dst(dt) else "SST"

    def fromutc(self, dt: datetime) -> datetime:
        if dt.tzinfo is not self:
            raise ValueError("fromutc: non-self tzinfo")
        if self._is_dst_utc(dt):
            return (dt + timedelta(hours=-3)).replace(fold=0)
        # Disambiguate repeated fall-back hour 01:00..02:00 (06:00..07:00 UTC -> fold=1).
        naive = dt.replace(tzinfo=None)
        fall = self.FALL_UTC.replace(tzinfo=None)
        fold = 1 if fall <= naive < fall + timedelta(hours=1) else 0
        return (dt + timedelta(hours=-4)).replace(fold=fold)


async def _enable_pro_license(admin, state) -> str:
    priv = Ed25519PrivateKey.generate()
    pub = base64.b64encode(
        priv.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
    ).decode("ascii")
    state.config = dataclasses.replace(state.config, license_public_key=pub)
    token = sign_license(
        priv,
        LicenseClaims(
            license_id=uuid4(),
            edition="pro",
            holder="Schedule Test",
            email="sched@example.test",
            seats=1,
            lifetime=True,
            issued_at=datetime.now(timezone.utc),
        ),
    )
    res = await admin.put("/api/license", json={"license_key": token})
    assert res.status_code == 200, res.text
    return token


async def _create_bundled_source(admin, state, name: str = "SchedSrc") -> dict:
    src = (
        await admin.post(
            "/api/sources",
            json={"name": name, "base_url": "https://sched.example.com"},
        )
    ).json()
    async with state.db.write() as session:
        src_row = await session.scalar(
            select(Source).where(Source.id == UUID(src["id"]))
        )
        assert src_row is not None
        bundle = Bundle(
            org_id=src_row.org_id,
            name=f"{name}-bundle",
            version=1,
            sha256="a" * 64,
            size_bytes=42,
            manifest={
                "entrypoint": "main.py",
                "python_version": "3.12",
                "packages": [],
                "allowed_hosts": [],
                "limits": {
                    "memory_mb": 256,
                    "cpus": 1.0,
                    "pids": 64,
                    "timeout_s": 30,
                    "output_bytes": 1_000_000,
                },
                "needs_browser": False,
            },
            signature="{}",
            signing_key_fingerprint="stub",
        )
        session.add(bundle)
        await session.flush()
        src_row.instruction = {
            "bundle_id": str(bundle.id),
            "sha256": "a" * 64,
            "version": 1,
            "entrypoint": "main.py",
            "params": {},
        }
        src_row.instruction_version = 1
    return src


def test_cron_named_fields_offsets_and_dst_handling():
    tz = _SyntheticDstTz()
    # Named month and weekday range: Jan Mon-Fri at 09:00 UTC+05:30 -> 03:30 UTC.
    jan_thu = cron.next_cron_time(
        "0 9 * JAN MON-FRI",
        datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc),
        tz="UTC+05:30",
    )
    assert jan_thu == datetime(2026, 1, 1, 3, 30, tzinfo=timezone.utc)

    # Spring-forward: 02:30 does not exist on 2026-06-01 -> skip to 2026-06-02 02:30 SDT.
    spring_next = cron.next_cron_time(
        "30 2 * * *",
        datetime(2026, 6, 1, 5, 30, tzinfo=timezone.utc),
        tz=tz,
    )
    assert spring_next == datetime(2026, 6, 2, 5, 30, tzinfo=timezone.utc)

    # Fall-back: 01:30 occurs once at fold=0 (04:30 UTC), NOT duplicated at 05:30 UTC (fold=1).
    fall_first = cron.next_cron_time(
        "30 1 * * *",
        datetime(2026, 11, 1, 4, 0, tzinfo=timezone.utc),
        tz=tz,
    )
    assert fall_first == datetime(2026, 11, 1, 4, 30, tzinfo=timezone.utc)
    fall_next = cron.next_cron_time("30 1 * * *", fall_first, tz=tz)
    assert fall_next == datetime(2026, 11, 2, 5, 30, tzinfo=timezone.utc)

    # Overnight quiet window check & defer.
    in_night = datetime(2026, 12, 9, 23, 30, tzinfo=timezone.utc)
    assert cron.is_in_quiet_window(in_night, "UTC", "22:00", "06:00") is True
    assert cron.defer_past_quiet_window(in_night, "UTC", "22:00", "06:00") == datetime(
        2026, 12, 10, 6, 0, tzinfo=timezone.utc
    )


async def test_commercial_gating_preview_and_cli_for_schedules(
    admin, state, monkeypatch
):
    # Community unlicensed blocks all /api/schedules* endpoints + CLI.
    for method, path, payload in (
        ("GET", "/api/schedules", None),
        (
            "POST",
            "/api/schedules/preview",
            {"kind": "cron", "cron_expr": "0 * * * *", "timezone": "UTC+05:30"},
        ),
    ):
        res = await admin.request(method, path, json=payload)
        assert res.status_code == 403
        assert res.json()["error"]["code"] == "license_required"

    monkeypatch.setattr(Config, "from_env", classmethod(lambda cls: state.config))
    cli_denied = await asyncio.to_thread(
        CliRunner().invoke, cli_app, ["schedule", "list"]
    )
    assert cli_denied.exit_code == 1
    assert "Scheduled jobs require an active Vahak Pro" in cli_denied.output

    # Pro license unlocks API, preview, scheduler engine, and CLI.
    await _enable_pro_license(admin, state)
    preview = await admin.post(
        "/api/schedules/preview",
        json={
            "kind": "cron",
            "cron_expr": "0 9 * * MON-FRI",
            "timezone": "UTC+05:30",
            "jitter_seconds": 30,
            "count": 3,
        },
    )
    assert preview.status_code == 200, preview.text
    upcoming = preview.json()["upcoming"]
    assert len(upcoming) == 3
    assert "+05:30" in upcoming[0]["local_time"]

    src = await _create_bundled_source(admin, state, "CliSrc")
    created = await admin.post(
        "/api/schedules",
        json={
            "source_id": src["id"],
            "name": "Morning Sync",
            "kind": "cron",
            "cron_expr": "0 9 * * *",
            "timezone": "UTC+05:30",
            "urls": [
                "https://sched.example.com/feed?d={{local_date}}&n={{run_number}}"
            ],
            "parameters": {"slot": "{{scheduled_for}}", "prev": "{{previous_run_at}}"},
        },
    )
    assert created.status_code == 201, created.text
    sched = created.json()

    # Temporarily downgrade config key so license appears invalid -> reaper must NOT fire schedule.
    good_pub = state.config.license_public_key
    state.config = dataclasses.replace(state.config, license_public_key="invalid-pub")
    future = utcnow() + timedelta(days=2)
    pass_res = await schedules.run_due_pass(state, now=future)
    assert pass_res.jobs == []
    state.config = dataclasses.replace(state.config, license_public_key=good_pub)

    # Now CLI schedule list/run/runs succeed.
    cli_list = await asyncio.to_thread(
        CliRunner().invoke, cli_app, ["schedule", "list"]
    )
    assert cli_list.exit_code == 0, cli_list.output
    assert "Morning Sync" in cli_list.output

    cli_run = await asyncio.to_thread(
        CliRunner().invoke, cli_app, ["schedule", "run", sched["id"]]
    )
    assert cli_run.exit_code == 0, cli_run.output

    cli_runs = await asyncio.to_thread(
        CliRunner().invoke, cli_app, ["schedule", "runs", sched["id"]]
    )
    assert cli_runs.exit_code == 0, cli_runs.output
    assert "manual" in cli_runs.output


async def test_drift_free_slots_jitter_quiet_windows_bounds_and_dynamic_payloads(
    admin, state
):
    await _enable_pro_license(admin, state)
    src = await _create_bundled_source(admin, state, "WindowSrc")

    # 1) Drift-free slots + deterministic jitter + dynamic payloads + max_runs.
    created = (
        await admin.post(
            "/api/schedules",
            json={
                "source_id": src["id"],
                "name": "GridJitter",
                "kind": "interval",
                "interval_seconds": 300,
                "jitter_seconds": 20,
                "max_runs": 2,
                "overlap_policy": "allow",
                "urls": ["https://sched.example.com/{{scheduled_date}}/{{run_number}}"],
                "parameters": {"run": "{{run_number}}", "prev": "{{previous_run_at}}"},
            },
        )
    ).json()
    sched_id = UUID(created["id"])
    first_slot = datetime.fromisoformat(created["next_slot_at"])
    first_wake = datetime.fromisoformat(created["next_run_at"])
    assert timedelta(0) <= (first_wake - first_slot) <= timedelta(seconds=20)

    # Trigger 140s late after wake time -> next_slot_at advances from first_slot (+300s), NOT now!
    late_now = first_wake + timedelta(seconds=140)
    pass1 = await schedules.run_due_pass(state, now=late_now)
    assert len(pass1.jobs) == 1
    assert pass1.jobs[0].parameters == {"run": "1", "prev": ""}

    after1 = (await admin.get(f"/api/schedules/{sched_id}")).json()
    second_slot = datetime.fromisoformat(after1["next_slot_at"])
    assert second_slot == first_slot + timedelta(seconds=300)

    # Second pass hits max_runs=2 -> runs and auto-disables with paused_reason='max_runs_reached'.
    pass2 = await schedules.run_due_pass(state, now=second_slot + timedelta(seconds=25))
    assert len(pass2.jobs) == 1
    assert pass2.jobs[0].parameters["run"] == "2"
    assert pass2.jobs[0].parameters["prev"] != ""

    after2 = (await admin.get(f"/api/schedules/{sched_id}")).json()
    assert after2["enabled"] is False
    assert after2["paused_reason"] == "max_runs_reached"
    assert after2["run_count"] == 2

    runs_res = (await admin.get(f"/api/schedules/{sched_id}/runs")).json()["runs"]
    assert len(runs_res) == 2
    assert runs_res[0]["drift_ms"] >= 0

    # 2) Quiet window 'skip' logs skipped run with reason 'quiet_window'; 'defer' shifts past end.
    q_skip = (
        await admin.post(
            "/api/schedules",
            json={
                "source_id": src["id"],
                "name": "QuietSkip",
                "kind": "cron",
                "cron_expr": "0 * * * *",
                "quiet_window_start": "00:00",
                "quiet_window_end": "23:59",
                "quiet_window_policy": "skip",
                "urls": ["https://sched.example.com/q"],
            },
        )
    ).json()
    q_slot = datetime.fromisoformat(q_skip["next_run_at"]) + timedelta(seconds=5)
    q_pass = await schedules.run_due_pass(state, now=q_slot)
    assert q_pass.jobs == []
    q_runs = (await admin.get(f"/api/schedules/{q_skip['id']}/runs")).json()["runs"]
    assert q_runs[0]["outcome"] == "skipped"
    assert q_runs[0]["skip_reason"] == "quiet_window"

    q_defer = (
        await admin.post(
            "/api/schedules",
            json={
                "source_id": src["id"],
                "name": "QuietDefer",
                "kind": "cron",
                "cron_expr": "30 2 * * *",
                "quiet_window_start": "01:00",
                "quiet_window_end": "05:00",
                "quiet_window_policy": "defer",
                "urls": ["https://sched.example.com/d"],
            },
        )
    ).json()
    deferred_slot = datetime.fromisoformat(q_defer["next_slot_at"])
    assert (deferred_slot.hour, deferred_slot.minute) == (5, 0)


async def test_misfire_overlap_policies_wakeup_and_failure_circuit_breaker(
    admin, state, make_vahan
):
    await _enable_pro_license(admin, state)
    received_alerts: list[dict] = []
    state.alert_transport = httpx.MockTransport(
        lambda req: (
            received_alerts.append(json.loads(req.content)),
            httpx.Response(200, json={"ok": True}),
        )[1]
    )

    src = await _create_bundled_source(admin, state, "PolicySrc")
    await admin.post(
        "/api/alerts",
        json={
            "name": "SchedAlert",
            "kind": "webhook",
            "events": ["schedule_failed", "schedule_paused", "schedule_skipped"],
            "endpoint_url": "https://hooks.example.com/sched",
        },
    )

    # 1) Misfire 'catchup' replays missed slots (with trigger_kind='catchup' & 'scheduled').
    catchup_sched = (
        await admin.post(
            "/api/schedules",
            json={
                "source_id": src["id"],
                "name": "Catchup",
                "kind": "interval",
                "interval_seconds": 60,
                "misfire_policy": "catchup",
                "overlap_policy": "allow",
                "urls": ["https://sched.example.com/c"],
            },
        )
    ).json()
    first_due = datetime.fromisoformat(catchup_sched["next_run_at"])
    # Jump 3.5 minutes forward -> should catch up 3 slots (+current 4th).
    catchup_res = await schedules.run_due_pass(
        state, now=first_due + timedelta(seconds=190)
    )
    assert len(catchup_res.jobs) == 4
    c_runs = (await admin.get(f"/api/schedules/{catchup_sched['id']}/runs")).json()[
        "runs"
    ]
    assert {r["trigger_kind"] for r in c_runs} == {"catchup", "scheduled"}

    # Clean up catchup schedule before testing single-active overlap & failure policies.
    await admin.delete(f"/api/schedules/{catchup_sched['id']}")

    # 2) Misfire 'skip' with misfire_grace_seconds=30 records 'misfire_skipped'.
    misfire_sched = (
        await admin.post(
            "/api/schedules",
            json={
                "source_id": src["id"],
                "name": "GraceSkip",
                "kind": "interval",
                "interval_seconds": 300,
                "misfire_policy": "skip",
                "misfire_grace_seconds": 30,
                "urls": ["https://sched.example.com/m"],
            },
        )
    ).json()
    m_due = datetime.fromisoformat(misfire_sched["next_run_at"])
    m_res = await schedules.run_due_pass(state, now=m_due + timedelta(seconds=90))
    assert m_res.jobs == []
    m_runs = (await admin.get(f"/api/schedules/{misfire_sched['id']}/runs")).json()[
        "runs"
    ]
    assert m_runs[0]["skip_reason"] == "misfire_skipped"
    await admin.delete(f"/api/schedules/{misfire_sched['id']}")

    # 3) Overlap 'queue' & 'cancel_previous'.
    q_sched = (
        await admin.post(
            "/api/schedules",
            json={
                "source_id": src["id"],
                "name": "QueueAndCancel",
                "kind": "interval",
                "interval_seconds": 60,
                "overlap_policy": "queue",
                "max_consecutive_failures": 2,
                "urls": ["https://sched.example.com/q"],
            },
        )
    ).json()
    q_due = datetime.fromisoformat(q_sched["next_run_at"])
    # Start first job.
    r1 = await schedules.run_due_pass(state, now=q_due + timedelta(seconds=5))
    assert len(r1.jobs) == 1
    first_job_id = r1.jobs[0].id

    # Second slot overlaps -> queues 1 pending run instead of skipping or double-running.
    r2 = await schedules.run_due_pass(state, now=q_due + timedelta(seconds=70))
    assert r2.jobs == []
    mid = (await admin.get(f"/api/schedules/{q_sched['id']}")).json()
    assert mid["queued_runs"] == 1

    # Complete first_job via real Vahan with 500 error -> marks failure #1, clears active,
    # and background wakeup (or next due pass) drains the queued run!
    vahan = await make_vahan("sched-worker")
    g1 = (await vahan.next(job_id=str(first_job_id))).json()
    att1 = g1["attempt"]["id"]
    await vahan.result(
        att1, status="failed", kind="navigation", http_status=500, error="http_500"
    )

    await schedules.run_due_pass(state, now=q_due + timedelta(seconds=80))
    d_runs = (await admin.get(f"/api/schedules/{q_sched['id']}/runs")).json()["runs"]
    queued_run = next((r for r in d_runs if r["trigger_kind"] == "queued"), None)
    assert queued_run is not None and queued_run["job_id"] is not None
    second_job_id = queued_run["job_id"]
    assert UUID(second_job_id) != first_job_id

    # Switch to cancel_previous -> aborts second_job and starts third_job immediately!
    await admin.patch(
        f"/api/schedules/{q_sched['id']}", json={"overlap_policy": "cancel_previous"}
    )
    q_next = datetime.fromisoformat(
        (await admin.get(f"/api/schedules/{q_sched['id']}")).json()["next_run_at"]
    )
    r3 = await schedules.run_due_pass(state, now=q_next + timedelta(seconds=5))
    assert len(r3.jobs) == 1
    third_job_id = r3.jobs[0].id
    second_job = (await admin.get(f"/api/jobs/{second_job_id}")).json()
    assert second_job["status"] == "aborted"

    # Complete third_job with failure -> consecutive_failures hits 2 -> auto-pauses & alerts.
    g3 = (await vahan.next(job_id=str(third_job_id))).json()
    att3 = g3["attempt"]["id"]
    await vahan.result(
        att3, status="failed", kind="navigation", http_status=500, error="http_500"
    )

    paused_view = (await admin.get(f"/api/schedules/{q_sched['id']}")).json()
    assert paused_view["enabled"] is False
    assert paused_view["paused_reason"] == "consecutive_failures"
    assert paused_view["consecutive_failures"] == 2
    assert any(a["event"] == "schedule_paused" for a in received_alerts)

    # Re-enabling clears paused_reason and resets consecutive_failures, and precision wakeup works.
    resumed = (
        await admin.patch(f"/api/schedules/{q_sched['id']}", json={"enabled": True})
    ).json()
    assert resumed["enabled"] is True
    assert resumed["paused_reason"] is None
    assert resumed["consecutive_failures"] == 0
    delay = await schedules.next_wakeup_delay(state)
    assert 0.0 <= delay <= 60.0

    # Verify wake_scheduler unblocks schedule_wake immediately.
    state.schedule_wake.clear()
    state.wake_scheduler()
    await asyncio.wait_for(state.schedule_wake.wait(), timeout=1.0)
    _ = reaper
