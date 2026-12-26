"""Vendor pages Postgres refused were dropped on every run, named only in the log.

Portworx and Barracuda serve stray NUL bytes in their HTML (Portworx around a
footnote's back arrow), which a text column rejects; one IBM image carries an alt
text longer than its column. 20 pages in 6 sources never updated.
"""
import pytest
from sqlalchemy import select

from app.models import Article
from app.models.image import ArticleImage
from tests.test_unread_pages import BASE, _browserless, _patch, _pending, _raw, _seed, _store, db  # noqa: F401
from app.services.firecrawl import firecrawl_service as svc


async def _process(db, src, run, md, html):
    return await svc.process_article_result(
        db=db, source_id=src.id, run_id=run.id, url=BASE + "/p", markdown_content=md,
        doc_html=html, toc_entry_id=None, sort_order=0, title="T\x00itle")


@pytest.mark.asyncio
async def test_nul_bytes_are_dropped_not_the_page(db):  # noqa: F811
    src, run = await _seed(db)
    assert await _process(db, src, run, "Back\x00\x00 \u21a9 to text", "<p>Back\x00 to text</p>") == "new"
    a = (await db.execute(select(Article))).scalar_one()
    assert (a.title, a.content_markdown.strip(), a.content_html) == (
        "Title", "Back \u21a9 to text", "<p>Back to text</p>")


@pytest.mark.asyncio
async def test_an_overlong_alt_text_is_shortened(db, monkeypatch):  # noqa: F811
    src, run = await _seed(db)
    img, alt = "https://docs.example.com/a.png", "x" * 3000

    async def one(url, d, **kw):
        return "a.png"
    _patch(monkeypatch, svc, "_download_image", one)
    assert await _process(db, src, run, f"Text ![{alt}]({img})",
                          f'<p>Text <img src="{img}" alt="{alt}"></p>') == "new"
    assert len((await db.execute(select(ArticleImage.alt_text))).scalar_one()) == 1024
    assert alt in (await db.execute(select(Article.content_markdown))).scalar_one()


@pytest.mark.asyncio
@pytest.mark.parametrize("scrape", [_raw, _browserless])
async def test_a_page_that_fails_to_store_is_listed(db, monkeypatch, scrape):  # noqa: F811
    src, run = await _seed(db)

    async def boom(**kw):
        raise ValueError("cannot store")
    _patch(monkeypatch, svc, "process_article_result", boom)
    await scrape(db, src, run, monkeypatch, {BASE + "/new": "<p>Real article body.</p>"})
    assert await _pending(db, run) == {BASE + "/new": "unread"}
