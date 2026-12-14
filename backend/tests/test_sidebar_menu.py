"""Skyvia documentation (docs.skyvia.com): the whole sidebar is server-rendered.

Every page carries the complete nav in ``nav.sidebar-menu`` as nested
``ul > li.nav-item`` lists (742 links, three levels, every one in the sitemap),
so the TOC is one plain GET. The body is ``main div.content``; the page footer
inside it ("Last updated: <time>", the "Was this page helpful?" form) is chrome,
but its ``<time datetime>`` is the page's revision date.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.html_to_md import html_to_markdown
from app.services.page_dates import SOURCE_PAGE_MARKUP, extract_last_updated
from app.services.profiles import registry
from app.services.profiles.scraper import FakeScraper
from app.services.profiles.sidebar_menu import SidebarMenuProfile

ROOT = "https://docs.skyvia.com/overview.html"
H = "https://docs.skyvia.com"


def _item(href, title, children=""):
    key = href.rstrip("/").removesuffix(".html")
    return (f'<li class="nav-item"><a href="{href}" id="-{href.strip("/")}">{title}</a>'
            + ('<span class="arrow"></span>' if children else "")
            + f'<script>window.tree["{key}"] = {{ title: "{title}", url: "{href}" }}</script>'
            + (f"<ul>{children}</ul>" if children else "") + "</li>")


NAV = ('<nav class="sidebar-menu"><div class="sidebar-menu-list">'
       '<div class="visible-sm-inline"><form action="/search.html"><input name="q"/></form></div><ul>'
       + _item("/overview.html", "Overview")
       + _item("/account-management/", "Account Management",
               _item("/account-management/account-security.html", "Security")
               + _item("/account-management/workspaces/", "Workspaces",
                       _item("/account-management/workspaces/roles.html", "Workspace Roles")))
       + _item("/backup/", "Backup")
       + "</ul></div></nav>")

PAGE = f"""<html><head><title>Security | Skyvia Docs</title></head><body>
<header><a href="/">Skyvia</a></header>
<aside class="col-lg-2 sidenav">{NAV}</aside>
<main class="col-lg-10"><div class="wrapper"><div class="wrapper-content">
  <ul class="breadcrumbs" id="breadcrumb"></ul>
  <div class="content">
    <h1 id="security">Security</h1>
    <p>Control access to your Skyvia account with IP filtering.</p>
    <h2 id="ip-filtering">IP Filtering</h2>
    <p><img src="/images/ip-restriction-1.png" alt="IP"></p>
    <blockquote>Only users with Admin rights can configure the security settings.</blockquote>
    <p class="last-updated">Last updated: <time datetime="2026-11-11">November 11, 2026</time></p>
    <div class="feedback-container"><div class="text">Was this page helpful?</div>
      <div class="button">Yes</div><div class="button">No</div></div>
  </div></div></div>
  <nav class="aside-right">On This Page IP Filtering</nav>
</main><footer>© Devart</footer></body></html>"""


def _rows(entries):
    return [(e.title, e.level, e.url.replace(H, ""), e.parent_url and e.parent_url.replace(H, ""))
            for e in entries]


@pytest.mark.asyncio
async def test_the_sidebar_is_the_ordered_tree():
    scraper = FakeScraper({}, raw_by_url={ROOT: PAGE})
    entries = await SidebarMenuProfile().build_toc(ROOT, scraper)
    assert _rows(entries) == [
        ("Overview", 0, "/overview.html", None),
        ("Account Management", 0, "/account-management/", None),
        ("Security", 1, "/account-management/account-security.html", "/account-management/"),
        ("Workspaces", 1, "/account-management/workspaces/", "/account-management/"),
        ("Workspace Roles", 2, "/account-management/workspaces/roles.html", "/account-management/workspaces/"),
        ("Backup", 0, "/backup/", None),
    ]
    assert all(e.is_article for e in entries)


@pytest.mark.asyncio
async def test_a_page_without_the_sidebar_gives_no_tree():
    scraper = FakeScraper({}, raw_by_url={ROOT: "<html><body><p>maintenance</p></body></html>"})
    assert await SidebarMenuProfile().build_toc(ROOT, scraper) == []


def _body():
    return SidebarMenuProfile().extract_content_html(PAGE, f"{H}/account-management/account-security.html")


def test_content_keeps_the_article_and_drops_the_chrome():
    md = html_to_markdown(_body())
    for kept in ("Security", "Control access", "IP Filtering", "Admin rights"):
        assert kept in md
    for dropped in ("Last updated", "Was this page helpful", "On This Page", "Workspace Roles",
                    "Devart", "Search"):
        assert dropped not in md


def test_the_revision_date_is_kept_without_its_label():
    when, how = extract_last_updated(_body())
    assert how == SOURCE_PAGE_MARKUP and when.date().isoformat() == "2026-11-11"


def test_image_urls_are_absolute():
    assert 'src="https://docs.skyvia.com/images/ip-restriction-1.png"' in _body()


def test_a_page_without_the_content_container_is_skipped():
    assert SidebarMenuProfile().extract_content_html("<html><body><main></main></body></html>", ROOT) is None


def test_it_detects_only_the_sidebar_menu_layout():
    p = SidebarMenuProfile()
    assert p.detect(PAGE, ROOT)
    assert not p.detect('<nav class="sidebar-menu"><ul><li><a href="/x">x</a></li></ul></nav>', ROOT)
    reg = registry.get("sidebar_menu")
    assert reg is not None and reg.browser_free and reg.content_engine == "raw_http"
