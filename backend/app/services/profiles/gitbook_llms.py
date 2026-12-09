"""GitBook sites read from GitBook's published llms.txt index (no browser).

Current GitBook publishes, for every site, ``/llms.txt``: a Markdown list with one
line per space (linking that space's own ``llms.txt``) and every page nested under
it two spaces per level, each linking the page's ``.md`` twin::

    - [BACKUP & RECOVERY](https://h/backup-and-recovery/llms.txt)
      - [Microsoft 365](https://h/backup-and-recovery/microsoft-365.md): …
        - [Backup](https://h/backup-and-recovery/microsoft-365/backup.md)

That is the site's complete, ordered tree — on helpcenter.gitprotect.io it matched
the sitemap page-for-page (303/303) — so the TOC is one GET, where the ``gitbook``
profile has to click through the sidebar in Browserless (only the current
section's children are ever in the DOM). A space line becomes a URL-less heading;
a page's URL is the ``.md`` link minus ``.md``; a nested page names its parent page.

Content is server-rendered in ``main#gitbook-main-content``: a header (controls,
breadcrumb, h1, description), the body, and a footer ("Last updated <time>8 days
ago</time>", "Was this helpful?"). Only the h1, description and body are kept.
The footer's relative text would change every day and flag every page "updated"
on every run, but its ``<time datetime>`` is a real per-page revision date, so an
empty ``<time datetime>`` is carried into the body for ``page_dates`` to read.
Bodies come from the page HTML rather than the ``.md`` twin so images, callouts
and details blocks go through the same HTML → Markdown path as every source.

Pinned per source (``platform = "gitbook_llms"``), never auto-detected: the
``gitbook`` profile owns detection, and a live GitBook source switched to a new
TOC by detection could be re-keyed.
"""
import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from app.services.profiles import registry
from app.services.profiles.base import TocEntry

# "  - [Title](url)" with an optional ": description" after it.
# The title may hold Markdown-escaped brackets ("Found \\[x\\] attachments").
_LINE_RE = re.compile(r"^(?P<indent> *)- \[(?P<title>(?:\\.|[^\]\\])+)\]\((?P<url>[^)\s]+)\)")
_UNESCAPE_RE = re.compile(r"\\(.)")


def parse_llms_index(text: str, root_url: str) -> list[TocEntry]:
    """The ordered TOC described by a GitBook site's llms.txt."""
    host = urlparse(root_url).netloc
    out: list[TocEntry] = []
    # Page URL at each depth, to name a nested page's parent page.
    page_at: dict[int, str | None] = {}
    in_pages = False
    for line in text.splitlines():
        if line.startswith("## "):
            # The index lives under "## Pages"; later sections ("## Optional")
            # list extras, not the tree.
            in_pages = line.strip() == "## Pages"
            continue
        m = _LINE_RE.match(line)
        if not m or not in_pages:
            continue
        url = urljoin(root_url, m.group("url"))
        if urlparse(url).netloc != host:
            continue
        level = len(m.group("indent")) // 2
        title = _UNESCAPE_RE.sub(r"\1", m.group("title")).strip()
        parent = next((page_at[d] for d in range(level - 1, -1, -1) if d in page_at), None)
        if url.endswith("/llms.txt"):
            out.append(TocEntry(title=title, url=None, level=level, is_article=False))
            page_at[level] = None
        elif url.endswith(".md"):
            url = url[: -len(".md")]
            out.append(TocEntry(title=title, url=url, level=level, is_article=True, parent_url=parent))
            page_at[level] = url
        else:
            continue
        for deeper in [d for d in page_at if d > level]:
            del page_at[deeper]
    return out


class GitbookLlmsProfile:
    name = "gitbook_llms"
    content_engine = "raw_http"
    # TOC and content are plain HTTP: eligible for the worker's side lane.
    browser_free = True

    def detect(self, root_html: str, root_url: str) -> bool:
        return False  # pinned only — see module docstring

    async def build_toc(self, root_url: str, scraper) -> list[TocEntry]:
        p = urlparse(root_url)
        index = await scraper.get_raw(f"{p.scheme}://{p.netloc}/llms.txt")
        return parse_llms_index(index or "", root_url)

    def extract_content_html(self, raw: str, url: str) -> str | None:
        soup = BeautifulSoup(raw, "html.parser")
        main = soup.find("main", id="gitbook-main-content")
        article = main.find("div", recursive=False) if main else None
        header = article.find("header", recursive=False) if article else None
        if article is None or header is None:
            return None
        kept = soup.new_tag("div")
        h1 = header.find("h1")
        if h1 is not None:
            kept.append(h1.extract())
        description = header.find("p", recursive=False)
        if description is not None:
            kept.append(description.extract())
        header.decompose()
        for part in list(article.children):
            kept.append(part.extract())
        # The footer's revision date, without its relative text or random id.
        when = main.find("time", attrs={"datetime": True})
        if when is not None:
            kept.append(soup.new_tag("time", attrs={"datetime": when["datetime"]}))
        for img in kept.find_all("img"):
            if img.get("src"):
                img["src"] = urljoin(url, img["src"])
        return str(kept)

    def content_config(self) -> dict:
        # Unused on the raw_http path (extract_content_html scopes the body).
        return {"includeTags": ["main"], "onlyMainContent": False}


PROFILE = GitbookLlmsProfile()
registry.register(PROFILE)
