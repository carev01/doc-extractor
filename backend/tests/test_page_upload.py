"""Uploaded-page sources: a page saved in the operator's browser, never fetched.

Some vendors must not be scraped (Cohesity's login-walled portal). The operator
saves the page — the .html alone, or a .zip of a browser's "complete" save with
its ``<name>_files/`` folder — and uploads it; a run turns it into one article
through the site's own profile, without any request to the vendor.
"""
import io
import os
import sys
import zipfile

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core.config import settings
from app.core.database import get_db
from app.main import app
from app.models import Article, ArticleImage, DocumentationSource, ExtractionRun, Product, Vendor
from app.models.extraction_run import RunStatus
from app.services import page_upload
from app.services.firecrawl import firecrawl_service
from app.services.queue import claim_next_run
from tests.db_reset import reset_schema

TEST_DATABASE_URL = settings.database_url.rsplit("/", 1)[0] + "/docextractor_test"
URL = "https://docs.cohesity.com/docs/supportmatrix/Matrix/CrossVersionSupportMatrix.htm"

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
OK_SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"><circle r="8"/></svg>'

PAGE = """<html><head><title>Matrix</title></head><body>
<div data-slot="sidebar-wrapper"><nav>sidebar</nav></div>
<main><article class="prose"><h1>Third-Party Software Support Matrix</h1>
<p>Legends:</p><p><img src="./Matrix_files/cdn" alt=""> - Supported</p>
<table><tr><th></th><th>7.5</th></tr><tr><td>OpenShift</td><td><img src="./Matrix_files/cdn" alt=""></td></tr></table>
<p><img src="./Matrix_files/diagram.png" alt="Topology"></p>
<p><img src="https://cdn.example.com/remote.png" alt="Remote"></p>
<p><img src="./Matrix_files/missing.png" alt="Missing"></p>
</article></main></body></html>"""


def _zip(page=PAGE, files=None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Matrix.html", page)
        for name, data in (files if files is not None else {
            "Matrix_files/cdn": OK_SVG, "Matrix_files/diagram.png": PNG,
        }).items():
            zf.writestr(name, data)
    return buf.getvalue()


@pytest.fixture(autouse=True)
def _dirs(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "pdf_dir", str(tmp_path / "pdf"))
    monkeypatch.setattr(settings, "media_dir", str(tmp_path / "media"))


# ── The upload itself ────────────────────────────────────────────────────────

def test_an_html_save_and_a_complete_save_zip_are_accepted():
    assert page_upload.validate_upload("Matrix.html", PAGE.encode()) == ".html"
    assert page_upload.validate_upload("Matrix.zip", _zip()) == ".zip"


@pytest.mark.parametrize("name,data", [
    ("notes.txt", b"just text"),
    ("broken.zip", b"PK\x03\x04broken"),
])
def test_anything_else_is_refused(name, data):
    with pytest.raises(page_upload.PageUploadError):
        page_upload.validate_upload(name, data)


def test_a_zip_without_a_page_is_refused():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Matrix_files/diagram.png", PNG)
    with pytest.raises(page_upload.PageUploadError):
        page_upload.validate_upload("x.zip", buf.getvalue())


def test_a_zips_own_images_are_inlined_and_the_rest_left_alone():
    page_upload.store_page("s1", _zip(), ".zip")
    html = page_upload.load_page("s1")
    assert "data:image/svg+xml;base64," in html   # extensionless "cdn" sniffed as SVG
    assert "data:image/png;base64," in html
    assert "https://cdn.example.com/remote.png" in html   # not in the zip: stays a link
    assert "./Matrix_files/missing.png" in html


def test_a_path_out_of_the_archive_reads_nothing():
    page = PAGE.replace("./Matrix_files/diagram.png", "../../../etc/passwd")
    page_upload.store_page("s2", _zip(page), ".zip")
    assert "../../../etc/passwd" in page_upload.load_page("s2")


def test_a_new_upload_replaces_the_other_format():
    page_upload.store_page("s3", _zip(), ".zip")
    page_upload.store_page("s3", PAGE.encode(), ".html")
    assert page_upload.stored_page_path("s3").endswith(".html")
    assert not os.path.exists(page_upload.page_path_for("s3", ".zip"))


# ── A run, end to end ────────────────────────────────────────────────────────

@pytest_asyncio.fixture
async def factory():
    engine = create_async_engine(TEST_DATABASE_URL, echo=False, poolclass=NullPool)
    f = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(reset_schema)

    async def override_get_db():
        async with f() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    yield f
    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.fixture
def no_network(monkeypatch):
    async def refuse(*a, **k):
        raise AssertionError("an uploaded page must never reach the network")
    monkeypatch.setattr(firecrawl_service, "fetch_raw", refuse)
    monkeypatch.setattr(firecrawl_service, "_download_images", refuse)
    monkeypatch.setattr(firecrawl_service, "_resolve_profile", refuse)


async def _product(f):
    async with f() as s:
        v = Vendor(name="Cohesity"); s.add(v); await s.flush()
        p = Product(vendor_id=v.id, name="DataProtect"); s.add(p); await s.commit()
        return p.id


async def _upload(path, data, **form):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        if path.endswith("/html") and "product_id" not in form:
            return await c.put(path, files={"file": ("Matrix.zip", data, "application/zip")})
        return await c.post(path, data=form, files={"file": ("Matrix.zip", data, "application/zip")})


async def _run_queued(f, sid):
    async with f() as db:
        run = await claim_next_run(db, "w", side_lane=True)  # no browser: side-lane work
        assert run is not None and run.source_id == sid
    async with f() as db:
        done = await firecrawl_service.extract_source(db, sid, run_id=run.id)
        await db.commit()  # as the worker does
        return done


@pytest.mark.asyncio
async def test_an_uploaded_page_becomes_one_article_without_a_request(factory, no_network):
    pid = await _product(factory)
    r = await _upload("/api/sources/html", _zip(), product_id=str(pid),
                      name="Third-Party Software Support Matrix", page_url=URL)
    assert r.status_code == 201, r.text
    body = r.json()
    assert (body["source_type"], body["base_url"]) == ("html", URL)

    run = await _run_queued(factory, __import__("uuid").UUID(body["id"]))
    assert run.status == RunStatus.COMPLETED, run.error_message

    async with factory() as s:
        art = (await s.execute(select(Article))).scalar_one()
        imgs = (await s.execute(select(ArticleImage))).scalars().all()
    assert (art.title, art.source_url) == ("Third-Party Software Support Matrix", URL)
    md = art.content_markdown
    assert "sidebar" not in md                       # scoped to <article> by the site's profile
    assert "| OpenShift | Supported |" in md          # legend icon read as its label
    assert "https://cdn.example.com/remote.png" in md  # left as a link, never fetched
    assert "base64" not in md
    assert len(imgs) == 1 and imgs[0].alt_text == "Topology"  # the zip's own image, stored


@pytest.mark.asyncio
async def test_a_newer_save_updates_the_article(factory, no_network):
    pid = await _product(factory)
    r = await _upload("/api/sources/html", _zip(), product_id=str(pid), name="Matrix", page_url=URL)
    sid = __import__("uuid").UUID(r.json()["id"])
    await _run_queued(factory, sid)

    r = await _upload(f"/api/sources/{sid}/html", _zip(PAGE.replace("OpenShift", "OpenShift 4.17")))
    assert r.status_code == 200, r.text
    run = await _run_queued(factory, sid)
    assert run.status == RunStatus.COMPLETED and run.articles_updated == 1
    async with factory() as s:
        assert "OpenShift 4\\.17" in (await s.execute(select(Article))).scalar_one().content_markdown


@pytest.mark.asyncio
async def test_a_page_saved_logged_out_fails_the_run_and_says_why(factory, no_network):
    pid = await _product(factory)
    shell = "<html><body><div data-slot='sidebar-wrapper'>Sign In</div></body></html>"
    r = await _upload("/api/sources/html", _zip(shell, {}), product_id=str(pid), name="M", page_url=URL)
    run = await _run_queued(factory, __import__("uuid").UUID(r.json()["id"]))
    assert run.status == RunStatus.FAILED and "logged in" in run.error_message
    async with factory() as s:
        assert (await s.execute(select(Article))).first() is None


@pytest.mark.asyncio
async def test_the_page_address_must_be_a_url(factory):
    pid = await _product(factory)
    r = await _upload("/api/sources/html", _zip(), product_id=str(pid), name="M", page_url="Matrix.htm")
    assert r.status_code == 422
