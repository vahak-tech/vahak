"""Tests for vahak 0.3.0 use-case enablers across all five workflows."""

from __future__ import annotations

import base64
import csv
import dataclasses
import hashlib
import io
import json
import zipfile
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from vahak import recipes
from vahak.commercial.alerts import service as alert_svc
from vahak.commercial.keys import sign_license
from vahak.commercial.models import LicenseClaims
from vahak_protocol.sandbox import BundleManifest


async def _enable_pro_license(admin, state) -> None:
    priv = Ed25519PrivateKey.generate()
    pub = base64.b64encode(
        priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    ).decode("ascii")
    state.config = dataclasses.replace(state.config, license_public_key=pub)
    token = sign_license(
        priv,
        LicenseClaims(
            license_id=uuid4(),
            edition="pro",
            holder="UseCase 030",
            email="uc030@example.test",
            seats=1,
            lifetime=True,
            issued_at=datetime.now(timezone.utc),
        ),
    )
    res = await admin.put("/api/license", json={"license_key": token})
    assert res.status_code == 200, res.text


def _pack_zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, files[name])
    return buf.getvalue()


def _page_record(uid: str, url: str, raw: bytes) -> dict:
    return {
        "uid": uid,
        "url": url,
        "final_url": url,
        "http_status": 200,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "content_hash": "sha256:" + hashlib.sha256(raw).hexdigest(),
        "size_bytes": len(raw),
    }


async def test_vertical_recipes_include_valid_parameters_schema(admin):
    res = await admin.get("/api/bundles/recipes")
    assert res.status_code == 200
    by_id = {r["id"]: r for r in res.json()["recipes"]}
    expected = {
        "news-feed-watcher",
        "pricing-catalog-monitor",
        "regulatory-change-watcher",
        "rag-markdown-sync",
    }
    assert expected <= set(by_id)
    for rid in expected:
        manifest = BundleManifest.model_validate(by_id[rid]["manifest"])
        assert manifest.parameters_schema is not None
        assert manifest.parameters_schema.get("type") == "object"
        assert rid in recipes.RECIPES


async def test_device_tags_regional_fanout_logs_and_tag_scoped_deltas(admin, make_vahan):
    v_us = await make_vahan("us-node", "203.0.113.11")
    v_eu = await make_vahan("eu-node", "203.0.113.12")

    # Vahan heartbeat sets device tags; admin PATCH can also manage tags.
    hb_us = await v_us.heartbeat(sandbox="ok", tags=["us-east", "residential"])
    assert hb_us.status_code == 200
    assert (
        await admin.patch(f"/api/devices/{v_eu.device_id}", json={"tags": ["eu-west"]})
    ).status_code == 200

    src = (
        await admin.post(
            "/api/sources",
            json={
                "name": "Regional Pricing",
                "base_url": "https://shop.example.com",
                "block_policy": "auto",
                "store_on_server": True,
                "target_tags": ["us-east", "eu-west"],
                "fanout_mode": "per_tag",
            },
        )
    ).json()
    assert src["target_tags"] == ["us-east", "eu-west"]
    assert src["fanout_mode"] == "per_tag"

    sku = "https://shop.example.com/sku/1"
    job1 = (
        await admin.post(
            "/api/jobs",
            json={"source_id": src["id"], "urls": [sku], "start": True},
        )
    ).json()
    assert job1["counts"]["pending"] == 2

    # Each regional node claims only its matching tag target.
    g_us_resp = await v_us.next()
    assert g_us_resp.status_code == 200
    g_us = g_us_resp.json()
    assert g_us["required_tag"] == "us-east"
    # Before finishing its running attempt, a repeat /next only resumes its own attempt.
    g_us_resume = (await v_us.next()).json()
    assert g_us_resume["attempt"]["id"] == g_us["attempt"]["id"]
    assert g_us_resume["resumed"] is True

    g_eu_resp = await v_eu.next()
    assert g_eu_resp.status_code == 200
    g_eu = g_eu_resp.json()
    assert g_eu["required_tag"] == "eu-west"

    us_v1 = json.dumps({"price": 19, "region": "us-east"}).encode("utf-8")
    eu_v1 = json.dumps({"price": 22, "region": "eu-west"}).encode("utf-8")
    r_us1 = (
        await v_us.result(
            g_us["attempt"]["id"],
            logs=["fetched us-east price=19", "saved sku/1"],
            page=_page_record("us-v1", sku, us_v1),
        )
    ).json()
    r_eu1 = (
        await v_eu.result(
            g_eu["attempt"]["id"],
            logs=["fetched eu-west price=22"],
            page=_page_record("eu-v1", sku, eu_v1),
        )
    ).json()
    assert (
        await v_us.client.post(f"/v1/pages/{r_us1['page_id']}/content", content=us_v1)
    ).status_code == 200
    assert (
        await v_eu.client.post(f"/v1/pages/{r_eu1['page_id']}/content", content=eu_v1)
    ).status_code == 200

    # With both job1 targets completed, us-east has nothing left to claim.
    assert (await v_us.next()).status_code == 204

    # Verify attempt logs persisted cleanly in job detail.
    detail1 = (await admin.get(f"/api/jobs/{job1['id']}")).json()
    logs_by_device = {a["device_id"]: a["logs"] for a in detail1["attempts"]}
    assert logs_by_device[v_us.device_id] == ["fetched us-east price=19", "saved sku/1"]
    assert logs_by_device[v_eu.device_id] == ["fetched eu-west price=22"]

    # Second run: us-east unchanged, eu-west changed -> tag-scoped previous_page_id!
    job2 = (
        await admin.post(
            "/api/jobs",
            json={"source_id": src["id"], "urls": [sku], "start": True},
        )
    ).json()
    g_us2 = (await v_us.next()).json()
    g_eu2 = (await v_eu.next()).json()
    eu_v2 = json.dumps({"price": 25, "region": "eu-west"}).encode("utf-8")
    r_us2 = (
        await v_us.result(g_us2["attempt"]["id"], page=_page_record("us-v2", sku, us_v1))
    ).json()
    r_eu2 = (
        await v_eu.result(g_eu2["attempt"]["id"], page=_page_record("eu-v2", sku, eu_v2))
    ).json()
    assert (
        await v_us.client.post(f"/v1/pages/{r_us2['page_id']}/content", content=us_v1)
    ).status_code == 200
    assert (
        await v_eu.client.post(f"/v1/pages/{r_eu2['page_id']}/content", content=eu_v2)
    ).status_code == 200

    us_pages = (await admin.get(f"/api/pages?job_id={job2['id']}&required_tag=us-east")).json()[
        "pages"
    ]
    eu_pages = (await admin.get(f"/api/pages?job_id={job2['id']}&required_tag=eu-west")).json()[
        "pages"
    ]
    assert us_pages[0]["previous_page_id"] == r_us1["page_id"]
    assert us_pages[0]["changed"] is False
    assert eu_pages[0]["previous_page_id"] == r_eu1["page_id"]
    assert eu_pages[0]["changed"] is True

    # Server-side JSON diff compares eu_v1 vs eu_v2 accurately.
    diff_res = await admin.get(f"/api/pages/{r_eu2['page_id']}/diff")
    assert diff_res.status_code == 200
    diff_data = diff_res.json()
    assert diff_data["mode"] == "json"
    assert diff_data["required_tag"] == "eu-west"
    assert diff_data["json_diff"]["modified"] == [{"key": "price", "old": 22, "new": 25}]


async def test_multi_artifact_exports_csv_unwrap_changed_only_trail_and_mcp(
    admin, make_vahan, state
):
    await _enable_pro_license(admin, state)
    v = await make_vahan("worker", "203.0.113.20")
    src = (
        await admin.post(
            "/api/sources",
            json={
                "name": "RAG Docs & News",
                "base_url": "https://docs.example.com",
                "store_on_server": True,
            },
        )
    ).json()

    url_changed = "https://docs.example.com/guide"
    url_same = "https://docs.example.com/faq"

    job1 = (
        await admin.post(
            "/api/jobs",
            json={"source_id": src["id"], "urls": [url_changed, url_same], "start": True},
        )
    ).json()

    bundle_guide_v1 = _pack_zip(
        {
            "document.md": b"# Guide v1\n\nHello world.",
            "result.json": json.dumps(
                {
                    "title": "Guide v1",
                    "items": [{"sku": "A", "price": 10}, {"sku": "B", "price": 20}],
                    "old_note": "drop me",
                }
            ).encode("utf-8"),
        }
    )
    bundle_faq = json.dumps({"items": [{"sku": "FAQ1", "price": 0}]}).encode("utf-8")

    for _ in range(2):
        g = (await v.next()).json()
        raw = bundle_guide_v1 if g["endpoint"] == url_changed else bundle_faq
        uid = "g1" if g["endpoint"] == url_changed else "f1"
        res = (
            await v.result(
                g["attempt"]["id"],
                page=_page_record(uid, g["endpoint"], raw),
            )
        ).json()
        up = await v.client.post(f"/v1/pages/{res['page_id']}/content", content=raw)
        assert up.status_code == 200

    # Job 2: guide changes, faq stays identical -> auto CSV with changed_only & unwrap_json
    job2 = (
        await admin.post(
            "/api/jobs",
            json={
                "source_id": src["id"],
                "urls": [url_changed, url_same],
                "start": True,
                "on_complete_export_format": "csv",
                "on_complete_changed_only": True,
                "on_complete_unwrap_json": True,
            },
        )
    ).json()
    bundle_guide_v2 = _pack_zip(
        {
            "document.md": b"# Guide v2\n\nUpdated body.",
            "result.json": json.dumps(
                {
                    "title": "Guide v2",
                    "items": [{"sku": "A", "price": 12}, {"sku": "B", "price": 20}],
                    "new_flag": True,
                }
            ).encode("utf-8"),
        }
    )
    guide_v2_page_id = ""
    for _ in range(2):
        g = (await v.next()).json()
        if g["endpoint"] == url_changed:
            raw, uid = bundle_guide_v2, "g2"
        else:
            raw, uid = bundle_faq, "f2"
        res = (
            await v.result(g["attempt"]["id"], page=_page_record(uid, g["endpoint"], raw))
        ).json()
        if g["endpoint"] == url_changed:
            guide_v2_page_id = res["page_id"]
        assert (
            await v.client.post(f"/v1/pages/{res['page_id']}/content", content=raw)
        ).status_code == 200

    # Check `?file=` artifact extraction on multi-artifact page.
    md_res = await admin.get(f"/api/pages/{guide_v2_page_id}/content?file=document.md")
    assert md_res.status_code == 200
    assert md_res.headers["content-type"].startswith("text/markdown")
    assert b"# Guide v2" in md_res.content

    # Auto-export CSV should contain only changed guide rows (2 SKU items unwrapped), excluding faq.
    exports_list = (await admin.get("/api/exports")).json()["exports"]
    assert exports_list
    auto_exp = exports_list[0]
    assert auto_exp["format"] == "csv"
    assert auto_exp["changed_only"] is True
    assert auto_exp["unwrap_json"] is True
    assert auto_exp["total_pages"] == 1
    csv_dl = await admin.get(f"/api/exports/{auto_exp['id']}/download")
    assert csv_dl.status_code == 200
    rows = list(csv.DictReader(io.StringIO(csv_dl.text)))
    assert [r["sku"] for r in rows] == ["A", "B"]
    assert rows[0]["price"] == "12"

    # Manual ZIP export unpacks multi-artifact ZIPs into pages/{id}/...
    zip_exp = (
        await admin.post("/api/exports", json={"job_id": job2["id"], "format": "zip"})
    ).json()
    zip_dl = await admin.get(f"/api/exports/{zip_exp['id']}/download")
    with zipfile.ZipFile(io.BytesIO(zip_dl.content)) as zf:
        names = set(zf.namelist())
        assert f"pages/{guide_v2_page_id}/document.md" in names
        assert f"pages/{guide_v2_page_id}/result.json" in names

    # Trail filters work for action and since/until bounds.
    now = datetime.now(timezone.utc)
    since = (now - timedelta(minutes=5)).isoformat()
    until = (now + timedelta(minutes=5)).isoformat()
    trail_res = (
        await admin.get(
            "/api/trail",
            params={"action": "job_created,export_created", "since": since, "until": until},
        )
    ).json()
    assert trail_res["events"]
    assert {e["action"] for e in trail_res["events"]} <= {"job_created", "export_created"}

    future_since = (now + timedelta(hours=1)).isoformat()
    assert (await admin.get("/api/trail", params={"since": future_since})).json()["events"] == []

    # Alert summary formats tag & optional delta_summary cleanly.
    msg = alert_svc._format_summary(
        "content_changed",
        {
            "url": url_changed,
            "required_tag": "us-east",
            "previous_hash": "sha256:aaaa",
            "content_hash": "sha256:bbbb",
            "delta_summary": "price: 10 -> 12",
        },
    )
    assert "[us-east]" in msg and "price: 10 -> 12" in msg

    # MCP 0.3.0 tools: search_pages, get_page_diff, and CSV export via create_export.
    tools_resp = (
        await admin.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    ).json()
    tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
    assert {"search_pages", "get_page_diff", "create_export"} <= tool_names

    search_resp = (
        await admin.post(
            "/api/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "search_pages",
                    "arguments": {
                        "source_id": src["id"],
                        "url_contains": "/guide",
                        "changed": True,
                    },
                },
            },
        )
    ).json()
    assert search_resp["result"]["isError"] is False
    found_pages = json.loads(search_resp["result"]["content"][0]["text"])["pages"]
    assert any(p["id"] == guide_v2_page_id for p in found_pages)

    diff_mcp = (
        await admin.post(
            "/api/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "get_page_diff", "arguments": {"page_id": guide_v2_page_id}},
            },
        )
    ).json()
    assert diff_mcp["result"]["isError"] is False
    mcp_diff_payload = json.loads(diff_mcp["result"]["content"][0]["text"])
    assert mcp_diff_payload["json_diff"]["total_changes"] >= 2

    exp_mcp = (
        await admin.post(
            "/api/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "create_export",
                    "arguments": {
                        "format": "jsonl",
                        "job_id": job2["id"],
                        "changed_only": True,
                        "unwrap_json": True,
                    },
                },
            },
        )
    ).json()
    assert exp_mcp["result"]["isError"] is False
    exp_mcp_row = json.loads(exp_mcp["result"]["content"][0]["text"])
    assert exp_mcp_row["changed_only"] is True
    assert exp_mcp_row["unwrap_json"] is True
    _ = job1
