"""Document-viewer (``docDisplay?docId=…``) profile.

A support portal that publishes every manual through one viewer page, e.g. HPE
Support Center, where Zerto's documentation moved from its Zoomin portal in
2026-12. The viewer is an empty shell — the first cookieless request even gets a
session-check page that reloads itself — and fills itself from a JSON document
API beside it, which answers without a session:

  TOC      GET  …/api/document/<docId>/toc
                → nested ``[{topicName, topicLink, description, children}]``
  CONTENT  GET  …/api/document/<docId>/render?page=<page>
                → ``{docId, page_html, …}``

An article's URL is the viewer's own link to the topic
(``docDisplay?docId=…&page=…``), which opens in a browser; ``content_url`` is the
API's. Three traps:

- **An unknown page answers 200 with the document's cover page** (title, publish
  date, legal notices), so a dead TOC link would be stored as an article full of
  trademarks. Topics are wrapped in ``<article>``; the cover is not.
- **An unknown document answers 200 in the viewer** and 404 only in the API, so
  a version bump probes ``availability_url``, or it would move a guide to a
  release it was never published for.
- The same page can sit at several places in a TOC (sub-topics published inside
  their parent's file, some linked as ``page#topic``); it is one article, at its
  first position — the pipeline drops the repeats by URL.

The cover's publish date is per document, not per page, so it is not used as a
revision date.
"""

import json
import re
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup

from app.services.profiles import registry
from app.services.profiles.base import TocEntry

_VIEWER = "/docDisplay"
# The page name exactly as the portal encodes it (some contain ``%20``).
_PAGE_RE = re.compile(r"[?&]page=([^&#]+)")
_API_LINK_RE = re.compile(r"^(.*)/api/document/([^/?#]+)/render\?[^#]*?\bpage=([^&#]+)[^#]*(#.*)?$")


def _parts(url: str) -> tuple[str, str, str | None] | None:
    """(portal base, docId, docLocale) of a viewer URL, or None."""
    p = urlparse(url)
    q = parse_qs(p.query)
    doc_id = (q.get("docId") or [""])[0]
    if not p.path.endswith(_VIEWER) or not doc_id:
        return None
    base = f"{p.scheme}://{p.netloc}{p.path[: -len(_VIEWER)]}"
    return base, doc_id, (q.get("docLocale") or [None])[0]


def _view_url(base: str, doc_id: str, page: str, locale: str | None) -> str:
    url = f"{base}{_VIEWER}?docId={doc_id}&page={page}"
    return f"{url}&docLocale={locale}" if locale else url


class DocDisplayProfile:
    name = "doc_display"
    content_engine = "raw_http"
    # TOC, content and images are plain HTTP: eligible for the worker's side lane.
    browser_free = True
    # Every topic is a separate uncached call to one vendor's support portal.
    raw_http_concurrency = 4

    def detect(self, root_html: str, root_url: str) -> bool:
        # By URL: the HTML a first request gets is the session-check shell.
        return _parts(root_url) is not None

    def availability_url(self, url: str) -> str:
        """What tells whether the document at *url* exists (404 when not)."""
        parts = _parts(url)
        return f"{parts[0]}/api/document/{parts[1]}/toc" if parts else url

    async def build_toc(self, root_url: str, scraper) -> list[TocEntry]:
        parts = _parts(root_url)
        if parts is None:
            return []
        base, doc_id, locale = parts
        try:
            nodes = json.loads(await scraper.get_raw(self.availability_url(root_url)))
        except Exception:
            return []
        if not isinstance(nodes, list):
            return []

        out: list[TocEntry] = []

        def walk(items, level: int, parent_url: str | None) -> None:
            for node in items:
                if not isinstance(node, dict):
                    continue
                title = (node.get("topicName") or "").strip()
                kids = node.get("children") or []
                m = _PAGE_RE.search(node.get("topicLink") or "")
                url = content_url = None
                if m:
                    url = _view_url(base, doc_id, m.group(1), locale)
                    content_url = f"{base}/api/document/{doc_id}/render?page={m.group(1)}"
                if url or title:
                    out.append(TocEntry(
                        title=title or url, url=url, level=level,
                        is_article=bool(url), parent_url=parent_url,
                        content_url=content_url,
                    ))
                walk(kids, level + 1, url)

        walk(nodes, 0, None)
        return out

    def extract_content_html(self, raw: str, url: str) -> str | None:
        try:
            data = json.loads(raw)
        except Exception:
            return None
        html = data.get("page_html") if isinstance(data, dict) else None
        if not html:
            return None
        soup = BeautifulSoup(html, "html.parser")
        if soup.find("article") is None:
            return None  # the cover page, served for a page that doesn't exist
        parts = _parts(url)
        locale = parts[2] if parts else None
        for a in soup.find_all("a", href=True):
            m = _API_LINK_RE.match(a["href"])
            if m:
                a["href"] = _view_url(m.group(1), m.group(2), m.group(3), locale) + (m.group(4) or "")
        for img in soup.find_all("img", src=True):
            # ``?v=<document revision>`` serves the same bytes with or without;
            # kept, a revision bump would flag every page with a picture.
            img["src"] = re.sub(r"\?v=\d+$", "", img["src"])
        return str(soup)

    def content_config(self) -> dict:
        # Unused on the raw_http path, but part of the profile interface.
        return {"onlyMainContent": True, "waitFor": 1500}


registry.register(DocDisplayProfile())
