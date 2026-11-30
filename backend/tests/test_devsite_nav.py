"""Google devsite book nav: link-less labels must become TOC headings.

The book nav groups pages two ways, neither of which is a link:
* a standalone ``devsite-nav-heading`` <li> that groups the siblings after it,
  up to the next heading;
* a ``devsite-nav-expandable`` <li> whose label is a ``-no-path`` <div> and
  whose pages sit in a nested ``ul.devsite-nav-section``.
The generic sidebar parser descended through both without emitting anything,
so Google Backup and DR stored 266 pages as one flat list.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.firecrawl import _resolve_toc_parents
from app.services.profiles.devsite import parse_devsite_book

ROOT = "https://docs.cloud.google.com/bdr/docs/overview"


def _page(slug, title):
    return (f'<li class="devsite-nav-item"><a class="devsite-nav-title" href="/bdr/docs/{slug}">'
            f'<span class="devsite-nav-text">{title}</span></a></li>')


def _heading(title):
    return ('<li class="devsite-nav-item devsite-nav-heading">'
            '<div class="devsite-nav-title devsite-nav-title-no-path">'
            f'<span class="devsite-nav-text">{title}</span></div></li>')


def _section(title, *items, href=None):
    label = (f'<a class="devsite-nav-title" href="{href}"><span class="devsite-nav-text">{title}</span></a>'
             if href else
             '<div class="devsite-nav-title devsite-nav-title-no-path" role="button">'
             f'<span class="devsite-nav-text">{title}</span></div>')
    return ('<li class="devsite-nav-item devsite-nav-expandable"><div class="devsite-expandable-nav">'
            '<a aria-hidden="true" class="devsite-nav-toggle"></a>'
            f'{label}<ul class="devsite-nav-section">{"".join(items)}</ul></div></li>')


def _book(*items):
    return ('<html><body><nav class="devsite-book-nav">'
            f'<ul class="devsite-nav-list" menu="_book">{"".join(items)}</ul></nav></body></html>')


def _rows(entries):
    return [(e.title, e.url.rsplit("/", 1)[1] if e.url else None, e.level) for e in entries]


def test_standalone_heading_groups_the_pages_after_it():
    html = _book(_page("intro", "Intro"),
                 _heading("Discover"), _page("a", "A"), _page("b", "B"),
                 _heading("Get started"), _page("c", "C"))

    assert _rows(parse_devsite_book(html, ROOT)) == [
        ("Intro", "intro", 0),
        ("Discover", None, 0), ("A", "a", 1), ("B", "b", 1),
        ("Get started", None, 0), ("C", "c", 1),
    ]


def test_expandable_label_is_a_heading_and_nests_its_pages():
    html = _book(_heading("Get started"),
                 _section("Trial", _page("t1", "T1"),
                          _section("Deep", _page("d1", "D1"))),
                 _page("after", "After"))

    assert _rows(parse_devsite_book(html, ROOT)) == [
        ("Get started", None, 0),
        ("Trial", None, 1), ("T1", "t1", 2),
        ("Deep", None, 2), ("D1", "d1", 3),
        ("After", "after", 1),
    ]


def test_an_expandable_with_its_own_page_keeps_the_link():
    html = _book(_section("Guide", _page("g1", "G1"), href="/bdr/docs/guide"))

    e = parse_devsite_book(html, ROOT)
    assert _rows(e) == [("Guide", "guide", 0), ("G1", "g1", 1)]
    assert e[0].is_article and e[1].parent_url == "https://docs.cloud.google.com/bdr/docs/guide"


def test_headings_are_not_articles_and_the_toggle_is_ignored():
    e = parse_devsite_book(_book(_section("Trial", _page("t1", "T1"))), ROOT)

    assert [(x.title, x.is_article) for x in e] == [("Trial", False), ("T1", True)]


def test_the_pipeline_links_each_page_to_its_heading():
    html = _book(_heading("Discover"), _page("a", "A"),
                 _section("Trial", _page("t1", "T1")),
                 _heading("Next"), _page("b", "B"))
    entries = [vars(x) for x in parse_devsite_book(html, ROOT)]

    parents = _resolve_toc_parents(entries)
    named = [(e["title"], entries[p]["title"] if p is not None else None)
             for e, p in zip(entries, parents)]
    assert named == [("Discover", None), ("A", "Discover"), ("Trial", "Discover"),
                     ("T1", "Trial"), ("Next", None), ("B", "Next")]


def test_missing_book_nav_yields_nothing():
    assert parse_devsite_book("<html><body><p>No nav</p></body></html>", ROOT) == []
