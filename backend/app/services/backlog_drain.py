"""Daily backlog drain: queue the image work that otherwise waits for a click.

Two backlogs outlive the run that created them and are drained only by hand in
the UI: images with no description ("Describe missing images", a kind="enrich"
run) and PDF pages whose VLM re-conversion failed ("Retry escalation", a
kind="escalate" run). Once a day the scheduler queues those runs for every
source that has such a backlog. They go through the ordinary single-worker queue,
so they never run beside an extraction or add load on Firecrawl/Browserless.

Skips, per source: a run already queued/running/paused (one run per source; a
paused run may be waiting days for a cookie), the VLM feature switched off, and
for escalation a login that has lapsed (the retry resolves the realm's session
before it starts). A source with both backlogs gets the escalation: it rewrites
PDF sections, and the next day's drain picks up what's left to describe.

Cost guard: a retry that finished with exactly the pages it was handed still
failing made no progress, so it is not repeated until something changes (a new
extraction, or a manual retry that moves the list). Retrying a page the VLM
keeps failing would otherwise spend tokens every day for nothing. A retry that
*failed* (crashed, outage) is retried — it spent no tokens on pages.
"""
from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, time, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.article import Article
from app.models.auth_realm import AuthRealm, RealmStatus
from app.models.extraction_run import ExtractionRun, RunStatus
from app.models.image import ArticleImage
from app.models.source import DocumentationSource
from app.services.bulk_extract import realm_blocks_extraction
from app.services.queue import ActiveRunExists, enqueue_run

logger = logging.getLogger(__name__)

TRIGGER = "maintenance"
_BUSY = (RunStatus.PENDING, RunStatus.RUNNING, RunStatus.PAUSED)

# The date the drain last fired in this process. A restart forgets it, so the
# gate also checks the DB for a maintenance run queued since today's slot.
_last_drain_date: date | None = None


def _slot(now: datetime) -> datetime:
    return datetime.combine(now.date(), time(settings.backlog_drain_hour_utc), tzinfo=timezone.utc)


async def maybe_drain_backlogs(db: AsyncSession, now: datetime | None = None) -> dict | None:
    """Drain once per UTC day, at or after ``backlog_drain_hour_utc``. Returns
    the drain result when it fired, else None."""
    global _last_drain_date
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if not settings.backlog_drain_enabled or now < _slot(now) or _last_drain_date == now.date():
        return None
    already = (await db.execute(
        select(func.count()).select_from(ExtractionRun).where(
            ExtractionRun.trigger == TRIGGER, ExtractionRun.created_at >= _slot(now))
    )).scalar()
    _last_drain_date = now.date()
    if already:
        return None
    result = await drain_backlogs(db, now)
    logger.info("Daily backlog drain: %s", result)
    return result


def _pending(run: ExtractionRun) -> list:
    p = run.escalation_pending
    return p if isinstance(p, list) else []


async def _escalation_candidates(db: AsyncSession) -> dict[uuid.UUID, ExtractionRun]:
    """source_id -> the run whose escalation_pending should be retried."""
    if not settings.pdf_vlm_escalation_enabled:
        return {}
    rows = (await db.execute(
        select(ExtractionRun, DocumentationSource.auth_realm_id)
        .join(DocumentationSource, DocumentationSource.id == ExtractionRun.source_id)
        .where(
            DocumentationSource.source_type == "pdf",
            ExtractionRun.kind.in_(("extract", "escalate")),
            ExtractionRun.status.in_((RunStatus.COMPLETED, RunStatus.FAILED)),
        )
        .order_by(ExtractionRun.source_id, ExtractionRun.created_at.desc())
    )).all()
    history: dict[uuid.UUID, list[ExtractionRun]] = {}
    realms: dict[uuid.UUID, uuid.UUID | None] = {}
    for run, realm_id in rows:
        history.setdefault(run.source_id, []).append(run)
        realms[run.source_id] = realm_id

    out: dict[uuid.UUID, ExtractionRun] = {}
    for sid, runs in history.items():
        latest = runs[0]
        if not _pending(latest):
            continue
        if (latest.kind == "escalate" and latest.status == RunStatus.COMPLETED
                and len(runs) > 1 and _pending(runs[1]) == _pending(latest)):
            continue  # the last retry fixed nothing
        if realms[sid] is not None:
            realm = await db.get(AuthRealm, realms[sid])
            if realm is None or realm.status != RealmStatus.ACTIVE or realm_blocks_extraction(realm):
                continue
        out[sid] = latest
    return out


async def _enrich_candidates(db: AsyncSession) -> list[uuid.UUID]:
    """Sources with images still to describe (same predicate as the button)."""
    if not settings.image_vlm_enabled:
        return []
    return list((await db.execute(
        select(Article.source_id)
        .join(ArticleImage, ArticleImage.article_id == Article.id)
        .where(ArticleImage.description.is_(None), ArticleImage.is_meaningful.isnot(False))
        .distinct()
    )).scalars().all())


async def drain_backlogs(db: AsyncSession, now: datetime | None = None) -> dict:
    """Queue one maintenance run per source with an image backlog."""
    escalate = await _escalation_candidates(db)
    enrich = [s for s in await _enrich_candidates(db) if s not in escalate]
    busy = set((await db.execute(
        select(ExtractionRun.source_id).where(ExtractionRun.status.in_(_BUSY))
    )).scalars().all())

    result = {"escalate": 0, "enrich": 0, "skipped_busy": 0}
    for sid, prior in escalate.items():
        if sid in busy:
            result["skipped_busy"] += 1
            continue
        try:
            run = await enqueue_run(db, sid, trigger=TRIGGER, kind="escalate")
        except ActiveRunExists:
            result["skipped_busy"] += 1
            continue
        # As the manual retry route does: carry the pages + the cached PDF's hash.
        run.escalation_pending = prior.escalation_pending
        run.pdf_hash = prior.pdf_hash
        await db.commit()
        result["escalate"] += 1
    for sid in enrich:
        if sid in busy:
            result["skipped_busy"] += 1
            continue
        try:
            await enqueue_run(db, sid, trigger=TRIGGER, kind="enrich")
        except ActiveRunExists:
            result["skipped_busy"] += 1
            continue
        result["enrich"] += 1
    return result


async def enqueue_followup_enrich(db: AsyncSession, source_id: uuid.UUID) -> bool:
    """After a completed extraction, queue the image descriptions it no longer
    does inline (enrichment worker only). Returns True if a run was queued."""
    if not (settings.enrichment_worker_enabled and settings.image_vlm_enabled):
        return False
    pending = (await db.execute(
        select(func.count())
        .select_from(ArticleImage)
        .join(Article, Article.id == ArticleImage.article_id)
        .where(Article.source_id == source_id,
               ArticleImage.description.is_(None), ArticleImage.is_meaningful.isnot(False))
    )).scalar()
    if not pending:
        return False
    try:
        await enqueue_run(db, source_id, trigger="followup", kind="enrich")
    except ActiveRunExists:
        return False  # something else is already queued for it; the daily drain catches up
    return True
