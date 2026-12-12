"""Zoho Desk help centers (support.infrascale.com/portal/en/kb).

The portal is a client-rendered app — a raw GET of any KB page has no links and
no article text — but the app reads a public JSON API that needs no login,
keyed by the ``portalId`` embedded in every page:

    /portal/api/kbRootCategories?portalId=…&locale=en         top-level categories
    /portal/api/kbRootCategories/<id>/categoryTree?…          a category's subtree
    /portal/api/kbArticles?portalId=…&locale=en&from=1&limit=50   every article
    /portal/api/kbArticles/<id>/locale/en?portalId=…          one article, body in "answer"
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.html_to_md import html_to_markdown
from app.services.page_dates import SOURCE_PAGE_MARKUP, extract_last_updated
from app.services.profiles import registry
from app.services.profiles.scraper import FakeScraper
from app.services.profiles.zoho_desk import ZohoDeskProfile

H = "https://support.example.com"
ROOT = f"{H}/portal/en/kb"
API = f"{H}/portal/api"
P = "edbsn2d63abc"
Q = f"portalId={P}&locale=en"

SHELL = f"""<html><head><script src="https://static.zohocdn.com/helpcenter/classic/js/main.js"></script>
<link rel="preload" href="/portal/api/helpCenters/?orgId=800214869&portalId={P}"></head>
<body><div id="container"></div></body></html>"""

ROOTS = {"data": [
    {"id": "1", "name": "Announcements", "permalink": "announcements"},
    {"id": "2", "name": "IBDR", "permalink": "ibdr-1"},
    {"id": "3", "name": "Finance - AR", "permalink": "finance-ar"},
]}
TREES = {
    "1": {"id": "1", "name": "Announcements", "child": []},
    "2": {"id": "2", "name": "IBDR", "child": [
        {"id": "21", "name": "General", "child": []},
        {"id": "22", "name": "Troubleshooting", "child": [
            {"id": "221", "name": "Restore", "child": []}]},
        {"id": "23", "name": "Empty", "child": []},
    ]},
    "3": {"id": "3", "name": "Finance - AR", "child": [{"id": "31", "name": "General", "child": []}]},
}


def _art(aid, cat, title, modified="2025-05-07T10:00:00.000Z"):
    return {"id": aid, "categoryId": cat, "title": title, "modifiedTime": modified,
            "webUrl": f"{H}/portal/en/kb/articles/{title.lower().replace(' ', '-')}"}


ARTICLES = [
    _art("a1", "1", "New Support Platform"),
    _art("a2", "2", "Boot a VM"),
    _art("a3", "21", "Appliance Requirements"),
    _art("a4", "221", "Restore Fails"),
    _art("a5", "22", "Slow Backups"),
]


def _raw(articles=ARTICLES, page=50):
    raw = {ROOT: SHELL, f"{API}/kbRootCategories?{Q}": json.dumps(ROOTS)}
    for rid, tree in TREES.items():
        raw[f"{API}/kbRootCategories/{rid}/categoryTree?{Q}"] = json.dumps(tree)
    for i in range(0, max(len(articles), 1) + page, page):
        chunk = articles[i:i + page]
        raw[f"{API}/kbArticles?{Q}&from={i + 1}&limit={page}"] = json.dumps({"data": chunk}) if chunk else ""
    return raw


def _rows(entries):
    return [(e.title, e.level, e.url and e.url.removeprefix(f"{H}/portal/en/kb/articles/"))
            for e in entries]


@pytest.mark.asyncio
async def test_categories_become_headings_over_their_articles():
    entries = await ZohoDeskProfile().build_toc(ROOT, FakeScraper({}, raw_by_url=_raw()))
    assert _rows(entries) == [
        ("Announcements", 0, None),
        ("New Support Platform", 1, "new-support-platform"),
        ("IBDR", 0, None),
        ("Boot a VM", 1, "boot-a-vm"),
        ("General", 1, None),
        ("Appliance Requirements", 2, "appliance-requirements"),
        ("Troubleshooting", 1, None),
        ("Slow Backups", 2, "slow-backups"),
        ("Restore", 2, None),
        ("Restore Fails", 3, "restore-fails"),
    ]  # categories with no article anywhere beneath them are left out


@pytest.mark.asyncio
async def test_articles_are_fetched_from_the_article_api():
    entries = await ZohoDeskProfile().build_toc(ROOT, FakeScraper({}, raw_by_url=_raw()))
    first = next(e for e in entries if e.is_article)
    assert first.content_url == f"{API}/kbArticles/a1/locale/en?portalId={P}"


@pytest.mark.asyncio
async def test_every_page_of_the_article_list_is_read():
    many = [_art(f"x{i}", "1", f"Note {i}") for i in range(120)]
    entries = await ZohoDeskProfile().build_toc(ROOT, FakeScraper({}, raw_by_url=_raw(many)))
    assert len([e for e in entries if e.is_article]) == 120


@pytest.mark.asyncio
async def test_a_category_url_keeps_that_category():
    raw = _raw()
    url = f"{ROOT}/ibdr-1"
    raw[url] = SHELL
    entries = await ZohoDeskProfile().build_toc(url, FakeScraper({}, raw_by_url=raw))
    assert entries[0].title == "IBDR" and "New Support Platform" not in [e.title for e in entries]


@pytest.mark.asyncio
async def test_a_page_without_a_portal_id_gives_no_tree():
    raw = {ROOT: "<html><body>maintenance</body></html>"}
    assert await ZohoDeskProfile().build_toc(ROOT, FakeScraper({}, raw_by_url=raw)) == []


ARTICLE_JSON = json.dumps({
    "id": "a2", "title": "Boot a VM", "modifiedTime": "2025-05-07T13:22:41.000Z",
    "answer": ('<h2 class="toc_anchors" id="Introduction">Introduction<br/></h2>'
               "<div>Running backup jobs for VMs booted on the DR Appliance.</div>"
               '<div><img class="docsimage" src="/galleryDocuments/edbsnd08?inline=true"/></div>'),
    "likeCount": "0", "commentCount": "0",
})


def _body():
    return ZohoDeskProfile().extract_content_html(ARTICLE_JSON, f"{H}/portal/en/kb/articles/boot-a-vm")


def test_the_body_is_the_article_answer():
    md = html_to_markdown(_body())
    assert "Introduction" in md and "DR Appliance" in md


def test_the_revision_date_is_the_article_modified_time():
    when, how = extract_last_updated(_body())
    assert how == SOURCE_PAGE_MARKUP and when.isoformat().startswith("2025-05-07T13:22:41")


def test_image_urls_are_absolute():
    assert f'src="{H}/galleryDocuments/edbsnd08?inline=true"' in _body()


def test_a_response_without_an_answer_is_skipped():
    p = ZohoDeskProfile()
    assert p.extract_content_html('{"errorCode": "NOT_FOUND"}', ROOT) is None
    assert p.extract_content_html("<html>not json</html>", ROOT) is None


def test_it_detects_the_zoho_help_center():
    p = ZohoDeskProfile()
    assert p.detect(SHELL, ROOT)
    assert not p.detect("<html><body>docs</body></html>", "https://docs.example.com/")
    reg = registry.get("zoho_desk")
    assert reg is not None and reg.browser_free and reg.content_engine == "raw_http"
