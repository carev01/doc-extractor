"""Worker process: claim pending extraction runs and export jobs and execute them.

Lanes run concurrently in one process: the main extraction lane (any run), a
side extraction lane (browser-free sources only, see claim_next_run; off when
``worker_extraction_lanes`` is 1), and exports one at a time beside them
(generation runs on a thread). Extractions and exports exclude each other per
source; no two extraction runs of one vendor run at once.

Run with: python -m app.worker
"""

import asyncio
import contextvars
import logging
import socket
import threading
import uuid
import weakref
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update

# Ensure models are registered before any query runs.
import app.models  # noqa: F401
from app.core.config import settings
from app.core.database import async_session
from app.models.extraction_run import ExtractionRun, RunStatus
from app.models.source import DocumentationSource, SourceStatus
from app.services.firecrawl import firecrawl_service
from app.services.maintenance import run_maintenance_sweeps
from app.services.pdf_import import PdfAcquireError
from app.services.backlog_drain import enqueue_followup_enrich
from app.services.queue import claim_next_run, claim_next_export, retry_delay_seconds
from app.services.export_runner import run_export_job_sync

logging.basicConfig(level=logging.INFO, format="%(levelname)s:%(name)s:%(message)s")
logger = logging.getLogger(__name__)

POLL_INTERVAL = 2.0
HEARTBEAT_INTERVAL = 15.0
LOG_FLUSH_INTERVAL = 10.0
LOG_TEXT_CAP = 200_000  # keep the last ~200KB of a run's logs
WORKER_ID = socket.gethostname()


# Set inside the export lane. asyncio.to_thread copies the context into the
# export thread, so _RunLogHandler can tell an export's log records apart from
# the extraction it is capturing.
_EXPORT_LANE: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "export_lane", default=False
)
# The extraction run whose work is executing in this context. Set by the lane
# for the run's duration; tasks and asyncio.to_thread inherit it, so each run's
# _RunLogHandler keeps only its own records while two lanes run at once.
_RUN_ID: contextvars.ContextVar[uuid.UUID | None] = contextvars.ContextVar(
    "extraction_run_id", default=None
)
# Claims from the two extraction lanes are serialized: claim_next_run's "vendor
# already running" check is only race-free if one claim commits before the next.
# One lock per event loop (an asyncio.Lock is bound to the loop that uses it).
_CLAIM_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = (
    weakref.WeakKeyDictionary()
)


def _claim_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _CLAIM_LOCKS.get(loop)
    if lock is None:
        lock = _CLAIM_LOCKS[loop] = asyncio.Lock()
    return lock


class _RunLogHandler(logging.Handler):
    """Buffers formatted log records so the worker can persist a run's logs.

    Attached to the root logger for the duration of a single run and detached
    afterwards. With ``run_id`` it keeps only records emitted in that run's
    context (``_RUN_ID``), so two extraction lanes don't swap log lines; records
    from the export lane are always skipped. Thread-safe drain (logging may emit
    from worker threads).
    """

    def __init__(self, run_id: uuid.UUID | None = None) -> None:
        super().__init__(level=logging.INFO)
        self.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%H:%M:%S")
        )
        self._lock = threading.Lock()
        self._buf: list[str] = []
        self._run_id = run_id

    def emit(self, record: logging.LogRecord) -> None:
        if _EXPORT_LANE.get():
            return
        if self._run_id is not None and _RUN_ID.get() != self._run_id:
            return
        try:
            line = self.format(record)
        except Exception:  # never let logging crash the run
            return
        with self._lock:
            self._buf.append(line)

    def drain(self) -> str:
        with self._lock:
            if not self._buf:
                return ""
            chunk = "\n".join(self._buf) + "\n"
            self._buf.clear()
            return chunk


async def _flush_logs(run_id: uuid.UUID, handler: "_RunLogHandler", session_factory) -> None:
    """Periodically append the handler's buffered lines to the run's log_text.

    Append + tail-cap happen in one UPDATE via right(coalesce(log_text,'')||chunk,
    cap), so stored logs never exceed LOG_TEXT_CAP. Must never crash the worker.
    """
    while True:
        await asyncio.sleep(LOG_FLUSH_INTERVAL)
        await _flush_once(run_id, handler, session_factory)


async def _flush_once(run_id: uuid.UUID, handler: "_RunLogHandler", session_factory) -> None:
    chunk = handler.drain()
    if not chunk:
        return
    try:
        async with session_factory() as db:
            await db.execute(
                update(ExtractionRun)
                .where(ExtractionRun.id == run_id)
                .values(
                    log_text=func.right(
                        func.coalesce(ExtractionRun.log_text, "") + chunk, LOG_TEXT_CAP
                    )
                )
            )
            await db.commit()
    except Exception:
        logger.exception("Log flush failed for run %s", run_id)


async def _heartbeat(run_id: uuid.UUID, session_factory) -> None:
    """Bump heartbeat_at on its own session until cancelled."""
    while True:
        await asyncio.sleep(HEARTBEAT_INTERVAL)
        try:
            async with session_factory() as db:
                await db.execute(
                    update(ExtractionRun)
                    .where(ExtractionRun.id == run_id)
                    .values(heartbeat_at=datetime.now(timezone.utc))
                )
                await db.commit()
        except Exception:  # heartbeat must never crash the worker
            logger.exception("Heartbeat update failed for run %s", run_id)


async def _heartbeat_export(job_id: uuid.UUID, session_factory) -> None:
    """Bump ExportJob.heartbeat_at on its own session until cancelled."""
    from app.models.export_job import ExportJob
    while True:
        await asyncio.sleep(HEARTBEAT_INTERVAL)
        try:
            async with session_factory() as db:
                await db.execute(
                    update(ExportJob)
                    .where(ExportJob.id == job_id)
                    .values(heartbeat_at=datetime.now(timezone.utc))
                )
                await db.commit()
        except Exception:
            logger.exception("Export heartbeat failed for %s", job_id)


async def run_one(claim_session_factory=None, work_session_factory=None) -> bool:
    """Claim and execute one extraction run, else one export job (both lanes,
    serially). Returns True if something was handled."""
    if await run_one_extraction(claim_session_factory, work_session_factory):
        return True
    return await run_one_export(claim_session_factory, work_session_factory)


async def run_one_extraction(claim_session_factory=None, work_session_factory=None,
                             *, side_lane: bool = False, enrichment: bool = False) -> bool:
    """Claim and execute one run: on the side lane only a run that may go beside
    the main one, on the enrichment worker only enrich/escalate runs. Returns
    True if a run was handled."""
    claim_session_factory = claim_session_factory or async_session
    work_session_factory = work_session_factory or async_session

    # Claim an extraction run — open, claim, close.
    async with _claim_lock(), claim_session_factory() as db:
        run = await claim_next_run(db, WORKER_ID, side_lane=side_lane, enrichment=enrichment)
        run_id = run.id if run else None
        source_id = run.source_id if run else None
        run_kind = run.kind if run else None
    # claim session is now closed.

    if run_id is not None:
        # Everything below — and every task/thread it starts — runs in this
        # run's context, which is how its log handler tells its records apart.
        run_token = _RUN_ID.set(run_id)
        hb = asyncio.create_task(_heartbeat(run_id, work_session_factory))
        # Capture this run's logs into extraction_runs.log_text for the UI.
        log_handler = _RunLogHandler(run_id)
        root_logger = logging.getLogger()
        root_logger.addHandler(log_handler)
        flush = asyncio.create_task(_flush_logs(run_id, log_handler, work_session_factory))
        try:
            async with work_session_factory() as db:
                if run_kind == "escalate":
                    await firecrawl_service.retry_escalation_run(db, source_id, run_id)
                elif run_kind == "enrich":
                    await firecrawl_service.enrich_source_run(db, source_id, run_id)
                elif run_kind == "retry_blocked":
                    await firecrawl_service.retry_blocked_run(db, source_id, run_id)
                else:
                    await firecrawl_service.extract_source(db, source_id, run_id=run_id)
                await db.commit()
            if run_kind == "extract":
                await _followup_enrich(run_id, source_id, work_session_factory)
        except Exception as exc:
            logger.exception("Run %s failed", run_id)
            # extract_source's own failure handler only flush()es before
            # re-raising, so its FAILED writes roll back when this session exits
            # without committing. Persist the terminal state here on a clean
            # session — both the run AND the source, so the source can't get
            # stuck showing "extracting" after a failed run.
            async with work_session_factory() as db:
                res = await db.execute(
                    select(ExtractionRun).where(ExtractionRun.id == run_id)
                )
                r = res.scalar_one_or_none()
                if r is not None and r.status not in (
                    RunStatus.COMPLETED, RunStatus.FAILED,
                ):
                    # Transient PDF download failures (e.g. Dell's CDN) are requeued
                    # with backoff so the source is retried later without blocking
                    # the queue — until the attempt cap, then it fails for real.
                    retryable = (
                        isinstance(exc, PdfAcquireError)
                        and getattr(exc, "retryable", False)
                        and r.attempts < settings.pdf_download_max_attempts
                    )
                    if retryable:
                        delay = retry_delay_seconds(r.attempts)
                        now = datetime.now(timezone.utc)
                        r.status = RunStatus.PENDING
                        r.next_attempt_at = now + timedelta(seconds=delay)
                        r.claimed_by = None
                        r.claimed_at = None
                        r.heartbeat_at = None
                        r.error_message = (
                            f"PDF download failed (attempt {r.attempts}/"
                            f"{settings.pdf_download_max_attempts}); "
                            f"retrying in {delay}s: {exc}"
                        )[:4096]
                        # Not actively extracting while it waits — reflect "queued".
                        src = await db.get(DocumentationSource, source_id)
                        if src is not None and src.status == SourceStatus.EXTRACTING:
                            src.status = SourceStatus.PENDING
                        logger.warning(
                            "Run %s requeued after retryable PDF failure "
                            "(attempt %d/%d, next in %ds)",
                            run_id, r.attempts, settings.pdf_download_max_attempts, delay,
                        )
                    else:
                        r.status = RunStatus.FAILED
                        r.error_message = str(exc)[:4096]
                        r.completed_at = datetime.now(timezone.utc)
                        src = await db.get(DocumentationSource, source_id)
                        if src is not None and src.status == SourceStatus.EXTRACTING:
                            src.status = SourceStatus.FAILED
                            src.error_message = str(exc)[:4096]
                    await db.commit()
        finally:
            hb.cancel()
            flush.cancel()
            root_logger.removeHandler(log_handler)
            # Final flush of anything buffered after the last interval tick.
            await _flush_once(run_id, log_handler, work_session_factory)
            _RUN_ID.reset(run_token)
        return True
    return False


async def _followup_enrich(run_id: uuid.UUID, source_id: uuid.UUID, session_factory) -> None:
    """Queue the image descriptions a completed extraction no longer does inline
    (enrichment worker). Best-effort: the daily backlog drain is the safety net."""
    try:
        async with session_factory() as db:
            status = (await db.execute(
                select(ExtractionRun.status).where(ExtractionRun.id == run_id)
            )).scalar_one_or_none()
            if status == RunStatus.COMPLETED and await enqueue_followup_enrich(db, source_id):
                logger.info("Queued follow-up image enrichment for source %s", source_id)
    except Exception:
        logger.exception("Could not queue follow-up enrichment for source %s", source_id)


async def run_one_export(claim_session_factory=None, work_session_factory=None) -> bool:
    """Claim and execute one export job. Returns True if a job was handled."""
    claim_session_factory = claim_session_factory or async_session
    work_session_factory = work_session_factory or async_session

    # Claim an export job — open, claim, close.
    async with claim_session_factory() as db:
        job = await claim_next_export(db, WORKER_ID)
        job_id = job.id if job else None
    # claim session is now closed.

    if job_id is None:
        return False

    hb = asyncio.create_task(_heartbeat_export(job_id, work_session_factory))
    # Reset on exit: run_one calls this from the extraction lane's own task.
    lane = _EXPORT_LANE.set(True)
    try:
        # Generation is synchronous; run it off the event loop.
        await asyncio.to_thread(run_export_job_sync, job_id)
    finally:
        _EXPORT_LANE.reset(lane)
        hb.cancel()
    return True


async def _maintenance_tick() -> None:
    """Run the hourly-gated volume sweeps (export purge + media GC). The worker
    mounts the media and exports volumes, so it — not the scheduler — drives
    these. Self-gated, so calling it every loop is cheap when not due."""
    try:
        async with async_session() as db:
            await run_maintenance_sweeps(db)
    except Exception:
        logger.exception("Maintenance sweep error; will retry next loop")


async def _lane(name: str, step, *, maintenance: bool = False) -> None:
    while True:
        if maintenance:
            await _maintenance_tick()
        try:
            handled = await step()
        except Exception:
            logger.exception("Worker %s lane error; backing off", name)
            handled = False
        if not handled:
            await asyncio.sleep(POLL_INTERVAL)


def _lanes(role: str = "extraction") -> list[tuple]:
    """(name, step, maintenance) for each lane this worker runs. The enrichment
    role (the scale-to-zero enricher deployment) runs one lane of enrich/escalate
    runs and nothing else — maintenance sweeps and exports stay on the worker."""
    if role == "enrichment":
        return [("enrichment", lambda: run_one_extraction(enrichment=True), False)]
    lanes: list[tuple] = [("extraction", run_one_extraction, True)]
    if settings.worker_extraction_lanes >= 2:
        lanes.append(("extraction-side", lambda: run_one_extraction(side_lane=True), False))
    lanes.append(("export", run_one_export, False))
    if settings.pdf_prefetch_enabled:
        # Stages queued login-walled PDFs while their session is live; downloads
        # only, so it never contends for the conversion slot.
        from app.services.pdf_prefetch import prefetch_one
        lanes.append(("pdf-prefetch", prefetch_one, False))
    return lanes


async def main_loop(role: str = "extraction") -> None:
    lanes = _lanes(role)
    logger.info("Worker %s started (role=%s, lanes: %s)", WORKER_ID, role,
                ", ".join(name for name, *_ in lanes))
    # Each lane is its own task, so a lane's context vars stay out of the
    # others. Maintenance rides the main extraction lane, as before.
    await asyncio.gather(*(
        _lane(name, step, maintenance=maintenance) for name, step, maintenance in lanes
    ))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="DocExtractor worker")
    parser.add_argument("--role", choices=("extraction", "enrichment"), default="extraction")
    asyncio.run(main_loop(parser.parse_args().role))
