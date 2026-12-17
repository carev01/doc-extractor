"""Put icons back into the PDF table cells they sit in.

docling lifts every picture out of a table: the table comes back with the icon
cells empty and the icons listed as body pictures in front of it. A support
matrix loses its meaning (Cohesity's Data Security guide p.57: 19 check/cross
icons, every support cell blank) and so does an icon legend (NetVault's
"Backup selection tree icons": the Icon column empty, 26 icons above the table).
All of them were also too small to be judged meaningful, so image enrichment
never filled the gap either.

The positions survive in docling's JSON: each table cell has a bbox (TOPLEFT
origin) and each picture a provenance bbox (usually BOTTOMLEFT). A picture whose
centre falls inside a table is assigned to the row band and column range it
sits in, the table's markdown is rebuilt from the grid with the icon in its
cell, and the copy docling put in front of the table is removed.

An icon that repeats within one table is a status glyph candidate (UI icons in
a legend are each distinct); once one of those is a status mark, the table's
other icons are candidates too (a cross may appear once). Each distinct icon is
classified once by the vision model as check / cross / dash and written as ``✓`` / ``✗`` / ``–``, so
the cell says what the icon meant. Anything else stays the image, now in its
cell. Runs per docling batch, before page numbers are offset (pictures aren't
offset, so pictures and tables must be matched on the batch's own numbering)
and before images are content-addressed.

Some PDFs draw their icons as vector shapes rather than images (Cohesity's
Data Security guide: every check and cross is a small filled path, and the page
has no raster image at all). docling turns only some of those into pictures, so
given the PDF docling converted, each paired table's body cells are also read
for small drawn shapes: paths that touch are one icon, and icons drawn with the
same paths, colours and size are one shape, rendered once and classified like a
repeated picture. A drawn shape is written only as a status mark — a bullet or
decoration is not turned into an image — and a picture docling made of a drawn
icon is classified by the shape under it, because each such picture's bytes
differ (Data Security pp.57-63: 60 classifier calls became 2).

Each JSON table is paired with its markdown block by its body rows, in order —
never by position or header. docling writes no markdown for a table whose grid
is empty (NetVault's Administration Guide: 38 tables, 37 blocks, so pairing by
count skipped the whole batch), and newer docling folds a multi-row header into
one markdown row. So the block's own header lines are kept, only its body is
rebuilt, and a table whose body matches no block is left exactly as docling
wrote it.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from collections import Counter

import fitz
import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

GLYPHS = {"check": "✓", "cross": "✗", "dash": "–"}
_IMG_LINE = "![Image]({uri})"
_DATA_URI = re.compile(r"^data:(image/[\w.+-]+);base64,(.+)$", re.S)

_CLASSIFY_PROMPT = (
    "This small icon comes from a cell of a documentation table. Is it a status "
    "mark? Answer with JSON {\"glyph\": X} where X is one of: \"check\" (a tick / "
    "check mark meaning yes or supported), \"cross\" (an X meaning no or not "
    "supported), \"dash\" (a dash or minus meaning not applicable), or \"other\" "
    "(anything else, e.g. a product or UI icon)."
)


def _box(b: dict, page_h: float | None) -> tuple[float, float, float, float] | None:
    """(left, top, right, bottom) with the origin at the page's top-left."""
    try:
        l, t, r, bot = float(b["l"]), float(b["t"]), float(b["r"]), float(b["b"])
    except (KeyError, TypeError, ValueError):
        return None
    if str(b.get("coord_origin", "")).upper() == "BOTTOMLEFT":
        if not page_h:
            return None
        t, bot = page_h - t, page_h - bot
    return (min(l, r), min(t, bot), max(l, r), max(t, bot))


def _bands(spans: dict[int, tuple[float, float]], lo: float, hi: float, n: int):
    """Split [lo, hi] into one interval per index, cutting halfway between the
    known extents of neighbouring indices. Indices with no extent get none."""
    known = sorted(spans.items())
    out: dict[int, tuple[float, float]] = {}
    for k, (i, (a, b)) in enumerate(known):
        start = lo if k == 0 else (known[k - 1][1][1] + a) / 2
        end = hi if k == len(known) - 1 else (b + known[k + 1][1][0]) / 2
        out[i] = (start, end)
    return out


def _grid_texts(table: dict) -> list[list[str]] | None:
    data = table.get("data") or {}
    grid = data.get("grid")
    if grid:
        return [[(c or {}).get("text") or "" for c in row] for row in grid]
    rows, cols = data.get("num_rows"), data.get("num_cols")
    if not rows or not cols:
        return None
    out = [["" for _ in range(cols)] for _ in range(rows)]
    for c in data.get("table_cells") or []:
        out[c["start_row_offset_idx"]][c["start_col_offset_idx"]] = c.get("text") or ""
    return out


def _layout(table: dict, page_h: dict[int, float]):
    """(page, table box, row bands, column bands) — TOPLEFT points — or None."""
    prov = (table.get("prov") or [None])[0]
    if not prov:
        return None
    page = prov.get("page_no")
    tbox = _box(prov.get("bbox") or {}, page_h.get(page))
    if tbox is None:
        return None
    rows: dict[int, tuple[float, float]] = {}
    cols: dict[int, tuple[float, float]] = {}
    for c in (table.get("data") or {}).get("table_cells") or []:
        cb = _box(c.get("bbox") or {}, page_h.get(page))
        if cb is None:
            continue
        if c.get("row_span", 1) == 1:
            r = c["start_row_offset_idx"]
            a, b = rows.get(r, (cb[1], cb[3]))
            rows[r] = (min(a, cb[1]), max(b, cb[3]))
        if c.get("col_span", 1) == 1:
            k = c["start_col_offset_idx"]
            a, b = cols.get(k, (cb[0], cb[2]))
            cols[k] = (min(a, cb[0]), max(b, cb[2]))
    if not rows or not cols:
        return None
    return page, tbox, _bands(rows, tbox[1], tbox[3], len(rows)), _bands(cols, tbox[0], tbox[2], len(cols))


def _cell_at(layout, cx: float, cy: float) -> tuple[int, int] | None:
    _, tbox, row_bands, col_bands = layout
    if not (tbox[0] <= cx <= tbox[2] and tbox[1] <= cy <= tbox[3]):
        return None
    r = next((i for i, (a, b) in row_bands.items() if a <= cy <= b), None)
    k = next((i for i, (a, b) in col_bands.items() if a <= cx <= b), None)
    return None if r is None or k is None else (r, k)


def _place(layout, pictures: list[dict], page_h: dict[int, float]):
    """[(row, col, picture)] for the pictures sitting inside this table."""
    page = layout[0]
    placed = []
    for pic in pictures:
        pp = (pic.get("prov") or [None])[0]
        if not pp or pp.get("page_no") != page:
            continue
        pb = _box(pp.get("bbox") or {}, page_h.get(page))
        if pb is None:
            continue
        at = _cell_at(layout, (pb[0] + pb[2]) / 2, (pb[1] + pb[3]) / 2)
        if at is not None:
            placed.append((*at, pic))
    return placed


# A vector icon is a cluster of small paths: anything larger is a border, a rule
# or a cell's shading; anything thinner is a hairline.
_ICON_MAX = 24.0
_ICON_MIN = 2.5


def _clusters(rects: list) -> list[list[int]]:
    """Indices of rects grouped by overlap (touching counts): one group per icon."""
    parent = list(range(len(rects)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    grown = [fitz.Rect(r) + (-1, -1, 1, 1) for r in rects]
    for i in range(len(rects)):
        for j in range(i + 1, len(rects)):
            if grown[i].intersects(grown[j]):
                parent[find(i)] = find(j)
    groups: dict[int, list[int]] = {}
    for i in range(len(rects)):
        groups.setdefault(find(i), []).append(i)
    return list(groups.values())


def _shape_key(drawings: list[dict], box) -> tuple:
    """Same key = same icon drawn again: size, then each path's colours and ops."""
    def rgb(c):
        return tuple(round(v, 2) for v in c) if c else ()
    paths = sorted((rgb(d.get("fill")), rgb(d.get("color")),
                    "".join(str(it[0]) for it in d.get("items") or []),
                    round(d["rect"].width), round(d["rect"].height)) for d in drawings)
    return (round(box.width), round(box.height), tuple(paths))


def _vector_icons(pdf_bytes: bytes, tables: dict[int, tuple]):
    """{table index: [(row, col, shape key)]} for the small vector shapes drawn
    inside each table's body cells, and one PNG rendering per shape key."""
    found: dict[int, list[tuple[int, int, tuple]]] = {}
    renders: dict[tuple, bytes] = {}
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        drawings_of: dict[int, list[dict]] = {}
        for idx, (layout, head) in tables.items():
            page_no = layout[0]
            if not isinstance(page_no, int) or not 1 <= page_no <= doc.page_count:
                continue
            page = doc[page_no - 1]
            if page_no not in drawings_of:
                drawings_of[page_no] = [
                    d for d in page.get_drawings()
                    if d["rect"].width <= _ICON_MAX and d["rect"].height <= _ICON_MAX
                    and max(d["rect"].width, d["rect"].height) >= _ICON_MIN]
            tbox = layout[1]
            inside = [d for d in drawings_of[page_no]
                      if tbox[0] <= (d["rect"].x0 + d["rect"].x1) / 2 <= tbox[2]
                      and tbox[1] <= (d["rect"].y0 + d["rect"].y1) / 2 <= tbox[3]]
            for group in _clusters([d["rect"] for d in inside]):
                paths = [inside[i] for i in group]
                box = fitz.Rect(paths[0]["rect"])
                for d in paths[1:]:
                    box |= d["rect"]
                if box.width > _ICON_MAX or box.height > _ICON_MAX:
                    continue
                at = _cell_at(layout, (box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2)
                if at is None or at[0] < head:
                    continue
                key = _shape_key(paths, box)
                found.setdefault(idx, []).append((*at, key))
                if key not in renders:
                    clip = box + (-2, -2, 2, 2)
                    renders[key] = page.get_pixmap(matrix=fitz.Matrix(6, 6), clip=clip).tobytes("png")
    finally:
        doc.close()
    return found, renders


def _md_table_blocks(lines: list[str]) -> list[tuple[int, int]]:
    blocks, i = [], 0
    while i < len(lines):
        if lines[i].lstrip().startswith("|"):
            j = i
            while j < len(lines) and lines[j].lstrip().startswith("|"):
                j += 1
            blocks.append((i, j))
            i = j
        else:
            i += 1
    return blocks


_PIPE = re.compile(r"(?<!\\)\|")
_SEPARATOR = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")


def _norm(text: str) -> str:
    return " ".join((text or "").split())


def _cells(line: str) -> list[str]:
    inner = line.strip()
    inner = inner[1:] if inner.startswith("|") else inner
    inner = inner[:-1] if inner.endswith("|") and not inner.endswith("\\|") else inner
    return [_norm(c.replace("\\|", "|").replace("&#124;", "|")) for c in _PIPE.split(inner)]


def _pair(tables: list[dict], blocks: list[tuple[int, int]], lines: list[str]):
    """{table index: (block index, header rows)} — each table to the first
    later block whose body rows are the grid's last rows, in document order."""
    pairs: dict[int, tuple[int, int]] = {}
    nxt = 0
    for idx, table in enumerate(tables):
        grid = _grid_texts(table)
        if not grid or len(grid) < 2:
            continue
        want = [[_norm(c) for c in row] for row in grid]
        for k in range(nxt, len(blocks)):
            a, b = blocks[k]
            if b - a < 3 or not _SEPARATOR.match(lines[a + 1]):
                continue
            body = [_cells(l) for l in lines[a + 2:b]]
            n = len(body)
            if n < len(grid) and body == want[-n:] and any(c for row in body for c in row):
                pairs[idx] = (k, len(grid) - n)
                nxt = k + 1
                break
    return pairs


def _render_rows(rows: list[list[str]]) -> list[str]:
    return ["| " + " | ".join(c.replace("|", "\\|").replace("\n", " ") for c in r) + " |" for r in rows]


async def classify_status_icon(uri: str, client: httpx.AsyncClient | None = None) -> str | None:
    """'check' / 'cross' / 'dash', or None (not a status mark, or no answer)."""
    m = _DATA_URI.match(uri or "")
    if not m or not settings.image_vlm_api_key:
        return None
    body = {
        "model": settings.image_vlm_model,
        "max_tokens": 60,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": _CLASSIFY_PROMPT},
            {"type": "image_url", "image_url": {"url": uri}},
        ]}],
        "response_format": {"type": "json_object"},
        "reasoning": {"enabled": False},
    }
    headers = {"Authorization": f"Bearer {settings.image_vlm_api_key}", "content-type": "application/json"}
    own = client is None
    c = client or httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0))
    try:
        resp = await c.post(settings.image_vlm_base_url, headers=headers, json=body)
        resp.raise_for_status()
        text = resp.json()["choices"][0]["message"]["content"]
        glyph = str(json.loads(text).get("glyph", "")).strip().lower()
        return glyph if glyph in GLYPHS else None
    except Exception as exc:  # never let a classification fail the conversion
        logger.info("Status-icon classification failed: %s", exc)
        return None
    finally:
        if own:
            await c.aclose()


async def reseat_table_icons(doc: dict, classify=None, pdf_bytes: bytes | None = None) -> dict:
    """Rewrite ``doc["md_content"]`` so table icons sit in their cells (see module
    docstring). ``pdf_bytes`` (the PDF docling converted, same page numbering)
    lets icons drawn as vector shapes be read too. Returns ``doc``; any table it
    can't match is left untouched."""
    classify = classify or classify_status_icon
    jc = doc.get("json_content") or {}
    tables, pictures = jc.get("tables") or [], jc.get("pictures") or []
    md = doc.get("md_content") or ""
    if not tables or not md or not (pictures or pdf_bytes):
        return doc
    page_h = {}
    for k, v in (jc.get("pages") or {}).items():
        try:
            page_h[int(k)] = float((v.get("size") or {}).get("height"))
        except (TypeError, ValueError):
            pass

    lines = md.split("\n")
    blocks = _md_table_blocks(lines)
    pairs = _pair(tables, blocks, lines)
    layouts = {idx: _layout(t, page_h) for idx, t in enumerate(tables)}

    vectors: dict[int, list] = {}
    renders: dict[tuple, bytes] = {}
    if pdf_bytes:
        want = {idx: (layouts[idx], head) for idx, (_, head) in pairs.items() if layouts[idx]}
        if want:
            try:
                vectors, renders = await asyncio.to_thread(_vector_icons, pdf_bytes, want)
            except Exception as exc:  # noqa: BLE001 — pictures are still reseated
                logger.info("PDF table icons: vector shapes unreadable: %s", exc)

    glyph_of: dict = {}

    async def ask(key) -> str | None:
        if key not in glyph_of:
            uri = key if isinstance(key, str) else (
                "data:image/png;base64," + base64.b64encode(renders[key[1]]).decode())
            answer = await classify(uri)
            glyph_of[key] = answer if answer in GLYPHS else None
        return glyph_of[key]

    rebuilt: dict[int, list[str]] = {}
    removals: Counter = Counter()
    unpaired = 0
    for idx, table in enumerate(tables):
        layout = layouts[idx]
        placed = _place(layout, pictures, page_h) if layout else []
        if idx not in pairs:
            unpaired += bool(placed)
            continue
        blk, head = pairs[idx]
        placed = [(r, c, p) for r, c, p in placed if r >= head]  # body cells only
        shape_at = {(r, c): ("vec", key) for r, c, key in vectors.get(idx, [])}
        taken = {(r, c) for r, c, _ in placed}
        # (row, col, key, image uri): a picture is keyed by its uri — or by the
        # vector shape under it, when docling pictured a drawn icon (each such
        # picture's bytes differ, the shape doesn't, so it is asked about once);
        # a vector shape alone is written only when it is a status mark.
        items = [(r, c, shape_at.get((r, c), u), u)
                 for r, c, p in placed if (u := (p.get("image") or {}).get("uri") or "")]
        items += [(r, c, key, None) for (r, c), key in shape_at.items() if (r, c) not in taken]
        if not items:
            continue
        counts = Counter(key for _, _, key, _ in items)
        repeated = [key for key, n in counts.items() if n >= 2]
        status = [await ask(key) for key in repeated]
        # A repeated icon that is a status mark makes this a status table: its
        # other icons (a cross that appears only once) are asked too.
        if any(status):
            for key in counts:
                await ask(key)
        grid = _grid_texts(table)
        cells: dict[tuple[int, int], list[str]] = {}
        for r, k, key, uri in items:
            glyph = GLYPHS.get(glyph_of.get(key) or "")
            if glyph:
                cells.setdefault((r, k), []).append(glyph)
            elif uri:
                cells.setdefault((r, k), []).append(_IMG_LINE.format(uri=uri))
            if uri:
                removals[uri] += 1
        if not cells:
            continue
        for (r, k), tokens in cells.items():
            if r < len(grid) and k < len(grid[r]):
                grid[r][k] = " ".join([*tokens, grid[r][k]]).strip()
        a, _ = blocks[blk]
        rebuilt[blk] = lines[a:a + 2] + _render_rows(grid[head:])

    if unpaired:
        logger.info("PDF table icons: %d table(s) with icons matched no markdown table — left as is",
                    unpaired)
    if not rebuilt:
        return doc
    out: list[str] = []
    pos = 0
    for k, (a, b) in enumerate(blocks):
        out.extend(lines[pos:a])
        out.extend(rebuilt.get(k, lines[a:b]))
        pos = b
    out.extend(lines[pos:])
    # Drop the copies docling put in front of the tables: one standalone line
    # per placed picture (in-table tokens are on table rows, never matched here).
    # A blank line next to a dropped one is dropped too when the line before it
    # is already blank, so no run of empty lines is left where the icons were.
    kept: list[str] = []
    dropped = False
    for line in out:
        s = line.strip()
        if s.startswith("![Image](") and s.endswith(")"):
            uri = s[len("![Image]("):-1]
            if removals.get(uri, 0) > 0:
                removals[uri] -= 1
                dropped = True
                continue
        if not s and dropped and (not kept or not kept[-1].strip()):
            continue
        if s:
            dropped = False
        kept.append(line)
    doc["md_content"] = "\n".join(kept)
    return doc
