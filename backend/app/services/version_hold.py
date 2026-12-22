"""Keep a source on its last release when the vendor skips it in a new one.

Vendors often re-publish only some guides in a minor release: NetBackup
11.2.0.1's landing lists 33 publications and no Kubernetes guide, which stayed
at 11.2.0. Moving every templated source to the product's new version would
point that guide at a release it doesn't exist in. So each source has its own
*working* version — ``held_version`` when set, else the product's — and every
place that resolves a source's URL or derives its article keys uses it.

A source is held only on a definitive "not in this release":

- ``{rev}`` templates: the profile's ``resolve_revision`` raises
  ``NotPublished`` (the release lists other publications, not this one);
- ``{version}``-only templates: the resolved URL answers 404 / 410 (or the
  profile's ``availability_url`` for it, where the page itself never does).

Anything less certain (a failed lookup, a 403 from an edge, a timeout) is
"unknown" and keeps today's behaviour: a ``{rev}`` bump is blocked until it
resolves, a ``{version}``-only source moves. Holding on a guess would quietly
stop a source following its product.

A held source is checked again at the start of each of its runs
(``catch_up``); once the vendor publishes it for the product's version it
moves forward and the hold is cleared. Article keys don't change across the
move: they are derived with the template at the working version, so the same
topic keys the same way at either release.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

from app.services.profiles.base import NotPublished, call_resolve_revision
from app.services.versioning import REVISION_PLACEHOLDER, resolve_template

logger = logging.getLogger(__name__)

PUBLISHED = "published"
NOT_PUBLISHED = "not_published"
UNKNOWN = "unknown"

_PROBE_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)


@dataclass
class Availability:
    status: str  # PUBLISHED | NOT_PUBLISHED | UNKNOWN
    url: str | None = None  # the source's URL at that version, when published
    revision: str | None = None
    detail: str | None = None


def working_version(source, product_version: str | None) -> str | None:
    """The release a source's URLs and article keys are at."""
    return getattr(source, "held_version", None) or product_version


async def probe_url(url: str, user_agent: str | None = None) -> bool | None:
    """True for a 2xx, False for 404/410, None for anything else (blocked,
    redirected to a login, unreachable) — only an explicit "gone" counts.

    Streams so a PDF URL isn't downloaded just to read its status."""
    try:
        async with httpx.AsyncClient(
            follow_redirects=True, timeout=20,
            headers={"User-Agent": user_agent or _PROBE_UA},
        ) as client:
            async with client.stream("GET", url) as r:
                if r.status_code in (404, 410):
                    return False
                if 200 <= r.status_code < 300:
                    return True
                return None
    except Exception as exc:
        logger.info("Availability probe failed for %s: %s", url, exc)
        return None


async def check_published(source, template: str, version: str, profile, scraper) -> Availability:
    """Is *source* published at *version*? See the module docstring for what
    counts as a definitive answer."""
    if REVISION_PLACEHOLDER in template:
        resolver = getattr(profile, "resolve_revision", None) if profile else None
        if resolver is None:
            return Availability(UNKNOWN, detail=(
                f"No {REVISION_PLACEHOLDER} found for {version}"
                + ("" if profile else " (source has no platform profile)")
            ))
        try:
            revision = await call_resolve_revision(resolver, template, version, scraper, source)
        except NotPublished as exc:
            return Availability(NOT_PUBLISHED, detail=str(exc))
        except Exception as exc:
            return Availability(UNKNOWN, detail=str(exc))
        if not revision:
            return Availability(UNKNOWN, detail=f"No {REVISION_PLACEHOLDER} found for {version}")
        return Availability(
            PUBLISHED, url=resolve_template(template, version, revision), revision=revision
        )

    url = resolve_template(template, version)
    # A viewer that answers 200 for any document id is probed where a missing one
    # does 404 (see doc_display).
    probe_at = getattr(profile, "availability_url", None)
    found = await probe_url(
        probe_at(url) if probe_at else url, getattr(profile, "raw_user_agent", None)
    )
    if found is False:
        return Availability(NOT_PUBLISHED, url=url, detail=f"{url} is not found (404)")
    return Availability(PUBLISHED if found else UNKNOWN, url=url)


async def catch_up(db, source, product_version: str | None, profile, scraper) -> str | None:
    """At run start: move a held source to the product's version if the vendor
    has published it there since. Returns the source's working version."""
    held = getattr(source, "held_version", None)
    if not held or not product_version or held == product_version or not source.url_template:
        return working_version(source, product_version)
    avail = await check_published(source, source.url_template, product_version, profile, scraper)
    if avail.status != PUBLISHED or not avail.url:
        logger.info(
            "%s stays on %s: %s", source.name, held,
            avail.detail or f"not confirmed for {product_version}",
        )
        return held
    logger.info(
        "%s is now published for %s: base_url %s -> %s (hold on %s cleared)",
        source.name, product_version, source.base_url, avail.url, held,
    )
    source.base_url = avail.url
    source.held_version = None
    await db.commit()
    return product_version
