"""Modern DocFX sites (AvePoint Graph API, learn.avepoint.com/graphapi) and
Firecrawl's v2 map shape.

* The modern template emits no generator <meta>, only ``docfx:*`` metas and
  ``docfx.min.js``, so the source fell through to the generic profile.
* Its ``toc.json`` nests children under ``items`` (as the root list is), not
  ``children``: the profile saw 5 of the 111 pages.
* The generic profile then crashed, because Firecrawl ``/v2/map`` returns link
  objects ``{"url", "title", ...}`` rather than bare URL strings.
"""
import json
import os
import sys

import httpx
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.firecrawl import FirecrawlService
from app.services.profiles.docfx import DocFxProfile
from app.services.profiles.scraper import FakeScraper

ROOT = "https://learn.example.com/graphapi/docs/Overview.html"

_MODERN_HEAD = (
    '<html><head><meta name="docfx:tocrel" content="toc.html">'
    '<meta name="docfx:rel" content="../"></head>'
    '<body><script src="./../public/docfx.min.js"></script>'
    '<div class="content"><article>Body</article></div></body></html>'
)


def test_modern_docfx_template_is_detected_without_a_generator_meta():
    assert DocFxProfile().detect(_MODERN_HEAD, ROOT)


def test_a_page_merely_mentioning_docfx_is_not_detected():
    assert not DocFxProfile().detect("<p>We build our docs with DocFX.</p>", ROOT)


@pytest.mark.asyncio
async def test_modern_toc_nests_children_under_items():
    toc = {"items": [
        {"name": "Overview", "href": "Overview.html"},
        {"name": "Services", "items": [
            {"name": "Online Services", "items": [
                {"name": "Audits", "href": "services/aos/aos.html"},
                {"name": "Jobs", "href": "services/aos/jobs.html"},
            ]},
        ]},
    ]}
    scraper = FakeScraper({}, raw_by_url={"https://learn.example.com/graphapi/docs/toc.json": json.dumps(toc)})

    entries = await DocFxProfile().build_toc(ROOT, scraper)

    assert [(e.title, e.level, (e.url or "").rsplit("/docs/", 1)[-1] or None) for e in entries] == [
        ("Overview", 0, "Overview.html"),
        ("Services", 0, None),
        ("Online Services", 1, None),
        ("Audits", 2, "services/aos/aos.html"),
        ("Jobs", 2, "services/aos/jobs.html"),
    ]


@pytest.mark.asyncio
async def test_learn_style_toc_still_uses_children():
    toc = {"items": [{"toc_title": "Backup", "href": "backup", "children": [
        {"toc_title": "Overview", "href": "overview"}]}]}
    scraper = FakeScraper({}, raw_by_url={"https://learn.example.com/graphapi/docs/toc.json": json.dumps(toc)})

    entries = await DocFxProfile().build_toc(ROOT, scraper)

    assert [(e.title, e.level) for e in entries] == [("Backup", 0), ("Overview", 1)]


@pytest.mark.asyncio
async def test_map_urls_accepts_v2_link_objects():
    def handler(request):
        return httpx.Response(200, json={"success": True, "links": [
            {"url": "https://x.example/docs/a", "title": "A"},
            "https://x.example/docs/b",
            {"title": "no url"},
        ]})

    svc = FirecrawlService()
    svc.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    assert await svc.map_urls("https://x.example/docs/") == [
        "https://x.example/docs/a", "https://x.example/docs/b"]


def test_modern_docfx_is_detected_from_firecrawls_rendered_dom():
    # Unauthenticated sources are detected on Firecrawl's rendered HTML, which
    # drops every <meta> and <script>, so no "docfx" string survives. The
    # template's <body data-yaml-mime> attribute does.
    rendered = ('<!DOCTYPE html><html data-bs-theme="light">'
                '<body class="tex2jax_ignore" data-layout="" data-yaml-mime="">'
                '<header><nav id="autocollapse" class="navbar"></nav></header>'
                '<div class="content"><article>Body</article></div></body></html>')
    assert DocFxProfile().detect(rendered, ROOT)
