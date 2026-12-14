"""Server-rendered nested sidebar menus (``nav.sidebar-menu``), no browser — e.g. docs.skyvia.com.

Every page carries the complete navigation in ``nav.sidebar-menu``: nested
``ul > li.nav-item`` lists, each item an ``<a>`` followed by a
``window.tree["<path>"] = {…}`` script and, for a section, its child ``<ul>``.
On 2026-12-11 that was 742 links three levels deep, every one in the sitemap
(which adds 5 unlisted pages), so the TOC is one GET of the source page.
A section's own link is a real landing page (``/backup/``), so every item is an
article; nesting comes from the lists, not the URL.

The body is ``main div.content``. Its footer — "Last updated: <time>" and the
"Was this page helpful?" form — is dropped, but the ``<time datetime>`` is kept,
empty, for ``page_dates``. Note that date is the site's own "Last updated"
stamp and 629 of 747 sitemap entries share 2026-11-11 (a site-wide republish);
pages edited since carry their own dates.
"""
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from app.services.profiles import registry
from app.services.profiles.base import TocEntry


class SidebarMenuProfile:
    name = "sidebar_menu"
    content_engine = "raw_http"
    # TOC and content are plain HTTP: eligible for the worker's side lane.
    browser_free = True

    def detect(self, root_html: str, root_url: str) -> bool:
        # The sidebar class alone is generic; the per-item window.tree scripts
        # are this site generator's own.
        return 'class="sidebar-menu"' in root_html and 'window.tree["' in root_html

    async def build_toc(self, root_url: str, scraper) -> list[TocEntry]:
        soup = BeautifulSoup(await scraper.get_raw(root_url), "html.parser")
        nav = soup.find("nav", class_="sidebar-menu")
        top = nav.find("ul") if nav else None
        if top is None:
            return []
        out: list[TocEntry] = []

        def walk(ul, level: int, parent: str | None) -> None:
            for li in ul.find_all("li", recursive=False):
                a = li.find("a", recursive=False)
                if a is None or not a.get("href"):
                    continue
                url = urljoin(root_url, a["href"])
                out.append(TocEntry(title=a.get_text(strip=True) or url, url=url, level=level,
                                    is_article=True, parent_url=parent))
                child = li.find("ul", recursive=False)
                if child is not None:
                    walk(child, level + 1, url)

        walk(top, 0, None)
        return out

    def extract_content_html(self, raw: str, url: str) -> str | None:
        soup = BeautifulSoup(raw, "html.parser")
        main = soup.find("main")
        content = main.find("div", class_="content") if main else None
        if content is None:
            return None
        stamp = content.select_one("p.last-updated time[datetime]")
        when = stamp["datetime"] if stamp is not None else None  # read before decompose
        for chrome in content.select("p.last-updated, .feedback-container, script, style"):
            chrome.decompose()
        if when is not None:
            content.append(soup.new_tag("time", attrs={"datetime": when}))
        for img in content.find_all("img"):
            if img.get("src"):
                img["src"] = urljoin(url, img["src"])
        return str(content)

    def content_config(self) -> dict:
        # Unused on the raw_http path (extract_content_html scopes the body).
        return {"includeTags": ["main"], "onlyMainContent": False}


PROFILE = SidebarMenuProfile()
registry.register(PROFILE)
