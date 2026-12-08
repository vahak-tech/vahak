"""Tests for BlockPolicy scheduling, Job.parameters, PATCH /devices/{id}, and PilotKey rotation."""

import base64
from pathlib import Path
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import select

from vahak import signing
from vahak.models import DeviceCommand, Event, Source
from vahak_protocol.sandbox import key_fingerprint


def _pub_b64(key: Ed25519PrivateKey) -> str:
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode("ascii")


async def test_block_policy_pause_stops_job_and_clears_device_assignment(admin, make_vahan):
    vahan = await make_vahan("worker-a", "203.0.113.10")
    source = (
        await admin.post(
            "/api/sources",
            json={
                "name": "PausedOnBlock",
                "base_url": "https://pause.example.com",
                "block_policy": "pause",
            },
        )
    ).json()
    job = (
        await admin.post(
            "/api/jobs",
            json={
                "source_id": source["id"],
                "urls": [
                    "https://pause.example.com/1",
                    "https://pause.example.com/2",
                ],
            },
        )
    ).json()
    patched = await admin.patch(
        f"/api/devices/{vahan.device_id}", json={"assigned_job_id": job["id"]}
    )
    assert patched.status_code == 200
    assert patched.json()["assigned_job_id"] == job["id"]

    grant = (await vahan.next()).json()
    res = await vahan.result(
        grant["attempt"]["id"], status="failed", http_status=403, signal="blocked"
    )
    assert res.status_code == 200

    job_after = (await admin.get(f"/api/jobs/{job['id']}")).json()
    assert job_after["status"] == "paused"

    dev_after = (await admin.get(f"/api/devices/{vahan.device_id}")).json()
    assert dev_after["assigned_job_id"] is None

    # No further grants from the paused job.
    assert (await vahan.next()).status_code == 204


async def test_block_policy_other_source_switches_source_on_block(admin, make_vahan):
    vahan = await make_vahan("worker-b", "203.0.113.20")
    src_a = (
        await admin.post(
            "/api/sources",
            json={
                "name": "SourceA",
                "base_url": "https://a.example.com",
                "block_policy": "other_source",
            },
        )
    ).json()
    src_b = (
        await admin.post(
            "/api/sources",
            json={
                "name": "SourceB",
                "base_url": "https://b.example.com",
            },
        )
    ).json()
    job_a1 = (
        await admin.post(
            "/api/jobs",
            json={
                "source_id": src_a["id"],
                "urls": ["https://a.example.com/1", "https://a.example.com/2"],
            },
        )
    ).json()
    job_a2 = (
        await admin.post(
            "/api/jobs",
            json={"source_id": src_a["id"], "urls": ["https://a2.example.com/1"]},
        )
    ).json()
    job_b = (
        await admin.post(
            "/api/jobs",
            json={"source_id": src_b["id"], "urls": ["https://b.example.com/1"]},
        )
    ).json()

    await admin.patch(f"/api/devices/{vahan.device_id}", json={"assigned_job_id": job_a1["id"]})
    grant1 = (await vahan.next()).json()
    assert grant1["job"]["id"] == job_a1["id"]

    await vahan.result(grant1["attempt"]["id"], status="failed", http_status=403, signal="blocked")

    # Pinned job is now blocked for this device, and other_source skips job_a2 too.
    grant2 = (await vahan.next()).json()
    assert grant2["job"]["id"] == job_b["id"]
    assert job_a2["id"] != grant2["job"]["id"]


async def test_block_policy_queue_falls_through_when_assigned_job_is_blocked(admin, make_vahan):
    vahan = await make_vahan("worker-q", "203.0.113.30")
    src_a = (
        await admin.post(
            "/api/sources",
            json={
                "name": "QueueA",
                "base_url": "https://qa.example.com",
                "block_policy": "queue",
            },
        )
    ).json()
    src_b = (
        await admin.post(
            "/api/sources",
            json={"name": "QueueB", "base_url": "https://qb.example.com"},
        )
    ).json()
    job_a = (
        await admin.post(
            "/api/jobs",
            json={
                "source_id": src_a["id"],
                "urls": ["https://qa.example.com/1", "https://qa.example.com/2"],
            },
        )
    ).json()
    job_b = (
        await admin.post(
            "/api/jobs",
            json={"source_id": src_b["id"], "urls": ["https://qb.example.com/1"]},
        )
    ).json()

    await admin.patch(f"/api/devices/{vahan.device_id}", json={"assigned_job_id": job_a["id"]})
    g1 = (await vahan.next()).json()
    assert g1["job"]["id"] == job_a["id"]
    await vahan.result(g1["attempt"]["id"], status="failed", http_status=403, signal="blocked")

    g2 = (await vahan.next()).json()
    assert g2["job"]["id"] == job_b["id"]


async def test_job_parameters_merge_override_and_edit_before_start(admin, make_vahan, state):
    vahan = await make_vahan("worker-p", "203.0.113.40")
    source = (
        await admin.post(
            "/api/sources",
            json={"name": "ParamSource", "base_url": "https://params.example.com"},
        )
    ).json()
    # Give the source default params via its instruction, as a linked bundle would.
    created = await admin.post(
        "/api/jobs",
        json={
            "source_id": source["id"],
            "urls": ["https://params.example.com/1"],
            "start": False,
            "parameters": {"cursor": 10, "mode": "fast"},
        },
    )
    assert created.status_code == 201, created.text
    job = created.json()
    assert job["parameters"] == {"cursor": 10, "mode": "fast"}

    async with state.db.write() as session:
        src_row = await session.get(Source, UUID(source["id"]))
        src_row.instruction = {**src_row.instruction, "params": {"cursor": 0, "limit": 50}}

    patched = await admin.patch(
        f"/api/jobs/{job['id']}",
        json={"parameters": {"cursor": 25}},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["parameters"] == {"cursor": 25}

    assert (await admin.post(f"/api/jobs/{job['id']}/start")).status_code == 200
    grant = (await vahan.next()).json()
    assert grant["instruction"]["params"] == {"cursor": 25, "limit": 50}


async def test_patch_device_rename_assign_and_rejects(admin, make_vahan, make_job):
    vahan = await make_vahan("old-name", "203.0.113.50")
    job = await make_job(["https://rename.example.com/1"])

    renamed = await admin.patch(f"/api/devices/{vahan.device_id}", json={"name": "  new-name  "})
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "new-name"
    assert renamed.json()["assigned_job_id"] is None

    assigned = await admin.patch(
        f"/api/devices/{vahan.device_id}", json={"assigned_job_id": job["id"]}
    )
    assert assigned.status_code == 200
    assert assigned.json()["assigned_job_id"] == job["id"]

    cleared = await admin.patch(f"/api/devices/{vahan.device_id}", json={"assigned_job_id": None})
    assert cleared.status_code == 200
    assert cleared.json()["assigned_job_id"] is None

    assert (await admin.post(f"/api/jobs/{job['id']}/abort")).status_code == 200
    ended = await admin.patch(
        f"/api/devices/{vahan.device_id}", json={"assigned_job_id": job["id"]}
    )
    assert ended.status_code == 409


async def test_pilot_key_rotation_api_and_cli_helper(admin, config, make_vahan, state, tmp_path):
    old_key_path = Path(tmp_path) / "old.key"
    await signing.generate(config, old_key_path)
    old_private = signing.load_private(old_key_path)
    org_id = await signing.default_org(config)
    await make_vahan("rot-device", "203.0.113.60")

    new_private = Ed25519PrivateKey.generate()
    new_pub = _pub_b64(new_private)

    # Wrong signature rejected cleanly.
    bad_sig, issued_at = signing.sign_key_rotation(new_private, new_pub, org_id)
    rejected = await admin.post(
        "/api/pilot-key/rotate",
        json={
            "new_public_key": new_pub,
            "signature": bad_sig,
            "issued_at": issued_at.isoformat(),
        },
    )
    assert rejected.status_code == 400

    # Valid signature rotates key and queues rotate_pilot_key command for paired devices.
    good_sig, issued_at = signing.sign_key_rotation(old_private, new_pub, org_id)
    rotated = await admin.post(
        "/api/pilot-key/rotate",
        json={
            "new_public_key": new_pub,
            "signature": good_sig,
            "issued_at": issued_at.isoformat(),
        },
    )
    assert rotated.status_code == 200, rotated.text
    assert rotated.json() == {"fingerprint": key_fingerprint(new_pub), "commands_queued": 1}

    me = (await admin.get("/api/me")).json()
    assert me["pilot_key_fingerprint"] == key_fingerprint(new_pub)

    async with state.db.read() as session:
        cmds = list(await session.scalars(select(DeviceCommand)))
        assert len(cmds) == 1
        assert cmds[0].type == "rotate_pilot_key"
        assert cmds[0].payload["new_public_key"] == new_pub
        ev = await session.scalar(select(Event).where(Event.action == "pilot_key_rotated"))
        assert ev is not None

    # CLI helper rotates again from new_private -> third generated key written to disk.
    second_key_path = Path(tmp_path) / "second.key"
    second_key_path.write_text(
        base64.b64encode(
            new_private.private_bytes(
                serialization.Encoding.Raw,
                serialization.PrivateFormat.Raw,
                serialization.NoEncryption(),
            )
        ).decode("ascii")
        + "\n"
    )
    third_key_path = Path(tmp_path) / "third.key"
    third_fp, queued = await signing.rotate_key(config, second_key_path, new_key_out=third_key_path)
    assert queued == 1
    assert third_key_path.exists()
    assert (await signing.show_public(config))[1] == third_fp
