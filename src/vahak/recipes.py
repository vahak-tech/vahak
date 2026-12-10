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
    Recipe(
        id="news-feed-watcher",
        title="News & Article Feed Watcher",
        summary="Deterministic HTML/RSS headline extractor with keyword filtering and discovery.",
        runtime="python",
        tags=("news", "rss", "monitoring", "discovery"),
        manifest={
            "entrypoint": "script.py",
            "python_version": "3.12",
            "packages": [],
            "allowed_hosts": [],
            "limits": {
                "memory_mb": 256,
                "cpus": 0.5,
                "pids": 64,
                "timeout_s": 30,
                "output_bytes": 5_000_000,
            },
            "needs_browser": False,
            "parameters_schema": {
                "type": "object",
                "properties": {
                    "selector": {
                        "type": "string",
                        "title": "Item CSS Selector",
                        "description": "CSS selector for article/item blocks or links",
                        "default": "article a, .post-title a, item title",
                    },
                    "keywords": {
                        "type": "array",
                        "items": {"type": "string"},
                        "title": "Filter Keywords",
                        "description": "Optional keywords to filter matched items",
                    },
                    "max_items": {
                        "type": "integer",
                        "title": "Max Items",
                        "default": 25,
                        "minimum": 1,
                        "maximum": 200,
                    },
                    "extract_links": {
                        "type": "boolean",
                        "title": "Enqueue Discovered Links",
                        "default": True,
                    },
                },
            },
        },
        script='''"""Deterministic news/feed item watcher for Use Case 1."""

from urllib.parse import urljoin


def handle(ctx, ep):
    resp = ctx.fetch(ep.url)
    p = ep.params or ctx.params
    selector = p.get("selector") or "article a, h2 a, item link"
    keywords = [str(k).strip().lower() for k in (p.get("keywords") or []) if str(k).strip()]
    max_items = int(p.get("max_items") or 25)
    items = []
    discovered = []
    for el in resp.css(selector):
        title = " ".join(el.css("::text").getall()).strip()
        href = el.attrib.get("href") or ""
        link = urljoin(resp.url, href) if href else resp.url
        if keywords and not any(k in title.lower() for k in keywords):
            continue
        if not title and not href:
            continue
        items.append({"title": title, "url": link})
        if href and href.startswith(("http://", "https://", "/")):
            discovered.append(link)
        if len(items) >= max_items:
            break
    if p.get("extract_links", True) and discovered:
        ctx.endpoints(discovered)
    ctx.log(f"matched {len(items)} news items")
    ctx.save({"source_url": resp.url, "count": len(items), "items": items})
''',
        readme="""# News & Article Feed Watcher

Extracts headlines and article links deterministically (omitting fetch timestamps so unchanged
feeds produce identical hashes). Configure `selector`, `keywords`, `max_items`, and
`extract_links` via job or schedule parameters.
""",
    ),
    Recipe(
        id="pricing-catalog-monitor",
        title="Regional Pricing & Stock Monitor",
        summary="Extracts normalized price, currency, and availability per region tag.",
        runtime="python",
        tags=("ecommerce", "pricing", "regional", "tags"),
        manifest={
            "entrypoint": "script.py",
            "python_version": "3.12",
            "packages": [],
            "allowed_hosts": [],
            "limits": {
                "memory_mb": 256,
                "cpus": 0.5,
                "pids": 64,
                "timeout_s": 30,
                "output_bytes": 2_000_000,
            },
            "needs_browser": False,
            "parameters_schema": {
                "type": "object",
                "properties": {
                    "title_selector": {
                        "type": "string",
                        "title": "Title Selector",
                        "default": "h1",
                    },
                    "price_selector": {
                        "type": "string",
                        "title": "Price Selector",
                        "default": ".price, [data-price]",
                    },
                    "stock_selector": {
                        "type": "string",
                        "title": "Availability Selector",
                        "default": ".stock, [data-availability]",
                    },
                    "currency": {
                        "type": "string",
                        "title": "Currency Code",
                        "default": "USD",
                    },
                },
            },
        },
        script='''"""Normalized SKU pricing and availability monitor for Use Case 2."""

import re


def _clean_text(nodes):
    return " ".join(" ".join(n.css("::text").getall()).split()).strip()


def handle(ctx, ep):
    resp = ctx.fetch(ep.url)
    p = ep.params or ctx.params
    title = _clean_text(resp.css(p.get("title_selector") or "h1"))
    raw_price = _clean_text(resp.css(p.get("price_selector") or ".price, [data-price]"))
    stock_text = _clean_text(resp.css(p.get("stock_selector") or ".stock, [data-availability]"))
    match = re.search(r"([0-9]+(?:[.,][0-9]{1,2})?)", raw_price.replace(",", ""))
    price = float(match.group(1)) if match else None
    in_stock = "out" not in stock_text.lower() if stock_text else None
    payload = {
        "url": resp.url,
        "title": title,
        "price": price,
        "raw_price": raw_price,
        "currency": p.get("currency") or "USD",
        "in_stock": in_stock,
        "stock_text": stock_text,
    }
    ctx.log(f"sku={title[:40]!r} price={price} stock={in_stock}")
    ctx.save(payload)
''',
        readme="""# Regional Pricing & Stock Monitor

Pair this bundle with device tags (`us-east`, `eu-west`) and `fanout_mode = "per_tag"` so each
regional Vahan tracks separate `previous_page_id` histories for the same SKU URL.
""",
    ),
    Recipe(
        id="regulatory-change-watcher",
        title="Regulatory & Compliance Watcher",
        summary="Normalizes HTML notices or PDF filings into deterministic text for diff tracking.",
        runtime="python",
        tags=("compliance", "legal", "pdf", "diff"),
        manifest={
            "entrypoint": "script.py",
            "python_version": "3.12",
            "packages": [],
            "allowed_hosts": [],
            "limits": {
                "memory_mb": 512,
                "cpus": 1.0,
                "pids": 64,
                "timeout_s": 45,
                "output_bytes": 10_000_000,
            },
            "needs_browser": False,
            "parameters_schema": {
                "type": "object",
                "properties": {
                    "content_selector": {
                        "type": "string",
                        "title": "Main Content Selector",
                        "default": "main, article, body",
                    },
                    "keywords": {
                        "type": "array",
                        "items": {"type": "string"},
                        "title": "Compliance Keywords",
                    },
                },
            },
        },
        script='''"""Deterministic HTML/PDF regulatory filing monitor for Use Case 3."""


def handle(ctx, ep):
    resp = ctx.fetch(ep.url)
    p = ep.params or ctx.params
    ctype = (resp.headers.get("content-type") or "").lower()
    if "application/pdf" in ctype or resp.url.lower().endswith(".pdf"):
        text = ctx.pdf_text(resp)
        title = resp.url.rsplit("/", 1)[-1]
    else:
        sel = p.get("content_selector") or "main, article, body"
        nodes = resp.css(sel) or [resp]
        parts = [" ".join(n.css("::text").getall()).split() for n in nodes]
        text = " ".join(w for group in parts for w in group).strip()
        title = " ".join(resp.css("title::text").getall()).strip()
    keywords = [str(k).strip() for k in (p.get("keywords") or []) if str(k).strip()]
    hits = [k for k in keywords if k.lower() in text.lower()]
    ctx.log(f"extracted {len(text)} chars, keyword_hits={hits}")
    ctx.save({"url": resp.url, "title": title, "keyword_hits": hits, "text": text})
''',
        readme="""# Regulatory & Compliance Watcher

Extracts normalized text from regulatory HTML pages or PDF filings (via `ctx.pdf_text`) and saves
deterministic JSON so `GET /api/pages/{id}/diff` and alerts highlight every clause change.
""",
    ),
    Recipe(
        id="rag-markdown-sync",
        title="Docs-to-Markdown RAG Sync",
        summary=("Converts documentation pages to Markdown and saves dual JSON + .md artifacts."),
        runtime="python",
        tags=("rag", "markdown", "docs", "multi-artifact"),
        manifest={
            "entrypoint": "script.py",
            "python_version": "3.12",
            "packages": [],
            "allowed_hosts": [],
            "limits": {
                "memory_mb": 512,
                "cpus": 1.0,
                "pids": 64,
                "timeout_s": 45,
                "output_bytes": 10_000_000,
            },
            "needs_browser": False,
            "parameters_schema": {
                "type": "object",
                "properties": {
                    "content_selector": {
                        "type": "string",
                        "title": "Documentation Body Selector",
                        "default": "main, article",
                    },
                    "follow_prefix": {
                        "type": "string",
                        "title": "Follow URL Prefix",
                        "description": "Optional prefix for child doc links to enqueue",
                    },
                    "max_links": {
                        "type": "integer",
                        "title": "Max Child Links",
                        "default": 50,
                        "minimum": 0,
                        "maximum": 500,
                    },
                },
            },
        },
        script='''"""Multi-artifact HTML-to-Markdown crawler for Use Case 4."""

from urllib.parse import urljoin


def handle(ctx, ep):
    resp = ctx.fetch(ep.url)
    p = ep.params or ctx.params
    selector = p.get("content_selector") or "main, article"
    markdown = ctx.markdown(resp, selector=selector) or ctx.markdown(resp)
    title = " ".join(resp.css("title::text, h1::text").getall()).strip()
    prefix = (p.get("follow_prefix") or "").strip()
    max_links = int(p.get("max_links") or 50)
    links = []
    if max_links > 0:
        for href in resp.css("a::attr(href)").getall():
            abs_url = urljoin(resp.url, href).split("#", 1)[0]
            if prefix and not abs_url.startswith(prefix):
                continue
            if abs_url.startswith(("http://", "https://")) and abs_url not in links:
                links.append(abs_url)
            if len(links) >= max_links:
                break
        if links:
            ctx.endpoints(links)
    payload = {
        "url": resp.url,
        "title": title,
        "links_discovered": len(links),
        "chars": len(markdown),
    }
    ctx.save(payload)
    ctx.save_text(markdown, name="document", ext="md")
    ctx.log(f"saved document.md ({len(markdown)} chars, {len(links)} links)")
''',
        readme="""# Docs-to-Markdown RAG Sync

Uses `ctx.markdown(resp, selector=...)` to strip navigation/chrome and emit both `result.json`
metadata and `document.md` in a single multi-artifact ZIP archive, plus `changed_only` exports.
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
