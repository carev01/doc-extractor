"""A separate, scale-to-zero worker for image enrichment and PDF escalation.

With ``enrichment_worker_enabled`` the extraction worker stops claiming
``enrich`` / ``escalate`` runs and stops describing images inline at the end of
an extraction; a completed extraction queues a ``followup`` enrich run instead
(same per-run budget as the inline phase had). The enricher deployment claims
only those runs, and the scheduler scales it 0 <-> 1 through the Kubernetes API.
"""
import asyncio
import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core.config import settings
from app.models import Article, ArticleImage, DocumentationSource, ExtractionRun, Product, Vendor
from app.models.extraction_run import RunStatus
from app.services import enricher_scaler
from app.services import firecrawl as fc_mod
from app.services.firecrawl import FirecrawlService
from app.services.profiles.base import TocEntry
from app.services.queue import claim_next_run
import app.worker as worker
from tests.db_reset import reset_schema

TEST_DATABASE_URL = settings.database_url.rsplit("/", 1)[0] + "/docextractor_test"
pytestmark = pytest.mark.asyncio
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


@pytest_asyncio.fixture
async def sessions(monkeypatch):
    monkeypatch.setattr(settings, "enrichment_worker_enabled", True)
    monkeypatch.setattr(settings, "image_vlm_enabled", True)
    engine = create_async_engine(TEST_DATABASE_URL, echo=False, poolclass=NullPool)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(reset_schema)
    yield factory
    await engine.dispose()


async def _source(db, vendor="V", platform="prerendered_toc") -> uuid.UUID:
    v = (await db.execute(select(Vendor).where(Vendor.name == vendor))).scalar_one_or_none()
    if v is None:
        v = Vendor(name=vendor); db.add(v); await db.flush()
    p = Product(vendor_id=v.id, name=f"P-{uuid.uuid4().hex[:6]}"); db.add(p); await db.flush()
    s = DocumentationSource(product_id=p.id, name=f"S-{uuid.uuid4().hex[:6]}",
                            base_url=f"http://x/{uuid.uuid4().hex[:6]}/p0.html", platform=platform)
    db.add(s); await db.commit()
    return s.id


async def _queue(db, sid, kind="extract", status=RunStatus.PENDING, trigger="manual"):
    r = ExtractionRun(source_id=sid, kind=kind, status=status, trigger=trigger)
    db.add(r); await db.commit()
    return r.id


async def _undescribed_image(db, sid):
    a = Article(source_id=sid, title="A", source_url=f"http://x/{uuid.uuid4().hex}",
                topic_key=uuid.uuid4().hex, content_markdown="# A", content_hash="h")
    db.add(a); await db.flush()
    db.add(ArticleImage(article_id=a.id, original_url="http://x/i.png", local_filename="i.png",
                        local_path="/tmp/i.png"))
    await db.commit()


# ── Who claims what ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("kind", ["enrich", "escalate"])
async def test_extraction_lanes_leave_image_runs_to_the_enricher(sessions, kind):
    async with sessions() as db:
        await _queue(db, await _source(db), kind=kind)
    async with sessions() as db:
        assert await claim_next_run(db, "w") is None
        assert await claim_next_run(db, "w", side_lane=True) is None
    async with sessions() as db:
        assert (await claim_next_run(db, "w", enrichment=True)).kind == kind


async def test_the_enricher_takes_no_extractions(sessions):
    async with sessions() as db:
        await _queue(db, await _source(db))
    async with sessions() as db:
        assert await claim_next_run(db, "w", enrichment=True) is None


async def test_image_runs_do_not_make_a_vendor_busy(sessions):
    # An enrich/escalate run never contacts the vendor, so it neither blocks nor
    # is blocked by that vendor's extractions.
    async with sessions() as db:
        await _queue(db, await _source(db, "Veeam"), kind="enrich", status=RunStatus.RUNNING)
        rid = await _queue(db, await _source(db, "Veeam"))
        enrich = await _queue(db, await _source(db, "Arctera"), kind="enrich")
        await _queue(db, await _source(db, "Arctera"), status=RunStatus.RUNNING)
    async with sessions() as db:
        assert (await claim_next_run(db, "w")).id == rid
    async with sessions() as db:
        assert (await claim_next_run(db, "w", enrichment=True)).id == enrich


async def test_without_the_enricher_the_main_lane_keeps_image_runs(sessions, monkeypatch):
    monkeypatch.setattr(settings, "enrichment_worker_enabled", False)
    async with sessions() as db:
        rid = await _queue(db, await _source(db), kind="escalate")
    async with sessions() as db:
        assert (await claim_next_run(db, "w")).id == rid


# ── Follow-up enrichment after an extraction ─────────────────────────────────

def _fake_extract(final_status):
    async def fake(db, source_id, run_id=None):
        run = await db.get(ExtractionRun, run_id)
        run.status = final_status
        await db.commit()
    return fake


async def _extract_once(sessions, final_status=RunStatus.COMPLETED):
    with patch.object(worker.firecrawl_service, "extract_source", new=_fake_extract(final_status)):
        assert await worker.run_one_extraction(sessions, sessions) is True


async def test_a_completed_extraction_queues_a_followup_enrich_run(sessions):
    async with sessions() as db:
        sid = await _source(db)
        await _undescribed_image(db, sid)
        await _queue(db, sid)
    await _extract_once(sessions)
    async with sessions() as db:
        follow = (await db.execute(select(ExtractionRun).where(
            ExtractionRun.kind == "enrich"))).scalar_one()
        assert (follow.status, follow.trigger, follow.source_id) == (RunStatus.PENDING, "followup", sid)


@pytest.mark.parametrize("case", ["no_images", "failed", "paused", "disabled"])
async def test_no_followup_when_there_is_nothing_to_do(sessions, monkeypatch, case):
    if case == "disabled":
        monkeypatch.setattr(settings, "enrichment_worker_enabled", False)
    async with sessions() as db:
        sid = await _source(db)
        if case != "no_images":
            await _undescribed_image(db, sid)
        await _queue(db, sid)
    status = {"failed": RunStatus.FAILED, "paused": RunStatus.PAUSED}.get(case, RunStatus.COMPLETED)
    await _extract_once(sessions, status)
    async with sessions() as db:
        assert (await db.execute(select(ExtractionRun).where(
            ExtractionRun.kind == "enrich"))).first() is None


@pytest.mark.parametrize("trigger,budget", [("followup", None), ("manual", 10**9), ("maintenance", 10**9)])
async def test_a_followup_run_keeps_the_inline_per_run_budget(sessions, monkeypatch, trigger, budget):
    # Inline enrichment was capped at image_vlm_max_per_run new descriptions per
    # extraction (cost control); moving it to its own run must not lift that.
    async with sessions() as db:
        sid = await _source(db)
        rid = await _queue(db, sid, kind="enrich", status=RunStatus.RUNNING, trigger=trigger)
    seen = {}

    async def fake_enrich(db, source_id, run_id, *, describe=None, max_new=None):
        seen["max_new"] = max_new
        return 0
    monkeypatch.setattr(fc_mod.image_describe, "enrich_run_images", fake_enrich)
    async with sessions() as db:
        await FirecrawlService().enrich_source_run(db, sid, rid)
    assert seen["max_new"] == budget


class _Stub:
    name = "stub"
    content_engine = "raw_http"
    render_engine = None

    def content_config(self):
        return {}

    async def build_toc(self, root_url, scraper):
        return [TocEntry(title="P0", url=root_url, level=0)]


@pytest.mark.parametrize("enabled", [True, False])
async def test_extraction_describes_images_inline_only_without_the_enricher(
        sessions, monkeypatch, enabled):
    monkeypatch.setattr(settings, "enrichment_worker_enabled", enabled)
    async with sessions() as db:
        sid = await _source(db)
        rid = await _queue(db, sid)
    svc = FirecrawlService()
    monkeypatch.setattr(fc_mod, "async_session", sessions)
    calls = []

    async def available():
        return True

    async def resolve(source, auth_cookies=None):
        return _Stub()

    async def no_scrape(*a, **kw):
        return None

    async def fake_enrich(db, source_id, run_id, **kw):
        calls.append(source_id)
        return 0
    monkeypatch.setattr(svc, "_check_available", available)
    monkeypatch.setattr(svc, "_resolve_profile", resolve)
    monkeypatch.setattr(svc, "_scrape_via_raw_http", no_scrape)
    monkeypatch.setattr(fc_mod.image_describe, "enrich_run_images", fake_enrich)
    async with sessions() as db:
        await svc.extract_source(db, sid, run_id=rid)
    assert calls == ([] if enabled else [sid])


# ── The worker's role ────────────────────────────────────────────────────────

def test_the_enrichment_role_runs_one_image_lane_and_nothing_else():
    assert [name for name, *_ in worker._lanes("enrichment")] == ["enrichment"]
    assert "enrichment" not in [name for name, *_ in worker._lanes("extraction")]


# ── Scaling the enricher 0 <-> 1 ─────────────────────────────────────────────

class _FakeKube:
    def __init__(self, replicas):
        self.replicas = replicas
        self.patches = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer tok"
        assert request.url.path == "/apis/apps/v1/namespaces/ns/deployments/enricher/scale"
        if request.method == "PATCH":
            body = json.loads(request.content)
            self.patches.append(body["spec"]["replicas"])
            self.replicas = body["spec"]["replicas"]
        return httpx.Response(200, json={"spec": {"replicas": self.replicas}})


@pytest.fixture
def kube(tmp_path, monkeypatch):
    (tmp_path / "token").write_text("tok")
    (tmp_path / "namespace").write_text("ns")
    monkeypatch.setattr(settings, "kube_sa_dir", str(tmp_path))
    monkeypatch.setattr(settings, "enrichment_deployment", "enricher")
    monkeypatch.setattr(settings, "enrichment_scale_down_idle_minutes", 10)
    monkeypatch.setattr(enricher_scaler, "_last_busy_at", None)

    def make(replicas):
        fake = _FakeKube(replicas)
        monkeypatch.setattr(enricher_scaler, "_transport", lambda: httpx.MockTransport(fake.handler))
        return fake
    return make


async def test_pending_image_work_scales_the_enricher_up(sessions, kube):
    fake = kube(0)
    async with sessions() as db:
        await _queue(db, await _source(db), kind="enrich")
        assert await enricher_scaler.scale_enricher(db, NOW) == 1
    assert fake.patches == [1]


async def test_an_idle_enricher_scales_down_only_after_the_grace_period(sessions, kube):
    fake = kube(1)
    async with sessions() as db:
        sid = await _source(db)
        rid = await _queue(db, sid, kind="enrich", status=RunStatus.RUNNING)
        await enricher_scaler.scale_enricher(db, NOW)              # busy: stays up
        (await db.get(ExtractionRun, rid)).status = RunStatus.COMPLETED
        await db.commit()
        await enricher_scaler.scale_enricher(db, NOW + timedelta(minutes=9))
        assert fake.patches == []                                  # within grace
        await enricher_scaler.scale_enricher(db, NOW + timedelta(minutes=11))
    assert fake.patches == [0]


async def test_a_restart_waits_out_the_grace_period_before_scaling_down(sessions, kube):
    # No memory of when work last ran: count from now, never kill straight away.
    fake = kube(1)
    async with sessions() as db:
        await enricher_scaler.scale_enricher(db, NOW)
        assert fake.patches == []
        await enricher_scaler.scale_enricher(db, NOW + timedelta(minutes=11))
    assert fake.patches == [0]


async def test_queued_extractions_alone_do_not_wake_the_enricher(sessions, kube):
    fake = kube(0)
    async with sessions() as db:
        await _queue(db, await _source(db))
        await enricher_scaler.scale_enricher(db, NOW)
    assert fake.patches == []


async def test_scaling_is_off_without_a_deployment_name(sessions, kube, monkeypatch):
    fake = kube(0)
    monkeypatch.setattr(settings, "enrichment_deployment", "")
    async with sessions() as db:
        await _queue(db, await _source(db), kind="enrich")
        assert await enricher_scaler.scale_enricher(db, NOW) is None
    assert fake.patches == []


async def test_a_kubernetes_error_is_logged_not_raised(sessions, kube, monkeypatch, caplog):
    kube(0)
    monkeypatch.setattr(enricher_scaler, "_transport",
                        lambda: httpx.MockTransport(lambda r: httpx.Response(403, json={})))
    async with sessions() as db:
        await _queue(db, await _source(db), kind="enrich")
        assert await enricher_scaler.scale_enricher(db, NOW) is None
    assert "Could not scale" in caplog.text
