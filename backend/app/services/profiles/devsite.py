"""Devsite documentation profile (Google's open documentation framework).

Devsite (used across Google's developer/cloud documentation) renders the left
nav as a persistent ``<nav class="devsite-book-nav">`` whose book tree is a
``<ul class="devsite-nav-list" menu="_book">``. The generic ``nav.devsite-nav``
selector matches the *outer* nav, whose first ``<ul>`` is the small product-tab
list (Overview / Guides / Reference) — so a naive sidebar parse captures only
those tabs. Target the book ``<ul>`` directly to get the full article tree.

Content: ``.devsite-article-body`` — the article wrapper — is served as static
HTML, so the body is fetched with a plain GET (``content_engine = "raw_http"``)
while the TOC is read from a single render of the (also static) book nav.

The book groups pages under labels that are not links, in two forms: a
standalone ``devsite-nav-heading`` item that heads the siblings after it (up to
the next heading), and a ``devsite-nav-expandable`` item whose ``-no-path``
label owns a nested ``ul.devsite-nav-section``. The generic sidebar parser
skips link-less labels, which flattened Google Backup and DR into one list, so
``parse_devsite_book`` emits both as URL-less headings. A heading carries no
``parent_url``; its pages find it by level (``_resolve_toc_parents``).
"""

from urllib.parse import urljoin

from bs4 import BeautifulSoup

from app.services.profiles import registry
from app.services.profiles.base import TocEntry

# The book tree, not the outer product-tab nav.
_BOOK_NAV_SELECTOR = 'ul.devsite-nav-list[menu="_book"]'


def parse_devsite_book(html: str, root_url: str) -> list[TocEntry]:
    """Parse the devsite book nav into an ordered TOC, keeping its headings."""
    soup = BeautifulSoup(html, "html.parser")
    book = soup.select_one(_BOOK_NAV_SELECTOR)
    out: list[TocEntry] = []
    if book is None:
        return out

    def text(el) -> str:
        span = el.select_one(".devsite-nav-text")
        return (span or el).get_text(" ", strip=True)

    def walk(ul, level: int, parent_url: str | None) -> None:
        # Pages after a standalone heading sit one level under it.
        depth, parent = level, parent_url
        for li in ul.find_all("li", recursive=False):
            classes = li.get("class") or []
            if "devsite-nav-heading" in classes:
                out.append(TocEntry(title=text(li), url=None, level=level,
                                    is_article=False, parent_url=parent_url))
                depth, parent = level + 1, None
                continue
            wrapper = li.find("div", class_="devsite-expandable-nav", recursive=False)
            if wrapper is not None:
                label = wrapper.find(class_="devsite-nav-title", recursive=False)
                href = label.get("href") if label is not None and label.name == "a" else None
                url = urljoin(root_url, href) if href else None
                out.append(TocEntry(title=text(label) if label is not None else "",
                                    url=url, level=depth, is_article=url is not None,
                                    parent_url=parent))
                section = wrapper.find("ul", class_="devsite-nav-section", recursive=False)
                if section is not None:
                    walk(section, depth + 1, url)
                continue
            a = li.find("a", href=True)
            if a is None:
                continue
            url = urljoin(root_url, a["href"])
            out.append(TocEntry(title=text(a), url=url,
                                level=depth, is_article=True, parent_url=parent))
            nested = li.find("ul", recursive=False)
            if nested is not None:
                walk(nested, depth + 1, url)

    walk(book, 0, None)
    return out


class DevsiteProfile:
    name = "devsite"
    # Article bodies are static under .devsite-article-body (see content_config),
    # so fetch them directly — no JS render needed for content.
    content_engine = "raw_http"

    def detect(self, root_html: str, root_url: str) -> bool:
        return "devsite-book-nav" in root_html or "devsite-nav-list" in root_html

    async def build_toc(self, root_url: str, scraper) -> list[TocEntry]:
        return parse_devsite_book(await scraper.get_html(root_url, 1500), root_url)

    def content_config(self) -> dict:
        return {
            "includeTags": [".devsite-article-body"],
            # Devsite injects feedback widgets and "Send feedback" links inside
            # the article wrapper; drop them so they don't leak into the body.
            "excludeTags": [".devsite-article-meta", ".devsite-floating-action-buttons"],
            "onlyMainContent": False,
            "waitFor": 1500,
        }


PROFILE = DevsiteProfile()
registry.register(PROFILE)
