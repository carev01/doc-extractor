"""Tests for the prerendered_toc profile (full nav tree in static HTML; e.g. Veeam).

The complete nested TOC is server-rendered into every page under
``.page-toc .page-toc__search-links`` (a list the search box filters); the topic
body is ``article.js-page-article``. Both static, so raw_http.

Hermetic: a FakeScraper serves canned HTML, no network.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

from app.services.profiles.scraper import FakeScraper
from app.services.profiles.detector import detect_platform
from app.services.profiles.content_scope import scope_content_html
from app.services.profiles.prerendered_toc import PrerenderedTocProfile

ROOT = "https://helpcenter.veeam.com/docs/vbr/userguide/overview.html"

PAGE = """
<html><body>
  <nav class="page-toc mobile-hidden js-page-toc">
    <div class="page-toc__search js-toc-search"><input></div>
    <ul class="page-toc__search-links js-toc-search-links">
      <li class="current"><a href="overview.html">About Veeam Backup &amp; Replication</a></li>
      <li class="has-list">
        <a href="planning.html">Planning and Preparation</a><i></i>
        <ul>
          <li class="has-list">
            <a href="platform_support.html">Workloads</a><i></i>
            <ul>
              <li><a href="platform_support_vm.html">VMware vSphere</a></li>
              <li><a href="platform_support_hv.html">Microsoft Hyper-V</a></li>
            </ul>
          </li>
        </ul>
      </li>
    </ul>
  </nav>
  <div class="content">
    <div class="topic"><div class="topic__inner">
      <article class="js-page-article">
        <h1>About Veeam Backup &amp; Replication</h1>
        <aside class="mini-toc__container">In this article</aside>
        <div><p>Veeam Backup &amp; Replication is a data protection solution.</p></div>
        <footer>Page updated 6/5/2026 Send feedback</footer>
      </article>
    </div></div>
  </div>
</body></html>
"""


def _scraper():
    return FakeScraper({}, raw_by_url={ROOT: PAGE})


def test_opts_into_raw_http():
    assert PrerenderedTocProfile().content_engine == "raw_http"


def test_detects_via_registry():
    assert detect_platform(PAGE, ROOT) == "prerendered_toc"


def test_detect_needs_both_hooks():
    prof = PrerenderedTocProfile()
    assert prof.detect(PAGE, ROOT) is True
    assert prof.detect('<nav class="js-page-toc"></nav>', ROOT) is False
    assert prof.detect('<article class="js-page-article"></article>', ROOT) is False
    assert prof.detect("<html><body><p>hi</p></body></html>", "https://x/") is False


@pytest.mark.asyncio
async def test_builds_nested_tree_in_order():
    toc = await PrerenderedTocProfile().build_toc(ROOT, _scraper())
    shape = [(e.level, e.title, e.is_article) for e in toc]
    assert shape == [
        (0, "About Veeam Backup & Replication", True),   # leaf
        (0, "Planning and Preparation", False),          # parent: section, but…
        (1, "Workloads", False),
        (2, "VMware vSphere", True),
        (2, "Microsoft Hyper-V", True),
    ]


@pytest.mark.asyncio
async def test_parent_topics_keep_url_and_are_scraped():
    toc = await PrerenderedTocProfile().build_toc(ROOT, _scraper())
    # Parent topics are real landing pages: not is_article, but carry a URL so
    # the pipeline (scrapable = any entry with a url) still fetches them.
    base = "https://helpcenter.veeam.com/docs/vbr/userguide/"
    planning = next(e for e in toc if e.title == "Planning and Preparation")
    assert planning.is_article is False
    assert planning.url == base + "planning.html"          # relative href resolved
    assert all(e.url for e in toc)                          # every node has a URL


@pytest.mark.asyncio
async def test_missing_nav_returns_empty():
    s = FakeScraper({}, raw_by_url={ROOT: "<html><body><p>no nav</p></body></html>"})
    assert await PrerenderedTocProfile().build_toc(ROOT, s) == []


def test_content_scopes_article_and_drops_chrome():
    cfg = PrerenderedTocProfile().content_config()
    out = scope_content_html(PAGE, ROOT, cfg["includeTags"], cfg["excludeTags"])
    assert "data protection solution" in out          # body kept
    assert "About Veeam Backup" in out                # h1 kept
    assert "In this article" not in out               # mini-TOC dropped
    assert "Send feedback" not in out                 # footer dropped
    assert "Planning and Preparation" not in out      # sidebar outside scope


# ── Scoping without parsing the whole nav (pages are 1.4 MB) ─────────────────

def _big_page(nav_items=12000):
    nav = "".join(f'<li><a href="p{i}.html">Page {i}</a></li>' for i in range(nav_items))
    return PAGE.replace("<body>", f'<body><div class="huge-nav"><ul>{nav}</ul></div>', 1)


def test_extract_content_matches_the_full_parse_exactly():
    # Any byte of difference would flag every Veeam page "updated" next run.
    p = PrerenderedTocProfile()
    cfg = p.content_config()
    for page in (PAGE, _big_page(50)):
        assert p.extract_content_html(page, ROOT) == scope_content_html(
            page, ROOT, cfg["includeTags"], cfg["excludeTags"])


def test_extract_content_falls_back_without_the_article_marker():
    p = PrerenderedTocProfile()
    page = PAGE.replace("js-page-article", "js-other")
    assert p.extract_content_html(page, ROOT) is None


def test_extract_content_skips_the_nav_quickly():
    import time
    page = _big_page()
    start = time.perf_counter()
    out = PrerenderedTocProfile().extract_content_html(page, ROOT)
    assert "data protection solution" in out
    assert time.perf_counter() - start < 0.25   # a full parse takes ~1 s


def test_an_article_marker_inside_a_script_or_comment_is_not_the_cut():
    p = PrerenderedTocProfile()
    cfg = p.content_config()
    decoy = ('<script>var t = \'<article class="js-page-article">decoy</article>\';</script>'
             '<!-- <article class="js-page-article">old</article> -->')
    page = PAGE.replace("<body>", "<body>" + decoy, 1)
    out = p.extract_content_html(page, ROOT)
    assert out == scope_content_html(page, ROOT, cfg["includeTags"], cfg["excludeTags"])
    assert "decoy" not in out and "old" not in out
