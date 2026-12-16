"""Uploaded-page sources: a page an operator saved from their browser.

Some vendors must not be scraped (a login-walled portal whose terms make
automated access a risk — Cohesity's docs.cohesity.com). For such a page the
operator saves the HTML from their own logged-in browser and uploads it; the
source (``source_type="html"``) stores the file, and a run turns it into one
article exactly as a fetched page would be: the site's profile scopes the body
(chosen from the platform pin, else detected offline from the file), the usual
conversion, versioning and delta-feed rows apply.

The upload is either the ``.html`` alone or a ``.zip`` of what the browser's
"Save page as… (complete)" writes: the page plus its ``<name>_files/`` folder.
From a zip, every ``<img>`` whose file is in the archive is inlined (as a
``data:`` URI) before scoping, so it is stored like any article image —
content-addressed, so an unchanged image keeps its name across re-uploads — and
can be described. The archive is read in memory, never extracted to disk (no
path in it can escape), with per-file and total size caps.

Nothing here contacts the vendor: ``base_url`` is the page's real URL, used as
the article's identity and link only; no realm, no revision lookup, and an
image the upload doesn't contain stays a link
(``process_article_result(fetch_images=False)``). A scheduled run simply
re-reads the stored file; uploading a newer save queues a run, and a changed
body becomes a new version like any other update.
"""
import base64
import io
import logging
import os
import posixpath
import zipfile
from urllib.parse import unquote
from datetime import datetime, timezone

from bs4 import BeautifulSoup
from sqlalchemy import delete, select

from app.core.config import settings
from app.models.extraction_run import ExtractionRun, RunStatus
from app.models.source import SourceStatus
from app.models.toc import TOCEntry
from app.services.html_to_md import html_to_markdown
from app.services.profiles import registry as profile_registry
from app.services.profiles.content_scope import scope_content_html
from app.services.profiles.detector import detect_platform

logger = logging.getLogger(__name__)


class PageUploadError(Exception):
    """The uploaded page can't become an article (missing file, no body)."""


def page_dir() -> str:
    # Rides the PDF volume, which is already persisted and mounted by the worker.
    return os.path.join(settings.pdf_dir, "pages")


MAX_UPLOAD_BYTES = 100 * 1024 * 1024
_MAX_MEMBER_BYTES = 25 * 1024 * 1024
_MAX_TOTAL_BYTES = 300 * 1024 * 1024
_EXTS = (".html", ".zip")


def page_path_for(source_id, ext: str = ".html") -> str:
    return os.path.join(page_dir(), f"{source_id}{ext}")


def stored_page_path(source_id) -> str | None:
    for ext in _EXTS:
        path = page_path_for(source_id, ext)
        if os.path.exists(path):
            return path
    return None


def validate_upload(filename: str | None, data: bytes) -> str:
    """The stored extension for an upload, or raise ``PageUploadError``."""
    if len(data) > MAX_UPLOAD_BYTES:
        raise PageUploadError("The upload exceeds the 100 MB limit")
    name = (filename or "").lower()
    if data[:4] == b"PK\x03\x04" or name.endswith(".zip"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                _html_member(zf)
        except zipfile.BadZipFile as exc:
            raise PageUploadError("The zip file can't be read") from exc
        return ".zip"
    if name.endswith((".html", ".htm")) or b"<html" in data[:4096].lower():
        return ".html"
    raise PageUploadError("Upload the saved page (.html) or a .zip of it with its files folder")


def store_page(source_id, data: bytes, ext: str) -> None:
    os.makedirs(page_dir(), exist_ok=True)
    for other in _EXTS:
        if other != ext and os.path.exists(page_path_for(source_id, other)):
            os.remove(page_path_for(source_id, other))
    with open(page_path_for(source_id, ext), "wb") as fh:
        fh.write(data)


def _html_member(zf: zipfile.ZipFile) -> zipfile.ZipInfo:
    """The saved page: the shallowest .html/.htm in the archive (a browser's
    complete save puts the page at the top and its files one folder down)."""
    pages = [i for i in zf.infolist()
             if not i.is_dir() and i.filename.lower().endswith((".html", ".htm"))
             and not i.filename.startswith("__MACOSX/")]
    if not pages:
        raise PageUploadError("The zip holds no .html page")
    return min(pages, key=lambda i: (i.filename.count("/"), -i.file_size))


def _sniff_image(data: bytes) -> str | None:
    head = data[:512].lstrip()
    if data.startswith(b"\x89PNG"):
        return "png"
    if data.startswith(b"\xff\xd8"):
        return "jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in data[:2048]):
        return "svg+xml"
    return None


def _inline_zip_images(zf: zipfile.ZipFile, page: zipfile.ZipInfo, raw: str) -> str:
    """Point every ``<img>`` whose file the archive holds at an inline copy."""
    soup = BeautifulSoup(raw, "html.parser")
    names = {i.filename: i for i in zf.infolist() if not i.is_dir()}
    base = posixpath.dirname(page.filename)
    budget = _MAX_TOTAL_BYTES
    cache: dict[str, str | None] = {}
    for img in soup.find_all("img"):
        src = (img.get("src") or "").split("#", 1)[0].split("?", 1)[0]
        if not src or "://" in src or src.startswith(("data:", "/")):
            continue
        member = posixpath.normpath(posixpath.join(base, unquote(src)))
        if member not in cache:
            info = names.get(member)
            uri = None
            if info is not None and info.file_size <= min(_MAX_MEMBER_BYTES, budget):
                data = zf.read(info)
                budget -= len(data)
                fmt = _sniff_image(data)
                if fmt:
                    uri = f"data:image/{fmt};base64,{base64.b64encode(data).decode()}"
            cache[member] = uri
        if cache[member]:
            img["src"] = cache[member]
            for attr in ("srcset", "data-src"):
                if img.has_attr(attr):
                    del img[attr]
    return str(soup)


def load_page(source_id) -> str:
    """The uploaded page's HTML, with a zip's own images inlined."""
    path = stored_page_path(source_id)
    if path is None:
        raise PageUploadError("No uploaded page is stored for this source")
    if path.endswith(".zip"):
        with zipfile.ZipFile(path) as zf:
            page = _html_member(zf)
            if page.file_size > _MAX_TOTAL_BYTES:
                raise PageUploadError("The page in the zip is too large")
            raw = zf.read(page).decode("utf-8", errors="replace")
            return _inline_zip_images(zf, page, raw)
    with open(path, "rb") as fh:
        return fh.read().decode("utf-8", errors="replace")


def _profile_for(source, raw: str):
    name = source.platform or detect_platform(raw, source.base_url)
    return profile_registry.get(name) if name else None


def scope_uploaded_page(source, raw: str) -> tuple[str | None, object | None]:
    """The page body, scoped as the site's profile scopes a fetched page."""
    profile = _profile_for(source, raw)
    extractor = getattr(profile, "extract_content_html", None)
    if callable(extractor):
        return extractor(raw, source.base_url), profile
    if profile is not None:
        cfg = profile.content_config()
        return scope_content_html(
            raw, source.base_url, cfg.get("includeTags") or [], cfg.get("excludeTags") or []
        ), profile
    return scope_content_html(raw, source.base_url, ["article", "main"], []), None


async def run_html_upload_extraction(service, db, source, run, run_pk) -> ExtractionRun:
    source.status = SourceStatus.EXTRACTING
    run.current_phase = "content_scrape"
    await db.commit()
    try:
        raw = load_page(source.id)
    except (OSError, zipfile.BadZipFile) as exc:
        raise PageUploadError(f"Uploaded page can't be read: {exc}") from exc

    body, profile = scope_uploaded_page(source, raw)
    md = html_to_markdown(body) if body else ""
    if not md.strip():
        raise PageUploadError(
            "No content body in the uploaded page — was it saved while logged in, "
            "with the article visible?"
        )

    await db.execute(delete(TOCEntry).where(TOCEntry.source_id == source.id))
    toc = TOCEntry(
        source_id=source.id, title=source.name, url=source.base_url, level=0,
        sort_order=0, is_article=True,
    )
    db.add(toc)
    run.articles_total = 1
    await db.flush()

    await service.process_article_result(
        db=db, source_id=source.id, run_id=run_pk, url=source.base_url,
        markdown_content=md, doc_html=body, toc_entry_id=toc.id, sort_order=0,
        title=source.name, topic_key=source.base_url,
        page_html=raw if getattr(profile, "vendor_page_dates", True) else None,
        # The operator's own saved copy: no WAF in the way, and nothing fetched.
        detect_blocks=False, fetch_images=False,
    )

    await service._reconcile_removals(db, source.id, run_pk)
    run = (await db.execute(select(ExtractionRun).where(ExtractionRun.id == run_pk))).scalar_one()
    run.status = RunStatus.COMPLETED
    run.completed_at = datetime.now(timezone.utc)
    source.status = SourceStatus.COMPLETED
    source.last_extracted_at = run.completed_at
    await db.flush()
    return run
