"""One-off: convert the LaTeX tables earlier VLM page escalations stored."""
import os
import sys
from datetime import datetime, timezone

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core.config import settings
from tests.db_reset import reset_schema
from app.models import Article, DocumentationSource, ExtractionRun, Product, Vendor
from app.models.content_change import ContentChange
from app.ops.fix_latex_tables import FixAborted, fix

TEST_DATABASE_URL = settings.database_url.rsplit("/", 1)[0] + "/docextractor_test"
pytestmark = pytest.mark.asyncio
T = datetime(2026, 7, 1, tzinfo=timezone.utc)
LATEX = "Intro\n\n" r"\begin{tabular}{|l|l|} \hline A &amp; B \ \hline 1 &amp; 2 \ \hline \end{tabular}"


@pytest_asyncio.fixture
async def factory():
    engine = create_async_engine(TEST_DATABASE_URL, echo=False, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(reset_schema)
    yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await engine.dispose()


@pytest_asyncio.fixture
async def corpus(factory):
    async with factory() as s:
        v = Vendor(name="V"); s.add(v); await s.flush()
        p = Product(vendor_id=v.id, name="P"); s.add(p); await s.flush()
        pdf = DocumentationSource(product_id=p.id, name="G", base_url="http://d/g.pdf", source_type="pdf")
        web = DocumentationSource(product_id=p.id, name="W", base_url="http://d/w")
        s.add_all([pdf, web]); await s.flush()

        def art(src, key, md, removed=False):
            return Article(source_id=src, title=key, source_url=f"http://d/{key}", topic_key=key,
                           content_markdown=md, content_hash="h", content_changed_at=T,
                           removed_at=T if removed else None)
        s.add_all([art(pdf.id, "a", LATEX), art(pdf.id, "b", "plain"),
                   art(pdf.id, "gone", LATEX, removed=True), art(web.id, "w", LATEX)])
        await s.commit()
        return pdf.id, web.id


async def test_rewrites_live_pdf_articles_and_records_an_update(factory, corpus):
    pdf_id, _ = corpus
    async with factory() as s:
        n, left = await fix(s)
        await s.commit()
    assert (n, left) == (1, 0)
    async with factory() as s:
        rows = {a.topic_key: a for a in (await s.execute(select(Article))).scalars()}
        changes = (await s.execute(select(ContentChange))).scalars().all()
    assert rows["a"].content_markdown == "Intro\n\n| A | B |\n| --- | --- |\n| 1 | 2 |"
    assert rows["a"].content_hash == "h"                 # raw fingerprint untouched
    assert rows["a"].content_changed_at > T
    assert rows["gone"].content_markdown == LATEX        # removed rows left alone
    assert rows["w"].content_markdown == LATEX           # only PDF sources
    assert [(c.change_type, c.source_id) for c in changes] == [("updated", pdf_id)]


async def test_refuses_during_an_active_run(factory, corpus):
    pdf_id, _ = corpus
    async with factory() as s:
        s.add(ExtractionRun(source_id=pdf_id, status="RUNNING")); await s.commit()
    async with factory() as s:
        with pytest.raises(FixAborted):
            await fix(s)
