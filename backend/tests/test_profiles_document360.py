"""Tests for the Document360 profile.

Document360 knowledge bases (e.g. Securiti's helpcenter.securiti.ai/docs) embed
the whole nav tree as Angular TransferState JSON in a
``<script id="serverApp-state">`` tag, and server-render each article body under
``#articleContent``. The profile builds the ordered TOC from that JSON and scopes
content to the article container.

Hermetic: a FakeScraper serves the committed fixture (a compact page mirroring
the real serverApp-state schema); no network.
"""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

from app.services.profiles.scraper import FakeScraper
from app.services.profiles.detector import detect_platform
from app.services.profiles.document360 import (
    Document360Profile,
    parse_document360_nav,
    parse_document360_tree,
)

FIXTURE_DIR = os.path.join(os.path.dirname(__file__), "fixtures", "platforms")
ROOT = "https://helpcenter.securiti.ai/docs"


def _fixture() -> str:
    return open(os.path.join(FIXTURE_DIR, "document360.html"), encoding="utf-8").read()


# ── Detection ──────────────────────────────────────────────────────────────

def test_document360_opts_into_raw_http():
    assert Document360Profile().content_engine == "raw_http"


def test_detects_document360_fixture():
    assert detect_platform(_fixture(), ROOT) == "document360"


def test_detects_on_banner_and_web_component():
    p = Document360Profile()
    assert p.detect("<!-- powered by Document360 -->", ROOT) is True
    assert p.detect("<d360-article id='articleContent'></d360-article>", ROOT) is True
    assert p.detect("<html>nothing here</html>", ROOT) is False


def test_document360_wins_over_zendesk_despite_zendesk_mention():
    # The fixture contains a "/docs/zendesk" link; detection must NOT route it to
    # the zendesk profile (registration order + tightened zendesk.detect).
    assert "zendesk" in _fixture().lower()
    assert detect_platform(_fixture(), ROOT) == "document360"


def test_bare_zendesk_mention_does_not_detect_as_zendesk():
    from app.services.profiles.zendesk import ZendeskProfile
    html = "<html><body><a href='/docs/zendesk'>Zendesk integration</a></body></html>"
    assert ZendeskProfile().detect(html, "https://helpcenter.securiti.ai/docs") is False


# ── TOC parsing ──────────────────────────────────────────────────────────────

def test_build_toc_orders_and_nests_the_tree():
    toc = parse_document360_nav(_fixture(), ROOT)
    rows = [(e.level, e.is_article, e.title, e.url) for e in toc]

    # Sorted by `order`: Getting Started (order 1) precedes What's New (order 2),
    # even though What's New appears... they're emitted in order.
    titles = [t for _, _, t, _ in rows]
    assert titles == [
        "Getting Started",                     # L0 page-category (categoryType 1 — has body)
        "Data Security Posture Management",    # L1 pure folder (url-less header)
        "DSPM Overview",                       # L2 article under the folder
        "Quickstart",                          # L1 article
        "What's New in Securiti",              # L0 index category (categoryType 2 — header)
        "What's New in 1.147",                 # L1 article
        "What's New in 1.146",                 # L1 article
        # "Secret Draft" is isHidden → skipped
    ]
    assert "Secret Draft" not in titles


def test_build_toc_article_vs_header_and_urls():
    toc = parse_document360_nav(_fixture(), ROOT)
    by_title = {e.title: e for e in toc}

    # A categoryType-1 "page category" has its own body → scrapable article that
    # also parents children.
    gs = by_title["Getting Started"]
    assert gs.is_article is True
    assert gs.url == "https://helpcenter.securiti.ai/docs/getting-started"
    assert gs.level == 0

    # Pure folder (slug None) is a url-less structural header.
    folder = by_title["Data Security Posture Management"]
    assert folder.is_article is False
    assert folder.url is None
    assert folder.level == 1

    # Nested article carries the correct URL and nests under Getting Started.
    art = by_title["DSPM Overview"]
    assert art.is_article is True
    assert art.url == "https://helpcenter.securiti.ai/docs/dspm-overview"
    assert art.level == 2
    assert art.parent_url == gs.url


def test_index_category_is_header_but_children_are_scraped():
    # categoryType==2 is a body-less index/landing page → emitted as a url-less
    # structural header (so it doesn't inflate the article total or waste a
    # fetch), but its child articles are still emitted as scrapable pages.
    toc = parse_document360_nav(_fixture(), ROOT)
    by_title = {e.title: e for e in toc}

    idx = by_title["What's New in Securiti"]
    assert idx.is_article is False
    assert idx.url is None

    child = by_title["What's New in 1.147"]
    assert child.is_article is True
    assert child.url == "https://helpcenter.securiti.ai/docs/what-s-new-in-1-147"


def test_build_toc_empty_when_no_state():
    assert parse_document360_nav("<html><body>no state here</body></html>", ROOT) == []


@pytest.mark.asyncio
async def test_build_toc_via_scraper():
    scraper = FakeScraper(html_by_url={}, raw_by_url={ROOT: _fixture()})
    toc = await Document360Profile().build_toc(ROOT, scraper)
    assert len(toc) == 7
    # 5 scrapable articles; 2 url-less headers (a pure folder + the ct-2 index).
    assert sum(1 for e in toc if e.is_article) == 5
    assert sum(1 for e in toc if not e.is_article) == 2


# ── Category-tree API (Document360 site build 2026-11-01 onwards) ────────────
#
# The new reader app no longer embeds the nav in TransferState: the sidebar is
# fetched from /api/document/get-category-tree. The only tree left in the page
# state is the current page's own article index (ARTICLE_BODY_TRANSFER_KEY), and
# taking that for the nav collapsed Securiti's 2,535-page TOC to 19 entries.

API = "https://helpcenter.securiti.ai/api/document/get-category-tree?x-versiontype=Knowledgebase"


def _state_page(state: dict) -> str:
    return ('<html><head><!-- Document360 --></head><body>'
            '<script id="serverApp-state" type="application/json">'
            + json.dumps(state) + '</script></body></html>')


def _article_index_page(project: dict | None = None) -> str:
    # A new-build root page: project info plus the landing article's index of its
    # sibling articles, which carries categoryType like real nav nodes do.
    return _state_page({
        "project-primary-data-key": {"project": project or {"hostingPath": "docs"}},
        "ARTICLE_BODY_TRANSFER_KEY": {"result": {"articleData": {"articleIndex": {
            "children": [
                {"title": "What's New in 1.152", "slug": "what-s-new-in-1-152",
                 "categoryType": 0, "order": 1, "children": []},
                {"title": "What's New in 1.151", "slug": "what-s-new-in-1-151",
                 "categoryType": 0, "order": 2, "children": []},
            ]}}}},
    })


def _tree_response() -> dict:
    # Shape of GET /api/document/get-category-tree: documentationType 0 is a
    # category, 1 an article.
    return {"success": True, "result": {"order": 0, "documentationType": 0, "children": [
        {"title": "Getting Started", "slug": "getting-started", "categoryType": 1,
         "documentationType": 0, "order": 1, "isHidden": False, "children": [
            {"title": "Quickstart", "slug": "quickstart", "categoryType": 0,
             "documentationType": 1, "order": 1, "isHidden": False, "children": []},
            {"title": "Draft", "slug": "draft", "categoryType": 0,
             "documentationType": 1, "order": 2, "isHidden": True, "children": []},
        ]},
        {"title": "What's New", "slug": "whats-new", "categoryType": 2,
         "documentationType": 0, "order": 2, "isHidden": False, "children": [
            {"title": "What's New in 1.152", "slug": "what-s-new-in-1-152",
             "categoryType": 0, "documentationType": 1, "order": 1,
             "isHidden": False, "children": []},
        ]},
    ]}}


def test_parse_tree_response():
    toc = parse_document360_tree(_tree_response(), ROOT)
    assert [(e.level, e.title, e.url) for e in toc] == [
        (0, "Getting Started", "https://helpcenter.securiti.ai/docs/getting-started"),
        (1, "Quickstart", "https://helpcenter.securiti.ai/docs/quickstart"),
        (0, "What's New", None),
        (1, "What's New in 1.152", "https://helpcenter.securiti.ai/docs/what-s-new-in-1-152"),
    ]


def test_embedded_article_index_is_not_the_nav():
    # The landing article's sibling list must never pass for the site's nav.
    assert parse_document360_nav(_article_index_page(), ROOT) == []


@pytest.mark.asyncio
async def test_build_toc_reads_the_category_tree_api():
    scraper = FakeScraper(html_by_url={}, raw_by_url={
        ROOT: _article_index_page(), API: json.dumps(_tree_response())})
    toc = await Document360Profile().build_toc(ROOT, scraper)
    assert [e.title for e in toc] == [
        "Getting Started", "Quickstart", "What's New", "What's New in 1.152"]


@pytest.mark.asyncio
async def test_build_toc_uses_the_projects_site_api_path():
    root_html = _article_index_page({"hostingPath": "docs", "siteApiPath": "kb-api"})
    api = "https://helpcenter.securiti.ai/kb-api/document/get-category-tree?x-versiontype=Knowledgebase"
    scraper = FakeScraper(html_by_url={}, raw_by_url={
        ROOT: root_html, api: json.dumps(_tree_response())})
    toc = await Document360Profile().build_toc(ROOT, scraper)
    assert len(toc) == 4


@pytest.mark.asyncio
async def test_build_toc_falls_back_to_embedded_nav_when_api_is_unusable():
    # Older builds still embed the nav; an API error or a non-tree answer (e.g. a
    # login page) must not hide it.
    for api_body in (None, "<html>Login</html>", json.dumps({"success": False})):
        raw = {ROOT: _fixture()}
        if api_body is not None:
            raw[API] = api_body
        toc = await Document360Profile().build_toc(ROOT, FakeScraper(html_by_url={}, raw_by_url=raw))
        assert len(toc) == 7


# ── Paged category tree (Document360 site build 2026-12-20 onwards) ──────────
#
# get-category-tree now answers 404. The sidebar is read a page at a time from
# /api/categories/tree-page: flat nodes in tree order, each naming its parent,
# followed with ``after=<nextCursor>`` while ``hasNext``.

PAGE_API = "https://helpcenter.securiti.ai/api/categories/tree-page"


def _node(id_, title, slug=None, parent=None, category_type=0, order=1):
    n = {"id": id_, "title": title, "categoryType": category_type, "order": order,
         "documentationType": 1 if category_type == 0 and slug else 0}
    if slug:
        n["slug"] = slug
    if parent:
        n["parentCategoryId"] = parent
    return n


def _tree_page(items, cursor=None) -> str:
    return json.dumps({"success": True, "result": {
        "items": items, "hasNext": cursor is not None, "nextCursor": cursor}})


def _paged_raw(root_html: str | None = None) -> dict[str, str]:
    # The second page continues a category opened on the first.
    return {
        ROOT: root_html or _article_index_page(),
        PAGE_API: _tree_page([
            _node("c1", "What's New", "whats-new", category_type=2),
            _node("a1", "What's New in 1.154", "what-s-new-in-1-154", "c1"),
        ], cursor="djE6+Q=="),
        PAGE_API + "?after=djE6%2BQ%3D%3D": _tree_page([
            _node("a2", "What's New in 1.153", "what-s-new-in-1-153", "c1", order=2),
            _node("c2", "Getting Started", "getting-started", category_type=1, order=2),
            _node("f1", "Setup", parent="c2"),
            _node("a3", "Quickstart", "quickstart", "f1"),
        ]),
    }


_PAGED_TOC = [
    (0, "What's New", None),
    (1, "What's New in 1.154", ROOT + "/what-s-new-in-1-154"),
    (1, "What's New in 1.153", ROOT + "/what-s-new-in-1-153"),
    (0, "Getting Started", ROOT + "/getting-started"),
    (1, "Setup", None),
    (2, "Quickstart", ROOT + "/quickstart"),
]


async def _toc(raw: dict[str, str]):
    return await Document360Profile().build_toc(ROOT, FakeScraper(html_by_url={}, raw_by_url=raw))


@pytest.mark.asyncio
async def test_build_toc_joins_the_paged_category_tree():
    assert [(e.level, e.title, e.url) for e in await _toc(_paged_raw())] == _PAGED_TOC


@pytest.mark.asyncio
async def test_paged_tree_asks_for_the_pages_own_version_and_language():
    root_html = _state_page({"project-primary-data-key": {
        "project": {"siteApiPath": "kb-api"},
        "selectedProjectVersion": {"id": "v-1"},
        "selectedProjectLanguage": {"code": "en"}}})
    api = "https://helpcenter.securiti.ai/kb-api/categories/tree-page?version-id=v-1&lang=en"
    toc = await _toc({ROOT: root_html, api: _tree_page([_node("a", "Quickstart", "quickstart")])})
    assert [e.title for e in toc] == ["Quickstart"]


@pytest.mark.asyncio
async def test_paged_tree_that_stops_halfway_fails_instead_of_returning_part():
    # Part of the menu would retire every page after the break.
    second = PAGE_API + "?after=djE6%2BQ%3D%3D"
    missing = _paged_raw()
    del missing[second]
    refused = {**_paged_raw(), second: json.dumps({"success": False})}
    looping = {**_paged_raw(), second: _tree_page([], cursor="djE6+Q==")}
    no_cursor = _paged_raw()
    no_cursor[PAGE_API] = json.dumps({"success": True, "result": {
        "items": [_node("a", "A", "a")], "hasNext": True, "nextCursor": None}})
    for raw in (missing, refused, looping, no_cursor):
        with pytest.raises(Exception):
            await _toc(raw)


@pytest.mark.asyncio
async def test_paged_tree_keeps_a_node_whose_parent_is_not_listed():
    raw = {ROOT: _article_index_page(),
           PAGE_API: _tree_page([_node("a", "Quickstart", "quickstart", parent="gone")])}
    assert [(e.level, e.title) for e in await _toc(raw)] == [(0, "Quickstart")]


def test_backoff_attributes():
    # Gentler concurrency + retry 403 (429/5xx already retried by fetch_raw) so a
    # large Document360 KB survives Cloudflare rate-limiting.
    p = Document360Profile()
    assert p.raw_http_concurrency == 4
    assert 403 in p.raw_http_retry_statuses


# ── Content extraction ───────────────────────────────────────────────────────

def test_extract_content_scopes_to_article_and_absolutises_images():
    p = Document360Profile()
    url = "https://helpcenter.securiti.ai/docs/dspm-overview"
    body = p.extract_content_html(_fixture(), url)
    assert body is not None
    assert "DSPM Overview" in body
    assert "Sensitive Data Intelligence" in body
    # In-article chrome is stripped…
    assert "Related junk" not in body
    # …and relative image srcs are absolutised against the article URL.
    assert 'src="https://helpcenter.securiti.ai/media/diagram.png"' in body


def test_extract_content_none_when_no_article_container():
    p = Document360Profile()
    assert p.extract_content_html("<html><body><p>no article</p></body></html>", ROOT) is None
