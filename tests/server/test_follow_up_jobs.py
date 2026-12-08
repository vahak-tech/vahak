"""Follow-up jobs and extracted_endpoints ingestion."""

import pytest

SITE = "https://quotes.example.com"


async def test_extracted_endpoints_create_prepared_follow_up_job(admin, make_job, make_vahan):
    parent = await make_job([SITE + "/start"])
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
    p1 = await make_job([SITE + "/a"])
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
    p2 = await make_job([SITE + "/c1", SITE + "/c2"])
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
