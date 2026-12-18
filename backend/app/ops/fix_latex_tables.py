"""One-off: turn the LaTeX tables already stored in PDF articles into Markdown.

Page escalation now converts a VLM answer's ``\\begin{tabular}`` tables as it takes
them (``latex_tables.latex_tables_to_markdown``); this rewrites what earlier runs
stored — 279 tables in 90 live articles across 30 PDF guides on 2026-12-18.

The served text changes the way image enrichment changes it: ``content_markdown``
and one ``updated`` outbox row per article (which stamps ``content_changed_at``),
with ``content_hash`` — the raw-conversion fingerprint — left alone. Refuses to
run beside an active extraction run. Dry run by default: the CLI applies and
rolls back.
"""
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Article, DocumentationSource, ExtractionRun
from app.services import change_log
from app.services.delta_feed import _ACTIVE
from app.services.latex_tables import latex_tables_to_markdown

_MARK = "\\begin{tabular}"


class FixAborted(Exception):
    """A pre- or postcondition failed; nothing may be committed."""


def _candidates():
    return (
        select(Article)
        .join(DocumentationSource, DocumentationSource.id == Article.source_id)
        .where(DocumentationSource.source_type == "pdf",
               Article.removed_at.is_(None),
               Article.content_markdown.contains(_MARK))
    )


async def fix(db: AsyncSession) -> tuple[int, int]:
    """Rewrite every candidate article; returns (articles changed, tables left).
    Never commits."""
    await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": change_log._DELETION_LOCK_KEY})
    active = (await db.execute(
        select(func.count()).select_from(ExtractionRun).where(ExtractionRun.status.in_(_ACTIVE))
    )).scalar_one()
    if active:
        raise FixAborted(f"{active} active extraction run(s); refusing to run during a run")

    changed = 0
    for article in (await db.execute(_candidates())).scalars().all():
        new = latex_tables_to_markdown(article.content_markdown)
        if new == article.content_markdown:
            continue
        article.content_markdown = new
        await change_log.record_change(db, article=article, change_type="updated", run_id=None)
        changed += 1
    await db.flush()
    left = sum(a.content_markdown.count(_MARK)
               for a in (await db.execute(_candidates())).scalars().all())
    return changed, left


async def run(db_url: str, apply: bool) -> int:
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    url = make_url(db_url)
    print(f"target: {url.host}:{url.port}/{url.database}  mode: {'APPLY' if apply else 'dry run'}")
    engine = create_async_engine(db_url, poolclass=NullPool)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            try:
                n, left = await fix(db)
            except BaseException:
                await db.rollback()
                raise
            await (db.commit() if apply else db.rollback())
            print(f"articles rewritten: {n}; LaTeX tables left: {left}",
                  "COMMITTED" if apply else "ROLLED BACK")
            return n
    finally:
        await engine.dispose()


if __name__ == "__main__":
    import argparse
    import asyncio
    import sys

    from app.core.config import settings

    ap = argparse.ArgumentParser(description="Convert stored LaTeX tables to Markdown (one-off).")
    ap.add_argument("--db-url", default=settings.database_url)
    ap.add_argument("--apply", action="store_true", help="commit (default: dry run, rolled back)")
    args = ap.parse_args()
    try:
        asyncio.run(run(args.db_url, args.apply))
    except FixAborted as exc:
        print(f"ABORTED: {exc}", file=sys.stderr)
        sys.exit(1)
