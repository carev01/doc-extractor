import os
import sys
import uuid

import fitz
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncSession, async_sessionmaker, create_async_engine,
)
from sqlalchemy.pool import NullPool

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core.config import settings
from app.core.database import Base
from tests.db_reset import reset_schema
from app.models import Vendor, Product, DocumentationSource, ExtractionRun, Article
from app.models.extraction_run import RunStatus
from app.services.firecrawl import FirecrawlService
from app.services.pdf_convert import ConvertedDoc
from app.services.pdf_import import pdf_path_for, PdfAcquireError
import app.services.pdf_import as _pdf_import_mod

TEST_DATABASE_URL = settings.database_url.rsplit("/", 1)[0] + "/docextractor_test"
pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def factory():
    engine = create_async_engine(TEST_DATABASE_URL, echo=False, poolclass=NullPool)
    f = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(reset_schema)
    yield f
    await engine.dispose()


@pytest_asyncio.fixture(autouse=True)
async def patch_convert_pdf(monkeypatch):
    """Patch convert_pdf in the pdf_import namespace so tests don't depend on
    docling-serve availability. The fake generates ATX-heading markdown from the
    PDF's actual outline so split_into_segments can find section boundaries.
    For corrupt PDFs, fitz.open raises naturally and the run is marked failed."""
    async def fake_convert(pdf_bytes, on_poll=None, on_progress=None):
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        try:
            toc = doc.get_toc(simple=True)
            page_texts = [
                doc[i].get_text("text").strip()
                for i in range(doc.page_count)
            ]
        finally:
            doc.close()

        lines = []
        if toc:
            for level, title, page1 in toc:
                p = max(0, page1 - 1)
                text = page_texts[p] if p < len(page_texts) else ""
                lines.append(f"{'#' * level} {title}\n\n{text}")
        else:
            lines = [t for t in page_texts if t] or ["content"]

        md = "\n\n".join(lines)
        return ConvertedDoc(
            markdown=md, headings=[], page_texts=page_texts,
            table_pages=set(), images=[], engine="fake",
        )

    monkeypatch.setattr(_pdf_import_mod, "convert_pdf", fake_convert)


async def test_extract_source_runs_pdf_pipeline(factory, tmp_path):
    settings.pdf_dir = str(tmp_path)
    async with factory() as s:
        v = Vendor(name="V"); s.add(v); await s.flush()
        p = Product(vendor_id=v.id, name="P"); s.add(p); await s.flush()
        src = DocumentationSource(product_id=p.id, name="M",
                                  base_url="file://x.pdf", source_type="pdf")
        s.add(src); await s.flush()
        run = ExtractionRun(source_id=src.id); s.add(run); await s.commit()
        sid, rid = src.id, run.id
    doc = fitz.open(); doc.new_page().insert_text((72, 72), "Hello")
    doc.set_toc([[1, "Intro", 1]])
    with open(pdf_path_for(sid, str(tmp_path)), "wb") as fh:
        fh.write(doc.tobytes())

    svc = FirecrawlService()
    async with factory() as s:
        await svc.extract_source(s, sid, run_id=rid)
        await s.commit()

    async with factory() as s:
        run = await s.get(ExtractionRun, rid)
        assert run.status == RunStatus.COMPLETED
        n = (await s.execute(select(Article).where(Article.source_id == sid))).scalars().all()
        assert len(n) == 1 and n[0].title == "Intro"


async def test_corrupt_pdf_marks_run_failed_not_orphaned(factory, tmp_path):
    settings.pdf_dir = str(tmp_path)
    async with factory() as s:
        v = Vendor(name="V"); s.add(v); await s.flush()
        p = Product(vendor_id=v.id, name="P"); s.add(p); await s.flush()
        src = DocumentationSource(product_id=p.id, name="M",
                                  base_url="file://x.pdf", source_type="pdf")
        s.add(src); await s.flush()
        run = ExtractionRun(source_id=src.id); s.add(run); await s.commit()
        sid, rid = src.id, run.id
    # A file with PDF content-type bytes that PyMuPDF cannot parse.
    with open(pdf_path_for(sid, str(tmp_path)), "wb") as fh:
        fh.write(b"%PDF-1.4 not actually a valid pdf body")

    svc = FirecrawlService()
    async with factory() as s:
        await svc.extract_source(s, sid, run_id=rid)
        await s.commit()

    # The run must be FAILED (with a message) — never left orphaned in RUNNING.
    async with factory() as s:
        run = await s.get(ExtractionRun, rid)
        assert run.status == RunStatus.FAILED
        assert run.error_message
        src = await s.get(DocumentationSource, sid)
        assert src.status.value == "failed"


async def _pdf_url_source(factory):
    async with factory() as s:
        v = Vendor(name="V"); s.add(v); await s.flush()
        p = Product(vendor_id=v.id, name="P"); s.add(p); await s.flush()
        src = DocumentationSource(product_id=p.id, name="M",
                                  base_url="https://docs.example.com/g.pdf", source_type="pdf")
        s.add(src); await s.flush()
        run = ExtractionRun(source_id=src.id); s.add(run); await s.commit()
        return src.id, run.id


async def test_retryable_acquire_error_propagates_not_failed(factory, monkeypatch):
    # A transient download failure (retryable PdfAcquireError, e.g. a Browserless
    # 502) must PROPAGATE so the worker can requeue it with backoff — extract_source
    # must NOT swallow it by committing the run FAILED.
    sid, rid = await _pdf_url_source(factory)

    async def boom(*a, **k):
        raise PdfAcquireError("browser download failed: status=502", retryable=True)

    monkeypatch.setattr(_pdf_import_mod, "run_pdf_extraction", boom)

    svc = FirecrawlService()
    with pytest.raises(PdfAcquireError):
        async with factory() as s:
            await svc.extract_source(s, sid, run_id=rid)

    async with factory() as s:
        run = await s.get(ExtractionRun, rid)
        assert run.status != RunStatus.FAILED   # left for the worker to requeue


async def test_non_retryable_acquire_error_marks_failed(factory, monkeypatch):
    # A permanent acquire failure still hard-fails (no infinite requeue).
    sid, rid = await _pdf_url_source(factory)

    async def boom(*a, **k):
        raise PdfAcquireError("missing uploaded file", retryable=False)

    monkeypatch.setattr(_pdf_import_mod, "run_pdf_extraction", boom)

    svc = FirecrawlService()
    async with factory() as s:
        await svc.extract_source(s, sid, run_id=rid)
        await s.commit()

    async with factory() as s:
        run = await s.get(ExtractionRun, rid)
        assert run.status == RunStatus.FAILED


MANUAL_PDF_TMPL = (
    "https://dl.dell.com/content/{rev}-dell-avamar-{version_dashed}-"
    "administration-guide.pdf?language=en-us"
)


async def _manual_pdf_source(factory, base_url):
    async with factory() as s:
        v = Vendor(name="Dell"); s.add(v); await s.flush()
        p = Product(vendor_id=v.id, name="Avamar", version="19.13"); s.add(p); await s.flush()
        src = DocumentationSource(
            product_id=p.id, name="Administration Guide", base_url=base_url,
            source_type="pdf", platform="manual_page_pdf", url_template=MANUAL_PDF_TMPL,
            profile_config={"manual_page": "https://www.dell.com/support/manuals/"
                            "en-us/avamar-server/avamar_administration_guide_{version}"},
        )
        s.add(src); await s.flush()
        run = ExtractionRun(source_id=src.id); s.add(run); await s.commit()
        return src.id, run.id


async def test_pdf_run_resolves_the_rev_token_before_downloading(factory, monkeypatch):
    """A bump that couldn't resolve Dell's manual id carries the old one; the next
    PDF run must look it up before acquiring, or it re-imports the old release."""
    from app.services.profiles.manual_page_pdf import PROFILE

    sid, rid = await _manual_pdf_source(
        factory, "https://dl.dell.com/content/manual25955871-dell-avamar-19-13-"
                  "administration-guide.pdf?language=en-us")
    asked, fetched = [], []

    async def fake_resolve(self, template, version, scraper, source=None):
        asked.append((version, source.profile_config["manual_page"]))
        return "manual99999999"

    async def fake_run(service, db, source, run, run_pk, auth_state=None):
        fetched.append(source.base_url)
        return run

    monkeypatch.setattr(PROFILE, "resolve_revision", fake_resolve.__get__(PROFILE))
    monkeypatch.setattr(_pdf_import_mod, "run_pdf_extraction", fake_run)

    async with factory() as s:
        await FirecrawlService().extract_source(s, sid, run_id=rid)
        await s.commit()

    assert asked and asked[0][0] == "19.13"
    assert fetched == ["https://dl.dell.com/content/manual99999999-dell-avamar-19-13-"
                       "administration-guide.pdf?language=en-us"]


async def test_pdf_run_keeps_base_url_when_the_lookup_fails(factory, monkeypatch):
    from app.services.profiles.manual_page_pdf import PROFILE

    base = ("https://dl.dell.com/content/manual25955871-dell-avamar-19-13-"
            "administration-guide.pdf?language=en-us")
    sid, rid = await _manual_pdf_source(factory, base)
    fetched = []

    async def fake_resolve(self, template, version, scraper, source=None):
        return None

    async def fake_run(service, db, source, run, run_pk, auth_state=None):
        fetched.append(source.base_url)
        return run

    monkeypatch.setattr(PROFILE, "resolve_revision", fake_resolve.__get__(PROFILE))
    monkeypatch.setattr(_pdf_import_mod, "run_pdf_extraction", fake_run)

    async with factory() as s:
        await FirecrawlService().extract_source(s, sid, run_id=rid)
        await s.commit()
    assert fetched == [base]
