"""Help sites whose sidebar tree loads each branch from a children endpoint — e.g. help.msp360.com.

The sidebar is an Element UI tree (``aside#nav .el-tree``) served expanded only
along the current page's path; every other branch is fetched on click from
``/toc/getchildrennodes?route=<node path>``, which returns that node's children
as ``div.el-tree-node`` HTML. A node's toggle carries ``is-leaf`` when it has
nothing beneath it; a toggle without it may still answer with an empty list.
The root page's tree lists every product of the site (MSP360: 19 top nodes), so
the source is the node whose link is the source's own path, and its subtree is
read depth first, one plain request per branch — no browser.

Measured on help.msp360.com/cloudberry-backup (2026-12-16): the sitemap lists
488 pages under the product, in no particular order, so it can't give the tree.

Pages are server-rendered: the body is ``#content > div.content`` (19 kB of text
on a typical page), opening with an attribute line — platform, product, article
id, "Last Modified" — which is kept as part of the article. That date is not
used as the vendor revision date (no per-page check has been made, see
CLAUDE.md), and nothing in ``<head>`` carries one.
"""
import logging
from urllib.parse import quote, urljoin, urlparse

from bs4 import BeautifulSoup

from app.services.profiles import registry
from app.services.profiles.base import TocEntry

logger = logging.getLogger(__name__)

_CHILDREN_PATH = "/toc/getchildrennodes?route="


def _link(node):
    content = node.find("div", class_="el-tree-node__content", recursive=False) or node
    a = content.find("a")
    if a is None:
        return None, None
    href = a.get("href") or a.get("data-href")
    title = " ".join(a.get_text(" ", strip=True).split())
    return title, href


def _is_leaf(node) -> bool:
    content = node.find("div", class_="el-tree-node__content", recursive=False) or node
    icon = content.find("span", class_="el-tree-node__expand-icon")
    return icon is not None and "is-leaf" in (icon.get("class") or [])


def _child_nodes(html: str):
    soup = BeautifulSoup(html or "", "html.parser")
    holder = soup.find("div", class_="el-tree-node__children") or soup
    return holder.find_all("div", class_="el-tree-node", recursive=False)


class ChildrenEndpointTreeProfile:
    name = "children_endpoint_tree"
    content_engine = "raw_http"
    # TOC and content are plain HTTP: eligible for the worker's side lane.
    browser_free = True

    def detect(self, root_html: str, root_url: str) -> bool:
        return ('id="nav"' in root_html and "el-tree-node" in root_html
                and "custom-tree-node" in root_html and 'id="content"' in root_html)

    async def build_toc(self, root_url: str, scraper) -> list[TocEntry]:
        try:
            raw = await scraper.get_raw(root_url)
        except Exception:
            return []
        tree = BeautifulSoup(raw or "", "html.parser").select_one("aside#nav .el-tree")
        if tree is None:
            return []
        p = urlparse(root_url)
        origin = f"{p.scheme}://{p.netloc}"
        root_path = p.path.rstrip("/") or "/"

        title = None
        for n in tree.find_all("div", class_="el-tree-node"):
            t, href = _link(n)
            if href and urlparse(urljoin(origin, href)).path.rstrip("/") == root_path:
                title = t
                break
        if title is None:
            return []

        out: list[TocEntry] = [TocEntry(title=title, url=urljoin(origin, root_path), level=0)]
        seen = {root_path}

        async def walk(path: str, level: int) -> None:
            try:
                html = await scraper.get_raw(f"{origin}{_CHILDREN_PATH}{quote(path, safe='/')}")
            except Exception as exc:
                logger.warning("Tree branch %s could not be read: %s", path, exc)
                return
            for n in _child_nodes(html):
                t, href = _link(n)
                if not href:
                    continue
                url = urljoin(origin, href)
                child = urlparse(url).path.rstrip("/")
                if child in seen:
                    continue
                seen.add(child)
                out.append(TocEntry(title=t or child, url=url, level=level))
                if not _is_leaf(n):
                    await walk(child, level + 1)

        await walk(root_path, 1)
        return out

    def extract_content_html(self, raw: str, url: str) -> str | None:
        soup = BeautifulSoup(raw, "html.parser")
        body = soup.select_one("#content > div.content") or soup.find(id="content")
        if body is None or not body.get_text(strip=True):
            return None
        for img in body.find_all("img"):
            if img.get("src"):
                img["src"] = urljoin(url, img["src"])
        return str(body)

    def content_config(self) -> dict:
        # Unused on the raw_http path (extract_content_html scopes the body).
        return {"includeTags": ["#content"], "onlyMainContent": False}


PROFILE = ChildrenEndpointTreeProfile()
registry.register(PROFILE)
