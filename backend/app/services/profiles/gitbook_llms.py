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
from dataclasses import replace
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from app.services.profiles import registry
from app.services.profiles.base import TocEntry

# "  - [Title](url)" with an optional ": description" after it.
# The title may hold Markdown-escaped brackets ("Found \\[x\\] attachments").
_LINE_RE = re.compile(r"^(?P<indent> *)- \[(?P<title>(?:\\.|[^\]\\])+)\]\((?P<url>[^)\s]+)\)")
_UNESCAPE_RE = re.compile(r"\\(.)")


# Sections of an llms.txt that list extras, not the page tree.
_NOT_TREE = {"optional"}


def _sections(text: str) -> list[tuple[str, list[str]]]:
    """The ``## <name>`` sections of an index, each with its list lines."""
    out: list[tuple[str, list[str]]] = []
    for line in text.splitlines():
        if line.startswith("## "):
            out.append((line[3:].strip(), []))
        elif out and _LINE_RE.match(line):
            out[-1][1].append(line)
    return [(name, lines) for name, lines in out if lines and name.lower() not in _NOT_TREE]


def parse_llms_index(text: str, root_url: str, section: str | None = None) -> list[TocEntry]:
    """The ordered TOC described by a GitBook site's llms.txt.

    GitBook writes the tree in three layouts, all read here: ``## Pages`` with a
    line per space and its pages nested beneath (helpcenter.gitprotect.io, and a
    space's own index); one ``## <space>`` section per space with its pages
    directly under it (learn.capstorm.com); and a site-titled section of space
    lines (knowledgebase.autorabit.com's root). When more than one section holds
    the tree, each section becomes a URL-less heading over its pages; *section*
    keeps just the named one (case-insensitive), at its own levels.
    """
    sections = _sections(text)
    if section is not None:
        sections = [(n, ls) for n, ls in sections if n.lower() == section.strip().lower()]
    headed = len(sections) > 1
    host = urlparse(root_url).netloc
    out: list[TocEntry] = []
    for name, lines in sections:
        shift = 0
        if headed and not _LINE_RE.match(lines[0]).group("url").endswith("/llms.txt"):
            out.append(TocEntry(title=name, url=None, level=0, is_article=False))
            shift = 1
        # Page URL at each depth, to name a nested page's parent page.
        page_at: dict[int, str | None] = {}
        for line in lines:
            m = _LINE_RE.match(line)
            url = urljoin(root_url, m.group("url"))
            if urlparse(url).netloc != host:
                continue
            level = len(m.group("indent")) // 2
            title = _UNESCAPE_RE.sub(r"\1", m.group("title")).strip()
            parent = next((page_at[d] for d in range(level - 1, -1, -1) if d in page_at), None)
            if url.endswith("/llms.txt"):
                out.append(TocEntry(title=title, url=None, level=level + shift, is_article=False))
                page_at[level] = None
            elif url.endswith(".md"):
                url = url[: -len(".md")]
                out.append(TocEntry(title=title, url=url, level=level + shift,
                                    is_article=True, parent_url=parent))
                page_at[level] = url
            else:
                continue
            for deeper in [d for d in page_at if d > level]:
                del page_at[deeper]
    return out


def subtree(entries: list[TocEntry], root_url: str) -> list[TocEntry]:
    """The page at *root_url* and everything nested under it, re-levelled so it
    is the top. A root that is not a page in the index (the site or a space
    root) keeps every entry."""
    path = urlparse(root_url).path.rstrip("/")
    if not path:
        return entries
    want = urljoin(root_url, path)
    start = next((i for i, e in enumerate(entries) if e.url == want), None)
    if start is None:
        return entries
    top = entries[start]
    kept = [top]
    for e in entries[start + 1:]:
        if e.level <= top.level:
            break
        kept.append(e)
    return [replace(e, level=e.level - top.level, parent_url=None if e is top else e.parent_url)
            for e in kept]


class GitbookLlmsProfile:
    name = "gitbook_llms"
    content_engine = "raw_http"
    # TOC and content are plain HTTP: eligible for the worker's side lane.
    browser_free = True

    def detect(self, root_html: str, root_url: str) -> bool:
        return False  # pinned only — see module docstring

    async def build_toc(self, root_url: str, scraper, source=None) -> list[TocEntry]:
        p = urlparse(root_url)
        origin = f"{p.scheme}://{p.netloc}"
        section = ((getattr(source, "profile_config", None) or {}).get("llms_section"))
        # A source inside a space reads that space's own index first: the site
        # root's can list only part of each space (AutoRABIT: 141 of 450 pages).
        first = next((s for s in p.path.split("/") if s), None)
        candidates = ([f"{origin}/{first}/llms.txt"] if first else []) + [f"{origin}/llms.txt"]
        entries: list[TocEntry] = []
        for index_url in candidates:
            try:
                index = await scraper.get_raw(index_url)
            except Exception:
                continue  # no such space index (404): fall back to the site's
            entries = parse_llms_index(index or "", root_url, section=section)
            if entries:
                break
        return subtree(entries, root_url)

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
