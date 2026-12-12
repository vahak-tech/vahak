"""Tests for vahak 0.1.2: sink inheritance, recipes + bundle init, and seed importer."""

from __future__ import annotations

import hashlib
import json
from uuid import UUID

import httpx
from server_helpers import client_for, sign_in
from sqlalchemy import select
from typer.testing import CliRunner

from vahak import recipes, signing
from vahak.auth.passwords import hash_password
from vahak.cli import app as cli_app
from vahak.models import Job, Org, User
from vahak.services import sinks


async def test_parent_to_child_completion_sink_inheritance(admin, make_job, make_vahan, state):
    wh_calls: list[dict] = []
    state.alert_transport = httpx.MockTransport(
        lambda req: (
            wh_calls.append(json.loads(req.content)),
            httpx.Response(200, json={"ok": True}),
        )[1]
    )

    seed = await make_job(["https://quotes.example.com/unused"], start=False)
    await admin.patch(f"/api/sources/{seed['source_id']}", json={"store_on_server": True})
    parent = (
        await admin.post(
            "/api/jobs",
            json={
                "source_id": seed["source_id"],
                "urls": ["https://quotes.example.com/start"],
                "auto_follow_up": True,
                "on_complete_export_format": "jsonl",
                "on_complete_webhook_url": "https://hooks.example.com/ingest",
                "on_complete_webhook_secret": "top-secret",
            },
        )
    ).json()
    assert parent["on_complete_export_format"] == "jsonl"
    assert parent["on_complete_webhook_url"] == "https://hooks.example.com/ingest"

    vahan = await make_vahan("sink-worker")
    g1 = (await vahan.next()).json()
    await vahan.result(
        g1["attempt"]["id"],
        http_status=200,
        extracted_endpoints=["https://quotes.example.com/child-1"],
    )

    all_jobs = (await admin.get("/api/jobs")).json()["jobs"]
    follow = next(j for j in all_jobs if j["parent_job_id"] == parent["id"])
    assert follow["on_complete_export_format"] == "jsonl"
    assert follow["on_complete_webhook_url"] == "https://hooks.example.com/ingest"

    # Approve and start child job explicitly.
    started = await admin.patch(f"/api/jobs/{follow['id']}", json={"approve": True})
    assert started.status_code == 200
    assert started.json()["status"] == "queued"

    g2 = (await vahan.next()).json()
    assert g2["job"]["id"] == follow["id"]
    body2 = b'{"title":"child"}'
    r2 = (
        await vahan.result(
            g2["attempt"]["id"],
            http_status=200,
            page={
                "uid": "child-uid-1",
                "url": "https://quotes.example.com/child-1",
                "http_status": 200,
                "fetched_at": "2026-12-10T10:00:00Z",
                "content_hash": f"sha256:{hashlib.sha256(body2).hexdigest()}",
                "size_bytes": len(body2),
            },
        )
    ).json()
    assert (
        await vahan.client.post(f"/v1/pages/{r2['page_id']}/content", content=body2)
    ).status_code == 200

    async with state.db.read() as session:
        parent_row = await session.scalar(select(Job).where(Job.id == UUID(parent["id"])))
        follow_row = await session.scalar(select(Job).where(Job.id == UUID(follow["id"])))
        assert parent_row is not None and follow_row is not None
        assert follow_row.on_complete_webhook_secret_ciphertext is not None
        assert follow_row.completion_sink_pending is False

    child_payloads = [p["data"] for p in wh_calls if p["data"]["job_id"] == follow["id"]]
    assert len(child_payloads) == 1
    assert child_payloads[0]["parent_job_id"] == parent["id"]
    assert child_payloads[0]["export"]["format"] == "jsonl"
    _ = sinks

    # Explicit child inherits from parent when omitted and allows overrides when supplied.
    parent2 = (
        await admin.post(
            "/api/jobs",
            json={
                "source_id": seed["source_id"],
                "urls": ["https://quotes.example.com/p2"],
                "start": False,
                "on_complete_export_format": "jsonl",
                "on_complete_webhook_url": "https://hooks.example.com/p2",
            },
        )
    ).json()
    override_child = await admin.post(
        "/api/jobs",
        json={
            "source_id": seed["source_id"],
            "urls": ["https://quotes.example.com/explicit-child"],
            "parent_job_id": parent2["id"],
            "on_complete_export_format": "zip",
        },
    )
    assert override_child.status_code == 201
    assert override_child.json()["on_complete_export_format"] == "zip"
    assert override_child.json()["on_complete_webhook_url"] == "https://hooks.example.com/p2"


async def test_recipes_api_and_bundle_init_cli(admin, tmp_path):
    res = await admin.get("/api/bundles/recipes")
    assert res.status_code == 200
    items = res.json()["recipes"]
    assert {r["id"] for r in items} == {
        "static-html",
        "json-api",
        "browser-render",
        "discovery-crawler",
        "rss-feed",
        "news-feed-watcher",
        "pricing-catalog-monitor",
        "regulatory-change-watcher",
        "rag-markdown-sync",
    }

    listed = CliRunner().invoke(cli_app, ["bundle", "init", "--list"])
    assert listed.exit_code == 0
    assert "static-html" in listed.output

    # Every starter recipe must scaffold cleanly and pass signing.pack() validation.
    for rec in recipes.list_recipes():
        dest = tmp_path / rec.id
        out = CliRunner().invoke(cli_app, ["bundle", "init", rec.id, "--out", str(dest)])
        assert out.exit_code == 0, out.output
        assert (dest / "manifest.json").is_file()
        assert (dest / "script.py").is_file()
        assert (dest / "README.md").is_file()
        archive, manifest = signing.pack(dest)
        assert archive
        assert manifest.entrypoint == "script.py"
        assert manifest.needs_browser is (rec.runtime == "browser")

    # Non-empty directory fails cleanly without --force, succeeds with --force.
    blocked = CliRunner().invoke(
        cli_app, ["bundle", "init", "static-html", "--out", str(tmp_path / "static-html")]
    )
    assert blocked.exit_code == 1
    forced = CliRunner().invoke(
        cli_app,
        ["bundle", "init", "static-html", "--out", str(tmp_path / "static-html"), "--force"],
    )
    assert forced.exit_code == 0


async def test_seed_discovery_sitemap_rss_atom_and_ssrf_guard(admin, app, state):
    # Sitemap XML direct parse + filter
    sitemap_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://docs.example.com/guide/intro</loc></url>
      <url><loc>https://docs.example.com/blog/post-1</loc></url>
      <url><loc>https://docs.example.com/guide/install</loc></url>
    </urlset>"""
    res = await admin.post(
        "/api/seeds/discover", json={"xml": sitemap_xml, "filter_contains": "/guide/"}
    )
    assert res.status_code == 200
    assert res.json() == {
        "kind": "sitemap",
        "urls": [
            "https://docs.example.com/guide/intro",
            "https://docs.example.com/guide/install",
        ],
        "total": 2,
    }

    # SitemapIndex HTTP fetch via MockTransport
    index_xml = """<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://docs.example.com/sub-1.xml</loc></sitemap>
    </sitemapindex>"""
    sub_xml = """<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://docs.example.com/sub-page</loc></url>
    </urlset>"""
    state.seed_transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200, text=index_xml if req.url.path == "/sitemap.xml" else sub_xml
        )
    )
    fetched = await admin.post(
        "/api/seeds/discover", json={"url": "https://docs.example.com/sitemap.xml"}
    )
    assert fetched.status_code == 200
    assert fetched.json()["kind"] == "sitemapindex"
    assert fetched.json()["urls"] == ["https://docs.example.com/sub-page"]

    # RSS 2.0 + Atom support
    rss_xml = """<rss version="2.0"><channel>
      <item><title>A</title><link>https://news.example.com/a</link></item>
    </channel></rss>"""
    rss_res = await admin.post("/api/seeds/discover", json={"xml": rss_xml})
    assert rss_res.status_code == 200
    assert rss_res.json()["kind"] == "rss"
    assert rss_res.json()["urls"] == ["https://news.example.com/a"]

    atom_xml = """<feed xmlns="http://www.w3.org/2005/Atom">
      <entry><title>B</title><link rel="alternate" href="https://news.example.com/b"/></entry>
    </feed>"""
    atom_res = await admin.post("/api/seeds/discover", json={"xml": atom_xml})
    assert atom_res.status_code == 200
    assert atom_res.json()["kind"] == "atom"
    assert atom_res.json()["urls"] == ["https://news.example.com/b"]

    # SSRF guard rejects loopback/private address when transport is not mocked.
    state.seed_transport = None
    blocked = await admin.post("/api/seeds/discover", json={"url": "http://127.0.0.1/sitemap.xml"})
    assert blocked.status_code == 400

    # Read-only demo login cannot POST to /api/seeds/discover.
    async with state.db.write() as session:
        org = await session.scalar(select(Org))
        assert org is not None
        session.add(
            User(
                org_id=org.id,
                email="demo-seed@example.test",
                password_hash=hash_password("Correct-Horse-9"),
                read_only=True,
            )
        )
    async with client_for(app, "198.51.100.12") as demo:
        assert (await sign_in(demo, email="demo-seed@example.test")).status_code == 200
        ro = await demo.post("/api/seeds/discover", json={"xml": rss_xml})
        assert ro.status_code == 403
