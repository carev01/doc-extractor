"""A source the vendor skipped in a new release stays on the release it is at.

Vendors often re-publish only some guides in a minor release: NetBackup
11.2.0.1's landing lists 33 guides and no Kubernetes guide, which stayed at
11.2.0. A bump must hold such a source (``held_version``) instead of pointing
it at a release it doesn't exist in, and move it forward once the vendor
publishes it there.
"""
import asyncio
import os
import sys
import types
import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import app.routes.products as products
from app.core.config import settings
from app.core.database import get_db
from app.main import app
from app.models import DocumentationSource, ExtractionRun, Product, Vendor
from app.services import version_hold
from app.services.profiles.base import NotPublished
from app.services.profiles.collapsible_sidebar import PROFILE as ZDOCS
from app.services.versioning import derive_topic_key
from tests.db_reset import reset_schema

TMPL = "https://docs.cohesity.com/docs/netbackup/{version}/150157643-{rev}-0"
HELD_URL = "https://docs.cohesity.com/docs/netbackup/11.2.0/150157643-170000001-0"


def _zdocs(base_url=HELD_URL, held=None):
    return types.SimpleNamespace(
        id=uuid.uuid4(), name="Kubernetes Guide", url_template=TMPL,
        base_url=base_url, platform="collapsible_sidebar", held_version=held,
    )


def _resolver(monkeypatch, answer):
    """Stub the zDocs lookup: a build id, None (can't tell), or NotPublished."""
    seen = []

    async def fake(self, template, version, scraper):
        seen.append(version)
        if answer is NotPublished:
            raise NotPublished("not listed")
        return answer(version) if callable(answer) else answer

    monkeypatch.setattr(ZDOCS, "resolve_revision", types.MethodType(fake, ZDOCS))
    return seen


def _plan(source, target, current):
    return asyncio.run(products._plan_bump([source], target, current))[0]


# ── Planning ────────────────────────────────────────────────────────────────

def test_a_guide_missing_from_the_new_release_is_held_where_it_is(monkeypatch):
    _resolver(monkeypatch, NotPublished)
    entry = _plan(_zdocs(), "11.2.0.1", "11.2.0")
    assert entry["status"] == "held"
    assert entry["held_version"] == "11.2.0"
    assert entry["resolved_url"] == HELD_URL  # untouched


def test_a_failed_lookup_still_blocks_rather_than_holding(monkeypatch):
    # Holding on a guess would quietly stop the source following its product.
    _resolver(monkeypatch, None)
    entry = _plan(_zdocs(), "11.2.0.1", "11.2.0")
    assert entry["status"] == "unresolved"
    assert entry["held_version"] is None


def test_a_held_source_is_planned_from_its_own_release(monkeypatch):
    # Product at 11.2.0.1, guide held at 11.2.0; the next bump finds it in 11.3.
    seen = _resolver(monkeypatch, "175000000")
    entry = _plan(_zdocs(held="11.2.0"), "11.3", "11.2.0.1")
    assert seen == ["11.3"]
    assert entry["status"] == "resolved"
    assert entry["resolved_url"] == (
        "https://docs.cohesity.com/docs/netbackup/11.3/150157643-175000000-0"
    )


def test_an_unresolved_held_source_carries_the_token_of_its_own_release(monkeypatch):
    # The carried build id is read at the release the URL is at (11.2.0), not at
    # the product's (11.2.0.1) — which wouldn't match the URL at all.
    _resolver(monkeypatch, None)
    entry = _plan(_zdocs(held="11.2.0"), "11.3", "11.2.0.1")
    assert entry["status"] == "unresolved"
    assert "170000001" in entry["resolved_url"] and "/11.3/" in entry["resolved_url"]


def _plain(base="https://docs.example.com/10.0/guide.htm"):
    return types.SimpleNamespace(
        id=uuid.uuid4(), name="Guide", url_template="https://docs.example.com/{version}/guide.htm",
        base_url=base, platform="generic", held_version=None,
    )


def _probe(monkeypatch, answer):
    async def fake(url, user_agent=None):
        return answer
    monkeypatch.setattr(version_hold, "probe_url", fake)


def test_a_version_only_url_that_404s_is_held(monkeypatch):
    _probe(monkeypatch, False)
    entry = _plan(_plain(), "11.0", "10.0")
    assert entry["status"] == "held" and entry["held_version"] == "10.0"
    assert entry["resolved_url"] == "https://docs.example.com/10.0/guide.htm"


@pytest.mark.parametrize("answer", [True, None])
def test_a_version_only_url_moves_unless_it_is_definitely_gone(monkeypatch, answer):
    # A 403 from an edge or a timeout is not "gone": keep today's substitution.
    _probe(monkeypatch, answer)
    entry = _plan(_plain(), "11.0", "10.0")
    assert entry["status"] == "ok"
    assert entry["resolved_url"] == "https://docs.example.com/11.0/guide.htm"


def test_article_keys_do_not_change_when_a_held_source_moves_forward():
    held = derive_topic_key(
        "https://docs.cohesity.com/docs/netbackup/11.2.0/150157643-170000001-0/v42-170000001",
        TMPL, version_hold.working_version(_zdocs(held="11.2.0"), "11.2.0.1"),
    )
    moved = derive_topic_key(
        "https://docs.cohesity.com/docs/netbackup/11.3/150157643-175000000-0/v42-175000000",
        TMPL, "11.3",
    )
    assert held == moved and "11.2" not in held


# ── The bump route and the run-start catch-up (DB) ──────────────────────────

TEST_DATABASE_URL = settings.database_url.rsplit("/", 1)[0] + "/docextractor_test"


@pytest_asyncio.fixture
async def factory():
    engine = create_async_engine(TEST_DATABASE_URL, echo=False, poolclass=NullPool)
    f = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(reset_schema)

    async def override_get_db():
        async with f() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    yield f
    app.dependency_overrides.clear()
    await engine.dispose()


async def _seed(f):
    async with f() as s:
        v = Vendor(name="HoldCo"); s.add(v); await s.flush()
        p = Product(vendor_id=v.id, name="Suite", version="10.0"); s.add(p); await s.flush()
        kept = DocumentationSource(
            product_id=p.id, name="Skipped Guide",
            base_url="https://docs.example.com/10.0/skipped.htm",
            url_template="https://docs.example.com/{version}/skipped.htm",
        )
        moved = DocumentationSource(
            product_id=p.id, name="Republished Guide",
            base_url="https://docs.example.com/10.0/main.htm",
            url_template="https://docs.example.com/{version}/main.htm",
        )
        s.add_all([kept, moved]); await s.commit()
        return p.id, kept.id, moved.id


@pytest.mark.asyncio
async def test_a_bump_holds_the_skipped_guide_and_moves_the_rest(factory, monkeypatch):
    async def probe(url, user_agent=None):
        return "skipped" not in url  # only the skipped guide 404s at 11.0
    monkeypatch.setattr(version_hold, "probe_url", probe)
    pid, kept_id, moved_id = await _seed(factory)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(f"/api/products/{pid}/versions/bump", json={"version": "11.0"})
    assert r.status_code == 200, r.text
    assert len(r.json()["runs"]) == 1  # nothing to re-extract for the held guide

    async with factory() as s:
        kept = await s.get(DocumentationSource, kept_id)
        moved = await s.get(DocumentationSource, moved_id)
        assert (kept.held_version, kept.base_url) == ("10.0", "https://docs.example.com/10.0/skipped.htm")
        assert (moved.held_version, moved.base_url) == (None, "https://docs.example.com/11.0/main.htm")
        runs = (await s.execute(select(ExtractionRun.source_id))).scalars().all()
        assert runs == [moved_id]
        assert (await s.get(Product, pid)).version == "11.0"

    # Next release: the skipped guide is back — it moves and the hold clears.
    monkeypatch.setattr(version_hold, "probe_url", lambda url, user_agent=None: _true())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(f"/api/products/{pid}/versions/bump", json={"version": "12.0"})
    assert r.status_code == 200, r.text
    async with factory() as s:
        kept = await s.get(DocumentationSource, kept_id)
        assert (kept.held_version, kept.base_url) == (None, "https://docs.example.com/12.0/skipped.htm")


async def _true():
    return True


@pytest.mark.asyncio
@pytest.mark.parametrize("published, expected", [
    (True, ("11.0", None, "https://docs.example.com/11.0/skipped.htm")),
    (False, ("10.0", "10.0", "https://docs.example.com/10.0/skipped.htm")),
])
async def test_a_run_moves_a_held_source_once_the_vendor_publishes_it(
    factory, monkeypatch, published, expected,
):
    async def probe(url, user_agent=None):
        return published
    monkeypatch.setattr(version_hold, "probe_url", probe)
    pid, kept_id, _ = await _seed(factory)
    async with factory() as s:
        (await s.get(Product, pid)).version = "11.0"
        (await s.get(DocumentationSource, kept_id)).held_version = "10.0"
        await s.commit()
    async with factory() as s:
        src = await s.get(DocumentationSource, kept_id)
        version = await version_hold.catch_up(s, src, "11.0", None, scraper=None)
    async with factory() as s:
        src = await s.get(DocumentationSource, kept_id)
        assert (version, src.held_version, src.base_url) == expected


@pytest.mark.asyncio
async def test_an_unheld_source_needs_no_lookup_at_run_start(monkeypatch):
    async def probe(url, user_agent=None):
        raise AssertionError("no probe for a source that follows its product")
    monkeypatch.setattr(version_hold, "probe_url", probe)
    src = types.SimpleNamespace(held_version=None, url_template="x/{version}", name="s")
    assert await version_hold.catch_up(None, src, "11.0", None, None) == "11.0"
