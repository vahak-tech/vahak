"""Starter bundle recipes shared between `vahak bundle init` CLI and the dashboard gallery."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Recipe:
    id: str
    title: str
    summary: str
    runtime: str
    tags: tuple[str, ...]
    manifest: dict[str, Any]
    script: str
    readme: str

    def to_view(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "summary": self.summary,
            "runtime": self.runtime,
            "tags": list(self.tags),
            "manifest": self.manifest,
            "script": self.script,
            "readme": self.readme,
        }


def _manifest(*, needs_browser: bool = False, timeout_s: int = 60) -> dict[str, Any]:
    return {
        "entrypoint": "script.py",
        "python_version": "3.12",
        "packages": [],
        "allowed_hosts": [],
        "limits": {
            "memory_mb": 512 if needs_browser else 256,
            "cpus": 1,
            "pids": 128 if needs_browser else 64,
            "timeout_s": timeout_s,
            "output_bytes": 1_000_000,
        },
        "needs_browser": needs_browser,
    }


_RECIPES_LIST: list[Recipe] = [
    Recipe(
        id="static-html",
        title="Static HTML Extractor",
        summary=(
            "Fetch HTML pages over HTTP and extract title, headings, and structured fields "
            "via CSS selectors."
        ),
        runtime="standard",
        tags=("html", "parsel", "fast"),
        manifest=_manifest(),
        script="""\"\"\"Extract title, headings, and paragraphs from a static HTML page.\"\"\"


def handle(ctx, endpoint):
    page = ctx.fetch(endpoint.url)
    title = (page.css("title::text").get() or "").strip()
    headings = [h.strip() for h in page.css("h1::text, h2::text").getall() if h.strip()]
    selector = (ctx.params or {}).get("selector", "main p, article p, p")
    items = [text.strip() for text in page.css(f"{selector}::text").getall() if text.strip()]
    ctx.save(
        {
            "url": page.url,
            "status": page.status,
            "title": title,
            "headings": headings[:20],
            "items": items[:100],
        }
    )
""",
        readme="""# Static HTML Extractor

Fetches each endpoint via `ctx.fetch()` and parses structured HTML with `parsel` (`page.css()`).

Optional run parameters (`ctx.params`):
- `selector`: CSS selector for extracted text blocks (default: `main p, article p, p`).

Build & sign:
```sh
vahak bundle sign .
```
""",
    ),
    Recipe(
        id="json-api",
        title="JSON API Poller",
        summary=(
            "Poll public JSON APIs or feeds and persist normalized records cleanly with "
            "content-hash diffing."
        ),
        runtime="standard",
        tags=("json", "api", "delta"),
        manifest=_manifest(),
        script="""\"\"\"Poll a JSON endpoint and save structured payload metadata.\"\"\"


def handle(ctx, endpoint):
    headers = (ctx.params or {}).get("headers") or {"Accept": "application/json"}
    page = ctx.fetch(endpoint.url, headers=headers)
    payload = page.json()
    field = (ctx.params or {}).get("items_key")
    records = payload.get(field) if (field and isinstance(payload, dict)) else payload
    ctx.save(
        {
            "url": page.url,
            "status": page.status,
            "records": records,
        }
    )
""",
        readme="""# JSON API Poller

Fetches JSON endpoints and stores parsed responses for Vahak content-hash delta
tracking (`New` / `Same` / `Changed`).

Optional run parameters (`ctx.params`):
- `headers`: Custom request header dict (default: `{"Accept": "application/json"}`).
- `items_key`: Optional top-level dictionary key to extract.

Build & sign:
```sh
vahak bundle sign .
```
""",
    ),
    Recipe(
        id="browser-render",
        title="Headless Browser Renderer",
        summary=(
            "Render client-side SPAs with Chromium via ctx.render() "
            "(requires `vahan sandbox install --browser`)."
        ),
        runtime="browser",
        tags=("playwright", "spa", "chromium"),
        manifest=_manifest(needs_browser=True, timeout_s=90),
        script="""\"\"\"Render a JavaScript application with headless Chromium.\"\"\"


def handle(ctx, endpoint):
    params = ctx.params or {}
    wait_until = params.get("wait_until", "networkidle")
    wait_for = params.get("wait_for")
    page = ctx.render(endpoint.url, wait_until=wait_until, wait_for=wait_for)
    title = (page.css("title::text").get() or "").strip()
    body_text = " ".join(t.strip() for t in page.css("body ::text").getall() if t.strip())
    ctx.save(
        {
            "url": page.url,
            "status": page.status,
            "title": title,
            "text": body_text[:50_000],
        }
    )
""",
        readme="""# Headless Browser Renderer

Uses `ctx.render()` inside the sandboxed Chromium runtime (`needs_browser: true`).
Make sure connected Vahan workers installed the browser image (`vahan sandbox install --browser`).

Optional run parameters (`ctx.params`):
- `wait_until`: `load`, `domcontentloaded`, `networkidle`, or `commit` (default: `networkidle`).
- `wait_for`: Optional CSS selector to await before extracting HTML.

Build & sign:
```sh
vahak bundle sign .
```
""",
    ),
    Recipe(
        id="discovery-crawler",
        title="Two-Stage Link Discovery",
        summary=(
            "Fetch an index page, extract matching child links via ctx.endpoints(), and run "
            "child detail scrapes."
        ),
        runtime="standard",
        tags=("discovery", "follow-up", "crawler"),
        manifest=_manifest(),
        script="""\"\"\"Extract links from index pages and dispatch child targets.\"\"\"

from urllib.parse import urljoin


def handle(ctx, endpoint):
    page = ctx.fetch(endpoint.url)
    params = ctx.params or {}
    link_selector = params.get("link_selector", "a[href]::attr(href)")
    contains = params.get("contains", "")
    discovered = []
    for href in page.css(link_selector).getall():
        target = urljoin(page.url, href.strip())
        if target.startswith(("http://", "https://")) and (not contains or contains in target):
            discovered.append(target)
    if discovered:
        ctx.endpoints(discovered)
    title = (page.css("title::text").get() or "").strip()
    ctx.save(
        {
            "url": page.url,
            "status": page.status,
            "title": title,
            "discovered_count": len(discovered),
            "sample_links": discovered[:20],
        }
    )
""",
        readme="""# Two-Stage Link Discovery

Extracts matching hyperlinks with `ctx.endpoints(...)` so Vahak creates and runs
a follow-up child job.

Optional run parameters (`ctx.params`):
- `link_selector`: Parsel selector returning URLs (default: `a[href]::attr(href)`).
- `contains`: Optional substring filter for discovered URLs.

Build & sign:
```sh
vahak bundle sign .
```
""",
    ),
    Recipe(
        id="rss-feed",
        title="RSS / Atom / Sitemap Monitor",
        summary=(
            "Parse RSS, Atom, or XML sitemaps using built-in ElementTree and track "
            "updated entries automatically."
        ),
        runtime="standard",
        tags=("rss", "atom", "sitemap"),
        manifest=_manifest(),
        script="""\"\"\"Parse RSS, Atom, or XML sitemap feeds into structured entries.\"\"\"

import xml.etree.ElementTree as ET


def _tag_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _child_text(node: ET.Element, name: str) -> str:
    for child in node:
        if _tag_name(child.tag) == name and child.text:
            return child.text.strip()
    return ""


def handle(ctx, endpoint):
    page = ctx.fetch(endpoint.url)
    root = ET.fromstring(page.content)
    items = []
    for elem in root.iter():
        kind = _tag_name(elem.tag)
        if kind == "item":
            items.append(
                {
                    "title": _child_text(elem, "title"),
                    "link": _child_text(elem, "link"),
                    "published": _child_text(elem, "pubdate"),
                }
            )
        elif kind == "entry":
            link = ""
            for child in elem:
                if _tag_name(child.tag) == "link":
                    link = (child.attrib.get("href") or child.text or "").strip()
                    if link:
                        break
            items.append(
                {
                    "title": _child_text(elem, "title"),
                    "link": link,
                    "published": _child_text(elem, "updated") or _child_text(elem, "published"),
                }
            )
        elif kind == "url":
            loc = _child_text(elem, "loc")
            if loc:
                items.append({"link": loc, "lastmod": _child_text(elem, "lastmod")})
    ctx.save({"url": page.url, "status": page.status, "count": len(items), "items": items[:500]})
""",
        readme="""# RSS / Atom / Sitemap Monitor

Parses RSS 2.0 (`<item>`), Atom (`<entry>`), or XML Sitemap (`<url>`) feeds
with stdlib `xml.etree.ElementTree`.

Build & sign:
```sh
vahak bundle sign .
```
""",
    ),
]

RECIPES: dict[str, Recipe] = {r.id: r for r in _RECIPES_LIST}


def list_recipes() -> list[Recipe]:
    return list(_RECIPES_LIST)


def init_recipe_dir(template: str, target_dir: Path, *, force: bool = False) -> Path:
    """Scaffold `manifest.json`, `script.py`, and `README.md` for a starter recipe."""
    recipe = RECIPES.get(template)
    if recipe is None:
        available = ", ".join(RECIPES.keys())
        raise ValueError(f"Unknown template '{template}'. Available templates: {available}")
    if target_dir.exists() and not target_dir.is_dir():
        raise ValueError(f"Target path {target_dir} exists and is not a directory.")
    if target_dir.exists() and any(target_dir.iterdir()) and not force:
        raise ValueError(f"Directory {target_dir} is not empty. Pass --force to overwrite files.")

    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / "manifest.json").write_text(
        json.dumps(recipe.manifest, indent=2) + "\n", encoding="utf-8"
    )
    (target_dir / "script.py").write_text(recipe.script, encoding="utf-8")
    (target_dir / "README.md").write_text(recipe.readme, encoding="utf-8")
    return target_dir
