"""Edition-comparison pages backed by an embedded JSON catalog (``edition_matrix``).

The page is a client-side viewer: every filter (product, license model, edition
columns, category) re-renders one table from a ``<script type="application/json"
id="catalog-data">`` catalog — products, editions, license models, categories
and features, each feature carrying an availability status per edition. Its
per-feature pages fill their matrix in the browser too, so the catalog is the
only complete, stable source. The profile turns it into one article per
category (a feature x edition table per license model, notes, descriptions)
plus the static licensing-notes page.
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.html_to_md import html_to_markdown
from app.services.profiles import registry
from app.services.profiles.edition_matrix import EditionMatrixProfile
from app.services.profiles.scraper import FakeScraper

D = "https://help.example.com/docs/suite"
INDEX = f"{D}/index.html"
ROOT = f"{INDEX}?product=backup&columns=basic-u%2Cpro-u&license=u"

CATALOG = {
    "meta": {"reader": {"homePath": "index.html", "guidancePath": "guidance.html",
                        "title": "Edition Comparison"}, "title": "Example Suite"},
    "products": [
        {"id": "backup", "name": "Example Backup",
         "editions": ["free-u", "basic-u", "pro-u", "std-s", "ent-s"]},
        {"id": "monitor", "name": "Example Monitor", "editions": ["free-u", "basic-u", "pro-u", "mon-s"]},
    ],
    "editions": [
        {"id": "free-u", "name": "Free", "comparison_models": ["u"], "optional_by_default": True},
        {"id": "basic-u", "name": "Basic", "license_model": "u"},
        {"id": "pro-u", "name": "Pro", "license_model": "u"},
        {"id": "std-s", "name": "Standard", "license_model": "s"},
        {"id": "ent-s", "name": "Enterprise", "license_model": "s"},
        {"id": "mon-s", "name": "Monitor Socket", "license_model": "s"},
    ],
    "licenseModels": [
        {"id": "u", "name": "Universal License", "description": "Portable license."},
        {"id": "u-rental", "name": "Universal Rental", "same_as": "u", "description": "Same as Universal."},
        {"id": "s", "name": "Sockets", "description": "Legacy per-socket licensing."},
    ],
    "categories": [
        {"id": "security", "name": "Security"},
        {"id": "dashboards", "name": "Dashboards"},
        {"id": "backup", "name": "Backup"},
    ],
    "platforms": [{"id": "hv1", "name": "Hypervisor One", "kind": "hypervisor"}],
    "platformSources": [{"id": "draft-1", "status": "draft", "note": "Pending confirmation."}],
    "features": [
        {"id": "malware-scan", "title": "Malware Scan", "products": ["backup"],
         "categories": ["security", "backup"], "tags": ["new"],
         "bodyText": "Scan restore points for malware.",
         "availability": {
             "free-u": {"status": "not_specified"}, "basic-u": {"status": "partial", "noteText": "Signature scan only."},
             "pro-u": {"status": "full"}, "std-s": {"status": "not_available"},
             "ent-s": {"status": "full", "noteText": "Signature scan only."},
         },
         "licenseDescriptions": {"s": {"bodyText": "Scan restore points (socket wording)."}},
         "platformCapabilities": [{"id": "malware-scan", "evidence": "draft-1",
                                   "support": {"hv1": {"status": "full"}}}]},
        {"id": "immutability", "title": "Immutable Backups", "products": ["backup"],
         "categories": ["backup"], "bodyText": "Make backups <immutable> & safe.",
         "availability": {"free-u": {"status": "full"}, "basic-u": {"status": "full"},
                          "pro-u": {"status": "full"}, "std-s": {"status": "full"},
                          "ent-s": {"status": "full"}}},
        {"id": "capacity-dash", "title": "Capacity Dashboard", "products": ["monitor"],
         "categories": ["dashboards"], "bodyText": "See capacity trends.",
         "availability": {"free-u": {"status": "not_available"}, "basic-u": {"status": "full"},
                          "pro-u": {"status": "full"}, "mon-s": {"status": "full"}}},
    ],
}

PAGE = ("<html><head><title>Edition Comparison</title></head><body><main>"
        "<p>No edition matrix for the selected products.</p>"
        '<table><tr data-feature="x"><td>pre-rendered</td></tr></table></main>'
        '<script type="application/json" id="catalog-data">'
        + json.dumps(CATALOG).replace("</", "<\\/") + "</script></body></html>")

GUIDANCE = """<html><body><header>Help Center</header><main>
<nav class="breadcrumb">Edition Comparison › Licensing notes</nav>
<p class="reference-return"><a href="index.html">← Back to Edition Comparison</a></p>
<h1 id="guidance-top">Licensing notes</h1>
<p class="intro">Licensing rules and context for interpreting the edition comparison.</p>
<nav class="guidance-toc"><strong>On this page</strong><a href="#a">Combining licenses</a></nav>
<div class="guidance-content"><section class="guidance-section"><h2>Combining licenses</h2>
<div class="prose"><p>The socket edition takes precedence in a merged environment.</p></div></section></div>
<p class="guidance-back"><a href="index.html">View all products in Edition Comparison →</a></p>
<footer class="footer">Send feedback © Example</footer></main></body></html>"""


def _scraper(page=PAGE):
    return FakeScraper({}, raw_by_url={ROOT: page, INDEX: page})


def _rows(entries):
    return [(e.title, e.level, e.url, e.is_article) for e in entries]


@pytest.mark.asyncio
async def test_licensing_notes_then_one_article_per_category_of_the_product():
    entries = await EditionMatrixProfile().build_toc(ROOT, _scraper())
    assert _rows(entries) == [
        ("Licensing notes", 0, f"{D}/guidance.html", True),
        ("Security", 0, f"{INDEX}?product=backup&category=security", True),
        ("Backup", 0, f"{INDEX}?product=backup&category=backup", True),
    ]  # Dashboards has no Example Backup feature


@pytest.mark.asyncio
async def test_without_a_product_every_category_is_kept():
    entries = await EditionMatrixProfile().build_toc(INDEX, _scraper())
    assert [e.title for e in entries] == ["Licensing notes", "Security", "Dashboards", "Backup"]
    assert entries[2].url == f"{INDEX}?category=dashboards"


@pytest.mark.asyncio
async def test_a_page_without_the_catalog_gives_no_tree():
    page = "<html><body><main>maintenance</main></body></html>"
    assert await EditionMatrixProfile().build_toc(ROOT, _scraper(page)) == []


def _md(url):
    html = EditionMatrixProfile().extract_content_html(PAGE, url)
    assert html is not None
    return html_to_markdown(html)


def test_a_category_article_has_one_table_per_license_model():
    md = _md(f"{INDEX}?product=backup&category=security")
    assert "Security" in md and "Example Backup" in md
    # Universal License: Free is a comparison column; its rental twin is named with it.
    assert "Universal License" in md and "Universal Rental" in md
    assert "| Feature | Free | Basic | Pro |" in md
    assert "| Feature | Standard | Enterprise |" in md
    assert "Monitor Socket" not in md  # another product's edition


def test_cells_use_the_pages_labels_and_carry_their_notes():
    md = _md(f"{INDEX}?product=backup&category=security")
    universal = md[md.index("| Feature | Free"):md.index("| Feature | Standard")]
    sockets = md[md.index("| Feature | Standard"):]

    def cells(table):
        row = next(line for line in table.splitlines() if line.startswith("| Malware Scan"))
        return [c.strip() for c in row.strip().strip("|").split("|")][1:]

    # not_specified reads as "Not available", as on the page
    assert cells(universal) == ["Not available", "Partial support, see note 1", "Full support"]
    assert cells(sockets) == ["Not available", "Full support, see note 1"]
    assert "Note 1: Signature scan only." in universal and "Note 1: Signature scan only." in sockets


def test_features_are_described_with_their_license_specific_wording():
    md = _md(f"{INDEX}?product=backup&category=security")
    assert "Scan restore points for malware." in md
    assert "Scan restore points (socket wording)." in md
    assert "New" in md or "new" in md  # tag


def test_only_the_categorys_features_are_listed():
    sec = _md(f"{INDEX}?product=backup&category=security")
    bak = _md(f"{INDEX}?product=backup&category=backup")
    assert "Immutable Backups" not in sec
    assert "Immutable Backups" in bak and "Malware Scan" in bak  # a feature in two categories
    raw = EditionMatrixProfile().extract_content_html(PAGE, f"{INDEX}?product=backup&category=backup")
    assert "Make backups &lt;immutable&gt; &amp; safe." in raw  # text is escaped, not parsed as markup


def test_draft_platform_data_is_left_out():
    assert "Hypervisor One" not in _md(f"{INDEX}?product=backup&category=security")


def test_an_unknown_category_or_a_missing_catalog_is_skipped():
    p = EditionMatrixProfile()
    assert p.extract_content_html(PAGE, f"{INDEX}?product=backup&category=nope") is None
    assert p.extract_content_html("<html><body></body></html>", f"{INDEX}?category=backup") is None


def test_the_licensing_notes_page_keeps_its_text_and_drops_the_chrome():
    html = EditionMatrixProfile().extract_content_html(GUIDANCE, f"{D}/guidance.html")
    md = html_to_markdown(html)
    for kept in ("Licensing notes", "Licensing rules and context", "Combining licenses", "takes precedence"):
        assert kept in md
    for dropped in ("Back to Edition Comparison", "On this page", "View all products", "Send feedback", "Help Center"):
        assert dropped not in md


def test_it_detects_the_catalog_viewer():
    p = EditionMatrixProfile()
    assert p.detect(PAGE, ROOT)
    assert not p.detect('<script type="application/json" id="other">{}</script>', ROOT)
    reg = registry.get("edition_matrix")
    assert reg is not None and reg.browser_free and reg.content_engine == "raw_http"
    assert reg.vendor_page_dates is False
