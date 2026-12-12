"""GitBook sites read from GitBook's own llms.txt index (GitProtect help center).

A multi-space GitBook site publishes ``/llms.txt``: one line per space (linking
that space's own llms.txt) with every page nested beneath it by indentation,
each linking the page's ``.md`` twin. It is the complete, ordered tree (it
matched the sitemap page-for-page on helpcenter.gitprotect.io: 303/303), so the
TOC needs no browser. Bodies are server-rendered in ``main#gitbook-main-content``
around page chrome that must not reach the stored text — above all the relative
"Last updated 8 days ago", which would change daily and flag every page updated.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.html_to_md import html_to_markdown
from app.services.page_dates import SOURCE_PAGE_MARKUP, extract_last_updated
from app.services.profiles import registry
from app.services.profiles.gitbook_llms import GitbookLlmsProfile, parse_llms_index
from app.services.profiles.scraper import FakeScraper

ROOT = "https://helpcenter.example.io/"
H = "https://helpcenter.example.io"

LLMS = f"""# Example Knowledge Base

## Pages

- [GITPROTECT]({H}/gitprotect/llms.txt)
  - [Software overview]({H}/gitprotect/software-overview.md): Information about the solution.
    - [System components & architecture]({H}/gitprotect/software-overview/system-components.md): Core parts.
  - [Licensing overview]({H}/gitprotect/licensing-overview.md)
- [BACKUP & RECOVERY]({H}/backup-and-recovery/llms.txt)
  - [Microsoft 365]({H}/backup-and-recovery/microsoft-365.md): M365.
    - [Backup]({H}/backup-and-recovery/microsoft-365/backup.md)
      - [Protected resources]({H}/backup-and-recovery/microsoft-365/backup/protected-resources.md): What is covered.
  - [GitHub]({H}/backup-and-recovery/github.md)

## Optional

- [Status page](https://status.example.io)
"""

PAGE = """<html><head><title>Protected resources</title></head><body>
<header><nav><a href="/">Home</a></nav></header>
<main id="gitbook-main-content"><div>
  <header>
    <div><div>Export as PDF</div><button aria-label="On this page">On this page</button>
         <button aria-label="On this page" id="base-ui-_R_v9b_"></button></div>
    <nav aria-label="Breadcrumb"><ol><li>BACKUP &amp; RECOVERY</li><li>Microsoft 365</li><li>Backup</li></ol></nav>
    <h1>Protected resources</h1>
    <p>Overview of Microsoft 365 resources protected by backup.</p>
  </header>
  <div><div>
    <p>Protected resources define what GitProtect can back up.</p>
    <h2 id="backup-coverage">Backup coverage</h2>
    <div aria-label="Information" role="note">The list is presented in alphabetical order.</div>
    <img src="/~gitbook/image?url=x%2Fa.png&amp;width=768&amp;sign=abc" alt="Coverage">
  </div></div>
</div>
<div>
  <p>Last updated <time datetime="2026-11-30T10:09:49.977Z" id="base-ui-_R_7p_">8 days ago</time></p>
  <div><div><p>Was this helpful?</p><div></div></div></div>
</div></main>
<footer>Powered by GitBook</footer>
</body></html>"""


def _rows(entries):
    return [(e.title, e.level, (e.url or "").replace(H, "") or None, e.is_article) for e in entries]


def test_index_becomes_the_ordered_tree():
    assert _rows(parse_llms_index(LLMS, ROOT)) == [
        ("GITPROTECT", 0, None, False),
        ("Software overview", 1, "/gitprotect/software-overview", True),
        ("System components & architecture", 2, "/gitprotect/software-overview/system-components", True),
        ("Licensing overview", 1, "/gitprotect/licensing-overview", True),
        ("BACKUP & RECOVERY", 0, None, False),
        ("Microsoft 365", 1, "/backup-and-recovery/microsoft-365", True),
        ("Backup", 2, "/backup-and-recovery/microsoft-365/backup", True),
        ("Protected resources", 3, "/backup-and-recovery/microsoft-365/backup/protected-resources", True),
        ("GitHub", 1, "/backup-and-recovery/github", True),
    ]


def test_a_nested_page_names_its_parent_page():
    by_title = {e.title: e for e in parse_llms_index(LLMS, ROOT)}
    assert by_title["Protected resources"].parent_url == f"{H}/backup-and-recovery/microsoft-365/backup"
    assert by_title["Software overview"].parent_url is None        # under a URL-less space heading


def test_links_off_the_site_are_left_out():
    assert all("status.example.io" not in (e.url or "") for e in parse_llms_index(LLMS, ROOT))


@pytest.mark.asyncio
async def test_build_toc_reads_the_site_root_index():
    scraper = FakeScraper({}, raw_by_url={f"{H}/llms.txt": LLMS})
    entries = await GitbookLlmsProfile().build_toc(ROOT, scraper)
    assert len([e for e in entries if e.is_article]) == 7
    # A source at one page keeps that page's subtree (see the AutoRABIT tests).
    entries = await GitbookLlmsProfile().build_toc(f"{H}/gitprotect/software-overview", scraper)
    assert [e.title for e in entries] == ["Software overview", "System components & architecture"]


def _body():
    return GitbookLlmsProfile().extract_content_html(PAGE, f"{H}/backup-and-recovery/microsoft-365/backup/protected-resources")


def test_content_keeps_the_article_and_drops_the_chrome():
    md = html_to_markdown(_body())
    for kept in ("Protected resources", "Overview of Microsoft 365 resources", "Backup coverage",
                 "alphabetical order", "what GitProtect can back up"):
        assert kept in md
    for dropped in ("Export as PDF", "On this page", "BACKUP & RECOVERY", "Last updated",
                    "days ago", "Was this helpful", "Powered by GitBook"):
        assert dropped not in md


def test_the_revision_date_is_kept_without_its_relative_text():
    body = _body()
    assert extract_last_updated(body)[1] == SOURCE_PAGE_MARKUP
    assert extract_last_updated(body)[0].isoformat().startswith("2026-11-30T10:09:49")
    assert "days ago" not in body and "base-ui" not in body


def test_image_urls_are_absolute():
    assert 'src="https://helpcenter.example.io/~gitbook/image?url=' in _body()


def test_a_page_without_the_article_container_is_skipped():
    assert GitbookLlmsProfile().extract_content_html("<html><body><p>x</p></body></html>", ROOT) is None


def test_it_is_only_used_when_pinned():
    # The gitbook profile (Trilio) keeps auto-detection; this one must never
    # steal a GitBook source by detection and re-key it.
    assert GitbookLlmsProfile().detect('<meta name="generator" content="GitBook (x)">', ROOT) is False
    p = registry.get("gitbook_llms")
    assert p is not None and p.browser_free and p.content_engine == "raw_http"


def test_a_title_with_escaped_brackets_is_read_whole():
    # helpcenter.gitprotect.io lists '"DW5205: Found \\[x\\] corrupted attachments" error';
    # stopping at the first "]" dropped that page from the TOC.
    text = ("## Pages\n\n- [COMMON ISSUES](https://helpcenter.example.io/common-issues/llms.txt)\n"
            '  - ["DW5205: Found \\[x\\] corrupted" error](https://helpcenter.example.io/common-issues/dw5205.md): Fix.\n')
    entries = parse_llms_index(text, ROOT)
    assert [(e.title, e.url) for e in entries if e.is_article] == [
        ('"DW5205: Found [x] corrupted" error', "https://helpcenter.example.io/common-issues/dw5205")]


# --- Other llms.txt layouts (CapStorm, AutoRABIT) -------------------------------

# learn.capstorm.com: one "## <space>" section per product, pages directly under
# it, no space lines — the "## Pages" reader found 0 pages here.
SPACES = f"""# Capstorm Learn

## CopyStorm

- [CopyStorm]({H}/readme.md)
- [Best Practices]({H}/best-practices.md)
  - [PostgreSQL Setup]({H}/best-practices/postgresql-setup.md)

## CopyStorm/Restore

- [CopyStorm/Restore]({H}/copystorm-restore/readme.md)
- [Overview]({H}/copystorm-restore/overview.md)

## Optional

- [Status](https://status.example.io)
"""


def test_each_space_section_becomes_a_heading_over_its_pages():
    assert _rows(parse_llms_index(SPACES, ROOT)) == [
        ("CopyStorm", 0, None, False),
        ("CopyStorm", 1, "/readme", True),
        ("Best Practices", 1, "/best-practices", True),
        ("PostgreSQL Setup", 2, "/best-practices/postgresql-setup", True),
        ("CopyStorm/Restore", 0, None, False),
        ("CopyStorm/Restore", 1, "/copystorm-restore/readme", True),
        ("Overview", 1, "/copystorm-restore/overview", True),
    ]
    by_url = {e.url: e for e in parse_llms_index(SPACES, ROOT) if e.url}
    assert by_url[f"{H}/best-practices/postgresql-setup"].parent_url == f"{H}/best-practices"
    # A page never names a parent from the previous section.
    assert by_url[f"{H}/copystorm-restore/readme"].parent_url is None


def test_one_space_section_can_be_chosen():
    assert _rows(parse_llms_index(SPACES, ROOT, section="copystorm")) == [
        ("CopyStorm", 0, "/readme", True),
        ("Best Practices", 0, "/best-practices", True),
        ("PostgreSQL Setup", 1, "/best-practices/postgresql-setup", True),
    ]


def test_a_single_tree_section_gets_no_extra_heading():
    # knowledgebase.autorabit.com's root: a site-titled section of space lines.
    text = (f"# KB\n\n## AutoRABIT Knowledge Base\n\n- [Fundamentals]({H}/fundamentals/llms.txt)\n"
            f"  - [Welcome]({H}/fundamentals/readme.md)\n")
    assert _rows(parse_llms_index(text, ROOT)) == [
        ("Fundamentals", 0, None, False), ("Welcome", 1, "/fundamentals/readme", True)]


# A space's own index (knowledgebase.autorabit.com/product-guides/llms.txt). The
# site root's index lists only part of each space there (141 of 450 pages, none
# of AutoRABIT Vault), so a source inside a space reads the space's index.
SPACE_INDEX = f"""# Product Guides

## Pages

- [ARM]({H}/product-guides/arm.md)
  - [Setup]({H}/product-guides/arm/setup.md)
- [AutoRABIT Vault]({H}/product-guides/vault.md)
  - [Freemium]({H}/product-guides/vault/freemium.md)
    - [User Registration]({H}/product-guides/vault/freemium/user-registration.md)
  - [Backups]({H}/product-guides/vault/backups.md)
- [CodeScan]({H}/product-guides/codescan.md)
"""


@pytest.mark.asyncio
async def test_a_source_inside_a_space_reads_that_space_and_keeps_its_subtree():
    scraper = FakeScraper({}, raw_by_url={f"{H}/product-guides/llms.txt": SPACE_INDEX,
                                          f"{H}/llms.txt": LLMS})
    entries = await GitbookLlmsProfile().build_toc(f"{H}/product-guides/vault", scraper)
    assert _rows(entries) == [
        ("AutoRABIT Vault", 0, "/product-guides/vault", True),
        ("Freemium", 1, "/product-guides/vault/freemium", True),
        ("User Registration", 2, "/product-guides/vault/freemium/user-registration", True),
        ("Backups", 1, "/product-guides/vault/backups", True),
    ]
    assert entries[0].parent_url is None
    assert entries[1].parent_url == f"{H}/product-guides/vault"


@pytest.mark.asyncio
async def test_a_source_at_a_space_root_keeps_the_whole_space():
    scraper = FakeScraper({}, raw_by_url={f"{H}/product-guides/llms.txt": SPACE_INDEX})
    entries = await GitbookLlmsProfile().build_toc(f"{H}/product-guides/", scraper)
    assert len([e for e in entries if e.is_article]) == 7


@pytest.mark.asyncio
async def test_without_a_space_index_the_site_index_is_read():
    scraper = FakeScraper({}, raw_by_url={f"{H}/llms.txt": LLMS})
    entries = await GitbookLlmsProfile().build_toc(
        f"{H}/backup-and-recovery/microsoft-365/backup", scraper)
    assert _rows(entries) == [
        ("Backup", 0, "/backup-and-recovery/microsoft-365/backup", True),
        ("Protected resources", 1, "/backup-and-recovery/microsoft-365/backup/protected-resources", True),
    ]


@pytest.mark.asyncio
async def test_the_section_comes_from_the_source_config():
    class Source:
        profile_config = {"llms_section": "CopyStorm"}
    scraper = FakeScraper({}, raw_by_url={f"{H}/llms.txt": SPACES})
    entries = await GitbookLlmsProfile().build_toc(ROOT, scraper, source=Source())
    assert [e.title for e in entries] == ["CopyStorm", "Best Practices", "PostgreSQL Setup"]
