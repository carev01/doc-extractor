"""Postgres-backed extraction job queue (the extraction_runs table)."""

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, case, exists, func, or_, select
from sqlalchemy.orm import aliased
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.sql import any_of
from app.models.extraction_run import ExtractionRun, RunStatus
from app.models.export_job import ExportJob, ExportStatus
from app.models.product import Product
from app.models.source import DocumentationSource, SourceStatus


class ActiveRunExists(Exception):
    """Raised when a source already has a pending/running run (coalesce/409)."""


def retry_delay_seconds(attempts: int) -> int:
    """Exponential backoff for a requeued run: base * 2^(attempts-1), capped.

    ``attempts`` is the run's attempt count (already incremented for the try that
    just failed), so the first retry waits ``base`` seconds. Pure/synchronous so
    the schedule is unit-testable.
    """
    base = settings.pdf_download_retry_base_seconds
    cap = settings.pdf_download_retry_max_seconds
    exp = max(0, attempts - 1)
    # Clamp the shift before multiplying so a large attempts count can't overflow.
    delay = base * (2 ** min(exp, 20))
    return int(min(delay, cap))


def _is_active_run_violation(exc: IntegrityError) -> bool:
    """Return True only for the uq_active_run_per_source unique-constraint violation."""
    orig = exc.orig
    constraint_match = "uq_active_run_per_source" in str(orig)
    sqlstate_match = getattr(orig, "sqlstate", None) == "23505"
    return constraint_match and sqlstate_match


async def enqueue_run(
    db: AsyncSession, source_id: uuid.UUID, trigger: str = "manual",
    kind: str = "extract", allow_toc_collapse: bool = False,
) -> ExtractionRun:
    """Insert a pending run. Raises ActiveRunExists if one is already active.

    ``allow_toc_collapse`` rides on the run row (not a global setting) so the
    TOC-collapse guard override applies to this run only.
    """
    run = ExtractionRun(
        source_id=source_id, status=RunStatus.PENDING, trigger=trigger, kind=kind,
        allow_toc_collapse=allow_toc_collapse,
    )
    db.add(run)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if _is_active_run_violation(exc):
            raise ActiveRunExists(str(source_id)) from exc
        raise
    await db.refresh(run)
    return run


# Run kinds that only touch stored content and the VLM / docling — never the
# vendor's site. The enrichment worker runs them (see claim_next_run).
IMAGE_RUN_KINDS = ("enrich", "escalate")


async def claim_next_run(
    db: AsyncSession, worker_id: str, *, side_lane: bool = False, enrichment: bool = False
) -> ExtractionRun | None:
    """Atomically claim the oldest *ready* pending run, or None if none is ready.

    A run whose source is being exported right now is skipped (not stalled
    behind): it is claimable again once that export ends.

    A run requeued with backoff (next_attempt_at in the future) is skipped until
    its delay elapses, so a transiently-failing source doesn't block the queue.
    Ready runs are ordered by coalesce(next_attempt_at, created_at): fresh runs
    keep FIFO order, and a requeued run sorts to the back (its next_attempt_at is
    later than the others' created_at).

    No lane claims a run of a vendor that already has a RUNNING run, so a second
    lane never doubles the request rate on one vendor's site. ``side_lane``
    restricts the claim to what may run beside the main lane: extract/enrich runs
    of a browser-free platform (no Firecrawl/Browserless — see
    ``registry.browser_free_platforms``) without a login realm (logins go through
    Browserless), and extract runs of a public PDF with no browser-resolved
    platform. No lane starts a PDF conversion while another one is RUNNING (it
    is the worker's memory peak), so PDFs run beside web work but never beside
    each other. The worker serializes claims across its lanes, which is what
    makes the vendor and PDF checks race-free.

    ``enrichment`` is the enrichment worker's claim: enrich/escalate runs only,
    with no vendor rule (they never contact the vendor, so they neither count as
    a busy vendor nor wait for one). While ``enrichment_worker_enabled``, the
    extraction lanes leave those kinds to it. Two runs of one source still never
    overlap — the one-active-run-per-source index covers every kind.
    """
    now = datetime.now(timezone.utc)
    src = aliased(DocumentationSource)
    prod = aliased(Product)
    busy_src = aliased(DocumentationSource)
    busy_prod = aliased(Product)
    busy_run = aliased(ExtractionRun)
    vendor_busy = (
        select(busy_run.id)
        .join(busy_src, busy_src.id == busy_run.source_id)
        .join(busy_prod, busy_prod.id == busy_src.product_id)
        .where(busy_run.status == RunStatus.RUNNING, busy_prod.vendor_id == prod.vendor_id,
               busy_run.kind.notin_(IMAGE_RUN_KINDS))
        .exists()
    )
    query = (
        select(ExtractionRun)
        .join(src, src.id == ExtractionRun.source_id)
        .join(prod, prod.id == src.product_id)
    )
    if enrichment:
        query = query.where(ExtractionRun.kind.in_(IMAGE_RUN_KINDS))
    else:
        query = query.where(~vendor_busy)
        if settings.enrichment_worker_enabled:
            query = query.where(ExtractionRun.kind.notin_(IMAGE_RUN_KINDS))
    from app.services.profiles.registry import browser_free_platforms
    # A PDF conversion (docling result handling, page splitting, images) is the
    # worker's memory peak, so at most one runs at a time across the lanes —
    # but it may run on either lane. Escalate runs re-convert pages too; they
    # reach the extraction lanes only when there is no enrichment worker.
    pdf_kinds = ("extract",) if settings.enrichment_worker_enabled else ("extract", "escalate")
    pdf_run = aliased(ExtractionRun)
    pdf_src = aliased(DocumentationSource)
    pdf_busy = (
        select(pdf_run.id)
        .join(pdf_src, pdf_src.id == pdf_run.source_id)
        .where(pdf_run.status == RunStatus.RUNNING, pdf_src.source_type == "pdf",
               pdf_run.kind.in_(pdf_kinds))
        .exists()
    )
    is_pdf_conversion = and_(src.source_type == "pdf", ExtractionRun.kind.in_(pdf_kinds))
    if not enrichment:
        query = query.where(~and_(is_pdf_conversion, pdf_busy))
    side_eligible = or_(
        and_(
            ExtractionRun.kind.in_(("extract", "enrich")),
            src.platform.in_(browser_free_platforms()),
            src.auth_realm_id.is_(None),
            src.source_type != "pdf",
        ),
        # An uploaded page is built from its stored file — no network at all.
        and_(ExtractionRun.kind.in_(("extract", "enrich")), src.source_type == "html"),
        # A public PDF is a plain download plus docling-serve: no Firecrawl, no
        # Browserless — unless its platform resolves a {rev} through a browser
        # (manual_page_pdf), so only an unprofiled or browser-free one qualifies.
        and_(
            ExtractionRun.kind == "extract",
            src.source_type == "pdf",
            or_(src.platform.is_(None), src.platform.in_(browser_free_platforms())),
            src.auth_realm_id.is_(None),
        ),
    )
    fifo = func.coalesce(ExtractionRun.next_attempt_at, ExtractionRun.created_at)
    if side_lane:
        query = query.where(side_eligible)
        order = (fifo,)
    elif not enrichment and settings.worker_extraction_lanes >= 2:
        # The main lane takes the oldest run only it can handle first and falls
        # back to side-lane work only when there is none: otherwise an older
        # browser-free run (an Arctera bump) holds the main lane while the side
        # lane, barred from that vendor, idles and a browser source waits.
        order = (case((side_eligible, 1), else_=0), fifo)
    else:
        order = (fifo,)
    result = await db.execute(
        query
        .where(
            ExtractionRun.status == RunStatus.PENDING,
            or_(
                ExtractionRun.next_attempt_at.is_(None),
                ExtractionRun.next_attempt_at <= now,
            ),
            # Exports run in their own lane: never start rewriting a source's
            # articles while it is being exported (see claim_next_export).
            ~exists().where(
                ExportJob.source_id == ExtractionRun.source_id,
                ExportJob.status == ExportStatus.RUNNING,
            ),
        )
        .order_by(*order)
        .with_for_update(of=ExtractionRun, skip_locked=True)
        .limit(1)
    )
    run = result.scalar_one_or_none()
    if run is None:
        return None
    now = datetime.now(timezone.utc)
    run.status = RunStatus.RUNNING
    run.claimed_by = worker_id
    run.claimed_at = now
    run.heartbeat_at = now
    run.started_at = now
    run.next_attempt_at = None
    run.attempts += 1
    await db.commit()
    await db.refresh(run)
    return run


async def reap_stale_runs(
    db: AsyncSession, max_attempts: int = 3, stale_seconds: int = 300
) -> int:
    """Requeue (or fail, at the attempt cap) runs whose worker stopped heartbeating."""
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=stale_seconds)
    result = await db.execute(
        select(ExtractionRun)
        .where(
            ExtractionRun.status == RunStatus.RUNNING,
            or_(ExtractionRun.heartbeat_at.is_(None), ExtractionRun.heartbeat_at < cutoff),
        )
        .with_for_update(skip_locked=True)
    )
    stale = result.scalars().all()
    for run in stale:
        if run.attempts >= max_attempts:
            run.status = RunStatus.FAILED
            run.error_message = (run.error_message or "worker lost")[:4096]
            run.completed_at = datetime.now(timezone.utc)
            # Don't leave the source stuck at "extracting" once the run is dead.
            src = await db.get(DocumentationSource, run.source_id)
            if src is not None and src.status == SourceStatus.EXTRACTING:
                src.status = SourceStatus.FAILED
                src.error_message = (run.error_message or "worker lost")[:4096]
        else:
            run.status = RunStatus.PENDING
            run.claimed_by = None
            run.claimed_at = None
            run.heartbeat_at = None
    await db.commit()
    return len(stale)


async def enqueue_export(
    db: AsyncSession,
    source_id: uuid.UUID,
    request: dict,
    batch_id: uuid.UUID | None = None,
    batch_seq: int | None = None,
    batch_label: str | None = None,
) -> ExportJob:
    """Insert a pending export job, optionally as part of a batch."""
    job = ExportJob(
        source_id=source_id, request=request, status=ExportStatus.PENDING,
        batch_id=batch_id, batch_seq=batch_seq, batch_label=batch_label,
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)
    return job


async def enqueue_export_batch(
    db: AsyncSession,
    sources: "list[tuple[uuid.UUID, dict]]",
    batch_label: str,
) -> uuid.UUID:
    """Insert one pending export job per source, sharing a new batch id.

    Committed as a single transaction so a batch is never half-queued: a partial
    batch would report a misleading total and its combined download would be
    quietly short a source.
    """
    batch_id = uuid.uuid4()
    for seq, (source_id, request) in enumerate(sources):
        db.add(ExportJob(
            source_id=source_id, request=request, status=ExportStatus.PENDING,
            batch_id=batch_id, batch_seq=seq, batch_label=batch_label,
        ))
    await db.commit()
    return batch_id


async def claim_next_export(
    db: AsyncSession, worker_id: str
) -> ExportJob | None:
    """Atomically claim the oldest claimable pending export job, or None.

    Exports have their own worker lane and run alongside extractions; the only
    thing that holds one back is its own source being extracted *right now* (a
    RUNNING run), so it never mixes pre- and post-run articles. It stays PENDING
    and is claimed once that run ends. A PENDING run doesn't block it — a job
    firing queues every source at once, which would hold exports for hours —
    and claim_next_run won't start one mid-export; nor does a PAUSED run, whose
    articles aren't changing (and which may wait days for a fresh cookie)."""
    result = await db.execute(
        select(ExportJob)
        .where(
            ExportJob.status == ExportStatus.PENDING,
            ~exists().where(
                ExtractionRun.source_id == ExportJob.source_id,
                ExtractionRun.status == RunStatus.RUNNING,
            ),
        )
        .order_by(ExportJob.created_at)
        .with_for_update(skip_locked=True)
        .limit(1)
    )
    job = result.scalar_one_or_none()
    if job is None:
        return None
    now = datetime.now(timezone.utc)
    job.status = ExportStatus.RUNNING
    job.claimed_by = worker_id
    job.claimed_at = now
    job.heartbeat_at = now
    job.started_at = now
    job.attempts += 1
    await db.commit()
    await db.refresh(job)
    return job


async def sources_extracting(
    db: AsyncSession, source_ids: "list[uuid.UUID]"
) -> set[uuid.UUID]:
    """Which of *source_ids* have a RUNNING extraction — i.e. whose pending
    exports are waiting on it (see claim_next_export)."""
    if not source_ids:
        return set()
    rows = await db.execute(
        select(ExtractionRun.source_id)
        .where(
            ExtractionRun.status == RunStatus.RUNNING,
            any_of(ExtractionRun.source_id, set(source_ids)),
        )
        .distinct()
    )
    return set(rows.scalars().all())


async def reap_stale_exports(
    db: AsyncSession, max_attempts: int = 3, stale_seconds: int = 300
) -> int:
    """Requeue (or fail, at the attempt cap) export jobs whose worker stopped heartbeating."""
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=stale_seconds)
    result = await db.execute(
        select(ExportJob)
        .where(
            ExportJob.status == ExportStatus.RUNNING,
            or_(ExportJob.heartbeat_at.is_(None), ExportJob.heartbeat_at < cutoff),
        )
        .with_for_update(skip_locked=True)
    )
    stale = result.scalars().all()
    for job in stale:
        if job.attempts >= max_attempts:
            job.status = ExportStatus.FAILED
            job.error_message = (job.error_message or "worker lost")[:4096]
            job.completed_at = datetime.now(timezone.utc)
        else:
            job.status = ExportStatus.PENDING
            job.claimed_by = None
            job.claimed_at = None
            job.heartbeat_at = None
    await db.commit()
    return len(stale)
