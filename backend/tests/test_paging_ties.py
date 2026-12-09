"""Offset-paged lists must return every row exactly once, whatever the page size.

A consumer reported ``GET /sources`` repeating one "Licensing Guide" and never
returning another: the list was ordered by ``name`` alone, three sources share
that name, and ``ORDER BY name LIMIT n OFFSET m`` lets Postgres put tied rows in
any order — a small LIMIT uses a top-N heapsort, a large one a full sort, so two
pages can disagree about which tied row sits on the boundary. Every paged list
therefore ends its ORDER BY on a unique key. Many tied rows are used here
because a handful happen to come back in insertion order and would hide the bug.
"""
import os
import sys
from datetime import datetime, timezone

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core.config import settings
from app.core.database import get_db
from app.main import app
from app.models import Article, ArticleVersion, DocumentationSource, Product, Vendor
from tests.db_reset import reset_schema

TEST_DATABASE_URL = settings.database_url.rsplit("/", 1)[0] + "/docextractor_test"
pytestmark = pytest.mark.asyncio

TIED = 60
PAGE_SIZES = (1, 2, 7, 37, 200)
WHEN = datetime(2026, 12, 9, 1, 0, tzinfo=timezone.utc)


@pytest_asyncio.fixture
async def client():
    engine = create_async_engine(TEST_DATABASE_URL, echo=False, poolclass=NullPool)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(reset_schema)

    async def override_get_db():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c, factory
    app.dependency_overrides.clear()
    await engine.dispose()


async def _read_all(c, path, key, page, params=None):
    ids, skip, total = [], 0, None
    while True:
        r = await c.get(path, params={**(params or {}), "skip": skip, "limit": page})
        assert r.status_code == 200, r.text
        body = r.json()
        total = body["total"]
        rows = body[key]
        ids += [row.get("id") or row.get("version_id") or row.get("article_id") for row in rows]
        skip += page
        if skip >= total:
            return ids, total


async def _assert_each_once(c, path, key, params=None):
    for page in PAGE_SIZES:
        ids, total = await _read_all(c, path, key, page, params)
        assert len(ids) == total, f"limit={page}: {len(ids)} rows for total {total}"
        assert len(set(ids)) == total, f"limit={page}: {total - len(set(ids))} repeated, others never returned"


async def test_sources_sharing_a_name_page_without_repeats(client):
    c, factory = client
    async with factory() as s:
        v = Vendor(name="Quest"); s.add(v); await s.flush()
        p = Product(vendor_id=v.id, name="NetVault"); s.add(p); await s.flush()
        s.add_all([DocumentationSource(product_id=p.id, name="Licensing Guide",
                                       base_url=f"http://x/{i}") for i in range(TIED)])
        await s.commit()
    await _assert_each_once(c, "/api/sources", "sources")


async def test_products_sharing_a_name_page_without_repeats(client):
    c, factory = client
    async with factory() as s:
        vendors = [Vendor(name=f"V{i:03}") for i in range(TIED)]
        s.add_all(vendors); await s.flush()
        s.add_all([Product(vendor_id=v.id, name="Backup") for v in vendors])
        await s.commit()
    await _assert_each_once(c, "/api/products", "products")


async def test_vendors_page_by_a_unique_key(client):
    # Vendor names are unique today, so ties can't occur yet; pin the order anyway.
    c, factory = client
    async with factory() as s:
        s.add_all([Vendor(name=f"V{i:03}") for i in range(TIED)])
        await s.commit()
    await _assert_each_once(c, "/api/vendors", "vendors")


async def test_changelog_entries_sharing_a_timestamp_page_without_repeats(client):
    # One run's reconcile stamps every removal with the same instant.
    c, factory = client
    async with factory() as s:
        v = Vendor(name="Veeam"); s.add(v); await s.flush()
        p = Product(vendor_id=v.id, name="VBR"); s.add(p); await s.flush()
        src = DocumentationSource(product_id=p.id, name="Guide", base_url="http://x/")
        s.add(src); await s.flush()
        s.add_all([Article(source_id=src.id, title=f"Page {i}", source_url=f"http://x/{i}",
                           topic_key=f"k{i}", content_markdown="x", removed_at=WHEN)
                   for i in range(TIED)])
        await s.commit()
        sid = src.id
    await _assert_each_once(c, f"/api/sources/{sid}/changelog", "entries")


async def test_article_versions_sharing_a_timestamp_page_without_repeats(client):
    c, factory = client
    async with factory() as s:
        v = Vendor(name="Veeam"); s.add(v); await s.flush()
        p = Product(vendor_id=v.id, name="VBR"); s.add(p); await s.flush()
        src = DocumentationSource(product_id=p.id, name="Guide", base_url="http://x/")
        s.add(src); await s.flush()
        a = Article(source_id=src.id, title="Page", source_url="http://x/1",
                    topic_key="k", content_markdown="x")
        s.add(a); await s.flush()
        s.add_all([ArticleVersion(article_id=a.id, content_markdown=f"v{i}", extracted_at=WHEN)
                   for i in range(TIED)])
        await s.commit()
        aid = a.id
    await _assert_each_once(c, f"/api/articles/{aid}/versions", "versions")
