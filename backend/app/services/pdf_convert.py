"""Whole-document PDF→markdown conversion via docling-serve, with a pymupdf
fallback, plus heading-boundary splitting into article segments.

Converting the whole document at once preserves reading order and keeps tables
whole across page breaks; splitting happens later at heading boundaries (never
page ranges), which eliminates the cross-section bleed of the old page-range
pipeline."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import logging
import os
import re
import tempfile
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import fitz  # PyMuPDF
import pymupdf4llm

from app.core.config import settings

if TYPE_CHECKING:
    from app.services.pdf_import import Segment
from app.services import docling_client, pdf_table_icons
from app.services.docling_client import DoclingServeError, _PAGE_BREAK
from app.services.sanitize import sanitize_markdown

logger = logging.getLogger(__name__)


@dataclass
class RenderedImage:
    filename: str   # content-addressed: "<sha16>.png"
    data: bytes
    alt: str


@dataclass
class DocHeading:
    text: str
    level: int
    page0: int  # 0-based page where the heading appears


@dataclass
class ConvertedDoc:
    markdown: str
    headings: list[DocHeading]
    page_texts: list[str]
    table_pages: set[int]
    images: list[RenderedImage] = field(default_factory=list)
    engine: str = "docling"
    page_line_starts: list[int] = field(default_factory=list)


# ── image content-addressing ────────────────────────────────────────────────

_DATA_URI_RE = re.compile(
    r"!\[(?P<alt>[^\]]*)\]\(data:image/[A-Za-z0-9.+-]+;base64,(?P<b64>[A-Za-z0-9+/=\s]+)\)"
)
_IMG_MARKER = re.compile(r"!\[(?P<alt>[^\]]*)\]\((?P<target>[^)]+)\)")


def _content_address_data_uris(markdown: str) -> tuple[str, list[RenderedImage]]:
    """Rewrite embedded data-URI image markers to content-addressed <sha>.png."""
    images: list[RenderedImage] = []
    seen: set[str] = set()

    def _replace(m: "re.Match") -> str:
        b64 = "".join(m.group("b64").split())
        try:
            data = base64.b64decode(b64)
        except Exception:  # noqa: BLE001 - leave malformed URIs untouched
            return m.group(0)
        sha = hashlib.sha256(data).hexdigest()[:16]
        filename = f"{sha}.png"
        if sha not in seen:
            seen.add(sha)
            images.append(RenderedImage(filename=filename, data=data, alt=m.group("alt")))
        return f"![{m.group('alt')}]({filename})"

    return _DATA_URI_RE.sub(_replace, markdown), images


def _content_address_files(markdown: str, image_dir: str) -> tuple[str, list[RenderedImage]]:
    """Rewrite file-path image markers (pymupdf4llm fallback) to <sha>.png."""
    images: list[RenderedImage] = []
    seen: dict[str, str] = {}
    seen_shas: set[str] = set()

    def _replace(m: "re.Match") -> str:
        target = m.group("target")
        alt = m.group("alt")
        if target.startswith("data:"):
            return m.group(0)
        path = os.path.join(image_dir, os.path.basename(target))
        if not os.path.isfile(path):
            return m.group(0)
        if target in seen:
            return f"![{alt}]({seen[target]})"
        with open(path, "rb") as fh:
            data = fh.read()
        filename = hashlib.sha256(data).hexdigest()[:16] + ".png"
        seen[target] = filename
        if filename not in seen_shas:
            seen_shas.add(filename)
            images.append(RenderedImage(filename=filename, data=data, alt=alt))
        return f"![{alt}]({filename})"

    return _IMG_MARKER.sub(_replace, markdown), images


# ── conversion ──────────────────────────────────────────────────────────────

def _page_texts(pdf_bytes: bytes) -> list[str]:
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        return [page.get_text("text") for page in doc]
    finally:
        doc.close()


def _page_count(pdf_bytes: bytes) -> int:
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        return doc.page_count
    finally:
        doc.close()


def _page_batches(page_count: int, size: int) -> list[tuple[int, int]]:
    """1-based inclusive page ranges of at most `size` pages."""
    return [(s + 1, min(s + size, page_count)) for s in range(0, page_count, size)]


def _merge_docling_docs(batch_docs: list[dict]) -> dict:
    """Stitch per-batch docling result dicts into one. docling reports absolute
    page numbers, so texts/tables concatenate without offset; markdowns join with
    the page-break placeholder so the merged page stream stays continuous."""
    mds = [(d.get("md_content") or "") for d in batch_docs]
    texts: list = []
    tables: list = []
    for d in batch_docs:
        jc = d.get("json_content") or {}
        texts.extend(jc.get("texts") or [])
        tables.extend(jc.get("tables") or [])
    return {
        "md_content": ("\n" + _PAGE_BREAK + "\n").join(mds),
        "json_content": {"texts": texts, "tables": tables},
    }


def _extract_page_range(pdf_bytes: bytes, start1: int, end1: int) -> bytes:
    """Extract a 1-based inclusive page range into a standalone PDF.

    docling-serve receives the document as a base64 payload; sending the WHOLE
    PDF on every batch (with only a page_range option) means a large document is
    uploaded in full each time and docling rejects it ("Input document is not
    valid"). Extracting just the batch's pages keeps each payload small.
    """
    src = fitz.open(stream=pdf_bytes, filetype="pdf")
    out = fitz.open()
    try:
        out.insert_pdf(src, from_page=start1 - 1, to_page=end1 - 1)
        return out.tobytes(deflate=True, garbage=3)
    finally:
        out.close()
        src.close()


def _offset_page_nos(doc: dict, offset: int) -> dict:
    """Shift docling json page numbers by ``offset`` so per-batch (page-extracted)
    results carry absolute page numbers for heading/table → page mapping."""
    if offset:
        jc = doc.get("json_content") or {}
        for item in list(jc.get("texts") or []) + list(jc.get("tables") or []):
            for p in (item.get("prov") or []):
                if isinstance(p.get("page_no"), int):
                    p["page_no"] += offset
    return doc


async def _convert_docling_batched(
    pdf_bytes: bytes, page_count: int, on_poll=None, on_progress=None
) -> dict:
    batch_docs: list[dict] = []
    images: list[RenderedImage] = []
    seen_images: set[str] = set()
    for start, end in _page_batches(page_count, settings.pdf_convert_batch_pages):
        # Send only this batch's pages (not the whole PDF + a page_range) so the
        # docling-serve payload stays small; re-base its page numbers to absolute.
        batch_bytes = await asyncio.to_thread(_extract_page_range, pdf_bytes, start, end)
        doc = await docling_client.convert_async(
            batch_bytes, image_export_mode="embedded",
            page_break_placeholder=_PAGE_BREAK, on_poll=on_poll,
        )
        # Icons back into their table cells — before the page offset (pictures
        # aren't re-based, so they match tables only on the batch's own numbers)
        # and before the images are content-addressed.
        doc = await pdf_table_icons.reseat_table_icons(doc, pdf_bytes=batch_bytes)
        _offset_page_nos(doc, start - 1)
        # Content-address this batch's images now and drop the base64 from the
        # markdown — otherwise every batch's embedded base64 is held across the
        # whole loop + the merge + a second decode in _build_converted_doc, which
        # is the peak-memory driver that OOMs the worker on image-heavy PDFs.
        clean_md, batch_imgs = _content_address_data_uris(doc.get("md_content") or "")
        doc["md_content"] = clean_md
        for im in batch_imgs:
            if im.filename not in seen_images:
                seen_images.add(im.filename)
                images.append(im)
        batch_docs.append(doc)
        # Report determinate progress as each batch finalizes: docling gives no
        # per-page progress for a single conversion, but a batched run has a
        # known page total, so the bar can advance instead of sitting at 0% for
        # the whole (often >1h) conversion.
        if on_progress is not None:
            await on_progress(end, page_count)
    merged = _merge_docling_docs(batch_docs)
    merged["images"] = images
    return merged


def _parse_headings(json_content: dict) -> list[DocHeading]:
    out: list[DocHeading] = []
    for item in (json_content.get("texts") or []):
        if item.get("label") not in ("section_header", "title"):
            continue
        text = (item.get("text") or "").strip()
        if not text:
            continue
        prov = item.get("prov") or []
        page0 = (prov[0].get("page_no", 1) - 1) if prov else 0
        level = 1 if item.get("label") == "title" else int(item.get("level") or 1)
        out.append(DocHeading(text=text, level=level, page0=page0))
    return out


def _parse_table_pages(json_content: dict) -> set[int]:
    pages: set[int] = set()
    for t in (json_content.get("tables") or []):
        prov = t.get("prov") or []
        if prov:
            pages.add(prov[0].get("page_no", 1) - 1)
    return pages


def _split_page_breaks(markdown: str) -> tuple[str, list[int]]:
    """Remove page-break placeholder lines; return (clean_md, page_line_starts)
    where page_line_starts[p] is the clean-markdown line index of page p (0-based).

    MUST run last (after content-addressing and sanitize), so the returned offsets
    index the *final* markdown — sanitize collapses blank runs (concentrated at the
    page-break gaps) and would otherwise drift the offsets by ~1 line per page,
    breaking the page-anchored boundary match on long documents. Consecutive
    markers (a batch-seam artifact, or an empty page carrying no content to anchor)
    are deduped so page indices stay aligned with the source PDF's numbering."""
    out: list[str] = []
    starts: list[int] = [0]
    for ln in markdown.split("\n"):
        if ln.strip() == _PAGE_BREAK:
            if starts[-1] != len(out):
                starts.append(len(out))
        else:
            out.append(ln)
    # Anchor each page at its first non-blank line: removing the marker leaves the
    # blank lines that framed it, so a raw offset would point at a blank just before
    # the page's heading. Advancing past blanks lands the anchor on real content.
    for i, s in enumerate(starts):
        while s < len(out) and not out[s].strip():
            s += 1
        starts[i] = s
    return "\n".join(out), starts


# ── drift-free page→line alignment (anchor-verified) ─────────────────────────
# docling's page-break markers are unreliable (it omits a marker for empty pages
# AND for some merged adjacent content pages), so the marker-derived starts
# under-count and their index stops equalling the fitz page number partway
# through — drift that grows down the document and mis-anchors outline entries.
# Rebuild a fitz-length map (index == fitz page) from independently-verifiable
# anchors instead. Errors are bounded per-bracket and never accumulate.

_ANCHOR_MIN_CHARS = 20  # min normalized length for a line/element to anchor


def _lis_keep(vals: list[int]) -> list[int]:
    """Indices of a longest strictly-increasing subsequence of ``vals`` (patience
    sort). Used to drop anchors that violate monotonicity — a stray false anchor
    removes only ITSELF, it can't shift any other page (the flaw that sank the
    single-cursor approach)."""
    import bisect
    tails: list[int] = []       # tails[k] = smallest possible tail value, len k+1
    tail_idx: list[int] = []    # index into vals of that tail
    prev: list[int] = [-1] * len(vals)
    for i, v in enumerate(vals):
        k = bisect.bisect_left(tails, v)
        if k == len(tails):
            tails.append(v); tail_idx.append(i)
        else:
            tails[k] = v; tail_idx[k] = i
        prev[i] = tail_idx[k - 1] if k > 0 else -1
    if not tail_idx:
        return []
    out: list[int] = []
    i = tail_idx[-1]
    while i != -1:
        out.append(i); i = prev[i]
    out.reverse()
    return out


def _align_page_lines(lines, json_texts, page_texts, page_count, seg_starts, json_tables=None):
    """Build a fitz-authoritative ``page_line_starts`` (length == page_count, index
    == fitz page) from verified anchors. Falls back to ``seg_starts`` (the marker
    behavior) when it can't build a trustworthy map, so no document regresses."""
    import bisect
    import collections
    if page_count <= 0 or len(lines) < 2:
        return seg_starts
    n_lines = len(lines)
    norm_lines = [_norm_core(l) for l in lines]

    # A normalized markdown line that occurs exactly once → locatable content.
    line_occ = collections.Counter(k for k in norm_lines if len(k) >= _ANCHOR_MIN_CHARS)
    line_of_key: dict[str, int] = {}
    for i, k in enumerate(norm_lines):
        if len(k) >= _ANCHOR_MIN_CHARS and line_occ[k] == 1:
            line_of_key.setdefault(k, i)

    # (1) Anchors from json text elements: a text unique AMONG elements (so a
    #     repeating header/footer can't anchor) that also locates once in the
    #     markdown → a verified (fitz page, line). No cursor: each is independent.
    elem_keys = [_norm_core(t.get("text") or "") for t in json_texts]
    elem_occ = collections.Counter(k for k in elem_keys if len(k) >= _ANCHOR_MIN_CHARS)
    raw: dict[int, int] = {}
    for t, k in zip(json_texts, elem_keys):
        if len(k) < _ANCHOR_MIN_CHARS or elem_occ[k] != 1:
            continue
        ln = line_of_key.get(k)
        if ln is None:
            continue
        prov = t.get("prov") or []
        p = prov[0].get("page_no") if prov else None
        if isinstance(p, int) and 0 <= p - 1 < page_count:
            raw.setdefault(p - 1, ln)
    text_anchored = set(raw)

    # (1b) Anchors from json tables: a table paired with its markdown block by its
    #      body rows starts on the page docling put it on. A page that is only
    #      tables has no text to anchor it, and its rows often repeat on other
    #      pages, so (3) would place it on whichever page first shows a row of it
    #      (NetVault Plug-in for MySQL pp.41-43: a page left empty, its table
    #      under the next page, and the VLM copy of it stored beside that).
    for p, ln in _table_anchors(lines, json_tables or [], page_count).items():
        raw[p] = min(raw.get(p, ln), ln)

    # (2) Keep only the longest page-ordered, line-increasing anchor subset.
    pages_sorted = sorted(raw)
    keep = _lis_keep([raw[p] for p in pages_sorted])
    anchors = {pages_sorted[i]: raw[pages_sorted[i]] for i in keep}
    # Need enough evidence to trust the rebuild; else keep current behavior.
    # Only text anchors count: tables refine a rebuild, they never enable one.
    if len(text_anchored.intersection(anchors)) < max(2, page_count // 10):
        return seg_starts

    anc_pages = sorted(anchors)

    def _npage(p: int) -> str:
        return _norm_core(page_texts[p]) if 0 <= p < len(page_texts) else ""

    # (3) Every page's start line. Anchored pages are exact; an unanchored page is
    #     placed by finding, WITHIN its bracket of verified neighbors, the first
    #     line whose content is on that page but NOT the previous one (its opening,
    #     via authoritative fitz page text) — else linear interpolation.
    starts = [0] * page_count
    for p in anchors:
        starts[p] = anchors[p]
    for p in range(page_count):
        if p in anchors:
            continue
        j = bisect.bisect_left(anc_pages, p)
        lo_p = anc_pages[j - 1] if j > 0 else None
        hi_p = anc_pages[j] if j < len(anc_pages) else None
        lo_line = anchors[lo_p] if lo_p is not None else 0
        hi_line = anchors[hi_p] if hi_p is not None else n_lines
        placed = None
        pn, prev_pn = _npage(p), _npage(p - 1)
        if pn:
            for i in range(max(0, lo_line), min(hi_line, n_lines)):
                k = norm_lines[i]
                if len(k) >= _ANCHOR_MIN_CHARS and k in pn and k not in prev_pn:
                    placed = i
                    break
        if placed is None:
            if lo_p is not None and hi_p is not None and hi_p > lo_p:
                frac = (p - lo_p) / (hi_p - lo_p)
                placed = int(round(lo_line + frac * (hi_line - lo_line)))
            else:
                placed = lo_line
            placed = _push_past_previous_page(
                lines, norm_lines, placed, min(hi_line, n_lines), pn, prev_pn)
        starts[p] = placed

    # (4) Monotone non-decreasing (clamp any residual disorder from interpolation).
    for p in range(1, page_count):
        if starts[p] < starts[p - 1]:
            starts[p] = starts[p - 1]

    # (5) Pull each start back over what the page opens with before its anchor.
    for p in range(1, page_count):
        starts[p] = _pull_back_page_start(
            lines, norm_lines, starts[p], starts[p - 1], _npage(p), _npage(p - 1))
    return starts


def _push_past_previous_page(lines, norm_lines, placed, hi, pn, prev_pn) -> int:
    """Move an interpolated start down past the lines that only the previous page
    has. An image-only page has no text to place it, so its start is a guess
    between its neighbours; landing on the previous page's last sentence would
    let a VLM transcription of the picture replace that sentence (Cohesity Data
    Security p.58). Stops at the first line that is this page's own."""
    i = placed
    while i < hi:
        k = norm_lines[i]
        if len(k) >= _OWN_LINE_MIN_CHARS:
            on_p, on_prev = k in pn, k in prev_pn
            if on_p and not on_prev:
                break
            if on_prev and not on_p:
                placed = i + 1
        i += 1
    while placed < hi and not lines[placed].strip():
        placed += 1
    return placed


def _table_anchors(lines: list[str], json_tables: list[dict], page_count: int) -> dict[int, int]:
    """{page: first line of the first table docling put on that page}, for each
    json table paired with a markdown block (body rows equal, document order)."""
    blocks = pdf_table_icons._md_table_blocks(lines)
    out: dict[int, int] = {}
    for idx, (k, _hdr) in pdf_table_icons._pair(json_tables, blocks, lines).items():
        prov = json_tables[idx].get("prov") or []
        p = prov[0].get("page_no") if prov else None
        if isinstance(p, int) and 0 <= p - 1 < page_count:
            a = blocks[k][0]
            out[p - 1] = min(out.get(p - 1, a), a)
    return out


_OWN_LINE_MIN_CHARS = 4  # a shorter normalized line ("l", "–") says nothing


def _pull_back_page_start(lines, norm_lines, start, prev_start, pn, prev_pn) -> int:
    """Move page ``p``'s start up over the lines just above it that are page p's.

    An anchor is the page's first *unique 20+ character* text, so whatever the page
    opens with before it — a table continued from the page before (table rows are
    no json text), a short heading, a legend — was left in the previous page's
    slice. A VLM re-conversion transcribes the whole page and replaces only the
    slice, so that content came back twice (Cohesity Data Security p.62: the NAS
    support table, the VLM's copy with blank cells).

    Walking up from the start, a line whose text is on this page and not the
    previous one (fitz text, normalized) is this page's; one only on the previous
    page stops the walk; anything else (blank, too short, on both or neither — a
    running header, a table header whose cells fitz orders differently) is passed
    over. The start moves to the earliest line of this page's found, and then to
    the top of the table that line is in, since a table header names no page.
    """
    # Down to the previous start itself: an empty page (an image-only page, or one
    # interpolated onto the next page's opening line) may end up with no lines.
    lo = prev_start
    earliest = None
    i = start - 1
    while i >= lo:
        k = norm_lines[i]
        if len(k) >= _OWN_LINE_MIN_CHARS:
            on_p, on_prev = k in pn, k in prev_pn
            if on_prev and not on_p:
                break
            if on_p and not on_prev:
                earliest = i
        i -= 1
    if earliest is None:
        return start
    while earliest - 1 >= lo and lines[earliest - 1].lstrip().startswith("|"):
        k = norm_lines[earliest - 1]
        if len(k) >= _OWN_LINE_MIN_CHARS and k in prev_pn and k not in pn:
            break
        earliest -= 1
    return earliest


def _build_converted_doc(doc: dict, pdf_bytes: bytes) -> ConvertedDoc:
    md = doc.get("md_content") or ""
    json_content = doc.get("json_content") or {}
    if "images" in doc:
        # Batched path already content-addressed images per batch (and stripped
        # the base64 from the markdown), to avoid holding every image twice.
        images = doc["images"]
    else:
        md, images = _content_address_data_uris(md)
    # Page-break markers (HTML comments) are carried THROUGH content-addressing and
    # sanitize — none of the sanitize rules touch comment lines — then stripped last
    # so page_line_starts indexes the final, sanitized markdown (see _split_page_breaks).
    md = sanitize_markdown(md)
    md, seg_starts = _split_page_breaks(md)
    # Rebuild a drift-free, fitz-indexed page_line_starts from verified anchors
    # (falls back to the marker-based seg_starts if it can't build a trustworthy
    # map). See _align_page_lines.
    page_texts = _page_texts(pdf_bytes)
    page_line_starts = _align_page_lines(
        md.split("\n"), json_content.get("texts") or [], page_texts,
        len(page_texts), seg_starts, json_tables=json_content.get("tables") or [])
    return ConvertedDoc(
        markdown=md,
        headings=_parse_headings(json_content),
        page_texts=page_texts,
        table_pages=_parse_table_pages(json_content),
        images=images,
        engine="docling",
        page_line_starts=page_line_starts,
    )


def _convert_pymupdf(pdf_bytes: bytes) -> ConvertedDoc:
    """Whole-doc pymupdf4llm conversion (no page ranges → no boundary bleed)."""
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        with tempfile.TemporaryDirectory() as image_dir:
            md = pymupdf4llm.to_markdown(
                doc, write_images=True, image_path=image_dir, image_format="png"
            ) or ""
            md, images = _content_address_files(md, image_dir)
    finally:
        doc.close()
    return ConvertedDoc(
        markdown=sanitize_markdown(md), headings=[], page_texts=_page_texts(pdf_bytes),
        table_pages=set(), images=images, engine="pymupdf", page_line_starts=[],
    )


async def convert_pdf(pdf_bytes: bytes, on_poll=None, on_progress=None) -> ConvertedDoc:
    """Convert a whole PDF to markdown via docling-serve (async); pymupdf on failure.
    Large PDFs are converted in page-range batches so docling-serve doesn't OOM.
    All heavy synchronous work runs off the event loop so the worker heartbeat
    keeps ticking on large documents.

    ``on_progress(pages_done, pages_total)`` is awaited after each batch finalizes
    (batched path only); a single-shot conversion has no intermediate progress."""
    if settings.pdf_converter == "pymupdf":
        return await asyncio.to_thread(_convert_pymupdf, pdf_bytes)
    try:
        page_count = await asyncio.to_thread(_page_count, pdf_bytes)
        if page_count > settings.pdf_convert_batch_pages:
            doc = await _convert_docling_batched(
                pdf_bytes, page_count, on_poll, on_progress)
        else:
            doc = await docling_client.convert_async(
                pdf_bytes, image_export_mode="embedded",
                page_break_placeholder=_PAGE_BREAK, on_poll=on_poll,
            )
            doc = await pdf_table_icons.reseat_table_icons(doc, pdf_bytes=pdf_bytes)
        if not (doc.get("md_content") or "").strip():
            raise DoclingServeError("empty markdown")
        return await asyncio.to_thread(_build_converted_doc, doc, pdf_bytes)
    except DoclingServeError as exc:
        logger.warning("docling-serve failed (%s); falling back to pymupdf", exc)
        return await asyncio.to_thread(_convert_pymupdf, pdf_bytes)


# ── splitting by heading boundaries ─────────────────────────────────────────

@dataclass
class RenderedSegment:
    title: str
    level: int
    path: list[str]
    page_start: int
    page_end: int
    markdown: str
    images: list[RenderedImage] = field(default_factory=list)
    # Index into the source outline of the entry that STARTS this article
    # (a "detected section": a Docling heading match or a top-level chapter).
    # -1 when segmentation didn't come from an outline (docling-headings/whole-doc
    # fallbacks). The full outline drives the TOC; articles are the coarser,
    # gap-free content units each outline entry links into (see split_into_segments).
    outline_index: int = -1


_ATX_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


def _heading_lines(lines: list[str]) -> list[tuple[int, str]]:
    out = []
    for i, ln in enumerate(lines):
        m = _ATX_RE.match(ln.strip())
        if m:
            out.append((i, m.group(2).strip()))
    return out


# A line that is entirely bold (optionally behind a list marker): "**Title**",
# "__Title__", "- **Title**". Docling renders many PDF section headings this way
# rather than as ATX '#' headings.
_BOLD_ONLY_RE = re.compile(r"^(?:[-*+]\s+)?(?:\*\*|__)(.+?)(?:\*\*|__)$")
# Max visible length for a bare line to be considered a title candidate (keeps
# body sentences out of the candidate set).
_TITLE_LINE_MAX = 120


def _title_candidate_lines(lines: list[str]) -> list[tuple[int, str, bool]]:
    """Lines that could delimit a section, as (index, title_text, strong).

    ``strong`` = an ATX heading or a fully-bold line (a confident heading, so it
    is eligible for looser containment matching). Bare short lines are ``weak``:
    matched only by exact normalized equality, so body prose can't be mistaken
    for a heading. This widens boundary detection well beyond ATX headings —
    essential for PDFs (e.g. Dell manuals) whose outline is far finer than the
    ATX headings Docling emits, most titles landing as bold or plain lines."""
    out: list[tuple[int, str, bool]] = []
    for i, ln in enumerate(lines):
        s = ln.strip()
        if not s:
            continue
        m = _ATX_RE.match(s)
        if m:
            out.append((i, m.group(2).strip(), True)); continue
        mb = _BOLD_ONLY_RE.match(s)
        if mb:
            out.append((i, mb.group(1).strip(), True)); continue
        # A short standalone line with no sentence-ending punctuation reads as a
        # heading Docling left unstyled; only exact matches use it (weak).
        if len(s) <= _TITLE_LINE_MAX and s[-1] not in ".:;,!?" and s[0] not in "|>![":
            out.append((i, s, False))
    return out


def _norm_core(s: str) -> str:
    """Match key: unescape entities, casefold, strip all non-alphanumerics.
    Makes '1Preface' == '1 Preface' and "What's" == 'What's'."""
    return re.sub(r"[^a-z0-9]+", "", html.unescape(s).lower())


def _find_heading_line(headings: list[tuple[int, str]], title: str, start: int) -> "int | None":
    t = _norm_core(title)
    if not t:
        return None
    # exact-core match first (safest), then containment as a secondary.
    for idx, text in headings:
        if idx >= start and _norm_core(text) == t:
            return idx
    for idx, text in headings:
        if idx < start:
            continue
        h = _norm_core(text)
        if t in h or h in t:
            return idx
    return None


_PAGE_WINDOW = 4          # accept a heading within N pages of its bookmark page
_FALLBACK_WINDOW = 600    # …or within N lines of the cursor when page offsets are absent
_ANCHOR_BACK = 3          # a heading may render a few lines above its page's top offset


def _match_in_window(
    candidates: list[tuple[int, str, bool]],
    title: str,
    lo: int,
    hi: int,
    anchor: int,
) -> "int | None":
    """Return the line of the heading matching *title* within ``[lo, hi]``, or None.

    An exact normalized match wins over containment; ties break by proximity to
    *anchor*. Containment is restricted to the SAFE direction — the heading is a
    substring of the title (``h in t``), which absorbs section numbering the
    heading lacks (outline '1.2 Foo' ↔ heading 'Foo'), and only for *strong*
    (ATX/bold) lines. The reverse (title ⊆ heading) is intentionally rejected: it
    matched a longer *sub*-heading (outline 'Avamar server' → heading 'Avamar
    server functional blocks'), pointing the article at the wrong place."""
    t = _norm_core(title)
    if not t:
        return None
    best: "int | None" = None
    best_key: "tuple[int, int] | None" = None
    for idx, text, strong in candidates:
        if idx < lo or idx > hi:
            continue
        h = _norm_core(text)
        if not h:
            continue
        exact = h == t
        contained = strong and (h in t)
        if not (exact or contained):
            continue
        key = (0 if exact else 1, abs(idx - anchor))
        if best_key is None or key < best_key:
            best, best_key = idx, key
    return best


def split_pages(converted: ConvertedDoc) -> list[str]:
    """Per-page markdown slices of ``converted.markdown`` using ``page_line_starts``.

    Page 0 includes any leading lines before the first recorded start. Returns one
    string per page-line-start entry; an empty list when there are no page offsets
    (the pymupdf fallback), signalling that page-level work is unavailable.
    """
    starts = converted.page_line_starts
    if not starts:
        return []
    lines = converted.markdown.split("\n")
    n = len(starts)
    pages: list[str] = []
    for p in range(n):
        lo = 0 if p == 0 else starts[p]
        hi = starts[p + 1] if p + 1 < n else len(lines)
        pages.append("\n".join(lines[lo:hi]))
    return pages


def rebuild_from_pages(pages: list[str]) -> "tuple[str, list[int]]":
    """Inverse of :func:`split_pages`: concatenate per-page markdown back into one
    document and recompute ``page_line_starts`` as cumulative line counts.

    Preserves an exact one-start-per-page mapping (unlike ``_split_page_breaks``'s
    marker dedup), so replacing a single page's markdown keeps every later page's
    offset correct — the page-anchored split in ``split_into_segments`` depends on
    that alignment.
    """
    lines: list[str] = []
    starts: list[int] = []
    for pg in pages:
        starts.append(len(lines))
        lines.extend(pg.split("\n"))
    return "\n".join(lines), starts


def split_into_segments(converted: ConvertedDoc, outline: "list[Segment]") -> list[RenderedSegment]:
    md = converted.markdown
    lines = md.split("\n")
    heading_lines = _heading_lines(lines)

    # boundary tuples: (line_index, title, level, path, page_start, page_end, outline_idx)
    boundaries: list[tuple[int, str, int, list[str], int, int, int]] = []
    if outline:
        # ARTICLES are the coarser, gap-free content units; the full outline drives
        # the TOC separately (in pdf_import). An article begins at a "detected
        # section" — an outline entry whose title Docling actually emitted as a
        # heading, or a top-level chapter — anchored to the entry's bookmark page
        # (page numbers are authoritative; Docling's heading detection is not).
        # Finer sub-entries with no heading of their own do NOT open an article;
        # their text stays in the article that covers their page (each TOC entry
        # links to that article), so nothing is dropped and the TOC stays faithful.
        # Titles match ATX headings, bold lines, or bare title lines.
        candidates = _title_candidate_lines(lines)
        starts = converted.page_line_starts
        n_pages = len(starts)
        # For each entry, the line where the NEXT strictly-later page begins bounds
        # its heading search, so an entry never matches a heading belonging to a
        # later section (outline page_starts are non-decreasing).
        next_page_line = [len(lines)] * len(outline)
        for i in range(len(outline) - 2, -1, -1):
            nxt_ps = outline[i + 1].page_start
            if nxt_ps > outline[i].page_start and 0 <= nxt_ps < n_pages:
                next_page_line[i] = starts[nxt_ps]
            else:
                next_page_line[i] = next_page_line[i + 1]
        cursor = 0
        for i, seg in enumerate(outline):
            has_page = bool(starts) and 0 <= seg.page_start < n_pages
            if has_page:
                page_top = starts[seg.page_start]
                lo = max(cursor, page_top - _ANCHOR_BACK)
                # exclusive of the next section's page top: a heading there is the
                # NEXT entry's, never this one's.
                hi = max(lo, next_page_line[i] - 1)
                anchor = max(cursor, page_top)
                matched = _match_in_window(candidates, seg.title, lo, hi, anchor)
            else:
                # No page offsets (pymupdf fallback): match within a line window of
                # the cursor; can't page-anchor blind, so only a heading opens here.
                matched = _match_in_window(
                    candidates, seg.title, cursor, cursor + _FALLBACK_WINDOW, cursor)
            # An article starts here only for a detected section: a matched heading,
            # or a top-level chapter (major division), or the very first entry (so
            # the document's opening content is never orphaned).
            starts_article = matched is not None or seg.level == 1 or not boundaries
            if not starts_article:
                continue
            if matched is not None:
                line = matched
            elif has_page and page_top >= cursor:
                line = page_top          # level-1 chapter, no heading → page top
            else:
                line = cursor            # can't place precisely → right after prev
            if line < cursor:
                line = cursor
            boundaries.append((line, seg.title, seg.level, seg.path or [seg.title],
                               seg.page_start, seg.page_end, i))
            cursor = line + 1
    elif converted.headings:
        cursor = 0
        stack: list[str] = []
        for h in converted.headings:
            line = _find_heading_line(heading_lines, h.text, cursor)
            if line is None:
                continue
            cursor = line + 1
            stack = stack[: h.level - 1]
            stack.append(h.text)
            boundaries.append((line, h.text, h.level, list(stack), h.page0, h.page0, -1))
    if not boundaries and heading_lines:
        for idx, text in heading_lines:
            boundaries.append((idx, text, 1, [text], 0, 0, -1))

    if not boundaries:
        return [RenderedSegment(
            title="Document", level=1, path=[], page_start=0,
            page_end=max(0, len(converted.page_texts) - 1),
            markdown=md.strip(), images=list(converted.images),
        )]

    segs: list[RenderedSegment] = []
    for i, (line, title, level, path, p_start, p_end, o_idx) in enumerate(boundaries):
        end_line = boundaries[i + 1][0] if i + 1 < len(boundaries) else len(lines)
        body = "\n".join(lines[line:end_line]).strip()
        if not body:
            # A detected section with no content before the next boundary — no
            # article to emit. Its outline entry still exists in the TOC and links
            # to the previous covering article, so nothing is lost.
            continue
        segs.append(RenderedSegment(
            title=title, level=level, path=path,
            page_start=p_start, page_end=p_end,
            markdown=body,
            images=[img for img in converted.images if img.filename in body],
            outline_index=o_idx,
        ))
    if not segs:
        # No heading-delimited section held content — keep the whole document as
        # one article rather than emitting nothing.
        return [RenderedSegment(
            title="Document", level=1, path=[], page_start=0,
            page_end=max(0, len(converted.page_texts) - 1),
            markdown=md.strip(), images=list(converted.images),
        )]
    return segs
