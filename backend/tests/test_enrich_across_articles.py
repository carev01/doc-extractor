"""enrich_run_images overlaps VLM calls across articles, not only within one.

Most articles carry 1–3 images, so describing one article at a time left the
`image_vlm_concurrency` slots mostly empty. Images are gathered over a window of
articles, described together, and applied per article (one 'updated' outbox row
each); a screenshot repeated across articles is described once.
"""
import asyncio
import io
import os
import sys

import pytest
import pytest_asyncio
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core.config import settings
from app.models import Article, DocumentationSource, ExtractionRun, Product, Vendor
from app.models.content_change import ContentChange
from app.models.image import ArticleImage
from app.services.image_describe import ImageDescription as Desc, enrich_run_images
from tests.db_reset import reset_schema

TEST_DATABASE_URL = settings.database_url.rsplit("/", 1)[0] + "/docextractor_test"
pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def factory(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "image_vlm_enabled", True)
    monkeypatch.setattr(settings, "media_dir", str(tmp_path))
    monkeypatch.setattr(settings, "image_vlm_concurrency", 4)
    engine = create_async_engine(TEST_DATABASE_URL, echo=False, poolclass=NullPool)
    f = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(reset_schema)
    yield f
    await engine.dispose()


def _png(seed: int) -> bytes:
    buf = io.BytesIO()
    Image.effect_noise((400 + seed, 300 + seed), 100).convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


async def _seed(factory, images: list[bytes]) -> tuple:
    """One article per image."""
    async with factory() as s:
        v = Vendor(name="V"); s.add(v); await s.flush()
        p = Product(name="P", vendor_id=v.id); s.add(p); await s.flush()
        src = DocumentationSource(name="S", base_url="https://x", product_id=p.id); s.add(src); await s.flush()
        run = ExtractionRun(source_id=src.id, status="running"); s.add(run); await s.flush()
        for n, data in enumerate(images):
            art = Article(source_id=src.id, extraction_run_id=run.id, created_run_id=run.id,
                          title=f"A{n}", source_url=f"https://x/a{n}", topic_key=f"https://x/a{n}",
                          content_markdown="", content_hash=f"h{n}")
            s.add(art); await s.flush()
            art.content_markdown = f"# A{n}\n\n![p](/media/{art.id}/i.png)\n"
            s.add(ArticleImage(article_id=art.id, original_url=f"https://x/{n}.png",
                               local_filename="i.png", local_path=f"/media/{art.id}/i.png"))
            d = os.path.join(settings.media_dir, str(art.id)); os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "i.png"), "wb") as fh:
                fh.write(data)
        await s.commit()
        return src.id, run.id


def _tracking(text="d"):
    state = {"inflight": 0, "peak": 0, "calls": 0}

    async def fake(data, alt, **kw):
        state["calls"] += 1
        state["inflight"] += 1
        state["peak"] = max(state["peak"], state["inflight"])
        await asyncio.sleep(0.05)
        state["inflight"] -= 1
        return Desc(text=text, kind="other")
    return fake, state


async def test_images_of_different_articles_are_described_concurrently(factory):
    src_id, run_id = await _seed(factory, [_png(i) for i in range(6)])
    fake, state = _tracking()

    async with factory() as db:
        assert await enrich_run_images(db, src_id, run_id, describe=fake, max_new=100) == 6

    assert state["peak"] >= 2, f"articles were described one at a time (peak {state['peak']})"
    assert state["peak"] <= 4                     # still bounded by image_vlm_concurrency
    async with factory() as s:
        arts = (await s.execute(select(Article))).scalars().all()
        assert all("> **Figure:** d" in a.content_markdown for a in arts)
        rows = (await s.execute(select(ContentChange).where(
            ContentChange.change_type == "updated"))).scalars().all()
        assert sorted(r.article_id for r in rows) == sorted(a.id for a in arts)


async def test_a_screenshot_repeated_across_articles_is_described_once(factory):
    same = _png(1)
    src_id, run_id = await _seed(factory, [same, same, same])
    fake, state = _tracking()

    async with factory() as db:
        assert await enrich_run_images(db, src_id, run_id, describe=fake, max_new=100) == 3

    assert state["calls"] == 1
    async with factory() as s:
        imgs = (await s.execute(select(ArticleImage))).scalars().all()
        assert [i.description for i in imgs] == ["d", "d", "d"]


async def test_the_budget_still_caps_new_descriptions(factory):
    src_id, run_id = await _seed(factory, [_png(i) for i in range(6)])
    fake, state = _tracking()

    async with factory() as db:
        assert await enrich_run_images(db, src_id, run_id, describe=fake, max_new=2) == 2
    assert state["calls"] == 2


async def test_the_circuit_breaker_still_stops_a_failing_provider(factory, monkeypatch):
    monkeypatch.setattr(settings, "image_vlm_max_consecutive_failures", 3)
    src_id, run_id = await _seed(factory, [_png(i) for i in range(20)])
    calls = 0

    async def failing(data, alt, **kw):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)   # real latency: calls overlap
        return None

    async with factory() as db:
        assert await enrich_run_images(db, src_id, run_id, describe=failing, max_new=100) == 0
    # New calls stop at the cap; only those already in flight can overshoot it.
    assert calls <= 3 + settings.image_vlm_concurrency - 1
    async with factory() as s:
        imgs = (await s.execute(select(ArticleImage))).scalars().all()
        assert all(i.description is None for i in imgs)   # still pending for next run
