"""Help sites whose sidebar tree loads each branch from a children endpoint.

help.msp360.com renders an Element UI tree (``aside#nav .el-tree``) expanded only
along the current page's path; every other branch is fetched on click from
``/toc/getchildrennodes?route=<path>``, which returns that node's children as
HTML (a leaf's toggle carries ``is-leaf``). Pages are server-rendered in
``#content``. The whole tree is therefore readable with plain HTTP: the source's
node, then its children, depth first — no browser.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.html_to_md import html_to_markdown
from app.services.profiles import registry
from app.services.profiles.children_endpoint_tree import ChildrenEndpointTreeProfile
from app.services.profiles.scraper import FakeScraper

H = "https://help.example.com"
ROOT = f"{H}/suite-backup"


def node(title, href, leaf=False, children=""):
    icon = "el-tree-node__expand-icon el-icon-caret-right" + (" is-leaf" if leaf else "")
    kids = f'<div class="el-tree-node__children">{children}</div>' if children else ""
    return (f'<div class="el-tree-node"><div class="el-tree-node__content">'
            f'<span class="{icon}"></span><span class="custom-tree-node">'
            f'<a data-headtitle="{title} | Help Center" href="{href}">{title}</a></span></div>{kids}</div>')


def kids(*nodes):
    return f'<div class="el-tree-node__children">{"".join(nodes)}</div>'


# The root page: its own product expanded one level, other products collapsed.
ROOT_PAGE = f"""<html><body><aside class="el-aside" id="nav"><main class="el-main toc-container">
<div class="el-tree tree">
{node("Backup", "/suite-backup", children=node("What's New", "/suite-backup/whats-new", leaf=True) + node("Backup", "/suite-backup/backup"))}
{node("Backup for Linux", "/suite-linux")}
</div></main></aside>
<div id="content"><div class="content"><h1>Backup</h1><p>Overview.</p></div></div></body></html>"""

API = f"{H}/toc/getchildrennodes?route="
RAW = {
    ROOT: ROOT_PAGE,
    API + "/suite-backup": kids(node("What's New", "/suite-backup/whats-new", leaf=True),
                                node("Backup", "/suite-backup/backup"),
                                node("Restore", "/suite-backup/restore")),
    API + "/suite-backup/backup": kids(node("File Backup", "/suite-backup/backup/file-backup"),
                                       node("Best Practices", "/suite-backup/backup/best-practices", leaf=True)),
    API + "/suite-backup/backup/file-backup": kids(node("File Backup Plan", "/suite-backup/backup/file-backup/nbf", leaf=True)),
    API + "/suite-backup/restore": "",   # a toggle with nothing under it
}


def _toc(raw=RAW):
    return asyncio.run(ChildrenEndpointTreeProfile().build_toc(ROOT, FakeScraper({}, raw_by_url=raw)))


def test_the_tree_is_the_sources_node_then_its_children_depth_first():
    rows = [(e.title, e.level, e.url.removeprefix(H)) for e in _toc()]
    assert rows == [
        ("Backup", 0, "/suite-backup"),
        ("What's New", 1, "/suite-backup/whats-new"),
        ("Backup", 1, "/suite-backup/backup"),
        ("File Backup", 2, "/suite-backup/backup/file-backup"),
        ("File Backup Plan", 3, "/suite-backup/backup/file-backup/nbf"),
        ("Best Practices", 2, "/suite-backup/backup/best-practices"),
        ("Restore", 1, "/suite-backup/restore"),
    ]  # other products in the same tree are not part of this source


def test_a_leaf_is_not_asked_for_children():
    asked = []

    class Spy(FakeScraper):
        async def get_raw(self, url):
            asked.append(url)
            return await super().get_raw(url)

    asyncio.run(ChildrenEndpointTreeProfile().build_toc(ROOT, Spy({}, raw_by_url=RAW)))
    assert API + "/suite-backup/whats-new" not in asked
    assert API + "/suite-backup/backup/best-practices" not in asked


def test_a_failed_branch_keeps_the_rest():
    raw = dict(RAW)
    del raw[API + "/suite-backup/backup"]
    titles = [e.title for e in _toc(raw)]
    assert titles == ["Backup", "What's New", "Backup", "Restore"]


def test_a_page_without_the_tree_gives_nothing():
    assert _toc({ROOT: "<html><body>maintenance</body></html>"}) == []


LEAF = """<html><body><aside id="nav">sidebar</aside><div id="content"><div class="content">
<div class="attributes-div"><div><span>Platform: Windows</span></div><div><span>Last Modified: 07-Oct-2026</span></div></div>
<h1>File Backup Plan</h1><p>A file backup plan backs up files.</p><img src="/images/plan.png"></div></div>
<footer>Was this helpful?</footer></body></html>"""


def test_the_body_is_the_content_block_with_absolute_images():
    html = ChildrenEndpointTreeProfile().extract_content_html(LEAF, f"{ROOT}/backup/file-backup/nbf")
    md = html_to_markdown(html)
    assert "File Backup Plan" in md and "Platform: Windows" in md
    assert "sidebar" not in md and "Was this helpful" not in md
    assert f'src="{H}/images/plan.png"' in html


def test_an_empty_body_is_skipped():
    assert ChildrenEndpointTreeProfile().extract_content_html(
        '<div id="content"><div class="content"> </div></div>', ROOT) is None


def test_it_detects_the_tree_and_runs_without_a_browser():
    p = ChildrenEndpointTreeProfile()
    assert p.detect(ROOT_PAGE, ROOT)
    assert not p.detect('<aside id="nav"><div class="nav-group"></div></aside>', ROOT)
    reg = registry.get("children_endpoint_tree")
    assert reg is not None and reg.browser_free and reg.content_engine == "raw_http"
