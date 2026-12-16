"""DocumentationSource CRUD routes."""

import csv as csvlib
import io
import os
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel
from sqlalchemy import select, func, literal, union_all
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.authz import (
    Principal,
    get_principal,
    require_admin,
    require_vendor_read,
    authorize_product,
    authorize_source,
)
from app.core.config import settings
from app.core.database import get_db
from app.services.pdf_import import pdf_path_for
from app.models.article import Article
from app.models.article_version import ArticleVersion
from app.models.extraction_run import ExtractionRun, RunStatus
from app.models.product import Product
from app.models.source import DocumentationSource
from app.models.toc import TOCEntry
from app.models.vendor import Vendor
from app.schemas.browse import BrowseTOCEntry, RemovedArticle, BrowseResponse
from app.schemas.source import (
    SourceCreate,
    SourceUpdate,
    SourceResponse,
    SourceListResponse,
    SourceImportRequest,
    SourceImportRow,
    SourceImportResult,
)
from app.schemas.version import ChangelogEntry, ChangelogResponse
from app.services import change_log
from app.services.profiles import registry as profile_registry
from app.services.versioning import (
    REVISION_PLACEHOLDER,
    extract_revision,
    resolve_template,
    templatize,
)

router = APIRouter(prefix="/api/sources", tags=["sources"])


def _resolve_with_carried_revision(
    template: str, version: str, current_url: str | None
) -> str:
    """Resolve *template* at *version*, carrying the ``{rev}`` token *current_url*
    already has.

    A template edited by hand (or pasted from the detect button) can carry
    ``{rev}``, whose value nobody can type — it is the vendor's per-release token.
    Substituting the version alone would leave a literal ``"{rev}"`` in base_url,
    which is not a URL at all. Carrying the current one keeps base_url fetchable
    until the next run re-resolves it against the vendor.
    """
    if REVISION_PLACEHOLDER not in template:
        return resolve_template(template, version)
    revision = None
    if current_url:
        head = template.split("{version}", 1)[0]
        if current_url.startswith(head):
            current_version = current_url[len(head):].split("/", 1)[0]
            revision = extract_revision(current_url, template, current_version)
    if revision:
        return resolve_template(template, version, revision)
    # Nothing to carry: substituting an empty token would build a malformed URL
    # that still looks plausible. Leave the URL alone and let the next run (or
    # the bump pre-flight) resolve it against the vendor.
    return current_url or resolve_template(template, version)


@router.post("", response_model=SourceResponse, status_code=201)
async def create_source(
    body: SourceCreate,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """Add a new documentation source to extract, under a product."""
    await authorize_product(db, principal, body.product_id, write=True)
    product = (
        await db.execute(select(Product).where(Product.id == body.product_id))
    ).scalar_one_or_none()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")

    base_url = body.base_url
    if body.url_template and product.version:
        base_url = _resolve_with_carried_revision(
            body.url_template, product.version, body.base_url
        )

    source = DocumentationSource(
        product_id=body.product_id,
        name=body.name,
        base_url=base_url,
        url_template=body.url_template,
        auth_realm_id=body.auth_realm_id,
    )
    db.add(source)
    await db.commit()
    await db.refresh(source)
    return source


@router.get("", response_model=SourceListResponse)
async def list_sources(
    product_id: uuid.UUID | None = Query(None),
    vendor_id: uuid.UUID | None = Query(None),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """List documentation sources, optionally filtered by product or vendor.

    ``product_id`` filters directly; ``vendor_id`` filters via the source's
    product (so "all sources for a vendor" still resolves under the new nesting).
    """
    if vendor_id:
        require_vendor_read(principal, vendor_id)
    elif product_id:
        await authorize_product(db, principal, product_id, write=False)

    base_query = select(DocumentationSource)
    count_query = select(func.count(DocumentationSource.id))

    if product_id:
        base_query = base_query.where(DocumentationSource.product_id == product_id)
        count_query = count_query.where(DocumentationSource.product_id == product_id)

    if vendor_id:
        vendor_products = (
            select(Product.id).where(Product.vendor_id == vendor_id).scalar_subquery()
        )
        base_query = base_query.where(DocumentationSource.product_id.in_(vendor_products))
        count_query = count_query.where(
            DocumentationSource.product_id.in_(vendor_products)
        )

    if not product_id and not vendor_id:
        visible = principal.visible_vendor_ids()
        if visible is not None:
            if not visible:
                return SourceListResponse(sources=[], total=0)
            visible_products = (
                select(Product.id).where(Product.vendor_id.in_(visible)).scalar_subquery()
            )
            base_query = base_query.where(DocumentationSource.product_id.in_(visible_products))
            count_query = count_query.where(
                DocumentationSource.product_id.in_(visible_products)
            )

    total_result = await db.execute(count_query)
    total = total_result.scalar()

    result = await db.execute(
        base_query.order_by(DocumentationSource.name, DocumentationSource.id).offset(skip).limit(limit)
    )
    sources = result.scalars().all()

    return SourceListResponse(sources=sources, total=total)


REQUIRED_COLUMNS = {"vendor", "product", "source_name", "base_url"}


@router.post("/import", response_model=SourceImportResult)
async def import_sources(
    body: SourceImportRequest,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """Bulk-import sources from CSV. Auto-creates vendors/products by name;
    skips a source when (product, base_url) already exists."""
    require_admin(principal)
    reader = csvlib.DictReader(io.StringIO(body.csv))
    if reader.fieldnames is None or not REQUIRED_COLUMNS.issubset(
        {(f or "").strip().lower() for f in reader.fieldnames}
    ):
        raise HTTPException(
            status_code=422,
            detail=f"CSV must have columns: {', '.join(sorted(REQUIRED_COLUMNS))}",
        )

    # In-request caches keyed by lowercased trimmed names.
    vendor_cache: dict[str, Vendor] = {}
    product_cache: dict[tuple[str, str], Product] = {}
    rows: list[SourceImportRow] = []
    created = skipped = errors = 0

    async def _vendor(name: str) -> Vendor:
        key = name.lower()
        if key in vendor_cache:
            return vendor_cache[key]
        existing = (
            await db.execute(
                select(Vendor).where(func.lower(Vendor.name) == key)
            )
        ).scalar_one_or_none()
        if existing is None:
            existing = Vendor(name=name)
            db.add(existing)
            await db.flush()
        vendor_cache[key] = existing
        return existing

    async def _product(vendor: Vendor, name: str) -> Product:
        key = (str(vendor.id), name.lower())
        if key in product_cache:
            return product_cache[key]
        existing = (
            await db.execute(
                select(Product).where(
                    Product.vendor_id == vendor.id,
                    func.lower(Product.name) == name.lower(),
                )
            )
        ).scalar_one_or_none()
        if existing is None:
            existing = Product(vendor_id=vendor.id, name=name)
            db.add(existing)
            await db.flush()
        product_cache[key] = existing
        return existing

    # Row numbers start at 2 (row 1 is the header).
    for i, raw in enumerate(reader, start=2):
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
        vendor_name = row.get("vendor", "")
        product_name = row.get("product", "")
        source_name = row.get("source_name", "")
        base_url = row.get("base_url", "")
        url_template = row.get("url_template", "") or None

        missing = [
            c for c, val in (
                ("vendor", vendor_name), ("product", product_name),
                ("source_name", source_name), ("base_url", base_url),
            ) if not val
        ]
        if missing:
            errors += 1
            rows.append(SourceImportRow(
                row=i, result="error", vendor=vendor_name or None,
                product=product_name or None, source_name=source_name or None,
                message=f"missing required value(s): {', '.join(missing)}",
            ))
            continue

        vendor = await _vendor(vendor_name)
        product = await _product(vendor, product_name)

        dup = (
            await db.execute(
                select(DocumentationSource.id).where(
                    DocumentationSource.product_id == product.id,
                    DocumentationSource.base_url == base_url,
                )
            )
        ).scalar_one_or_none()
        if dup is not None:
            skipped += 1
            rows.append(SourceImportRow(
                row=i, result="skipped", vendor=vendor_name,
                product=product_name, source_name=source_name,
                message="source with this base_url already exists",
            ))
            continue

        db.add(DocumentationSource(
            product_id=product.id, name=source_name,
            base_url=base_url, url_template=url_template,
        ))
        created += 1
        rows.append(SourceImportRow(
            row=i, result="created", vendor=vendor_name,
            product=product_name, source_name=source_name,
        ))

    await db.commit()
    return SourceImportResult(
        created=created, skipped=skipped, errors=errors, rows=rows,
    )


@router.post("/pdf", response_model=SourceResponse, status_code=201)
async def create_pdf_source(
    product_id: uuid.UUID = Form(...),
    name: str = Form(...),
    pdf_url: str | None = Form(None),
    auth_realm_id: uuid.UUID | None = Form(None),
    file: UploadFile | None = File(None),
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """Create a PDF source from either a URL (re-fetchable) or an uploaded file.
    ``auth_realm_id`` attaches an auth realm so a login-walled PDF URL downloads
    authenticated (same as web sources)."""
    await authorize_product(db, principal, product_id, write=True)
    product = (
        await db.execute(select(Product).where(Product.id == product_id))
    ).scalar_one_or_none()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    name = name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="name must not be blank")
    if bool(pdf_url) == bool(file):
        raise HTTPException(status_code=422, detail="Provide exactly one of pdf_url or file")

    if pdf_url:
        source = DocumentationSource(
            product_id=product_id, name=name, base_url=pdf_url, source_type="pdf",
            auth_realm_id=auth_realm_id,
        )
        db.add(source)
        await db.commit()
        await db.refresh(source)
        return source

    # Upload path.
    if file.content_type not in ("application/pdf", "application/x-pdf"):
        raise HTTPException(status_code=415, detail="File must be a PDF")
    data = await file.read()
    if len(data) > settings.pdf_max_upload_bytes:
        raise HTTPException(status_code=413, detail="PDF exceeds the maximum upload size")

    source = DocumentationSource(
        product_id=product_id, name=name, base_url="pending", source_type="pdf",
        auth_realm_id=auth_realm_id,
    )
    db.add(source)
    await db.flush()
    source.base_url = f"file://{source.id}.pdf"
    os.makedirs(settings.pdf_dir, exist_ok=True)
    with open(pdf_path_for(source.id, settings.pdf_dir), "wb") as fh:
        fh.write(data)
    await db.commit()
    await db.refresh(source)
    return source


@router.put("/{source_id}/pdf", response_model=SourceResponse)
async def replace_pdf_file(
    source_id: uuid.UUID,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """Replace the stored file for an upload-origin PDF source."""
    await authorize_source(db, principal, source_id, write=True)
    source = (
        await db.execute(select(DocumentationSource).where(DocumentationSource.id == source_id))
    ).scalar_one_or_none()
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")
    if source.source_type != "pdf" or not source.base_url.startswith("file://"):
        raise HTTPException(status_code=409, detail="Not an upload-origin PDF source")
    if file.content_type not in ("application/pdf", "application/x-pdf"):
        raise HTTPException(status_code=415, detail="File must be a PDF")
    data = await file.read()
    if len(data) > settings.pdf_max_upload_bytes:
        raise HTTPException(status_code=413, detail="PDF exceeds the maximum upload size")
    os.makedirs(settings.pdf_dir, exist_ok=True)
    with open(pdf_path_for(source.id, settings.pdf_dir), "wb") as fh:
        fh.write(data)
    await db.commit()
    await db.refresh(source)
    return source


@router.post("/html", response_model=SourceResponse, status_code=201)
async def create_page_upload_source(
    product_id: uuid.UUID = Form(...),
    name: str = Form(...),
    page_url: str = Form(...),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """Create a source from a page saved in the operator's browser — the ``.html``
    or a ``.zip`` with its files folder. ``page_url`` is the page's real address,
    used as the article's identity and link; it is never fetched (see
    ``page_upload``). Queues a run straight away."""
    from app.services import page_upload
    from app.services.queue import enqueue_run

    await authorize_product(db, principal, product_id, write=True)
    if (await db.get(Product, product_id)) is None:
        raise HTTPException(status_code=404, detail="Product not found")
    name, page_url = name.strip(), page_url.strip()
    if not name:
        raise HTTPException(status_code=422, detail="name must not be blank")
    if not page_url.startswith(("http://", "https://")):
        raise HTTPException(status_code=422, detail="page_url must be the page's http(s) address")
    data = await file.read()
    try:
        ext = page_upload.validate_upload(file.filename, data)
    except page_upload.PageUploadError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    source = DocumentationSource(
        product_id=product_id, name=name, base_url=page_url, source_type="html",
    )
    db.add(source)
    await db.flush()
    page_upload.store_page(source.id, data, ext)
    await db.commit()
    await db.refresh(source)
    await enqueue_run(db, source.id, trigger="upload")
    await db.refresh(source)
    return source


@router.put("/{source_id}/html", response_model=SourceResponse)
async def replace_uploaded_page(
    source_id: uuid.UUID,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """Replace an uploaded page with a newer save and queue a run; a changed body
    becomes a new version, like any other update."""
    from app.services import page_upload
    from app.services.queue import ActiveRunExists, enqueue_run

    await authorize_source(db, principal, source_id, write=True)
    source = await db.get(DocumentationSource, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Source not found")
    if source.source_type != "html":
        raise HTTPException(status_code=409, detail="Not an uploaded-page source")
    data = await file.read()
    try:
        ext = page_upload.validate_upload(file.filename, data)
    except page_upload.PageUploadError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    page_upload.store_page(source.id, data, ext)
    try:
        await enqueue_run(db, source_id, trigger="upload")
    except ActiveRunExists:
        pass  # the queued/running run will read the new file
    source = await db.get(DocumentationSource, source_id)
    await db.refresh(source)
    return source


@router.get("/{source_id}", response_model=SourceResponse)
async def get_source(
    source_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """Get a documentation source by ID."""
    await authorize_source(db, principal, source_id, write=False)
    result = await db.execute(
        select(DocumentationSource).where(DocumentationSource.id == source_id)
    )
    source = result.scalar_one_or_none()
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")
    return source


@router.patch("/{source_id}", response_model=SourceResponse)
async def update_source(
    source_id: uuid.UUID,
    body: SourceUpdate,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """Update a documentation source."""
    await authorize_source(db, principal, source_id, write=True)
    if body.product_id is not None:
        await authorize_product(db, principal, body.product_id, write=True)
    result = await db.execute(
        select(DocumentationSource).where(DocumentationSource.id == source_id)
    )
    source = result.scalar_one_or_none()
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")

    if body.name is not None:
        source.name = body.name
    if body.base_url is not None:
        new_url = body.base_url.strip()
        if source.source_type == "pdf":
            # Relocating a from-URL PDF (e.g. the vendor moved the file, or the
            # version is encoded in the filename in a format a {version} template
            # can't capture). Article identity is the heading-path topic_key, not
            # the URL, so re-extraction keeps tracking the same articles and their
            # version history across the move. Guard the upload/URL boundary so a
            # stored-file source isn't silently detached from its file:// blob.
            if source.base_url.startswith("file://"):
                raise HTTPException(
                    status_code=409,
                    detail="Upload-origin PDF: replace the file instead of editing the URL",
                )
            if not new_url.lower().startswith(("http://", "https://")):
                raise HTTPException(
                    status_code=422, detail="PDF URL must be an http(s) URL"
                )
            # A relocation invalidates any version template (the new host/path
            # won't match it). Clear it unless the caller is setting one in the
            # same request, so a later product-version bump can't re-resolve
            # base_url back to the old, dead location.
            if body.url_template is None:
                source.url_template = None
        source.base_url = new_url
    if body.product_id is not None and body.product_id != source.product_id:
        # Move the source to another product (must exist).
        target = (
            await db.execute(select(Product).where(Product.id == body.product_id))
        ).scalar_one_or_none()
        if not target:
            raise HTTPException(status_code=404, detail="Target product not found")
        source.product_id = body.product_id
    # Keyed on whether the caller SENT the field, not on its value: an explicit
    # null is how a template is cleared, and testing `is not None` made that a
    # silent no-op (the UI's "Clear template" button did nothing at all).
    if "url_template" in body.model_fields_set:
        source.url_template = body.url_template
        if body.url_template is not None:
            # Resolve base_url from the new template against the source's
            # EFFECTIVE product (i.e. the new product if product_id was just
            # reassigned above).
            product = (
                await db.execute(
                    select(Product).where(Product.id == source.product_id)
                )
            ).scalar_one_or_none()
            # A held source stays at its own release (version_hold).
            version = source.held_version or (product.version if product else None)
            if version:
                source.base_url = _resolve_with_carried_revision(
                    body.url_template, version, source.base_url
                )
    if body.platform is not None:
        # "" / "auto" clears the override so detection runs again next extraction.
        source.platform = None if body.platform in ("", "auto") else body.platform

    if body.refresh_profile and source.profile_config:
        # Drop the cached LLM-derived spec so the next extraction re-derives it.
        # New-dict assignment so SQLAlchemy detects the JSONB change.
        remaining = {k: v for k, v in source.profile_config.items() if k != "llm_spec"}
        source.profile_config = remaining or None

    # auth_realm_id uses exclude_unset so callers can explicitly clear it (set to null).
    update_data = body.model_dump(exclude_unset=True)
    if "auth_realm_id" in update_data:
        source.auth_realm_id = update_data["auth_realm_id"]

    await db.commit()
    await db.refresh(source)
    return source


class _DetectTokenBody(BaseModel):
    version: str


@router.post("/{source_id}/detect-version-token")
async def detect_version_token_route(
    source_id: uuid.UUID,
    body: _DetectTokenBody,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """Return a url_template by detecting the version token in the source's base_url."""
    await authorize_source(db, principal, source_id, write=False)
    source = await db.get(DocumentationSource, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Source not found")
    # Profile-aware: a platform that mints a per-release token besides the
    # version gets a {rev} template here too, so the UI's "detect" button and a
    # run's auto-detection can never disagree about a source's template.
    return {
        "url_template": templatize(
            source.base_url, body.version,
            profile_registry.get(source.platform or ""),
        )
    }


@router.delete("/{source_id}", status_code=204)
async def delete_source(
    source_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """Delete a documentation source and all associated data."""
    await authorize_source(db, principal, source_id, write=True)
    result = await db.execute(
        select(DocumentationSource).where(DocumentationSource.id == source_id)
    )
    source = result.scalar_one_or_none()
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")

    await change_log.record_source_deletions(db, source_ids=[source_id])
    await db.delete(source)
    await db.commit()


@router.get("/{source_id}/changelog", response_model=ChangelogResponse)
async def get_source_changelog(
    source_id: uuid.UUID,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """Consolidated changelog: every article change for a source, newest first.

    One entry per ArticleVersion (a superseded snapshot), joined to its article
    for the title. Link each entry to the article version-diff endpoint for the
    detailed change.
    """
    await authorize_source(db, principal, source_id, write=False)
    result = await db.execute(
        select(DocumentationSource.id).where(DocumentationSource.id == source_id)
    )
    if result.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="Source not found")

    # The baseline run is the earliest run that actually created articles for this
    # source (a failed first run that created nothing is skipped). Its pages are
    # collapsed into a single "initial" summary instead of one "added" per page.
    baseline_row = (
        await db.execute(
            select(
                Article.created_run_id,
                ExtractionRun.started_at,
                ExtractionRun.completed_at,
            )
            .join(ExtractionRun, ExtractionRun.id == Article.created_run_id)
            .where(Article.source_id == source_id)
            .order_by(ExtractionRun.started_at.asc())
            .limit(1)
        )
    ).first()
    baseline_run_id = baseline_row.created_run_id if baseline_row else None
    baseline_time = (
        (baseline_row.completed_at or baseline_row.started_at) if baseline_row else None
    )
    baseline_count = 0
    if baseline_run_id is not None:
        baseline_count = (
            await db.execute(
                select(func.count())
                .select_from(Article)
                .where(
                    Article.source_id == source_id,
                    Article.created_run_id == baseline_run_id,
                )
            )
        ).scalar()

    # Typed NULLs so all union branches agree on column types (an untyped NULL
    # can trip Postgres' UNION type resolution).
    null_version_id = literal(None).cast(ArticleVersion.id.type)
    null_article_id = literal(None).cast(Article.id.type)

    # 'added' — only pages added AFTER the baseline run (baseline is summarised).
    added = select(
        Article.id.label("article_id"),
        Article.title.label("title"),
        literal("added").label("change_type"),
        Article.created_at.label("timestamp"),
        null_version_id.label("version_id"),
        Article.created_run_id.label("extraction_run_id"),
        literal(False).label("has_diff"),
    ).where(Article.source_id == source_id, Article.created_run_id.isnot(None))
    if baseline_run_id is not None:
        added = added.where(Article.created_run_id != baseline_run_id)

    changed = select(
        ArticleVersion.article_id.label("article_id"),
        Article.title.label("title"),
        literal("changed").label("change_type"),
        ArticleVersion.extracted_at.label("timestamp"),
        ArticleVersion.id.label("version_id"),
        ArticleVersion.extraction_run_id.label("extraction_run_id"),
        ArticleVersion.diff_text.isnot(None).label("has_diff"),
    ).join(Article, Article.id == ArticleVersion.article_id).where(
        Article.source_id == source_id
    )

    removed = select(
        Article.id.label("article_id"),
        Article.title.label("title"),
        literal("removed").label("change_type"),
        Article.removed_at.label("timestamp"),
        null_version_id.label("version_id"),
        Article.removal_run_id.label("extraction_run_id"),
        literal(False).label("has_diff"),
    ).where(Article.source_id == source_id, Article.removed_at.isnot(None))

    parts = [added, changed, removed]
    if baseline_run_id is not None and baseline_count > 0:
        # One synthetic summary row for the baseline extraction.
        initial = select(
            null_article_id.label("article_id"),
            literal(
                f"Initial extraction — {baseline_count} articles added"
            ).label("title"),
            literal("initial").label("change_type"),
            literal(baseline_time).cast(Article.created_at.type).label("timestamp"),
            null_version_id.label("version_id"),
            literal(baseline_run_id).cast(Article.id.type).label("extraction_run_id"),
            literal(False).label("has_diff"),
        )
        parts.append(initial)

    events = union_all(*parts).subquery()
    total = (await db.execute(select(func.count()).select_from(events))).scalar()

    rows_q = (
        select(events, ExtractionRun.version.label("run_version"))
        .select_from(events)
        .outerjoin(ExtractionRun, ExtractionRun.id == events.c.extraction_run_id)
        # One run stamps many events with the same instant; the rest of the key
        # is unique per event, so offset pages never repeat or drop a tied row.
        .order_by(events.c.timestamp.desc(), events.c.change_type,
                  events.c.article_id, events.c.version_id)
        .offset(skip)
        .limit(limit)
    )
    rows = (await db.execute(rows_q)).all()

    entries = [
        ChangelogEntry(
            article_id=r.article_id,
            title=r.title,
            change_type=r.change_type,
            timestamp=r.timestamp,
            version_id=r.version_id,
            extraction_run_id=r.extraction_run_id,
            version=r.run_version,
            has_diff=r.has_diff,
        )
        for r in rows
    ]

    return ChangelogResponse(source_id=source_id, entries=entries, total=total)


@router.get("/{source_id}/browse", response_model=BrowseResponse)
async def browse_source(
    source_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """Return the TOC tree annotated for the documentation browser.

    Each article node carries a ``change_status`` relative to the most recent
    completed run (``new`` if first seen in that run, ``updated`` if a version
    snapshot was created by it, else ``unchanged``), a version count, and the
    last-updated timestamp. Articles no longer present in the rebuilt TOC
    (``toc_entry_id IS NULL``) are returned separately as ``removed``.
    """
    await authorize_source(db, principal, source_id, write=False)
    src = (await db.execute(
        select(DocumentationSource.source_type).where(DocumentationSource.id == source_id)
    )).scalar_one_or_none()
    if src is None:
        raise HTTPException(status_code=404, detail="Source not found")
    source_type = src

    # Most recent completed run — the baseline for change annotations.
    latest_run = (
        await db.execute(
            select(ExtractionRun)
            .where(
                ExtractionRun.source_id == source_id,
                ExtractionRun.status == RunStatus.COMPLETED,
            )
            .order_by(ExtractionRun.started_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    latest_run_id = latest_run.id if latest_run else None
    latest_started = latest_run.started_at if latest_run else None

    # Version counts per article, and which articles changed in the latest run.
    version_counts: dict[uuid.UUID, int] = {}
    for article_id, count in await db.execute(
        select(ArticleVersion.article_id, func.count())
        .join(Article, Article.id == ArticleVersion.article_id)
        .where(Article.source_id == source_id)
        .group_by(ArticleVersion.article_id)
    ):
        version_counts[article_id] = count

    updated_in_latest: set[uuid.UUID] = set()
    if latest_run_id is not None:
        for (article_id,) in await db.execute(
            select(ArticleVersion.article_id)
            .where(ArticleVersion.extraction_run_id == latest_run_id)
            .distinct()
        ):
            updated_in_latest.add(article_id)

    # All articles for the source (lightweight columns).
    articles = (
        await db.execute(
            select(
                Article.id,
                Article.toc_entry_id,
                Article.title,
                Article.source_url,
                Article.created_at,
                Article.last_updated_at,
                Article.extracted_at,
            ).where(Article.source_id == source_id)
        )
    ).all()

    def classify(article) -> str:
        if latest_started is not None and article.created_at >= latest_started:
            return "new"
        if article.id in updated_in_latest:
            return "updated"
        return "unchanged"

    article_by_toc: dict[uuid.UUID, object] = {}
    removed: list[RemovedArticle] = []
    for a in articles:
        if a.toc_entry_id is None:
            removed.append(RemovedArticle(
                article_id=a.id,
                title=a.title,
                source_url=a.source_url,
                last_extracted_at=a.extracted_at,
                version_count=version_counts.get(a.id, 0),
            ))
        else:
            article_by_toc[a.toc_entry_id] = a

    # Build the annotated TOC tree (same shape as the existing TOC endpoint).
    toc_rows = (
        await db.execute(
            select(TOCEntry)
            .where(TOCEntry.source_id == source_id)
            .order_by(TOCEntry.sort_order)
        )
    ).scalars().all()

    node_map: dict[uuid.UUID, BrowseTOCEntry] = {}
    for entry in toc_rows:
        article = article_by_toc.get(entry.id)
        node_map[entry.id] = BrowseTOCEntry(
            id=entry.id,
            title=entry.title,
            url=entry.url,
            level=entry.level,
            sort_order=entry.sort_order,
            is_article=entry.is_article,
            article_id=article.id if article else None,
            change_status=classify(article) if article else None,
            version_count=version_counts.get(article.id, 0) if article else 0,
            last_updated_at=article.last_updated_at if article else None,
            children=[],
        )

    # A PDF's TOC mirrors the bookmark outline verbatim: many entries aren't
    # standalone articles but sub-sections that fold into the article covering
    # their page. Resolve those to that covering article (the most recent
    # article-start in reading order — toc_rows is sort_order-ordered) so every
    # node navigates to the content that contains it, instead of rendering as a
    # dead, unclickable entry. Mirrors the same resolution in the /articles/toc
    # endpoint (routes/articles.py get_toc). Web TOCs keep strict semantics.
    if source_type == "pdf":
        covering: uuid.UUID | None = None
        for entry in toc_rows:
            node = node_map[entry.id]
            if node.article_id is not None:
                covering = node.article_id
            elif covering is not None:
                node.article_id = covering

    roots: list[BrowseTOCEntry] = []
    for entry in toc_rows:
        node = node_map[entry.id]
        if entry.parent_id and entry.parent_id in node_map:
            node_map[entry.parent_id].children.append(node)
        else:
            roots.append(node)

    return BrowseResponse(
        source_id=source_id,
        latest_run_id=latest_run_id,
        entries=roots,
        removed=removed,
    )
