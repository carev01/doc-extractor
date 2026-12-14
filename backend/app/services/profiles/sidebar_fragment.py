"""Doc sites whose nav loads from a static ``<site>/sidebar.html`` fragment — e.g. docs.netapp.com/us-en/<site>/.

Every NetApp doc site loads its left nav at runtime from ``<site>/sidebar.html``
(the page itself carries ~65 header/footer links), a static fragment holding the
whole tree: ``ul#ie-sidebar-list`` of nested ``li`` items, where a folder is an
``<a href="#">`` expand button (a URL-less heading) and a page is a link. On
data-services-backup-recovery (2026-12-11) that is 115 pages and 17 folders,
four levels deep, every page in the sitemap; the sitemap's 46 extra URLs are
pages left out of the nav, which serve an empty "article not available" shell.

The body is ``article#main``: the h1 block, a byline (the page's git commit
date, contributors, "Suggest changes", the PDF menu) and the text in
``.content-to-index``. Only the h1 and the text are kept, plus the byline's
``<time datetime>`` (a real per-page date: 2026-05-04 and 2026-12-01 on two
sampled pages) for ``page_dates``. A page with no text is skipped.
"""
import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from app.services.profiles import registry
from app.services.profiles.base import TocEntry

# /us-en/<site>/… — the doc site is the first path segment after the locale.
_SITE_RE = re.compile(r"^(/[a-z]{2}-[a-z]{2}/[^/]+/)")


class SidebarFragmentProfile:
    name = "sidebar_fragment"
    content_engine = "raw_http"
    # TOC and content are plain HTTP: eligible for the worker's side lane.
    browser_free = True

    def detect(self, root_html: str, root_url: str) -> bool:
        return "/common/2/js/ie-sidebar.js" in root_html or 'id="ie-sidebar-list"' in root_html

    async def build_toc(self, root_url: str, scraper) -> list[TocEntry]:
        p = urlparse(root_url)
        m = _SITE_RE.match(p.path)
        site = f"{p.scheme}://{p.netloc}{m.group(1) if m else p.path.rsplit('/', 1)[0] + '/'}"
        try:
            fragment = await scraper.get_raw(f"{site}sidebar.html")
        except Exception:
            return []
        top = BeautifulSoup(fragment or "", "html.parser").find("ul", id="ie-sidebar-list")
        if top is None:
            return []
        out: list[TocEntry] = []

        def walk(ul, level: int) -> None:
            for li in ul.find_all("li", recursive=False):
                a = li.find("a", recursive=False)
                if a is None:
                    continue
                title = " ".join(a.get_text(" ", strip=True).split())
                href = a.get("href") or "#"
                if href.startswith("#") or href.startswith("javascript"):
                    out.append(TocEntry(title=title, url=None, level=level, is_article=False))
                else:
                    out.append(TocEntry(title=title or href, url=urljoin(site, href),
                                        level=level, is_article=True))
                child = li.find("ul", recursive=False)
                if child is not None:
                    walk(child, level + 1)

        walk(top, 0)
        return out

    def extract_content_html(self, raw: str, url: str) -> str | None:
        soup = BeautifulSoup(raw, "html.parser")
        article = soup.find("article", id="main")
        text = article.find(class_="content-to-index") if article else None
        if text is None or not text.get_text(strip=True):
            return None
        kept = soup.new_tag("div")
        h1 = article.find("h1")
        if h1 is not None and h1.get_text(strip=True):
            kept.append(h1.extract())
        when = article.select_one("#ie-byline time[datetime]")
        stamp = when["datetime"] if when is not None else None
        kept.append(text.extract())
        if stamp:
            kept.append(soup.new_tag("time", attrs={"datetime": stamp}))
        for img in kept.find_all("img"):
            if img.get("src"):
                img["src"] = urljoin(url, img["src"])
        return str(kept)

    def content_config(self) -> dict:
        # Unused on the raw_http path (extract_content_html scopes the body).
        return {"includeTags": ["article"], "onlyMainContent": False}


PROFILE = SidebarFragmentProfile()
registry.register(PROFILE)
