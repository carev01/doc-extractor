"""A login-walled PDF is downloaded while its session is live, converted later.

PDF conversions run one at a time and a big guide takes hours, while a session
can last 30 minutes (Cohesity): a queue of login-walled PDFs used to download
each file only when its conversion started, so every run after the first half
hour failed on "needs login". The worker now stages each queued run's file in
the PDF cache right away (``run.pdf_hash``), and a run with a staged file
converts it without asking for a session.
"""
import hashlib
import os
import sys
import time

import fitz
from cryptography.fernet import Fernet
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core.config import settings
from app.models import Article, DocumentationSource, ExtractionRun, Product, Vendor
from app.models.auth_realm import AuthRealm, RealmStatus
from app.models.extraction_run import RunStatus
from app.services import pdf_cache, pdf_prefetch
from app.services.firecrawl import FirecrawlService
from app.services.pdf_convert import ConvertedDoc
import app.services.pdf_import as pdf_import
from tests.db_reset import reset_schema

TEST_DATABASE_URL = settings.database_url.rsplit("/", 1)[0] + "/docextractor_test"
pytestmark = pytest.mark.asyncio


def _pdf() -> bytes:
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "Hello")
    doc.set_toc([[1, "Intro", 1]])
    return doc.tobytes()


PDF = _pdf()


@pytest_asyncio.fixture
async def factory(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "pdf_dir", str(tmp_path / "pdf"))
    monkeypatch.setattr(settings, "pdf_cache_dir", str(tmp_path / "cache"))
    monkeypatch.setattr(settings, "secret_key", Fernet.generate_key().decode())
    pdf_prefetch._refused.clear()
    engine = create_async_engine(TEST_DATABASE_URL, echo=False, poolclass=NullPool)
    f = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(reset_schema)
    yield f
    await engine.dispose()


@pytest.fixture(autouse=True)
def fake_convert(monkeypatch):
    async def convert(pdf_bytes, on_poll=None, on_progress=None):
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        texts = [p.get_text("text").strip() for p in doc]
        md = "\n\n".join(f"{'#' * lvl} {t}\n\n{texts[max(0, pg - 1)]}" for lvl, t, pg in doc.get_toc())
        return ConvertedDoc(markdown=md, headings=[], page_texts=texts,
                            table_pages=set(), images=[], engine="fake")
    monkeypatch.setattr(pdf_import, "convert_pdf", convert)


@pytest.fixture
def downloads(monkeypatch):
    """Records each download's cookies; serves PDF unless told otherwise."""
    seen = {"calls": [], "body": PDF}

    async def fetch(url, cookies=None):
        seen["calls"].append([c["name"] for c in cookies or []])
        if isinstance(seen["body"], Exception):
            raise seen["body"]
        return seen["body"]

    async def browser(url, cookies):
        return seen["body"] if not isinstance(seen["body"], Exception) else b""

    monkeypatch.setattr(pdf_import, "_fetch_url_bytes", fetch)
    monkeypatch.setattr(pdf_import, "_fetch_url_bytes_via_browser", browser)
    return seen


def _cookies(expires_in: float):
    return {"cookies": [{"name": "auth_session", "value": "v", "domain": "docs.example.com",
                         "expires": time.time() + expires_in}], "origins": []}


async def _setup(f, *, realm=True, expires_in=1800.0, template=None):
    async with f() as s:
        v = Vendor(name="V"); s.add(v); await s.flush()
        p = Product(vendor_id=v.id, name="P"); s.add(p); await s.flush()
        rid = None
        if realm:
            r = AuthRealm(name="Docs", login_domain="docs.example.com", auth_type="cookie",
                          browserless_profile_name="docs", state_snapshot=_cookies(expires_in),
                          status=RealmStatus.ACTIVE)
            s.add(r); await s.flush(); rid = r.id
        src = DocumentationSource(product_id=p.id, name="Guide", source_type="pdf",
                                  base_url="https://docs.example.com/g.pdf",
                                  auth_realm_id=rid, url_template=template)
        s.add(src); await s.flush()
        run = ExtractionRun(source_id=src.id, status=RunStatus.PENDING)  # as enqueue_run queues it
        s.add(run); await s.commit()
        return src.id, run.id, rid


async def test_a_queued_login_walled_pdf_is_downloaded_while_the_session_is_live(factory, downloads):
    _, run_id, _ = await _setup(factory)
    assert await pdf_prefetch.prefetch_one(factory) is True
    async with factory() as s:
        run = await s.get(ExtractionRun, run_id)
    assert run.pdf_hash == hashlib.sha256(PDF).hexdigest()
    assert run.status == RunStatus.PENDING
    assert pdf_cache.load_pdf(run.pdf_hash) == PDF
    assert downloads["calls"] == [["auth_session"]]          # sent with the realm's cookies
    assert await pdf_prefetch.prefetch_one(factory) is False  # nothing left to stage
    assert len(downloads["calls"]) == 1


async def test_the_run_converts_the_staged_file_after_the_session_expired(factory, downloads):
    sid, run_id, realm_id = await _setup(factory)
    await pdf_prefetch.prefetch_one(factory)
    async with factory() as s:                    # 30 minutes later
        r = await s.get(AuthRealm, realm_id)
        r.state_snapshot = _cookies(-60)
        r.status = RealmStatus.EXPIRED       # another run hit the login wall
        await s.commit()
    downloads["body"] = RuntimeError("would need the session")

    async with factory() as s:
        await FirecrawlService().extract_source(s, sid, run_id=run_id)
        await s.commit()
    async with factory() as s:
        run = await s.get(ExtractionRun, run_id)
        arts = (await s.execute(select(Article).where(Article.source_id == sid))).scalars().all()
    assert run.status == RunStatus.COMPLETED, run.error_message
    assert [a.title for a in arts] == ["Intro"]
    assert len(downloads["calls"]) == 1                      # the staged copy, never re-fetched
    assert not pdf_cache.has_pdf(run.pdf_hash)               # cleaned up like any run's copy


@pytest.mark.parametrize("kw", [
    {"expires_in": -60},                      # session already dead
    {"template": "https://docs.example.com/{version}/g.pdf"},   # URL resolved at run start
    {"realm": False},                         # public: downloaded on its turn as before
])
async def test_nothing_is_staged_when_the_file_must_wait_for_its_run(factory, downloads, kw):
    _, run_id, _ = await _setup(factory, **kw)
    assert await pdf_prefetch.prefetch_one(factory) is False
    async with factory() as s:
        assert (await s.get(ExtractionRun, run_id)).pdf_hash is None
    assert downloads["calls"] == []


async def test_a_login_page_is_never_staged_or_retried_in_a_loop(factory, downloads):
    _, run_id, _ = await _setup(factory)
    downloads["body"] = b"<html>Sign in</html>"
    assert await pdf_prefetch.prefetch_one(factory) is False
    assert await pdf_prefetch.prefetch_one(factory) is False
    async with factory() as s:
        assert (await s.get(ExtractionRun, run_id)).pdf_hash is None
    assert len(downloads["calls"]) == 1
