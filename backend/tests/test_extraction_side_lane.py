"""A second extraction lane for sources that never touch Firecrawl/Browserless.

The worker ran one extraction at a time, so a slow-paced source (Arctera's 429
limit, 12 s a page) or a big one (Veeam, ~7 h a firing) held every other source.
A side lane runs beside the main one, but only for sources whose profile is
browser-free (plain HTTP for TOC and content), with no login realm (logins go
through Browserless), plus public PDFs — but never two PDF conversions at once
(docling memory). No two runs of one vendor ever run at once, so a vendor never
sees a doubled request rate.
"""
import asyncio
import logging
import os
import sys
import uuid
from unittest.mock import patch

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core.config import settings
from app.models import DocumentationSource, ExtractionRun, Product, Vendor
from app.models.auth_realm import AuthRealm, RealmStatus
from app.models.extraction_run import RunStatus
from app.services.profiles import registry
from app.services.queue import claim_next_run
import app.worker as worker
from tests.db_reset import reset_schema

TEST_DATABASE_URL = settings.database_url.rsplit("/", 1)[0] + "/docextractor_test"
pytestmark = pytest.mark.asyncio

BROWSER_FREE = {
    "aem_guides", "doc_display", "docfx", "document360", "fern", "gitbook_llms", "grouped_nav", "helpjuice",
    "sidebar_fragment",
    "edition_matrix",
    "children_endpoint_tree",
    "intercom_docs", "json_toc", "mindtouch", "oxygen_webhelp", "prerendered_toc",
    "sidebar_menu", "sphinx", "zendesk", "zoho_desk", "zoomin",
}


@pytest_asyncio.fixture
async def sessions():
    engine = create_async_engine(TEST_DATABASE_URL, echo=False, poolclass=NullPool)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(reset_schema)
    yield factory
    await engine.dispose()


async def _source(db, vendor: str, *, platform="prerendered_toc", source_type="web",
                  realm=False) -> uuid.UUID:
    v = (await db.execute(select(Vendor).where(Vendor.name == vendor))).scalar_one_or_none()
    if v is None:
        v = Vendor(name=vendor); db.add(v); await db.flush()
    p = Product(vendor_id=v.id, name=f"P-{uuid.uuid4().hex[:6]}"); db.add(p); await db.flush()
    realm_id = None
    if realm:
        r = AuthRealm(name=f"R-{uuid.uuid4().hex[:6]}", login_domain="x",
                      browserless_profile_name="r", status=RealmStatus.ACTIVE)
        db.add(r); await db.flush()
        realm_id = r.id
    s = DocumentationSource(product_id=p.id, name=f"S-{uuid.uuid4().hex[:6]}",
                            base_url=f"http://x/{uuid.uuid4().hex[:6]}", platform=platform,
                            source_type=source_type, auth_realm_id=realm_id)
    db.add(s); await db.commit()
    return s.id


async def _queue(db, sid, *, kind="extract", status=RunStatus.PENDING) -> uuid.UUID:
    r = ExtractionRun(source_id=sid, status=status, kind=kind)
    db.add(r); await db.commit()
    return r.id


def test_browser_free_profiles_are_exactly_the_audited_ones():
    # A profile joins the side lane only by declaring browser_free; mkdocs, for
    # one, builds its TOC through a Firecrawl render and must stay out.
    assert set(registry.browser_free_platforms()) == BROWSER_FREE


async def test_side_lane_skips_ahead_to_a_browser_free_source(sessions):
    async with sessions() as db:
        rendered = await _queue(db, await _source(db, "Commvault", platform="lazy_tree"))
        plain = await _queue(db, await _source(db, "Veeam"))
    async with sessions() as db:
        assert (await claim_next_run(db, "w", side_lane=True)).id == plain
    async with sessions() as db:
        assert (await claim_next_run(db, "w")).id == rendered   # main lane: anything


@pytest.mark.parametrize("kw,kind", [
    ({"realm": True}, "extract"),                 # logins go through Browserless
    ({"source_type": "pdf", "realm": True}, "extract"),  # login-walled PDF
    ({"source_type": "pdf", "platform": "manual_page_pdf"}, "extract"),  # {rev} via Browserless
    ({"platform": None}, "extract"),              # unknown → detection renders the root
    ({"platform": "mkdocs"}, "extract"),          # not browser-free
    ({}, "escalate"),                             # docling VLM pipeline
])
async def test_side_lane_leaves_the_rest_to_the_main_lane(sessions, kw, kind):
    async with sessions() as db:
        await _queue(db, await _source(db, "V", **kw), kind=kind)
    async with sessions() as db:
        assert await claim_next_run(db, "w", side_lane=True) is None
    async with sessions() as db:
        assert await claim_next_run(db, "w") is not None


async def test_side_lane_takes_enrich_runs(sessions):
    async with sessions() as db:
        rid = await _queue(db, await _source(db, "V"), kind="enrich")
    async with sessions() as db:
        assert (await claim_next_run(db, "w", side_lane=True)).id == rid


@pytest.mark.parametrize("side_lane", [False, True])
async def test_no_lane_starts_a_second_run_of_a_busy_vendor(sessions, side_lane):
    async with sessions() as db:
        await _queue(db, await _source(db, "Veeam"), status=RunStatus.RUNNING)
        await _queue(db, await _source(db, "Veeam"))
        other = await _queue(db, await _source(db, "Zerto", platform="zoomin"))
    async with sessions() as db:
        assert (await claim_next_run(db, "w", side_lane=side_lane)).id == other
    async with sessions() as db:
        assert await claim_next_run(db, "w", side_lane=side_lane) is None


async def _two_lanes(sessions, fake):
    with patch.object(worker.firecrawl_service, "extract_source", new=fake):
        return await asyncio.gather(
            worker.run_one_extraction(sessions, sessions),
            worker.run_one_extraction(sessions, sessions, side_lane=True),
        )


async def test_two_lanes_run_two_vendors_at_once(sessions):
    async with sessions() as db:
        await _queue(db, await _source(db, "Veeam"))
        await _queue(db, await _source(db, "Arctera", platform="aem_guides"))
    inflight = peak = 0

    async def fake(db, source_id, run_id=None):
        nonlocal inflight, peak
        inflight += 1; peak = max(peak, inflight)
        await asyncio.sleep(1.0)   # longer than a claim (~0.2 s with a fresh connection)
        inflight -= 1

    assert await _two_lanes(sessions, fake) == [True, True]
    assert peak == 2


async def test_two_lanes_never_claim_one_vendor_twice_in_a_race(sessions):
    async with sessions() as db:
        await _queue(db, await _source(db, "Veeam"))
        await _queue(db, await _source(db, "Veeam"))

    async def fake(db, source_id, run_id=None):
        await asyncio.sleep(0.2)

    assert sorted(await _two_lanes(sessions, fake)) == [False, True]


async def test_each_runs_log_holds_only_its_own_lines(sessions):
    async with sessions() as db:
        a = await _source(db, "Veeam")
        b = await _source(db, "Arctera", platform="aem_guides")
        await _queue(db, a); await _queue(db, b)
    log = logging.getLogger("app.services.firecrawl")

    async def fake(db, source_id, run_id=None):
        for i in range(3):
            log.warning("line-%s-%d", source_id, i)
            await asyncio.to_thread(log.warning, "thread-%s-%d", source_id, i)
            await asyncio.sleep(0.4)   # both runs logging at once (a claim is ~0.2 s)

    await _two_lanes(sessions, fake)
    async with sessions() as db:
        runs = (await db.execute(select(ExtractionRun))).scalars().all()
    for r in runs:
        mine, theirs = str(r.source_id), str(b if r.source_id == a else a)
        assert f"line-{mine}-2" in r.log_text and f"thread-{mine}-2" in r.log_text
        assert theirs not in r.log_text


async def test_one_lane_setting_keeps_the_old_single_lane(monkeypatch):
    monkeypatch.setattr(settings, "pdf_prefetch_enabled", False)
    monkeypatch.setattr(settings, "worker_extraction_lanes", 1)
    assert [name for name, *_ in worker._lanes()] == ["extraction", "export"]
    monkeypatch.setattr(settings, "worker_extraction_lanes", 2)
    assert [name for name, *_ in worker._lanes()] == ["extraction", "extraction-side", "export"]


async def test_the_pdf_prefetch_lane_runs_beside_the_others(monkeypatch):
    monkeypatch.setattr(settings, "worker_extraction_lanes", 2)
    monkeypatch.setattr(settings, "pdf_prefetch_enabled", True)
    assert [name for name, *_ in worker._lanes()] == [
        "extraction", "extraction-side", "export", "pdf-prefetch"]
    assert [name for name, *_ in worker._lanes("enrichment")] == ["enrichment"]


# ── The main lane leaves side-lane work to the side lane ─────────────────────
# An Arctera version bump (browser-free) queued before two new Cohesity sources
# (unknown platform: detection renders) kept the main lane on Arctera while the
# side lane — barred from Arctera by the vendor rule — sat idle and Cohesity
# waited. The main lane now takes the oldest run only it can handle first.

async def test_main_lane_takes_its_own_work_before_older_side_lane_work(sessions):
    async with sessions() as db:
        await _queue(db, await _source(db, "Arctera", platform="aem_guides"))
        cohesity = await _queue(db, await _source(db, "Cohesity", platform=None))
    async with sessions() as db:
        assert (await claim_next_run(db, "w")).id == cohesity


async def test_main_lane_falls_back_to_side_lane_work_when_it_has_none(sessions):
    async with sessions() as db:
        arctera = await _queue(db, await _source(db, "Arctera", platform="aem_guides"))
    async with sessions() as db:
        assert (await claim_next_run(db, "w")).id == arctera


async def test_with_one_lane_the_queue_stays_first_come_first_served(sessions, monkeypatch):
    monkeypatch.setattr(settings, "worker_extraction_lanes", 1)
    async with sessions() as db:
        arctera = await _queue(db, await _source(db, "Arctera", platform="aem_guides"))
        await _queue(db, await _source(db, "Cohesity", platform=None))
    async with sessions() as db:
        assert (await claim_next_run(db, "w")).id == arctera


# ── PDFs on the side lane, one conversion at a time ──────────────────────────
# Quest's and HYCU's PDF sources waited hours behind a 32-guide Cohesity bump
# (browser TOC, main lane only) while the side lane idled: PDFs were barred from
# it outright. A public PDF needs no browser, so it may run on either lane; only
# two conversions at once are ruled out, being the worker's memory peak.

async def test_side_lane_takes_a_public_pdf_while_the_main_lane_renders(sessions):
    async with sessions() as db:
        await _queue(db, await _source(db, "Cohesity", platform="collapsible_sidebar"),
                     status=RunStatus.RUNNING)
        await _queue(db, await _source(db, "Cohesity", platform="collapsible_sidebar"))
        pdf = await _queue(db, await _source(db, "Quest", platform=None, source_type="pdf"))
    async with sessions() as db:
        assert (await claim_next_run(db, "w", side_lane=True)).id == pdf


@pytest.mark.parametrize("side_lane", [False, True])
async def test_no_lane_starts_a_second_pdf_conversion(sessions, side_lane):
    async with sessions() as db:
        await _queue(db, await _source(db, "HYCU", platform=None, source_type="pdf"),
                     status=RunStatus.RUNNING)
        await _queue(db, await _source(db, "Quest", platform=None, source_type="pdf"))
    async with sessions() as db:
        assert await claim_next_run(db, "w", side_lane=side_lane) is None


async def test_the_main_lane_skips_a_pdf_for_other_work_while_one_converts(sessions):
    async with sessions() as db:
        await _queue(db, await _source(db, "HYCU", platform=None, source_type="pdf"),
                     status=RunStatus.RUNNING)
        await _queue(db, await _source(db, "Quest", platform=None, source_type="pdf"))
        web = await _queue(db, await _source(db, "Cohesity", platform="collapsible_sidebar"))
    async with sessions() as db:
        assert (await claim_next_run(db, "w")).id == web


async def test_a_running_image_run_on_a_pdf_does_not_block_conversions(sessions, monkeypatch):
    # With an enrichment worker, escalate runs live in another pod: they don't
    # share this worker's memory and must not hold its PDFs back.
    monkeypatch.setattr(settings, "enrichment_worker_enabled", True)
    async with sessions() as db:
        await _queue(db, await _source(db, "HYCU", platform=None, source_type="pdf"),
                     kind="escalate", status=RunStatus.RUNNING)
        pdf = await _queue(db, await _source(db, "Quest", platform=None, source_type="pdf"))
    async with sessions() as db:
        assert (await claim_next_run(db, "w", side_lane=True)).id == pdf


async def test_the_main_lane_leaves_a_public_pdf_to_the_side_lane(sessions):
    # The PDF is older, but the main lane takes the browser work only it can do.
    async with sessions() as db:
        await _queue(db, await _source(db, "Quest", platform=None, source_type="pdf"))
        cohesity = await _queue(db, await _source(db, "Cohesity", platform="collapsible_sidebar"))
    async with sessions() as db:
        assert (await claim_next_run(db, "w")).id == cohesity
