"""NetApp documentation (docs.netapp.com/us-en/<site>/).

Every NetApp doc site loads its left nav from a static ``<site>/sidebar.html``
fragment: ``ul#ie-sidebar-list`` of nested ``li`` items, where a folder is an
``<a href="#">`` (expand button, no page) and a page is a link. The page body is
``article#main``: an h1 heading block, a byline (git commit date, contributors,
"Suggest changes", PDF menu) and the text in ``.content-to-index``.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.html_to_md import html_to_markdown
from app.services.page_dates import SOURCE_PAGE_MARKUP, extract_last_updated
from app.services.profiles import registry
from app.services.profiles.sidebar_fragment import SidebarFragmentProfile
from app.services.profiles.scraper import FakeScraper

SITE = "https://docs.netapp.com/us-en/data-services-backup-recovery"
ROOT = f"{SITE}/index.html"


def _page(href, title, level):
    return (f'<li class="" data-entry-url="/{href}" data-li-level="{level}#">'
            f'<a class="ie-sidebar-menuitem-{level}" href="/us-en/data-services-backup-recovery/{href}">'
            f"\n        {title}\n      </a></li>")


def _folder(title, level, children):
    return (f'<li class="sidebar-folder" data-entry-url="" data-li-level="{level}">'
            f'<a class="ie-sidebar-menuitem-{level} ie-sidebar-button" href="#">'
            '<img alt="Expand section" src="https://docs.netapp.com/common/2/images/link_expand.svg"/>'
            '<img alt="Collapse section" src="https://docs.netapp.com/common/2/images/link_collapse.svg"/>'
            f"<!--<div> {title}</div>-->\n         {title}\n      </a>"
            f'<ul class="">{children}</ul></li>')


SIDEBAR = ("<script>let sidebarAccordion = true;</script>"
           '<div id="ie-sidebar-container"><ul id="ie-sidebar-list">'
           + _page("index.html", "NetApp Backup and Recovery docs", 1)
           + _folder("Release notes", 1,
                     _page("whats-new.html", "What's new in NetApp Backup and Recovery", 2)
                     + _folder("Known issues", 2, _page("known-issues.html", "Known issues", 3)))
           + _page("concept-backup-recovery.html", "Learn about NetApp Backup and Recovery", 1)
           + "</ul></div>")

SHELL = (f"<html><head><script src='https://docs.netapp.com/common/2/js/ie-sidebar.js'></script>"
         "<script>loadSidebar('/us-en/data-services-backup-recovery/sidebar.html')</script></head>"
         '<body><main id="n-main-content"><article class="page-content" id="main"></article></main></body></html>')


def _rows(entries):
    return [(e.title, e.level, e.url and e.url.removeprefix(SITE + "/"),
             e.parent_url and e.parent_url.removeprefix(SITE + "/")) for e in entries]


@pytest.mark.asyncio
async def test_the_sidebar_fragment_is_the_ordered_tree():
    scraper = FakeScraper({}, raw_by_url={f"{SITE}/sidebar.html": SIDEBAR})
    entries = await SidebarFragmentProfile().build_toc(ROOT, scraper)
    assert _rows(entries) == [
        ("NetApp Backup and Recovery docs", 0, "index.html", None),
        ("Release notes", 0, None, None),
        ("What's new in NetApp Backup and Recovery", 1, "whats-new.html", None),
        ("Known issues", 1, None, None),
        ("Known issues", 2, "known-issues.html", None),
        ("Learn about NetApp Backup and Recovery", 0, "concept-backup-recovery.html", None),
    ]
    assert [e.is_article for e in entries] == [True, False, True, False, True, True]


@pytest.mark.asyncio
async def test_any_page_of_the_site_finds_the_site_sidebar():
    scraper = FakeScraper({}, raw_by_url={f"{SITE}/sidebar.html": SIDEBAR})
    entries = await SidebarFragmentProfile().build_toc(f"{SITE}/whats-new.html", scraper)
    assert len(entries) == 6


@pytest.mark.asyncio
async def test_an_unreachable_sidebar_gives_no_tree():
    assert await SidebarFragmentProfile().build_toc(ROOT, FakeScraper({}, raw_by_url={})) == []


PAGE = f"""<html><body><nav id="ie-new-header">NetApp docs</nav>
<main id="n-main-content"><article class="page-content" id="main">
<script>function closeVersionNotification() {{}}</script>
<div class="ie-info-disclaimer" id="previous-version-notification">
  <span>The requested article is not available. Either it doesn't apply to this version.</span></div>
<div class="ie-component-detail-heading-wrap"><h1 class="ie-component-detail-heading">What's new in NetApp Backup and Recovery</h1></div>
<div id="ie-byline"><div class="page-details"><time datetime="2026-12-01 10:26:14 -0500">12/01/2026</time>
  <span id="avatars">Contributors <a href="https://github.com/someone"><img alt="someone" src="https://avatars.githubusercontent.com/u/1"/></a></span></div>
  <div class="page-controls">Suggest changes Create a GitHub issue Send us an email
  <a href="/us-en/data-services-backup-recovery/pdfs/x.pdf">PDF of this doc site</a></div></div>
<div class="content-to-index"><div id="preamble"><p>Learn about new features in NetApp Backup and Recovery.</p></div>
  <div class="sect1"><h2 id="_01_december_2026">01 December 2026</h2>
  <p>Faster indexing. <img src="./media/br-index.png" alt="index"></p></div></div>
</article></main><footer>© NetApp</footer></body></html>"""


def _body():
    return SidebarFragmentProfile().extract_content_html(PAGE, f"{SITE}/whats-new.html")


def test_content_keeps_heading_and_text_and_drops_the_chrome():
    md = html_to_markdown(_body())
    for kept in ("What's new in NetApp Backup and Recovery", "Learn about new features",
                 "01 December 2026", "Faster indexing"):
        assert kept in md
    for dropped in ("not available", "Contributors", "Suggest changes", "PDF of this doc site",
                    "NetApp docs", "12/01/2026"):
        assert dropped not in md


def test_the_commit_date_is_the_revision_date():
    when, how = extract_last_updated(_body())
    assert how == SOURCE_PAGE_MARKUP and when.isoformat() == "2026-12-01T10:26:14-05:00"


def test_image_urls_are_absolute():
    assert 'src="https://docs.netapp.com/us-en/data-services-backup-recovery/media/br-index.png"' in _body()


def test_a_page_without_the_article_text_is_skipped():
    assert SidebarFragmentProfile().extract_content_html("<html><body><article id='main'></article></body></html>", ROOT) is None


def test_it_detects_sidebar_fragment_sites():
    p = SidebarFragmentProfile()
    assert p.detect(SHELL, ROOT)
    assert not p.detect("<html><body><ul><li><a href='/x'>x</a></li></ul></body></html>", "https://docs.example.com/")
    reg = registry.get("sidebar_fragment")
    assert reg is not None and reg.browser_free and reg.content_engine == "raw_http"
