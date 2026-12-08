"""The vendor list carries a per-vendor content summary for the Vendors page:
product and source counts and the most recent extraction across its sources."""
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
from app.models import DocumentationSource, Product, Vendor
from tests.db_reset import reset_schema

TEST_DATABASE_URL = settings.database_url.rsplit("/", 1)[0] + "/docextractor_test"
pytestmark = pytest.mark.asyncio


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


async def test_vendor_list_summarises_products_sources_and_last_extraction(client):
    c, factory = client
    older = datetime(2026, 11, 1, tzinfo=timezone.utc)
    newer = datetime(2026, 12, 6, 9, 30, tzinfo=timezone.utc)
    async with factory() as s:
        veeam = Vendor(name="Veeam"); empty = Vendor(name="Afi.ai")
        s.add_all([veeam, empty]); await s.flush()
        vbr = Product(vendor_id=veeam.id, name="VBR"); vbo = Product(vendor_id=veeam.id, name="VB365")
        s.add_all([vbr, vbo]); await s.flush()
        s.add_all([
            DocumentationSource(product_id=vbr.id, name="User Guide", base_url="http://x/1",
                                last_extracted_at=older),
            DocumentationSource(product_id=vbr.id, name="EM Guide", base_url="http://x/2",
                                last_extracted_at=newer),
            DocumentationSource(product_id=vbo.id, name="Guide", base_url="http://x/3"),
        ])
        await s.commit()

    r = await c.get("/api/vendors", params={"limit": 200})
    assert r.status_code == 200
    rows = {v["name"]: v for v in r.json()["vendors"]}
    assert (rows["Veeam"]["product_count"], rows["Veeam"]["source_count"]) == (2, 3)
    assert rows["Veeam"]["last_extracted_at"].startswith("2026-12-06T09:30")
    assert (rows["Afi.ai"]["product_count"], rows["Afi.ai"]["source_count"],
            rows["Afi.ai"]["last_extracted_at"]) == (0, 0, None)


async def test_clearing_a_website_stores_no_website(client):
    c, factory = client
    async with factory() as s:
        v = Vendor(name="Velero", website="https://velero.io"); s.add(v); await s.commit()
        vid = v.id
    r = await c.patch(f"/api/vendors/{vid}", json={"website": "  "})
    assert r.status_code == 200 and r.json()["website"] is None
