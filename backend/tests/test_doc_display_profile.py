"""doc_display — a support portal's docDisplay viewer read through its document API."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

from app.services import version_hold
from app.services.profiles.detector import detect_platform
from app.services.profiles.doc_display import DocDisplayProfile
from app.services.profiles.scraper import FakeScraper
from app.services.versioning import derive_topic_key, resolve_template

DOC = "Admin.VC.HTML.10.10_en_us"
VIEW = "https://support.example.com/hpesc/public/docDisplay"
API = "https://support.example.com/hpesc/public/api/document"
ROOT = f"{VIEW}?docId={DOC}&docLocale=en_US"


def _topic(name, page, children=None):
    return {"topicName": name, "topicLink": f"{API}/{DOC}/render?page={page}",
            "description": None, "children": children}


def _url(page):
    return f"{VIEW}?docId={DOC}&page={page}&docLocale=en_US"


async def _toc(nodes, root=ROOT):
    return await DocDisplayProfile().build_toc(
        root, FakeScraper({}, raw_by_url={f"{API}/{DOC}/toc": json.dumps(nodes)}))


def test_detected_by_the_viewer_url_since_the_first_answer_is_a_cookie_shell():
    assert detect_platform("<html><title></title></html>", ROOT) == "doc_display"
    assert not DocDisplayProfile().detect("", "https://docs.example.com/docDisplay")


@pytest.mark.asyncio
async def test_toc_nests_topics_and_reads_bodies_from_the_api():
    out = await _toc([
        _topic("Intro", "Intro.html"),
        _topic("VPGs ", "VPGs.html", [_topic("Edit", "Edit_VPG%20.html")]),
    ])
    assert [(e.title, e.level, e.url, e.parent_url) for e in out] == [
        ("Intro", 0, _url("Intro.html"), None),
        ("VPGs", 0, _url("VPGs.html"), None),
        ("Edit", 1, _url("Edit_VPG%20.html"), _url("VPGs.html")),
    ]
    assert out[2].content_url == f"{API}/{DOC}/render?page=Edit_VPG%20.html"


@pytest.mark.asyncio
async def test_a_link_into_a_page_is_that_page():
    out = await _toc([_topic("A", "GUID-1_2.html#GUID-1")])
    assert out[0].url == _url("GUID-1_2.html")
    assert out[0].content_url == f"{API}/{DOC}/render?page=GUID-1_2.html"


@pytest.mark.asyncio
async def test_a_topic_without_a_page_is_a_heading():
    out = await _toc([{"topicName": "Part", "topicLink": None,
                       "children": [_topic("A", "A.html")]}])
    assert [(e.title, e.url, e.is_article, e.level) for e in out] == [
        ("Part", None, False, 0), ("A", _url("A.html"), True, 1)]


@pytest.mark.asyncio
async def test_no_toc_for_a_missing_document():
    p = DocDisplayProfile()
    assert await p.build_toc(ROOT, FakeScraper({}, raw_by_url={
        f"{API}/{DOC}/toc": json.dumps({"title": "Not Found", "status": 404})})) == []
    assert await p.build_toc(ROOT, FakeScraper({}, raw_by_url={})) == []


def _render(html):
    return json.dumps({"docId": DOC, "page_html": html})


def test_body_links_open_the_viewer_and_images_drop_their_revision():
    raw = _render(
        '<main><article><h1>T</h1><p>See '
        f'<a href="{API}/{DOC}/render?page=Other.html#S1">Other</a> and '
        '<a href="https://example.com/x">x</a></p>'
        f'<img src="{API}/{DOC}/GUID-1-high.png?v=3"></article></main>')
    html = DocDisplayProfile().extract_content_html(raw, _url("T.html"))
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    assert [a["href"] for a in soup.find_all("a")] == [
        _url("Other.html") + "#S1", "https://example.com/x"]
    assert soup.img["src"] == f"{API}/{DOC}/GUID-1-high.png"


def test_the_cover_page_served_for_an_unknown_page_is_not_content():
    cover = ('<main role="main" class="ditasrc"><h1>Guide</h1>'
             '<div class="publishedDate">Published: December 2026</div>'
             '<div class="notices"><h2>Notices</h2><p>Legal</p></div></main>')
    p = DocDisplayProfile()
    assert p.extract_content_html(_render(cover), _url("nope.html")) is None
    assert p.extract_content_html('{"detail": "sign in"}', _url("a.html")) is None
    assert p.extract_content_html("<html></html>", _url("a.html")) is None


def test_topic_key_survives_a_release():
    tpl = f"{VIEW}?docId=Admin.VC.HTML.{{version}}_en_us&docLocale=en_US"
    old = _url("A.html").replace("10.10", "10.9")
    assert derive_topic_key(old, tpl, "10.9") == derive_topic_key(_url("A.html"), tpl, "10.10")


@pytest.mark.asyncio
async def test_a_bump_probes_the_api_because_the_viewer_answers_200_for_any_id(monkeypatch):
    seen = []

    async def probe(url, user_agent=None):
        seen.append(url)
        return False

    monkeypatch.setattr(version_hold, "probe_url", probe)
    tpl = f"{VIEW}?docId=Admin.VC.HTML.{{version}}_en_us&docLocale=en_US"
    avail = await version_hold.check_published(None, tpl, "10.10", DocDisplayProfile(), None)
    assert seen == [f"{API}/{DOC}/toc"]
    assert avail.status == version_hold.NOT_PUBLISHED
    assert avail.url == resolve_template(tpl, "10.10")
