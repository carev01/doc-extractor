"""A page that yields no content is listed on the run for retry, like a blocked one.

Red Hat's 317-page OADP run (2026-12-25) finished COMPLETED with two pages
rendered empty, named only in the log; both loaded fine minutes later. Not every
contentless page is worth listing, though: ~25 sources carry TOC links that never
were documentation (YouTube, a status page, ``cshelp.html``). So a page is listed
when a live article for it exists, or when it was *rendered* (a slow render is
transient; a static 200 without a body is not) on the source's own host.
"""
import os
import sys
from datetime import datetime, timezone

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import app.services.browserless as browserless_mod
from app.core.config import settings
from app.models import Article, DocumentationSource, ExtractionRun, Product, Vendor
from app.models.auth_realm import AuthRealm, RealmStatus
from app.services.firecrawl import (
    _BLOCKED_MSG,
    _UNREAD_MSG,
    _NullCheckpoint,
    _pending_message,
    firecrawl_service as svc,
)
from tests.db_reset import reset_schema

TEST_DATABASE_URL = settings.database_url.rsplit("/", 1)[0] + "/docextractor_test"
BASE = "https://docs.example.com/guide"


@pytest_asyncio.fixture
async def db():
    engine = create_async_engine(TEST_DATABASE_URL, echo=False, poolclass=NullPool)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(reset_schema)
    async with factory() as s:
        yield s
    await engine.dispose()


def _patch(monkeypatch, obj, name, value):
    """Shadow a method on a shared singleton. ``monkeypatch.setattr`` would undo by
    *setting* the old bound method on the instance, hiding later class patches."""
    monkeypatch.setitem(vars(obj), name, value)


async def _seed(db, realm=False):
    v = Vendor(name="V"); db.add(v); await db.flush()
    p = Product(vendor_id=v.id, name="P"); db.add(p); await db.flush()
    r = None
    if realm:
        r = AuthRealm(name="R", login_domain="docs.example.com",
                      browserless_profile_name="r", status=RealmStatus.ACTIVE)
        db.add(r); await db.flush()
    src = DocumentationSource(product_id=p.id, name="S", base_url=BASE,
                              auth_realm_id=r.id if r else None)
    db.add(src); await db.flush()
    run = ExtractionRun(source_id=src.id); db.add(run); await db.commit()
    return src, run


async def _store(db, src, url, removed=False):
    db.add(Article(source_id=src.id, title="T", source_url=url, topic_key=url,
                   content_markdown="old", content_html="<p>old</p>", content_hash="h",
                   removed_at=datetime.now(timezone.utc) if removed else None))
    await db.commit()


def _entries(*urls):
    return {u: {"title": f"T {i}", "topic_key": u, "toc_entry_id": None, "sort_order": i}
            for i, u in enumerate(urls)}


async def _pending(db, run):
    run_id = inspect(run).identity[0]   # a rollback may have expired the instance
    items = (await db.execute(
        select(ExtractionRun.blocked_pending).where(ExtractionRun.id == run_id)
    )).scalar_one()
    return {i["url"]: i.get("reason") for i in items or []}


async def _browserless(db, src, run, monkeypatch, results):
    async def render(url, **kw):
        out = results[url]
        if isinstance(out, Exception):
            raise out
        return {"innerHtml": out, "title": "", "bodyText": ""}
    _patch(monkeypatch, browserless_mod.browserless_client, "warmup_render", render)
    await svc._scrape_via_browserless(
        db, src.id, run.id, _entries(*results), content_spec={"selector": "main"})


class _Raw:
    def content_config(self):
        return {}

    def extract_content_html(self, raw, url):
        return raw if "<p>" in raw else None


async def _raw(db, src, run, monkeypatch, results, **kw):
    async def fetch_raw(url, **_):
        out = results[url]
        if isinstance(out, int):
            req = httpx.Request("GET", url)
            raise httpx.HTTPStatusError(str(out), request=req, response=httpx.Response(out, request=req))
        return out
    _patch(monkeypatch, svc, "fetch_raw", fetch_raw)
    await svc._scrape_via_raw_http(
        db, src.id, run.id, _entries(*results), _Raw(), _NullCheckpoint(), **kw)


@pytest.mark.asyncio
async def test_an_empty_or_failed_render_is_listed(db, monkeypatch):
    src, run = await _seed(db)
    await _browserless(db, src, run, monkeypatch, {
        BASE + "/empty": "", BASE + "/ok": "<p>Real article body.</p>",
        BASE + "/timeout": browserless_mod.BrowserlessError("408"),
        "https://status.example.net/": "",
    })
    assert await _pending(db, run) == {BASE + "/empty": "unread", BASE + "/timeout": "unread"}


@pytest.mark.asyncio
async def test_a_static_page_is_listed_only_when_an_article_would_go_stale(db, monkeypatch):
    src, run = await _seed(db)
    for name in ("stale", "forbidden", "gone"):
        await _store(db, src, f"{BASE}/{name}")
    await _store(db, src, BASE + "/retired", removed=True)
    await _raw(db, src, run, monkeypatch, {
        BASE + "/stale": "<div></div>", BASE + "/forbidden": 403, BASE + "/gone": 404,
        BASE + "/retired": "<div></div>", BASE + "/cshelp.html": "<div></div>",
        BASE + "/ok": "<p>Real article body.</p>",
    })
    assert await _pending(db, run) == {BASE + "/stale": "unread", BASE + "/forbidden": "unread"}


@pytest.mark.asyncio
async def test_an_empty_batch_page_is_listed(db, monkeypatch):
    src, run = await _seed(db)
    a, b, c = BASE + "/a", BASE + "/b", BASE + "/c"

    async def status(url):
        if "skip=" in url:
            return {"status": "completed", "data": []}
        return {"status": "completed", "data": [
            {"metadata": {"sourceURL": a}, "markdown": "", "html": ""},
            {"metadata": {"sourceURL": b}, "markdown": "Real article body.", "html": ""}]}

    async def empty(url, **kw):
        return "", "", None, None

    async def down(url, **kw):
        raise httpx.ReadTimeout("slow")

    _patch(monkeypatch, svc, "_get_batch_status", status)
    _patch(monkeypatch, svc, "_scrape_article", empty)
    _patch(monkeypatch, svc, "_scrape_article_with_retry", down)   # c was dropped by the batch
    _patch(monkeypatch, svc, "EMPTY_CONTENT_RETRY_DELAY", 0)
    await svc._poll_batch_and_process(db, src.id, run.id, _entries(a, b, c), "job")
    assert await _pending(db, run) == {a: "unread", c: "unread"}


@pytest.mark.asyncio
async def test_rereading_known_failures_never_expires_the_session(db, monkeypatch):
    """A retry list is all failures by construction: neither the streak nor the
    failure-rate guard may read that as a dead login."""
    src, run = await _seed(db, realm=True)
    urls = [f"{BASE}/{i}" for i in range(20)]
    for u in urls:
        await _store(db, src, u)

    async def fetch_raw(url, **_):
        return "<div></div>"
    _patch(monkeypatch, svc, "fetch_raw", fetch_raw)
    items = [{"url": u, "title": "T", "toc_entry_id": None, "sort_order": 0, "topic_key": u}
             for u in urls]
    await svc._rescrape_blocked(db, src, run.id, items, _Raw(), None, "raw_http", [], None)
    assert set(await _pending(db, run)) == set(urls)
    realm = (await db.execute(select(AuthRealm))).scalar_one()
    assert realm.status == RealmStatus.ACTIVE


def test_the_message_blames_bot_protection_only_for_blocked_pages():
    unread, blocked = {"url": "a", "reason": "unread"}, {"url": "b"}
    assert _pending_message([unread]) == _UNREAD_MSG
    assert _pending_message([unread, blocked]) == _BLOCKED_MSG


@pytest.mark.asyncio
async def test_a_retry_that_errors_out_keeps_its_list(db, monkeypatch):
    """It read nothing, so it must not report every page as recovered."""
    src, run = await _seed(db)
    run.blocked_pending = [{"url": BASE + "/a", "title": "A", "reason": "unread"}]
    await db.commit()

    async def ok(*a, **k):
        return _Raw()

    async def boom(*a, **k):
        raise RuntimeError("scraper down")
    _patch(monkeypatch, svc, "_check_available", ok)
    _patch(monkeypatch, svc, "_resolve_profile", ok)
    _patch(monkeypatch, svc, "_rescrape_blocked", boom)
    done = await svc.retry_blocked_run(db, src.id, run.id)
    assert [i["url"] for i in done.blocked_pending] == [BASE + "/a"]
    assert done.error_message == _UNREAD_MSG
