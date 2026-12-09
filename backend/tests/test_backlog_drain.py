"""Daily backlog drain: queue the image-description and PDF-escalation retries
the UI offers as buttons ("Describe missing images", "Retry escalation")."""
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core.config import settings
from app.models import Article, ArticleImage, DocumentationSource, ExtractionRun, Product, Vendor
from app.models.auth_realm import AuthRealm, RealmStatus
from app.models.extraction_run import RunStatus
from app.services import backlog_drain
from app.services.backlog_drain import drain_backlogs, maybe_drain_backlogs
from tests.db_reset import reset_schema

TEST_DATABASE_URL = settings.database_url.rsplit("/", 1)[0] + "/docextractor_test"
pytestmark = pytest.mark.asyncio

NOW = datetime(2026, 12, 8, 1, 30, tzinfo=timezone.utc)
PENDING_A = [{"start": 3, "end": 4}]
PENDING_B = [{"start": 3, "end": 3}]


@pytest_asyncio.fixture
async def sessions(monkeypatch):
    engine = create_async_engine(TEST_DATABASE_URL, echo=False, poolclass=NullPool)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(reset_schema)
    monkeypatch.setattr(settings, "image_vlm_enabled", True)
    monkeypatch.setattr(settings, "pdf_vlm_escalation_enabled", True)
    monkeypatch.setattr(settings, "backlog_drain_enabled", True)
    monkeypatch.setattr(settings, "backlog_drain_hour_utc", 1)
    monkeypatch.setattr(backlog_drain, "_last_drain_date", None)
    yield factory
    await engine.dispose()


async def _source(db, *, source_type="web", realm_id=None) -> uuid.UUID:
    sfx = uuid.uuid4().hex[:8]
    v = Vendor(name=f"V-{sfx}"); db.add(v); await db.flush()
    p = Product(vendor_id=v.id, name=f"P-{sfx}"); db.add(p); await db.flush()
    s = DocumentationSource(product_id=p.id, name=f"S-{sfx}", base_url=f"http://x/{sfx}",
                            source_type=source_type, auth_realm_id=realm_id)
    db.add(s); await db.commit()
    return s.id


async def _image(db, source_id, *, description=None, is_meaningful=None):
    sfx = uuid.uuid4().hex[:8]
    a = Article(source_id=source_id, title="A", source_url=f"http://x/{sfx}",
                topic_key=f"http://x/{sfx}", content_markdown="# A", content_hash=sfx)
    db.add(a); await db.flush()
    db.add(ArticleImage(article_id=a.id, original_url=f"http://x/{sfx}.png",
                        local_filename="i.png", local_path="/tmp/i.png",
                        description=description, is_meaningful=is_meaningful))
    await db.commit()


async def _run(db, source_id, *, kind="extract", status=RunStatus.COMPLETED,
               pending=None, minutes_ago=60, trigger="manual"):
    r = ExtractionRun(source_id=source_id, kind=kind, status=status, trigger=trigger,
                      escalation_pending=pending, pdf_hash="abc",
                      created_at=NOW - timedelta(minutes=minutes_ago))
    db.add(r); await db.commit()
    return r.id


async def _queued(db, source_id=None):
    q = select(ExtractionRun).where(ExtractionRun.trigger == "maintenance")
    if source_id is not None:
        q = q.where(ExtractionRun.source_id == source_id)
    return (await db.execute(q)).scalars().all()


async def test_undescribed_images_get_an_enrich_run(sessions):
    async with sessions() as db:
        todo = await _source(db)
        await _image(db, todo)                       # unevaluated
        await _image(db, todo, is_meaningful=True)   # meaningful, no description
        done = await _source(db)
        await _image(db, done, description="a chart")
        await _image(db, done, is_meaningful=False)  # judged decorative: never retried

        result = await drain_backlogs(db, NOW)

        runs = await _queued(db)
        assert [(r.source_id, r.kind, r.status) for r in runs] == [(todo, "enrich", RunStatus.PENDING)]
        assert result["enrich"] == 1


async def test_sources_with_a_queued_running_or_paused_run_are_skipped(sessions):
    async with sessions() as db:
        ids = []
        for status in (RunStatus.PENDING, RunStatus.RUNNING, RunStatus.PAUSED):
            sid = await _source(db)
            await _image(db, sid)
            await _run(db, sid, status=status)
            ids.append(sid)

        await drain_backlogs(db, NOW)

        assert await _queued(db) == []


async def test_pdf_escalation_backlog_is_retried_from_the_latest_run(sessions):
    async with sessions() as db:
        sid = await _source(db, source_type="pdf")
        await _run(db, sid, pending=PENDING_A, minutes_ago=120)

        result = await drain_backlogs(db, NOW)

        (run,) = await _queued(db, sid)
        assert (run.kind, run.escalation_pending, run.pdf_hash) == ("escalate", PENDING_A, "abc")
        assert result["escalate"] == 1


async def test_a_newer_clean_run_clears_the_escalation_backlog(sessions):
    async with sessions() as db:
        sid = await _source(db, source_type="pdf")
        await _run(db, sid, pending=PENDING_A, minutes_ago=120)
        await _run(db, sid, pending=None, minutes_ago=60)

        await drain_backlogs(db, NOW)

        assert await _queued(db) == []


async def test_a_retry_that_fixed_nothing_is_not_repeated(sessions):
    # Retrying pages the VLM keeps failing would spend tokens every day.
    async with sessions() as db:
        sid = await _source(db, source_type="pdf")
        await _run(db, sid, pending=PENDING_A, minutes_ago=120)
        await _run(db, sid, kind="escalate", pending=PENDING_A, minutes_ago=60)

        await drain_backlogs(db, NOW)

        assert await _queued(db) == []


async def test_a_retry_that_made_progress_or_crashed_is_tried_again(sessions):
    async with sessions() as db:
        progressed = await _source(db, source_type="pdf")
        await _run(db, progressed, pending=PENDING_A, minutes_ago=120)
        await _run(db, progressed, kind="escalate", pending=PENDING_B, minutes_ago=60)
        crashed = await _source(db, source_type="pdf")
        await _run(db, crashed, pending=PENDING_A, minutes_ago=120)
        await _run(db, crashed, kind="escalate", status=RunStatus.FAILED,
                   pending=PENDING_A, minutes_ago=60)

        await drain_backlogs(db, NOW)

        assert {r.source_id: r.escalation_pending for r in await _queued(db)} == {
            progressed: PENDING_B, crashed: PENDING_A}


async def test_escalation_is_preferred_when_a_source_has_both_backlogs(sessions):
    async with sessions() as db:
        sid = await _source(db, source_type="pdf")
        await _image(db, sid)
        await _run(db, sid, pending=PENDING_A)

        await drain_backlogs(db, NOW)

        assert [r.kind for r in await _queued(db)] == ["escalate"]


async def test_escalation_skips_a_source_whose_login_has_lapsed(sessions):
    async with sessions() as db:
        realm = AuthRealm(name="R", login_domain="x", browserless_profile_name="r",
                          status=RealmStatus.EXPIRED)
        db.add(realm); await db.commit()
        sid = await _source(db, source_type="pdf", realm_id=realm.id)
        await _run(db, sid, pending=PENDING_A)

        await drain_backlogs(db, NOW)

        assert await _queued(db) == []


async def test_disabled_vlm_features_queue_nothing(sessions, monkeypatch):
    monkeypatch.setattr(settings, "image_vlm_enabled", False)
    monkeypatch.setattr(settings, "pdf_vlm_escalation_enabled", False)
    async with sessions() as db:
        await _image(db, await _source(db))
        await _run(db, await _source(db, source_type="pdf"), pending=PENDING_A)

        await drain_backlogs(db, NOW)

        assert await _queued(db) == []


async def test_drain_fires_once_a_day_at_the_configured_hour(sessions):
    async with sessions() as db:
        await _image(db, await _source(db))

        assert await maybe_drain_backlogs(db, NOW.replace(hour=0, minute=59)) is None
        assert await maybe_drain_backlogs(db, NOW) is not None
        assert await maybe_drain_backlogs(db, NOW + timedelta(hours=3)) is None
        assert len(await _queued(db)) == 1


async def test_a_scheduler_restart_does_not_fire_twice_the_same_day(sessions):
    async with sessions() as db:
        sid = await _source(db)
        await _image(db, sid)
        await maybe_drain_backlogs(db, NOW)
        backlog_drain._last_drain_date = None          # process restarted
        for r in await _queued(db):
            r.status = RunStatus.COMPLETED             # the run finished, backlog remains
            # The DB stamps created_at with the real clock; put it on the
            # test's clock, or the outcome depends on today's date.
            r.created_at = NOW + timedelta(minutes=1)
        await db.commit()

        assert await maybe_drain_backlogs(db, NOW + timedelta(hours=1)) is None
        assert len(await _queued(db)) == 1


async def test_drain_runs_again_the_next_day(sessions):
    async with sessions() as db:
        sid = await _source(db)
        await _image(db, sid)
        await maybe_drain_backlogs(db, NOW)
        for r in await _queued(db):
            r.status = RunStatus.COMPLETED
            # On the test's clock, not the DB's real one (this test began failing
            # once the real date passed NOW + 1 day).
            r.created_at = NOW + timedelta(minutes=1)
        await db.commit()

        assert await maybe_drain_backlogs(db, NOW + timedelta(days=1)) is not None
        assert len(await _queued(db)) == 2


async def test_disabled_setting_never_fires(sessions, monkeypatch):
    monkeypatch.setattr(settings, "backlog_drain_enabled", False)
    async with sessions() as db:
        await _image(db, await _source(db))

        assert await maybe_drain_backlogs(db, NOW) is None
        assert await _queued(db) == []


async def test_the_scheduler_tick_drives_the_drain(sessions):
    from app.services.scheduling import tick
    async with sessions() as db:
        await _image(db, await _source(db))
    async with sessions() as db:
        result = await tick(db, now=NOW)
        assert result["backlog_drain"] == {"escalate": 0, "enrich": 1, "skipped_busy": 0}
        assert len(await _queued(db)) == 1


async def test_a_drain_error_does_not_break_the_tick(sessions, monkeypatch):
    from app.services import scheduling

    async def boom(db, now):
        raise RuntimeError("drain broke")
    monkeypatch.setattr(scheduling, "maybe_drain_backlogs", boom)
    async with sessions() as db:
        result = await scheduling.tick(db, now=NOW)
        assert result["backlog_drain"] is None
