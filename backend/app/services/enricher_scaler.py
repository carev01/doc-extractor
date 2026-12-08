"""Scale the enrichment worker deployment 0 <-> 1 from the scheduler.

The enricher (``python -m app.worker --role enrichment``) runs only enrich and
escalate runs, which come in bursts: an extraction's follow-up descriptions, the
daily backlog drain, a "Describe missing images" click. So it is scaled to one
replica while any such run is queued or running, and back to zero once there
has been none for ``enrichment_scale_down_idle_minutes``. Never down while a run
is RUNNING; and if a pod is lost mid-run anyway, the reaper requeues the run.

No cluster add-on: the scheduler patches the deployment's ``/scale``
subresource with its own service-account token (a namespace Role grants exactly
get/patch on that one deployment's scale). Helm leaves ``replicas`` unset on the
enricher so an upgrade never resets what this decided. Every failure is logged
and swallowed — scaling must never break the scheduler tick.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.extraction_run import ExtractionRun, RunStatus
from app.services.queue import IMAGE_RUN_KINDS

logger = logging.getLogger(__name__)

# When image work was last seen queued/running. None after a (re)start, which
# counts as "just now": the grace period runs out before anything scales down.
_last_busy_at: datetime | None = None


def _transport() -> httpx.AsyncBaseTransport | None:
    """Test seam: None means the real network."""
    return None


def _read(name: str) -> str:
    with open(os.path.join(settings.kube_sa_dir, name)) as fh:
        return fh.read().strip()


async def scale_enricher(db: AsyncSession, now: datetime | None = None) -> int | None:
    """Bring the enricher to the replica count the image queue calls for.
    Returns the replica count it ends up at, or None when scaling is off or the
    Kubernetes call failed."""
    global _last_busy_at
    if not (settings.enrichment_worker_enabled and settings.enrichment_deployment):
        return None
    now = now or datetime.now(timezone.utc)
    busy = (await db.execute(
        select(func.count()).select_from(ExtractionRun).where(
            ExtractionRun.kind.in_(IMAGE_RUN_KINDS),
            ExtractionRun.status.in_((RunStatus.PENDING, RunStatus.RUNNING)),
        )
    )).scalar()
    if busy or _last_busy_at is None:
        _last_busy_at = now
    idle_for = now - _last_busy_at
    grace = timedelta(minutes=settings.enrichment_scale_down_idle_minutes)

    try:
        ca = os.path.join(settings.kube_sa_dir, "ca.crt")
        url = (f"{settings.kube_api_url}/apis/apps/v1/namespaces/{_read('namespace')}"
               f"/deployments/{settings.enrichment_deployment}/scale")
        headers = {"Authorization": f"Bearer {_read('token')}"}
        async with httpx.AsyncClient(
            transport=_transport(), timeout=10.0,
            verify=ca if os.path.exists(ca) else True,
        ) as client:
            resp = await client.get(url, headers=headers)
            resp.raise_for_status()
            current = int((resp.json().get("spec") or {}).get("replicas") or 0)
            desired = 1 if busy else (0 if idle_for >= grace else current)
            if desired != current:
                resp = await client.patch(
                    url, headers={**headers, "Content-Type": "application/merge-patch+json"},
                    json={"spec": {"replicas": desired}},
                )
                resp.raise_for_status()
                logger.info("Scaled %s to %d (image runs queued/running: %d)",
                            settings.enrichment_deployment, desired, busy)
            return desired
    except Exception as exc:  # noqa: BLE001 — never break the scheduler tick
        logger.warning("Could not scale %s: %s", settings.enrichment_deployment, exc)
        return None
