"""Download a queued login-walled PDF while its session is live; convert it later.

PDF conversions run one at a time (``pdf_busy`` in the queue) and a large guide
converts for hours, while a vendor session may last 30 minutes (Cohesity). A
run downloaded its file only when its conversion began, so in a queue of
login-walled PDFs every run after the first half hour failed on "needs login".

The worker's prefetch lane stages each such PENDING run's file in the PDF cache
as soon as it is queued and records the hash on the run (``run.pdf_hash``, the
same "the bytes are in pdf_cache" meaning an escalate run's hash has). When the
run's turn comes it converts the staged copy and asks for no session at all;
the completed run deletes the copy as it always has.

Only an untemplated URL is staged: a templated one may move at run start
(``version_hold.catch_up`` / ``{rev}``), which needs the session anyway. A
download that isn't a PDF (a login page) is never staged, and a run is tried at
most once per worker process — its own run downloads it as before.
"""
from __future__ import annotations

import asyncio
import logging
import uuid

from sqlalchemy import select, update

from app.core.database import async_session
from app.models import DocumentationSource, ExtractionRun
from app.models.auth_realm import AuthRealm, RealmStatus
from app.models.extraction_run import RunStatus
from app.services import pdf_cache, pdf_import
from app.services.auth.session import session_expired

logger = logging.getLogger(__name__)

# Pause after each download, so a freshly queued batch reaches the vendor as a
# slow trickle rather than a burst.
GAP_SECONDS = 3.0

_refused: set[uuid.UUID] = set()


async def prefetch_one(session_factory=None) -> bool:
    """Stage the oldest eligible run's PDF. True when one was staged."""
    f = session_factory or async_session
    async with f() as db:
        rows = (await db.execute(
            select(ExtractionRun.id, DocumentationSource, AuthRealm)
            .join(DocumentationSource, DocumentationSource.id == ExtractionRun.source_id)
            .join(AuthRealm, AuthRealm.id == DocumentationSource.auth_realm_id)
            .where(
                ExtractionRun.status == RunStatus.PENDING,
                ExtractionRun.kind == "extract",
                ExtractionRun.pdf_hash.is_(None),
                DocumentationSource.source_type == "pdf",
                DocumentationSource.url_template.is_(None),
                AuthRealm.status == RealmStatus.ACTIVE,
            )
            .order_by(ExtractionRun.created_at)
        )).all()
        pick = next(
            ((rid, src, realm) for rid, src, realm in rows
             if rid not in _refused and not pdf_import.pdf_is_upload(src)
             and not session_expired(realm)),
            None,
        )
        if pick is None:
            return False
        run_id, source, realm = pick
        cookies = (realm.state_snapshot or {}).get("cookies")

    _refused.add(run_id)  # one attempt per run per process, staged or not
    try:
        data, digest = await pdf_import.acquire_pdf(source, auth_cookies=cookies)
    except Exception as exc:  # noqa: BLE001 — the run downloads it itself
        logger.info("PDF prefetch for run %s failed: %s", run_id, exc)
        return False
    if not pdf_import._looks_like_pdf(data):
        logger.info("PDF prefetch for run %s got no PDF (session refused?) — not staged", run_id)
        return False

    await asyncio.to_thread(pdf_cache.save_pdf, digest, data)
    async with f() as db:
        staged = (await db.execute(
            update(ExtractionRun)
            .where(ExtractionRun.id == run_id, ExtractionRun.status == RunStatus.PENDING,
                   ExtractionRun.pdf_hash.is_(None))
            .values(pdf_hash=digest)
        )).rowcount
        await db.commit()
    logger.info("PDF prefetch: run %s %s (%d bytes)", run_id,
                "staged" if staged else "started meanwhile; copy left for it", len(data))
    if staged and session_factory is None:
        await asyncio.sleep(GAP_SECONDS)
    return bool(staged)


def staged_pdf(source, run) -> bool:
    """True when this extract run converts a file staged in the cache, so it
    needs no session (see module docstring)."""
    return (
        getattr(run, "kind", "extract") == "extract"
        and source.source_type == "pdf"
        and not source.url_template
        and bool(run.pdf_hash)
        and pdf_cache.has_pdf(run.pdf_hash)
    )
