"""The built dashboard must work under the server's Content-Security-Policy."""

import re

import pytest
from server_helpers import client_for

from vahak.app import DASHBOARD

built = pytest.mark.skipif(not (DASHBOARD / "index.html").is_file(), reason="dashboard not built")


@built
def test_the_page_has_no_inline_script_or_style():
    html = (DASHBOARD / "index.html").read_text()
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert "<style" not in html and not re.search(r"\sstyle=", html)
    assert not re.search(r"\son[a-z]+=", html)


@built
async def test_it_is_served_beside_the_api(app):
    async with client_for(app) as client:
        page = await client.get("/")
        assert page.status_code == 200 and "<title>Vahak</title>" in page.text
        assert "script-src 'self'" in page.headers["content-security-policy"]
        # The static mount never swallows an API path.
        assert (await client.get("/api/me")).status_code == 401
        missing = await client.get("/api/nothing")
        assert missing.status_code == 404 and missing.json()["error"]["code"] == "not_found"


@built
async def test_a_screen_address_opens_the_app_but_a_missing_file_does_not(app):
    async with client_for(app) as client:
        for address in ("/jobs", "/jobs/0b1c2d3e", "/devices/abc/", "/login"):
            page = await client.get(address)
            assert page.status_code == 200 and "<title>Vahak</title>" in page.text, address
        # Files and API paths still say 404, so a typo is not hidden behind the app.
        assert (await client.get("/_astro/missing.js")).status_code == 404
        assert (await client.get("/favicon.png")).status_code == 404
        assert (await client.get("/api/jobs/x/y")).status_code in (401, 404)
        gone = await client.get("/api/nothing")
        assert gone.status_code == 404 and gone.json()["error"]["code"] == "not_found"
        assert (await client.get("/v1/nothing")).status_code == 404
