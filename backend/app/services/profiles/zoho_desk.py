"""Zoho Desk help centers (support.infrascale.com/portal/en/kb) — read via the
portal's public JSON API, no browser.

The help center is a client-rendered app: a raw GET of a KB page carries no
links and no article text. The app reads an open API, keyed by the
``portalId`` every page embeds (``…helpCenters/?orgId=…&portalId=edbsn…``):

    /portal/api/kbRootCategories?portalId=…&locale=<l>          top-level categories
    /portal/api/kbRootCategories/<id>/categoryTree?portalId=…   one category's subtree
    /portal/api/kbArticles?portalId=…&locale=<l>&from=<n>&limit=50
                                                    every published article, paged
    /portal/api/kbArticles/<id>/locale/<l>?portalId=…           one article; body in "answer"

(the per-article call rejects a ``locale`` query parameter — it goes in the path).
A ``categoryId`` filter on the list returns the category's whole subtree, so the
tree is built from one unfiltered listing grouped by each article's own
``categoryId``. Categories are URL-less headings in the API's order, each over
its own articles then its subcategories; a category with no article anywhere
beneath it is left out. A source URL of ``/portal/<l>/kb/<permalink>`` keeps
just that top-level category.

Each article's ``modifiedTime`` is its revision date (40 distinct values over
Infrascale's 50 articles), carried as an empty ``<time datetime>`` for
``page_dates``.
"""
import json
import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from app.services.profiles import registry
from app.services.profiles.base import TocEntry

_KB_PATH_RE = re.compile(r"/portal/([A-Za-z]{2}(?:-[A-Za-z]{2,4})?)/kb(?:/([^/?#]+))?")
_PORTAL_ID_RE = re.compile(r"portalId[\"']?\s*[=:]\s*[\"']?([A-Za-z0-9]+)")


class ZohoDeskProfile:
    name = "zoho_desk"
    # Article bodies come from the JSON API via content_url (see module docstring).
    content_engine = "raw_http"
    # TOC and content are plain HTTP: eligible for the worker's side lane.
    browser_free = True

    PAGE = 50
    MAX_PAGES = 400  # safety bound (× PAGE = 20k articles)

    def detect(self, root_html: str, root_url: str) -> bool:
        return ("static.zohocdn.com/helpcenter" in root_html
                or "/portal/api/helpCenters/" in root_html)

    async def build_toc(self, root_url: str, scraper) -> list[TocEntry]:
        p = urlparse(root_url)
        m = _KB_PATH_RE.search(p.path)
        locale = m.group(1) if m else "en"
        only = m.group(2) if m and m.group(2) != "articles" else None
        pid = _PORTAL_ID_RE.search(await scraper.get_raw(root_url) or "")
        if pid is None:
            return []
        api = f"{p.scheme}://{p.netloc}/portal/api"
        q = f"portalId={pid.group(1)}&locale={locale}"

        roots = (await self._json(scraper, f"{api}/kbRootCategories?{q}") or {}).get("data") or []
        if only:
            roots = [r for r in roots if r.get("permalink") == only]

        by_category: dict[str, list] = {}
        for page in range(self.MAX_PAGES):
            start = page * self.PAGE + 1
            data = await self._json(scraper, f"{api}/kbArticles?{q}&from={start}&limit={self.PAGE}")
            items = (data or {}).get("data") or []
            for a in items:
                by_category.setdefault(str(a.get("categoryId")), []).append(a)
            if len(items) < self.PAGE:
                break

        out: list[TocEntry] = []

        def has_articles(node) -> bool:
            return bool(by_category.get(str(node.get("id")))) or any(
                has_articles(c) for c in node.get("child") or [])

        def walk(node, level: int) -> None:
            if not has_articles(node):
                return
            out.append(TocEntry(title=(node.get("name") or "").strip(), url=None,
                                level=level, is_article=False))
            for a in by_category.get(str(node.get("id")), []):
                if not a.get("webUrl") or a.get("id") is None:
                    continue
                out.append(TocEntry(
                    title=(a.get("title") or "").strip() or a["webUrl"], url=a["webUrl"],
                    level=level + 1, is_article=True,
                    content_url=f"{api}/kbArticles/{a['id']}/locale/{locale}?portalId={pid.group(1)}",
                ))
            for child in node.get("child") or []:
                walk(child, level + 1)

        for r in roots:
            tree = await self._json(scraper, f"{api}/kbRootCategories/{r['id']}/categoryTree?{q}")
            walk(tree or {**r, "child": []}, 0)
        return out

    @staticmethod
    async def _json(scraper, url: str):
        try:
            raw = await scraper.get_raw(url)
            return json.loads(raw) if raw and raw.strip() else None
        except Exception:
            return None  # an empty page (204) or a transient error ends that read

    def extract_content_html(self, raw: str, url: str) -> str | None:
        try:
            data = json.loads(raw)
        except Exception:
            return None
        answer = data.get("answer") if isinstance(data, dict) else None
        if not answer:
            return None
        soup = BeautifulSoup(answer, "html.parser")
        for img in soup.find_all("img"):
            if img.get("src"):
                img["src"] = urljoin(url, img["src"])
        if data.get("modifiedTime"):
            soup.append(soup.new_tag("time", attrs={"datetime": data["modifiedTime"]}))
        return str(soup)

    def content_config(self) -> dict:
        # Unused on the raw_http path (extract_content_html unwraps the body).
        return {"onlyMainContent": True, "waitFor": 1500}


PROFILE = ZohoDeskProfile()
registry.register(PROFILE)
