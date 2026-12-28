"""One-off: add the change-feed rows that earlier runs left out.

A feed consumer believes the last row it got for an article, and two gaps made
that row wrong (2026-12-28):

- a removed page that came back unchanged was revived without a row, so the feed
  still says ``removed`` for 400 live articles in 19 sources (fixed in
  ``_reconcile_removals``) → ``announce_returned`` writes an ``added`` row;
- 17,703 removed articles still read as live: 16,485 of CommCell Console were
  removed by hand on 2026-07-12 without a row, others got an ``updated`` row from
  image enrichment after their removal (fixed in ``enrich_run_images``) →
  ``announce_removed`` writes a ``removed`` row.

Articles with no row at all predate the feed and are left alone. Refuses to run
beside an active extraction run. Dry run by default: the CLI applies and rolls
back; ``--removed`` handles the second group instead of the first.
"""
from itertools import groupby

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.models import Article, ExtractionRun
from app.models.content_change import ChangeType, ContentChange
from app.services import change_log
from app.services.delta_feed import _ACTIVE


class ResyncAborted(Exception):
    """A precondition failed; nothing may be committed."""


async def _lock_and_check(db: AsyncSession) -> None:
    await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": change_log._DELETION_LOCK_KEY})
    active = (await db.execute(
        select(func.count()).select_from(ExtractionRun).where(ExtractionRun.status.in_(_ACTIVE))
    )).scalar_one()
    if active:
        raise ResyncAborted(f"{active} active extraction run(s); refusing to run during a run")


def _with_last_row(stmt):
    """Join each article's newest feed row. One grouped pass: content_changes has
    no index on article_id, so a lookup per article takes minutes."""
    last = (
        select(func.max(ContentChange.id).label("id"))
        .where(ContentChange.article_id.isnot(None))
        .group_by(ContentChange.article_id)
        .subquery()
    )
    return (stmt.join(ContentChange, ContentChange.article_id == Article.id)
            .join(last, last.c.id == ContentChange.id))


async def announce_returned(db: AsyncSession) -> int:
    """``added`` row per live article the feed last called removed. Never commits."""
    await _lock_and_check(db)
    articles = (await db.execute(
        _with_last_row(select(Article))
        .options(load_only(Article.source_id, Article.content_hash, Article.topic_key))
        .where(Article.removed_at.is_(None),
               ContentChange.change_type == ChangeType.REMOVED.value)
    )).scalars().all()
    for article in articles:
        await change_log.record_change(
            db, article=article, change_type=ChangeType.ADDED.value, run_id=None)
    await db.flush()
    return len(articles)


async def announce_removed(db: AsyncSession) -> int:
    """``removed`` row per removed article the feed last called live. Never commits."""
    await _lock_and_check(db)
    rows = (await db.execute(
        _with_last_row(select(Article.id, Article.source_id, Article.topic_key))
        .where(Article.removed_at.isnot(None),
               ContentChange.change_type != ChangeType.REMOVED.value)
        .order_by(Article.source_id, Article.id)
    )).all()
    for source_id, group in groupby(rows, key=lambda r: r.source_id):
        await change_log.record_removals(db, rows=group, source_id=source_id, run_id=None)
    await db.flush()
    return len(rows)


async def run(db_url: str, apply: bool, removed: bool) -> int:
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    url = make_url(db_url)
    print(f"target: {url.host}:{url.port}/{url.database}  mode: {'APPLY' if apply else 'dry run'}")
    engine = create_async_engine(db_url, poolclass=NullPool)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            try:
                n = await (announce_removed if removed else announce_returned)(db)
            except BaseException:
                await db.rollback()
                raise
            await (db.commit() if apply else db.rollback())
            print(f"{'removed' if removed else 'returned'} pages announced: {n}",
                  "COMMITTED" if apply else "ROLLED BACK")
            return n
    finally:
        await engine.dispose()


if __name__ == "__main__":
    import argparse
    import asyncio
    import sys

    from app.core.config import settings

    ap = argparse.ArgumentParser(description="Add missing change-feed rows (one-off).")
    ap.add_argument("--db-url", default=settings.database_url)
    ap.add_argument("--removed", action="store_true",
                    help="announce removed pages the feed calls live (default: returned pages)")
    ap.add_argument("--apply", action="store_true", help="commit (default: dry run, rolled back)")
    args = ap.parse_args()
    try:
        asyncio.run(run(args.db_url, args.apply, args.removed))
    except ResyncAborted as exc:
        print(f"ABORTED: {exc}", file=sys.stderr)
        sys.exit(1)
