"""Follow-up jobs and extracted_endpoints ingestion."""

import pytest

SITE = "https://quotes.example.com"


async def test_extracted_endpoints_recorded_without_creating_child_job_by_default(
    admin, make_job, make_vahan
):
    parent = await make_job([SITE + "/start"], job_name="Seed crawl")
    assert parent["name"] == "Seed crawl"
    assert parent["auto_follow_up"] is False
    vahan = await make_vahan()
    grant = (await vahan.next()).json()
    attempt_id = grant["attempt"]["id"]

    res = await vahan.result(
        attempt_id,
        http_status=200,
        extracted_endpoints=[
            SITE + "/start",  # already in parent -> stored with already_seen_in_chain=True
            SITE + "/next",
            SITE + "/next",  # duplicate -> deduped
            "javascript:alert(1)",  # invalid -> ignored
            SITE + "/other",
        ],
    )
    assert res.status_code == 200

    all_jobs = (await admin.get("/api/jobs")).json()["jobs"]
    follow_ups = [j for j in all_jobs if j["parent_job_id"] == parent["id"]]
    assert follow_ups == []

    detail = (await admin.get(f"/api/jobs/{parent['id']}")).json()
    assert detail["discovered_count"] == 3
    assert detail["requests_count"] == 1
    by_url = {d["url"]: d for d in detail["discovered_links"]}
    assert set(by_url) == {SITE + "/start", SITE + "/next", SITE + "/other"}
    assert by_url[SITE + "/start"]["already_seen_in_chain"] is True
    assert by_url[SITE + "/next"]["already_seen_in_chain"] is False
    assert by_url[SITE + "/next"]["discovered_from_url"] == SITE + "/start"
    assert by_url[SITE + "/next"]["source_attempt_id"] == attempt_id

    disc_page = (await admin.get(f"/api/jobs/{parent['id']}/discovered")).json()
    assert disc_page["total"] == 3
    assert len(disc_page["discovered_links"]) == 3


async def test_extracted_endpoints_create_prepared_follow_up_when_auto_follow_up_enabled(
    admin, make_job, make_vahan
):
    parent = await make_job([SITE + "/start"], auto_follow_up=True)
    vahan = await make_vahan()
    grant = (await vahan.next()).json()
    attempt_id = grant["attempt"]["id"]

    res = await vahan.result(
        attempt_id,
        http_status=200,
        extracted_endpoints=[
            SITE + "/start",  # already in parent -> skipped
            SITE + "/next",
            SITE + "/next",  # duplicate -> deduped
            "javascript:alert(1)",  # invalid -> ignored
            SITE + "/other",
        ],
    )
    assert res.status_code == 200

    all_jobs = (await admin.get("/api/jobs")).json()["jobs"]
    follow_ups = [j for j in all_jobs if j["parent_job_id"] == parent["id"]]
    assert len(follow_ups) == 1
    follow_up = follow_ups[0]
    assert follow_up["status"] == "prepared"
    assert follow_up["start_mode"] == "after_endpoints"

    detail = (await admin.get(f"/api/jobs/{follow_up['id']}")).json()
    assert [t["url"] for t in detail["targets"]] == [SITE + "/next", SITE + "/other"]
    assert all(t["origin"] == "parsed" for t in detail["targets"])


@pytest.mark.parametrize("start_mode", ["after_endpoints", "as_they_arrive"])
async def test_explicit_follow_up_job_honours_start_mode(admin, make_job, make_vahan, start_mode):
    parent = await make_job([SITE + "/p1", SITE + "/p2"])
    follow_up = await admin.post(
        "/api/jobs",
        json={
            "source_id": parent["source_id"],
            "urls": [],
            "start": False,
            "parent_job_id": parent["id"],
            "start_mode": start_mode,
        },
    )
    assert follow_up.status_code == 201, follow_up.text
    follow_id = follow_up.json()["id"]

    vahan = await make_vahan()
    g1 = (await vahan.next()).json()
    await vahan.result(
        g1["attempt"]["id"],
        http_status=200,
        extracted_endpoints=[SITE + "/child1"],
    )

    mid = (await admin.get(f"/api/jobs/{follow_id}")).json()
    if start_mode == "as_they_arrive":
        assert mid["status"] == "queued"
    else:
        assert mid["status"] == "prepared"

    g2 = (await vahan.next()).json()
    assert g2["job"]["id"] == parent["id"]
    await vahan.result(
        g2["attempt"]["id"],
        http_status=200,
        extracted_endpoints=[SITE + "/child2"],
    )

    after = (await admin.get(f"/api/jobs/{follow_id}")).json()
    assert after["status"] == "queued"
    assert {t["url"] for t in after["targets"]} == {SITE + "/child1", SITE + "/child2"}


async def test_patch_approves_auto_created_follow_up_and_post_adopts_it(
    admin, make_job, make_vahan
):
    p1 = await make_job([SITE + "/a"], auto_follow_up=True)
    vahan = await make_vahan()
    g1 = (await vahan.next()).json()
    await vahan.result(g1["attempt"]["id"], http_status=200, extracted_endpoints=[SITE + "/b"])

    follow = next(
        j for j in (await admin.get("/api/jobs")).json()["jobs"] if j["parent_job_id"] == p1["id"]
    )
    assert follow["status"] == "prepared"

    # Patching start_mode + approve starts immediately since parent already finished with 1 page.
    patched = await admin.patch(
        f"/api/jobs/{follow['id']}", json={"start_mode": "after_endpoints", "approve": True}
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["status"] == "queued"
    await admin.post(f"/api/jobs/{follow['id']}/abort")

    # A second auto-created follow-up can be adopted via POST /api/jobs without 409 conflict.
    p2 = await make_job([SITE + "/c1", SITE + "/c2"], auto_follow_up=True)
    g2 = (await vahan.next()).json()
    await vahan.result(g2["attempt"]["id"], http_status=200, extracted_endpoints=[SITE + "/d1"])
    adopted = await admin.post(
        "/api/jobs",
        json={
            "source_id": p2["source_id"],
            "urls": [SITE + "/d2"],
            "start": False,
            "parent_job_id": p2["id"],
            "start_mode": "as_they_arrive",
        },
    )
    assert adopted.status_code == 201, adopted.text
    assert adopted.json()["status"] == "queued"
    detail = (await admin.get(f"/api/jobs/{adopted.json()['id']}")).json()
    assert {t["url"] for t in detail["targets"]} == {SITE + "/d1", SITE + "/d2"}

    # Once adopted, another POST for the same parent conflicts.
    duplicate = await admin.post(
        "/api/jobs",
        json={"source_id": p2["source_id"], "urls": [], "start": False, "parent_job_id": p2["id"]},
    )
    assert duplicate.status_code == 409


async def test_mutual_links_deduplicated_across_ancestor_chain_and_depth_bounded(
    admin, make_job, make_vahan
):
    # A -> B, and B links back to A: A must not be re-queued, preventing an A <-> B loop.
    job_a = await make_job([SITE + "/page-a"], auto_follow_up=True)
    vahan = await make_vahan()
    g_a = (await vahan.next()).json()
    await vahan.result(
        g_a["attempt"]["id"], http_status=200, extracted_endpoints=[SITE + "/page-b"]
    )

    job_b = next(
        j
        for j in (await admin.get("/api/jobs")).json()["jobs"]
        if j["parent_job_id"] == job_a["id"]
    )
    await admin.patch(f"/api/jobs/{job_b['id']}", json={"approve": True})

    g_b = (await vahan.next()).json()
    assert g_b["job"]["id"] == job_b["id"]
    await vahan.result(
        g_b["attempt"]["id"],
        http_status=200,
        extracted_endpoints=[SITE + "/page-a"],
    )

    # /page-a is recorded in B's discovered links (already_seen_in_chain) with no child C.
    all_jobs = (await admin.get("/api/jobs")).json()["jobs"]
    assert [j for j in all_jobs if j["parent_job_id"] == job_b["id"]] == []
    b_detail = (await admin.get(f"/api/jobs/{job_b['id']}")).json()
    assert b_detail["discovered_count"] == 1
    assert b_detail["discovered_links"][0]["url"] == SITE + "/page-a"
    assert b_detail["discovered_links"][0]["already_seen_in_chain"] is True

    # Bounded discovery depth: at MAX_DISCOVERY_DEPTH, auto-follow-up stops spawning children.
    from vahak.services.jobs import MAX_DISCOVERY_DEPTH

    head = await make_job([SITE + "/d0"], auto_follow_up=True)
    source_id = head["source_id"]
    parent_id = head["id"]
    for depth in range(1, MAX_DISCOVERY_DEPTH + 1):
        child = await admin.post(
            "/api/jobs",
            json={
                "source_id": source_id,
                "urls": [SITE + f"/d{depth}"],
                "start": depth == MAX_DISCOVERY_DEPTH,
                "parent_job_id": parent_id,
                "auto_follow_up": True,
            },
        )
        assert child.status_code == 201, child.text
        parent_id = child.json()["id"]
    # Run the deepest job (depth == MAX_DISCOVERY_DEPTH)
    while True:
        g_deep = (await vahan.next()).json()
        if g_deep["job"]["id"] == parent_id:
            break
        await vahan.result(g_deep["attempt"]["id"], http_status=200)
    await vahan.result(
        g_deep["attempt"]["id"],
        http_status=200,
        extracted_endpoints=[SITE + "/beyond-depth-limit"],
    )
    deep_jobs = (await admin.get("/api/jobs")).json()["jobs"]
    assert [j for j in deep_jobs if j["parent_job_id"] == parent_id] == []


async def test_job_rename_and_last_error_cleared_on_recovery(admin, make_job, make_vahan):
    job = await make_job([SITE + "/flaky"], job_name="Initial Name")
    assert job["name"] == "Initial Name"
    renamed = await admin.patch(f"/api/jobs/{job['id']}", json={"name": "Renamed Job"})
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Renamed Job"

    vahan = await make_vahan()
    g1 = (await vahan.next()).json()
    await vahan.result(
        g1["attempt"]["id"],
        status="failed",
        error="dns_error",
        logs=["[preflight] dns_error for https://quotes.example.com/flaky"],
    )
    partial = (await admin.get(f"/api/jobs/{job['id']}")).json()
    assert partial["status"] == "partially_completed"
    assert partial["last_error"] == "dns_error"

    retried = await admin.post(f"/api/jobs/{job['id']}/retry-failed", json={})
    assert retried.status_code == 200
    assert retried.json()["last_error"] is None

    g2 = (await vahan.next()).json()
    await vahan.result(g2["attempt"]["id"], http_status=200)
    recovered = (await admin.get(f"/api/jobs/{job['id']}")).json()
    assert recovered["status"] == "completed"
    assert recovered["last_error"] is None
    assert recovered["name"] == "Renamed Job"


@pytest.mark.real_bundles
async def test_cross_bundle_follow_up_and_prepared_job_bundle_override(admin, config, make_vahan):
    import base64
    from uuid import UUID, uuid4

    from bundle_helpers import Pilot, bundle, manifest

    from vahak import signing

    org_id = UUID((await admin.get("/api/me")).json()["org"]["id"])
    pilot = Pilot()
    await signing.install(config, pilot.public)

    async def upload_bundle(name: str, entry_code: str, params_schema: dict | None = None):
        data = bundle({"script.py": entry_code})
        env = pilot.sign(data, manifest(parameters_schema=params_schema), org=org_id)
        res = await admin.post(
            "/api/bundles",
            content=data,
            headers={
                "X-Vahak-Signature": base64.b64encode(env.encode()).decode(),
                "X-Vahak-Bundle-Name": name,
            },
        )
        assert res.status_code == 201, res.text
        return res.json()

    feed_bundle = await upload_bundle(
        "feed-bundle",
        "def handle(ctx, ep): pass\n",
        {"type": "object", "properties": {"max_items": {"type": "integer", "default": 5}}},
    )
    article_bundle = await upload_bundle(
        "article-bundle",
        "def handle(ctx, ep): ctx.save({'ok': True})\n",
        {
            "type": "object",
            "properties": {"content_selector": {"type": "string", "default": "article"}},
        },
    )

    source = (
        await admin.post("/api/sources", json={"name": "CrossBundle", "base_url": SITE + "/feed"})
    ).json()
    linked = await admin.patch(
        f"/api/sources/{source['id']}",
        json={"bundle_id": feed_bundle["id"], "params": {"max_items": 3}},
    )
    assert linked.status_code == 200, linked.text

    parent = (
        await admin.post(
            "/api/jobs",
            json={"source_id": source["id"], "urls": [SITE + "/feed"], "start": True},
        )
    ).json()
    assert parent["bundle_id"] == feed_bundle["id"]

    vahan = await make_vahan()
    g1 = (await vahan.next()).json()
    assert g1["instruction"]["bundle_id"] == feed_bundle["id"]
    assert g1["instruction"]["params"] == {"max_items": 3}
    await vahan.result(
        g1["attempt"]["id"], http_status=200, extracted_endpoints=[SITE + "/article-1"]
    )

    # Unknown bundle_id returns 404.
    missing = await admin.post(
        "/api/jobs",
        json={
            "source_id": source["id"],
            "urls": [SITE + "/article-1"],
            "parent_job_id": parent["id"],
            "bundle_id": str(uuid4()),
        },
    )
    assert missing.status_code == 404

    # Cross-bundle follow-up uses article_bundle without inheriting feed_bundle's params.
    follow = await admin.post(
        "/api/jobs",
        json={
            "source_id": source["id"],
            "urls": [SITE + "/article-1"],
            "parent_job_id": parent["id"],
            "bundle_id": article_bundle["id"],
            "parameters": {"content_selector": "main"},
            "start": True,
        },
    )
    assert follow.status_code == 201, follow.text
    follow_json = follow.json()
    assert follow_json["bundle_id"] == article_bundle["id"]
    assert follow_json["parameters"] == {"content_selector": "main"}

    g2 = (await vahan.next()).json()
    assert g2["job"]["id"] == follow_json["id"]
    assert g2["instruction"]["bundle_id"] == article_bundle["id"]
    assert g2["instruction"]["params"] == {"content_selector": "main"}
    assert "max_items" not in g2["instruction"]["params"]
    await vahan.result(g2["attempt"]["id"], http_status=200)

    # Patching a prepared auto-created follow-up job can also switch bundles.
    p2 = (
        await admin.post(
            "/api/jobs",
            json={
                "source_id": source["id"],
                "urls": [SITE + "/feed-2"],
                "auto_follow_up": True,
                "start": True,
            },
        )
    ).json()
    g3 = (await vahan.next()).json()
    await vahan.result(
        g3["attempt"]["id"], http_status=200, extracted_endpoints=[SITE + "/article-2"]
    )
    auto_child = next(
        j for j in (await admin.get("/api/jobs")).json()["jobs"] if j["parent_job_id"] == p2["id"]
    )
    assert auto_child["bundle_id"] == feed_bundle["id"]

    patched = await admin.patch(
        f"/api/jobs/{auto_child['id']}",
        json={
            "bundle_id": article_bundle["id"],
            "parameters": {"content_selector": "body"},
            "approve": True,
        },
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["bundle_id"] == article_bundle["id"]
    assert patched.json()["status"] == "queued"

    g4 = (await vahan.next()).json()
    assert g4["instruction"]["bundle_id"] == article_bundle["id"]
    assert g4["instruction"]["params"] == {"content_selector": "body"}
