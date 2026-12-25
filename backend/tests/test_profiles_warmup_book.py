"""Tests for the warmup_book profile (WAF warm-up + chapter-book; e.g. Red Hat docs).

The cold page is a WAF block, so detection is URL-based and TOC/content go
through Browserless warm-up renders. The book index's #main-content lists each
chapter as its own page; a chapter's body is <article>.

Hermetic: a FakeScraper serves a canned warm-up render of the index, no network.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

from app.services.profiles.scraper import FakeScraper
from app.services.profiles.warmup_book import WarmupBookProfile, _to_multipage, _book_prefix

BOOK = "https://docs.redhat.com/en/documentation/openshift_container_platform/4.22/html/backup_and_restore/"
INDEX = BOOK + "index"
SINGLE = INDEX.replace("/html/", "/html-single/")

# #main-content outerHTML as observed: a global-nav sidebar (other books +
# this book's chapters + a sub-section #anchor), breadcrumb chrome, the chapter
# listing, and Next / duplicate Legal Notice links.
MAIN_CONTENT = f"""
<div id="main-content">
  <nav id="toc" class="table-of-contents">
    <a href="/en/documentation/openshift_container_platform/4.22/html/installing/index">Installing (other book)</a>
    <a href="{BOOK}backup-restore-overview">Backup and restore</a>
    <a href="{BOOK}oadp-application-backup-and-restore#oadp-features">OADP features (anchor)</a>
  </nav>
  <ol class="breadcrumb">
    <a href="/en">Home</a>
    <a href="/en/documentation/openshift_container_platform/4.22">OpenShift Container Platform</a>
  </ol>
  <article>
    <a href="{BOOK}index">Backup and restore</a>
    <a href="{BOOK}backup-restore-overview">Backup and restore</a>
    <a href="{BOOK}graceful-shutdown-cluster">Shutting down the cluster gracefully</a>
    <a href="{BOOK}graceful-restart-cluster">Restarting the cluster gracefully</a>
    <a href="{BOOK}hibernating-cluster">Hibernating an OpenShift Container Platform cluster</a>
    <a href="{BOOK}oadp-application-backup-and-restore">OADP Application backup and restore</a>
    <a href="{BOOK}control-plane-backup-and-restore">Control plane backup and restore</a>
    <a href="{BOOK}legal-notice">Legal Notice</a>
    <a href="{BOOK}legal-notice">Legal Notice</a>
    <a href="{BOOK}backup-restore-overview">Next</a>
  </article>
</div>
"""


def _scraper(index_url=INDEX):
    return FakeScraper({}, warmup_render_by_url={index_url: {"outerHtml": MAIN_CONTENT, "title": "Backup and restore"}})


def test_render_engine_is_browserless():
    assert WarmupBookProfile().render_engine == "browserless"


def test_detects_on_publisher_host_by_url():
    prof = WarmupBookProfile()
    # Cold HTML is a WAF "Access Denied" shell; match on the URL regardless.
    assert prof.detect("<html><title>Access Denied</title></html>", INDEX) is True
    assert prof.detect("", SINGLE) is True          # html-single form too
    assert prof.detect("", "https://example.com/docs/") is False
    assert prof.detect("", "https://docs.redhat.com/en/blog") is False  # not /documentation/


def test_html_single_normalised_to_multipage():
    assert _to_multipage(SINGLE) == INDEX
    assert _book_prefix(INDEX) == BOOK
    assert _book_prefix(BOOK + "oadp-application-backup-and-restore") == BOOK


@pytest.mark.asyncio
async def test_builds_flat_chapter_list_in_order():
    toc = await WarmupBookProfile().build_toc(INDEX, _scraper())
    assert [e.title for e in toc] == [
        "Backup and restore",
        "Shutting down the cluster gracefully",
        "Restarting the cluster gracefully",
        "Hibernating an OpenShift Container Platform cluster",
        "OADP Application backup and restore",
        "Control plane backup and restore",
        "Legal Notice",
    ]
    assert all(e.level == 0 and e.is_article for e in toc)
    oadp = next(e for e in toc if e.title.startswith("OADP"))
    assert oadp.url == BOOK + "oadp-application-backup-and-restore"


@pytest.mark.asyncio
async def test_noise_filtered_and_deduped():
    toc = await WarmupBookProfile().build_toc(INDEX, _scraper())
    urls = [e.url for e in toc]
    assert len(urls) == len(set(urls))                       # Legal Notice / Next deduped
    assert all(u.startswith(BOOK) for u in urls)             # other book + breadcrumb dropped
    assert not any("#" in u for u in urls)                   # sub-section anchor dropped
    assert INDEX not in urls                                 # book landing itself dropped
    assert not any("installing" in u for u in urls)


@pytest.mark.asyncio
async def test_html_single_source_extracts_multipage_book():
    # A source registered with the html-single URL still yields the per-chapter book.
    toc = await WarmupBookProfile().build_toc(SINGLE, _scraper(index_url=INDEX))
    assert len(toc) == 7


@pytest.mark.asyncio
async def test_missing_render_returns_empty():
    assert await WarmupBookProfile().build_toc(INDEX, FakeScraper({})) == []


def test_content_spec_targets_article_with_warmup_and_strips_chrome():
    spec = WarmupBookProfile().browserless_content_spec()
    assert spec["selector"] == "article"
    assert spec["warmup_url"] == "https://docs.redhat.com/en"
    # PreviousNext footer + per-heading copy-link widgets + the site banner are dropped.
    assert spec["excludeTags"] == [
        "nav.pagination", ".copy-link-tooltip", "rh-alert.banner-wrapper"]


# Rendered <article> as served from 2026-11-04: a site-wide promo banner is the
# article's first child, ahead of the chapter <h1>, so it led every page's text.
# Red Hat's real admonitions are <rh-alert> too, so only the banner may go.
BANNER_ARTICLE = (
    '<rh-alert class="html-container banner-wrapper" role="region" aria-label="info banner" '
    'state="info" dismissable=""><span slot="header">Streamline your workflow with the new '
    'MCP server for Red Hat product documentation.</span><span>Connect your AI tools and LLMs '
    'directly to live Red Hat product documentation. <a href="https://docs.redhat.com/en/'
    'documentation/mcp_server_for_red_hat_documentation/current ">Connect now</a>.</span>'
    '</rh-alert><div class="docs-content-container"><h1 class="chapter-title">Chapter 4. '
    'Hibernating a cluster</h1><section class="rhdocs"><rh-alert state="warning">'
    '<p>Back up etcd before hibernating.</p></rh-alert><p>Body.</p></section></div>'
)


def test_the_site_banner_is_stripped_but_real_admonitions_stay():
    from app.services.profiles.content_scope import strip_selectors
    spec = WarmupBookProfile().browserless_content_spec()
    out = strip_selectors(BANNER_ARTICLE, spec["excludeTags"])
    assert "MCP server" not in out and "Connect now" not in out
    assert "Back up etcd before hibernating." in out
    assert out.index("Chapter 4.") < out.index("Body.")


# ── Topic-per-page portals ──────────────────────────────────────────────────
# Since 2026-12 the portal serves one page per topic at `<product>/<version>/<slug>`,
# and every page's `nav#toc` is the whole product's tree (10,963 entries), as nested
# <ul>s inside one accordion panel per area.
DOC = "https://docs.redhat.com/en/documentation/openshift_container_platform/5.0/"
P = "/en/documentation/openshift_container_platform/5.0/"


def _li(slug, title, *children):
    kids = f'<ul hidden="">{"".join(children)}</ul>' if children else ""
    return (f'<li><div class="expandable-item"><rh-button></rh-button>'
            f'<a href="{P}{slug}">{title}</a></div>{kids}</li>')


TOPIC_NAV = (
    '<nav id="toc" class="topic-toc-list"><rh-accordion>'
    '<rh-accordion-header>Install</rh-accordion-header><rh-accordion-panel><ul>'
    + _li("install-intro", "Install")
    + '</ul></rh-accordion-panel>'
    '<rh-accordion-header>Administer</rh-accordion-header><rh-accordion-panel><ul>'
    + _li("administer-oadp_intro", "Protect application data with OADP",
          _li("administer-oadp_install_intro", "About installing OADP",
              _li("administer-oadp_install_aws", "Install on AWS")),
          _li("administer-oadp_uninstall_intro", "Uninstall OADP"))
    + _li("administer-bare_metal", "Expand a bare metal cluster")
    + _li("administer-graceful_cluster_shutdown_intro", "Shut down the cluster gracefully",
          _li("administer-graceful_shutdown", "Shutting down the cluster"))
    + _li("administer-hibernating_cluster_intro", "Hibernate a cluster")
    + '</ul></rh-accordion-panel></rh-accordion></nav>'
)


class _Source:
    def __init__(self, sections=None):
        self.profile_config = {"topic_sections": sections} if sections else None


def _topic_scraper(root="administer-oadp_intro"):
    return FakeScraper({}, warmup_render_by_url={DOC + root: {"outerHtml": TOPIC_NAV}})


@pytest.mark.asyncio
async def test_topic_page_keeps_only_its_own_subtree_nested():
    toc = await WarmupBookProfile().build_toc(DOC + "administer-oadp_intro", _topic_scraper())
    assert [(e.level, e.title, e.url.removeprefix(DOC), (e.parent_url or "").removeprefix(DOC))
            for e in toc] == [
        (0, "Protect application data with OADP", "administer-oadp_intro", ""),
        (1, "About installing OADP", "administer-oadp_install_intro", "administer-oadp_intro"),
        (2, "Install on AWS", "administer-oadp_install_aws", "administer-oadp_install_intro"),
        (1, "Uninstall OADP", "administer-oadp_uninstall_intro", "administer-oadp_intro"),
    ]


@pytest.mark.asyncio
async def test_topic_sections_add_other_subtrees():
    src = _Source(["administer-hibernating_cluster_intro",
                   "administer-graceful_cluster_shutdown_intro"])
    toc = await WarmupBookProfile().build_toc(
        DOC + "administer-oadp_intro", _topic_scraper(), source=src)
    # The base page's own subtree, then the portal's order, whatever the config's.
    assert [(e.level, e.url.removeprefix(DOC)) for e in toc[4:]] == [
        (0, "administer-graceful_cluster_shutdown_intro"),
        (1, "administer-graceful_shutdown"),
        (0, "administer-hibernating_cluster_intro"),
    ]


@pytest.mark.asyncio
async def test_a_section_inside_the_base_subtree_is_not_listed_twice():
    toc = await WarmupBookProfile().build_toc(
        DOC + "administer-oadp_intro", _topic_scraper(),
        source=_Source(["administer-oadp_install_intro"]))
    assert len(toc) == 4


@pytest.mark.asyncio
async def test_a_configured_section_the_portal_no_longer_lists_fails_the_run():
    # Dropping it quietly would retire its articles with a run that "succeeded".
    with pytest.raises(ValueError, match="administer-gone"):
        await WarmupBookProfile().build_toc(
            DOC + "administer-oadp_intro", _topic_scraper(), source=_Source(["administer-gone"]))


@pytest.mark.asyncio
async def test_unknown_topic_page_yields_nothing():
    # [] reaches the TOC-collapse guard; the whole product must never be taken instead.
    assert await WarmupBookProfile().build_toc(DOC + "nope", _topic_scraper("nope")) == []
    assert await WarmupBookProfile().build_toc(DOC + "nope", FakeScraper({})) == []


def test_topic_links_are_made_absolute():
    from app.services.profiles.content_scope import absolutize_links
    assert WarmupBookProfile().browserless_content_spec()["absolute_links"] is True
    out = absolutize_links(
        '<a href="administer-oadp_plugins">p</a><a href="#here">h</a>'
        '<a href="https://x.test/y">x</a><a href="mailto:a@b.c">m</a><a>n</a>',
        DOC + "administer-oadp_intro")
    assert f'href="{DOC}administer-oadp_plugins"' in out
    assert 'href="#here"' in out and 'href="https://x.test/y"' in out and 'href="mailto:a@b.c"' in out
