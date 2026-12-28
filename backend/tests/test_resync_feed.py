"""One-off: add the feed rows missing for returned and removed pages."""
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
from app.ops.resync_feed import ResyncAborted, announce_removed, announce_returned

TEST_DATABASE_URL = settings.database_url.rsplit("/", 1)[0] + "/docextractor_test"
pytestmark = pytest.mark.asyncio
T = datetime(2026, 7, 1, tzinfo=timezone.utc)

# topic_key -> (removed now?, its feed rows so far)
CORPUS = {
    "live-ok": (False, ["added"]),
    "live-returned": (False, ["added", "removed"]),
    "live-returned-and-told": (False, ["removed", "updated"]),
    "live-before-feed": (False, []),
    "gone-ok": (True, ["added", "removed"]),
    "gone-untold": (True, ["added"]),
    "gone-then-updated": (True, ["removed", "updated"]),
    "gone-before-feed": (True, []),
}


@pytest_asyncio.fixture
async def factory():
    engine = create_async_engine(TEST_DATABASE_URL, echo=False, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(reset_schema)
    f = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with f() as s:
        v = Vendor(name="V"); s.add(v); await s.flush()
        p = Product(vendor_id=v.id, name="P"); s.add(p); await s.flush()
        src = DocumentationSource(product_id=p.id, name="S", base_url="http://d"); s.add(src); await s.flush()
        for key, (removed, changes) in CORPUS.items():
            a = Article(source_id=src.id, title=key, source_url=f"http://d/{key}", topic_key=key,
                        content_markdown="x", content_hash="h", content_changed_at=T,
                        removed_at=T if removed else None)
            s.add(a); await s.flush()
            for c in changes:
                s.add(ContentChange(article_id=a.id, source_id=src.id, change_type=c, topic_key=key))
                await s.flush()
        await s.commit()
    yield f
    await engine.dispose()


async def _new_rows(s, before):
    rows = (await s.execute(select(ContentChange).order_by(ContentChange.id))).scalars().all()
    return [(r.topic_key, r.change_type) for r in rows[before:]]


BEFORE = sum(len(c) for _, c in CORPUS.values())


async def test_announces_only_live_pages_the_feed_calls_removed(factory):
    async with factory() as s:
        assert await announce_returned(s) == 1
        await s.commit()
        assert await _new_rows(s, BEFORE) == [("live-returned", "added")]
        art = (await s.execute(select(Article).where(Article.topic_key == "live-returned"))).scalar_one()
        assert art.content_changed_at > T
        assert await announce_returned(s) == 0      # nothing left on a second pass


async def test_announces_only_removed_pages_the_feed_calls_live(factory):
    async with factory() as s:
        assert await announce_removed(s) == 2
        await s.commit()
        assert sorted(await _new_rows(s, BEFORE)) == [
            ("gone-then-updated", "removed"), ("gone-untold", "removed")]
        assert await announce_removed(s) == 0


async def test_refuses_during_an_active_run(factory):
    async with factory() as s:
        src = (await s.execute(select(DocumentationSource.id))).scalar_one()
        s.add(ExtractionRun(source_id=src, status="RUNNING")); await s.commit()
        for step in (announce_returned, announce_removed):
            with pytest.raises(ResyncAborted):
                await step(s)
