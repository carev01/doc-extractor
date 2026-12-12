"""A source can switch vendor revision dates off (``profile_config["page_dates"] = False``).

A date earns its place only if it varies per page (see CLAUDE.md). Some sites
stamp nearly every page with one site-wide instant: learn.capstorm.com's
CopyStorm pages carry GitBook's "Last updated" of 2026-05-01T03:01:26.559 on 29
of 30 sampled pages, while the same profile's other sites (GitProtect: 30 of 30
distinct) carry real per-page dates. So the switch is per source, applied in
``process_article_result`` — the one funnel all three scrape paths share.
"""
import os
import sys

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core.config import settings
from app.models import Article, DocumentationSource, ExtractionRun, Product, Vendor
from app.models.extraction_run import RunStatus
from app.services.firecrawl import firecrawl_service
from tests.db_reset import reset_schema

TEST_DATABASE_URL = settings.database_url.rsplit("/", 1)[0] + "/docextractor_test"
pytestmark = pytest.mark.asyncio

BODY = '<article><p>Setup steps.</p><time datetime="2026-05-01T03:01:26.559Z"></time></article>'


@pytest_asyncio.fixture
async def factory():
    engine = create_async_engine(TEST_DATABASE_URL, echo=False, poolclass=NullPool)
    f = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(reset_schema)
    yield f
    await engine.dispose()


async def _store(f, profile_config):
    async with f() as s:
        v = Vendor(name="CapStorm"); s.add(v); await s.flush()
        p = Product(vendor_id=v.id, name="CopyStorm"); s.add(p); await s.flush()
        src = DocumentationSource(product_id=p.id, name="Docs", base_url="https://learn.example.com/",
                                  profile_config=profile_config)
        s.add(src); await s.flush()
        run = ExtractionRun(source_id=src.id, status=RunStatus.COMPLETED); s.add(run)
        await s.commit()
        sid, rid = src.id, run.id
    async with f() as db:
        await firecrawl_service.process_article_result(
            db=db, source_id=sid, run_id=rid, url="https://learn.example.com/setup",
            markdown_content="Setup steps.", doc_html=BODY, toc_entry_id=None, sort_order=0,
            title="Setup",
        )
        await db.commit()
    async with f() as s:
        return (await s.execute(select(Article))).scalar_one()


async def test_a_source_with_dates_off_stores_none(factory):
    a = await _store(factory, {"llms_section": "CopyStorm", "page_dates": False})
    assert (a.last_updated_at, a.last_updated_source) == (None, None)


async def test_other_sources_keep_their_dates(factory):
    a = await _store(factory, None)
    assert a.last_updated_source == "page_markup"
    assert a.last_updated_at.isoformat().startswith("2026-05-01T03:01:26")
