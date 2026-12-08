"""Tests for SandboxSummary persistence, list pagination/filters, and device heartbeats."""

from __future__ import annotations

from datetime import timedelta

from test_grants import page, urls

from vahak.ids import utcnow


async def test_sandbox_exit_code_and_killed_by_limit_persisted_and_logged(
    admin, make_vahan, make_job
):
    job = await make_job(urls(1))
    vahan = await make_vahan()
    grant = (await vahan.next()).json()
    res = await vahan.result(
        grant["attempt"]["id"],
        status="failed",
        error="sandbox_limit",
        sandbox={
            "exit_code": 137,
            "killed_by_limit": "memory",
            "refused_connections": 0,
            "refused_hosts": [],
        },
    )
    assert res.status_code == 200

    detail = (await admin.get(f"/api/jobs/{job['id']}")).json()
    attempt = detail["attempts"][0]
    assert attempt["sandbox_exit_code"] == 137
    assert attempt["sandbox_killed_by_limit"] == "memory"

    trail_res = (await admin.get("/api/trail?action=sandbox_limit_exceeded")).json()
    assert trail_res["total"] == 1
    ev = trail_res["events"][0]
    assert ev["object_id"] == job["id"]
    assert ev["detail"]["limit"] == "memory"
    assert ev["detail"]["exit_code"] == 137


async def test_jobs_pages_trail_pagination_and_device_heartbeats(admin, make_vahan):
    src_a = (
        await admin.post("/api/sources", json={"name": "A", "base_url": "https://a.example.com"})
    ).json()
    src_b = (
        await admin.post("/api/sources", json={"name": "B", "base_url": "https://b.example.com"})
    ).json()

    j1 = (
        await admin.post(
            "/api/jobs",
            json={"source_id": src_a["id"], "urls": ["https://a.example.com/1"]},
        )
    ).json()
    j2 = (
        await admin.post(
            "/api/jobs",
            json={"source_id": src_a["id"], "urls": ["https://a.example.com/2"], "start": False},
        )
    ).json()
    j3 = (
        await admin.post(
            "/api/jobs",
            json={"source_id": src_b["id"], "urls": ["https://b.example.com/1"]},
        )
    ).json()

    # /api/jobs pagination & filtering
    paged = (await admin.get("/api/jobs?limit=2&offset=0")).json()
    assert paged["total"] == 3 and paged["limit"] == 2 and paged["offset"] == 0
    assert len(paged["jobs"]) == 2
    by_src = (await admin.get(f"/api/jobs?source_id={src_a['id']}")).json()
    assert by_src["total"] == 2
    assert {j["id"] for j in by_src["jobs"]} == {j1["id"], j2["id"]}
    by_status = (await admin.get("/api/jobs?status=prepared")).json()
    assert [j["id"] for j in by_status["jobs"]] == [j2["id"]]

    # Device heartbeats history endpoint
    vahan = await make_vahan("worker-hb")
    base_time = utcnow()
    for idx, (cpu, ram) in enumerate([(11.5, 42.0), (27.0, 55.5)]):
        hb = await vahan.heartbeat(
            at=(base_time + timedelta(seconds=idx)).isoformat(),
            cpu_percent=cpu,
            ram_percent=ram,
        )
        assert hb.status_code == 200

    hbs = (await admin.get(f"/api/devices/{vahan.device_id}/heartbeats?limit=2")).json()[
        "heartbeats"
    ]
    assert len(hbs) == 2
    assert [h["cpu_percent"] for h in hbs] == [27.0, 11.5]

    # Run attempts on j1 and j3 then query /api/pages across jobs and with filters
    g1 = (await vahan.next()).json()
    await vahan.result(
        g1["attempt"]["id"],
        http_status=200,
        page=page("p-1", url=g1["endpoint"], http_status=200),
    )
    g2 = (await vahan.next()).json()
    await vahan.result(
        g2["attempt"]["id"],
        http_status=404,
        page=page("p-2", url=g2["endpoint"], http_status=404),
    )

    all_pages = (await admin.get("/api/pages?limit=1&offset=0")).json()
    assert all_pages["total"] == 2 and len(all_pages["pages"]) == 1
    src_pages = (await admin.get(f"/api/pages?source_id={src_a['id']}")).json()
    assert src_pages["total"] == 1
    status_pages = (await admin.get("/api/pages?http_status=404")).json()
    assert status_pages["total"] == 1 and status_pages["pages"][0]["job_id"] == j3["id"]

    # /api/trail pagination & filtering
    created_events = (await admin.get("/api/trail?action=job_created&limit=2&offset=1")).json()
    assert created_events["total"] == 3 and len(created_events["events"]) == 2
