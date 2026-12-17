"""Icons docling lifts out of PDF tables go back into their cells.

docling returns a table with its icon cells empty and the icons as body pictures
in front of it (Cohesity Data Security guide p.57: a support matrix with every
cell blank; NetVault's "Backup selection tree icons": the Icon column empty).
The JSON keeps both positions, so each icon is put back in the cell it sits in;
an icon repeated within a table is classified once, and a check / cross / dash
becomes ✓ / ✗ / –.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.pdf_table_icons import reseat_table_icons

H = 800.0
CHECK = "data:image/png;base64,Q0hFQ0s="
CROSS = "data:image/png;base64,Q1JPU1M="
UI_A = "data:image/png;base64,VUlB"
UI_B = "data:image/png;base64,VUlC"


def cell(r, c, text, l, t, w=60, h=12):
    return {"start_row_offset_idx": r, "end_row_offset_idx": r + 1, "start_col_offset_idx": c,
            "end_col_offset_idx": c + 1, "row_span": 1, "col_span": 1, "text": text,
            "bbox": {"l": l, "t": t, "r": l + w, "b": t + h, "coord_origin": "TOPLEFT"}}


def pic(uri, l, t, size=10, page=1):
    # docling reports pictures BOTTOMLEFT: t > b
    return {"image": {"uri": uri}, "prov": [{"page_no": page, "bbox": {
        "l": l, "t": H - t, "r": l + size, "b": H - t - size, "coord_origin": "BOTTOMLEFT"}}]}


def table(cells, rows, cols, l=50, t=100, r=400, b=200, page=1):
    return {"prov": [{"page_no": page, "bbox": {"l": l, "t": H - t, "r": r, "b": H - b, "coord_origin": "BOTTOMLEFT"}}],
            "data": {"num_rows": rows, "num_cols": cols, "table_cells": cells}}


# A support matrix: rows at t=110,130,150; columns Workload | YARA | Sophos
MATRIX = table([
    cell(0, 0, "Workload", 60, 110), cell(0, 1, "YARA", 160, 110), cell(0, 2, "Sophos", 260, 110),
    cell(1, 0, "VMware", 60, 130), cell(2, 0, "Hyper-V", 60, 150),
], rows=3, cols=3)
MATRIX_PICS = [pic(CHECK, 180, 131), pic(CROSS, 280, 131), pic(CHECK, 180, 151), pic(CHECK, 280, 151)]
MATRIX_MD = "\n".join([
    "Supported workloads:", "",
    f"![Image]({CHECK})", f"![Image]({CROSS})", f"![Image]({CHECK})", f"![Image]({CHECK})", "",
    "| Workload | YARA | Sophos |", "|---|---|---|", "| VMware | | |", "| Hyper-V | | |", "",
    "After the table.",
])


def _doc(tables, pics, md):
    return {"md_content": md, "json_content": {
        "tables": tables, "pictures": pics, "pages": {"1": {"size": {"width": 600, "height": H}}}}}


def _run(doc, answers):
    asked = []

    async def classify(uri):
        asked.append(uri)
        return answers.get(uri)

    out = asyncio.run(reseat_table_icons(doc, classify))["md_content"]
    return out, asked


def _rows(md):
    return [[c.strip() for c in l.strip().strip("|").split("|")]
            for l in md.splitlines() if l.startswith("|") and "---" not in l]


def test_status_icons_become_marks_in_their_cells():
    md, asked = _run(_doc([MATRIX], MATRIX_PICS, MATRIX_MD), {CHECK: "check", CROSS: "cross"})
    assert _rows(md) == [["Workload", "YARA", "Sophos"], ["VMware", "✓", "✗"], ["Hyper-V", "✓", "✓"]]
    assert "![Image]" not in md          # nothing left in front of the table
    assert asked == [CHECK, CROSS]        # the repeated icon first; a status table asks the rest
    assert md.index("Supported workloads") < md.index("| Workload") < md.index("After the table")


def test_a_table_whose_repeated_icon_is_not_a_status_mark_asks_nothing_more():
    _, asked = _run(_doc([MATRIX], MATRIX_PICS, MATRIX_MD), {})
    assert asked == [CHECK]


def test_an_unclassified_icon_stays_an_image_in_its_cell():
    md, _ = _run(_doc([MATRIX], MATRIX_PICS, MATRIX_MD), {})
    rows = _rows(md)
    assert rows[1] == ["VMware", f"![Image]({CHECK})", f"![Image]({CROSS})"]
    assert sum(l.startswith("![Image]") for l in md.splitlines()) == 0


LEGEND = table([cell(0, 0, "Icon", 60, 110), cell(0, 1, "Description", 160, 110),
                cell(1, 1, "Closed folder", 160, 130), cell(2, 1, "Open folder", 160, 150)], rows=3, cols=2)
LEGEND_MD = "\n".join([f"![Image]({UI_A})", f"![Image]({UI_B})", "", "Table 7. Icons", "",
                       "| Icon | Description |", "|---|---|", "| | Closed folder |", "| | Open folder |"])


def test_legend_icons_are_each_kept_as_the_image_in_their_row():
    md, asked = _run(_doc([LEGEND], [pic(UI_A, 62, 131), pic(UI_B, 62, 151)], LEGEND_MD), {})
    assert _rows(md)[1:] == [[f"![Image]({UI_A})", "Closed folder"], [f"![Image]({UI_B})", "Open folder"]]
    assert asked == []                    # distinct icons are not status marks
    assert "Table 7. Icons" in md


def test_a_picture_outside_any_table_is_left_where_it_is():
    outside = pic(UI_A, 60, 400)
    md, _ = _run(_doc([MATRIX], MATRIX_PICS + [outside], MATRIX_MD + f"\n\n![Image]({UI_A})"), {CHECK: "check"})
    assert f"![Image]({UI_A})" in md.splitlines()


def test_a_table_whose_body_differs_is_left_as_docling_wrote_it():
    renamed = MATRIX_MD.replace("| VMware |", "| KVM |")
    md, _ = _run(_doc([MATRIX], MATRIX_PICS, renamed), {CHECK: "check"})
    assert md == renamed


def test_a_markdown_table_the_json_does_not_know_does_not_stop_the_others():
    extra = "| a | b |\n|---|---|\n| 1 | 2 |"
    md, _ = _run(_doc([MATRIX], MATRIX_PICS, extra + "\n\n" + MATRIX_MD + "\n\n" + extra),
                 {CHECK: "check", CROSS: "cross"})
    assert ["VMware", "✓", "✗"] in _rows(md)
    assert md.count("| 1 | 2 |") == 2


def test_a_json_table_with_no_markdown_block_does_not_stop_the_others():
    # docling writes no markdown for a table with an empty grid (NetVault
    # Administration Guide: 38 tables in the JSON, 37 in the markdown).
    empty = table([], rows=0, cols=0, t=20, b=40)
    md, _ = _run(_doc([empty, MATRIX], MATRIX_PICS, MATRIX_MD), {CHECK: "check", CROSS: "cross"})
    assert ["Hyper-V", "✓", "✓"] in _rows(md)


def test_a_flattened_two_row_header_keeps_doclings_header():
    # Newer docling folds a multi-row header into one markdown header row.
    two = table([cell(0, 0, "", 60, 105, h=4), cell(0, 1, "Scanner", 160, 105, h=4), cell(0, 2, "Scanner", 260, 105, h=4),
                 cell(1, 0, "Workload", 60, 112, h=6), cell(1, 1, "YARA", 160, 112, h=6), cell(1, 2, "Sophos", 260, 112, h=6),
                 cell(2, 0, "VMware", 60, 130), cell(3, 0, "Hyper-V", 60, 150)], rows=4, cols=3)
    flat = MATRIX_MD.replace("| Workload | YARA | Sophos |", "| Workload | Scanner.YARA | Scanner.Sophos |")
    md, _ = _run(_doc([two], MATRIX_PICS, flat), {CHECK: "check", CROSS: "cross"})
    assert _rows(md) == [["Workload", "Scanner.YARA", "Scanner.Sophos"], ["VMware", "✓", "✗"], ["Hyper-V", "✓", "✓"]]
    assert "![Image]" not in md


def test_pictures_on_another_page_are_not_placed():
    other = [dict(p, prov=[dict(p["prov"][0], page_no=2)]) for p in MATRIX_PICS]
    md, _ = _run(_doc([MATRIX], other, MATRIX_MD), {CHECK: "check"})
    assert md == MATRIX_MD


def test_removing_the_hoisted_icons_leaves_no_run_of_blank_lines():
    spaced = MATRIX_MD.replace(f"![Image]({CHECK})\n![Image]({CROSS})", f"![Image]({CHECK})\n\n![Image]({CROSS})\n")
    md, _ = _run(_doc([MATRIX], MATRIX_PICS, spaced), {CHECK: "check", CROSS: "cross"})
    assert "\n\n\n" not in md
    assert "Supported workloads:\n\n| Workload" in md


# ── Vector icons ─────────────────────────────────────────────────────────────
# Cohesity's Data Security support matrices draw every check / cross as a small
# vector shape, not an image: the page has no raster image at all, docling
# turned only some of the shapes into pictures, and the rest of the cells stayed
# blank (Cloud Edition table: Azure VMs read "| | | | | ✓ |" for five ticks).

import fitz  # noqa: E402

GREEN, RED = (0, 0.62, 0), (0.96, 0.1, 0.18)
MATRIX_BLANK_MD = "\n".join([
    "Supported workloads:", "",
    "| Workload | YARA | Sophos |", "|---|---|---|", "| VMware | | |", "| Hyper-V | | |", "",
    "After the table.",
])


def _pdf(marks, borders=True):
    """A one-page PDF with the matrix's grid lines and a filled 8pt mark (a disc
    plus a white stroke across it, as a real icon is several paths) per (x, y, colour)."""
    doc = fitz.open()
    page = doc.new_page(width=600, height=H)
    if borders:
        for y in (105, 125, 145, 165):
            page.draw_line((50, y), (400, y), color=(0.5, 0.5, 0.5), width=0.5)
        for x in (50, 150, 250, 400):
            page.draw_line((x, 105), (x, 165), color=(0.5, 0.5, 0.5), width=0.5)
    for x, y, colour in marks:
        page.draw_circle((x + 4, y + 4), 4, color=None, fill=colour)
        page.draw_line((x + 2, y + 4), (x + 6, y + 4), color=(1, 1, 1), width=1)
    return doc.tobytes()


MATRIX_MARKS = [(180, 131, GREEN), (280, 131, RED), (180, 151, GREEN), (280, 151, GREEN)]


def _colour_classifier(answers=None):
    """Classifies a rendered icon by its centre pixel: green → check, red → cross."""
    asked = []

    async def classify(uri):
        import base64
        asked.append(uri)
        if answers is not None:
            return answers
        pix = fitz.Pixmap(base64.b64decode(uri.split(",", 1)[1]))
        n, s = pix.n, pix.samples
        px = [s[i:i + 3] for i in range(0, len(s), n)]
        green = sum(1 for r, g, b in px if g > 100 and r < 100)
        red = sum(1 for r, g, b in px if r > 150 and g < 100)
        return "check" if green > red else "cross" if red else None

    return classify, asked


def _run_pdf(doc, pdf, classify):
    return asyncio.run(reseat_table_icons(doc, classify, pdf_bytes=pdf))["md_content"]


def test_vector_status_marks_are_read_from_the_page():
    classify, asked = _colour_classifier()
    md = _run_pdf(_doc([MATRIX], [], MATRIX_BLANK_MD), _pdf(MATRIX_MARKS), classify)
    assert _rows(md) == [["Workload", "YARA", "Sophos"], ["VMware", "✓", "✗"], ["Hyper-V", "✓", "✓"]]
    assert len(asked) == 2                 # one rendering per distinct shape, grid lines never
    assert md.index("Supported workloads") < md.index("| Workload") < md.index("After the table")


def test_a_cell_docling_already_gave_a_picture_gets_no_second_mark():
    classify, _ = _colour_classifier()
    pics = [pic(CHECK, 180, 131)]          # docling caught this one shape as a picture
    md_in = MATRIX_BLANK_MD.replace("Supported workloads:", f"Supported workloads:\n\n![Image]({CHECK})")

    async def both(uri):
        return "check" if uri == CHECK else await classify(uri)

    md = _run_pdf(_doc([MATRIX], pics, md_in), _pdf(MATRIX_MARKS), both)
    assert _rows(md)[1:] == [["VMware", "✓", "✗"], ["Hyper-V", "✓", "✓"]]
    assert "![Image]" not in md


def test_a_picture_of_a_drawn_icon_is_asked_about_as_its_shape():
    # docling pictures many copies of one drawn tick, each with different bytes;
    # classified by the shape beneath, the table costs one call per shape.
    classify, asked = _colour_classifier()
    pics = [pic(CHECK, 180, 131), pic(UI_A, 180, 151), pic(UI_B, 280, 151)]
    md_in = MATRIX_BLANK_MD.replace("Supported workloads:", "Supported workloads:\n\n" + "\n".join(
        f"![Image]({u})" for u in (CHECK, UI_A, UI_B)))
    md = _run_pdf(_doc([MATRIX], pics, md_in), _pdf(MATRIX_MARKS), classify)
    assert _rows(md)[1:] == [["VMware", "✓", "✗"], ["Hyper-V", "✓", "✓"]]
    assert "![Image]" not in md
    assert len(asked) == 2


def test_vector_shapes_that_are_not_status_marks_leave_the_table_alone():
    classify, asked = _colour_classifier(answers="other")
    md = _run_pdf(_doc([MATRIX], [], MATRIX_BLANK_MD), _pdf(MATRIX_MARKS), classify)
    assert md == MATRIX_BLANK_MD
    assert len(asked) == 1                 # the repeated shape isn't a mark, so the rest aren't asked


def test_a_grid_with_no_marks_asks_nothing():
    classify, asked = _colour_classifier()
    md = _run_pdf(_doc([MATRIX], [], MATRIX_BLANK_MD), _pdf([]), classify)
    assert md == MATRIX_BLANK_MD and asked == []
