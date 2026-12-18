"""Drift-free page->line alignment (_align_page_lines / _lis_keep).

Rebuilds a fitz-indexed page_line_starts from verified json/fitz anchors so an
outline entry's fitz page indexes the right markdown line even when docling drops
or merges page-break markers. See pdf_convert._align_page_lines."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import app.services.pdf_convert as pc


def test_lis_keep_drops_only_the_violator():
    # 5,1,2,3,4 → the longest increasing run is 1,2,3,4 (indices 1..4); index 0 dropped.
    assert pc._lis_keep([5, 1, 2, 3, 4]) == [1, 2, 3, 4]
    assert pc._lis_keep([1, 2, 3]) == [0, 1, 2]
    assert pc._lis_keep([]) == []


def _elem(text, page1):
    return {"text": text, "prov": [{"page_no": page1}]}


def test_align_is_fitz_length_and_corrects_drift():
    # 4 fitz pages; docling produced markdown only for pages 0,1,3 (page 2 empty/
    # merged), so the marker-based seg_starts has just 3 entries and drifts.
    lines = [
        "## Alpha Section",                     # 0  page0 heading (short, not an anchor)
        "alpha body content that is unique aaa",  # 1  page0 anchor
        "## Beta Section",                      # 2  page1 heading
        "beta body content that is unique bbb",   # 3  page1 anchor
        "## Delta Section",                     # 4  page3 heading
        "delta body content that is unique ddd",  # 5  page3 anchor
    ]
    json_texts = [
        _elem("alpha body content that is unique aaa", 1),  # page0
        _elem("beta body content that is unique bbb", 2),   # page1
        _elem("delta body content that is unique ddd", 4),  # page3
    ]
    page_texts = [
        "Alpha Section alpha body content that is unique aaa",
        "Beta Section beta body content that is unique bbb",
        "image only page nothing in markdown here",           # page2: not in markdown
        "Delta Section delta body content that is unique ddd",
    ]
    seg_starts = [0, 2, 4]  # drifted: 3 entries for 4 pages

    out = pc._align_page_lines(lines, json_texts, page_texts, 4, seg_starts)

    assert len(out) == 4                       # fitz-length, not the drifted 3
    assert out == sorted(out)                  # monotone non-decreasing
    # Each anchored page's line carries that page's unique content.
    assert "alpha body content" in lines[out[0]]
    # Each page starts at its own opening line — its heading, not just the
    # first long text after it.
    assert lines[out[1]] == "## Beta Section"
    assert lines[out[3]] == "## Delta Section"

    # The empty page 2 is bracketed between beta and delta, and holds no line of
    # page 3's.
    assert out[1] <= out[2] <= out[3]
    assert out[2] == out[3]


def test_align_falls_back_when_too_few_anchors():
    # No usable anchors (all json text too short / not in markdown) → return
    # seg_starts unchanged (the marker behavior), so no document regresses.
    lines = ["## H", "x", "## H2", "y"]
    json_texts = [_elem("H", 1), _elem("H2", 2)]           # too short to anchor
    page_texts = ["H x", "H2 y"]
    seg_starts = [0, 2]
    assert pc._align_page_lines(lines, json_texts, page_texts, 2, seg_starts) is seg_starts


def test_align_lis_rejects_a_stray_anchor():
    # A false anchor whose line order contradicts its page order is dropped by LIS,
    # not allowed to shift other pages.
    lines = [
        "aaaa unique content for page zero here",   # 0
        "bbbb unique content for page one here",     # 1
        "cccc unique content for page two here",     # 2
    ]
    json_texts = [
        _elem("aaaa unique content for page zero here", 1),   # page0 -> line0 OK
        _elem("cccc unique content for page two here", 2),    # page1 -> line2 (too late/stray)
        _elem("bbbb unique content for page one here", 3),     # page2 -> line1 (violates order)
    ]
    page_texts = ["aaaa unique content for page zero here",
                  "x", "y"]
    seg_starts = [0, 1, 2]
    out = pc._align_page_lines(lines, json_texts, page_texts, 3, seg_starts)
    assert len(out) == 3
    assert out == sorted(out)   # still monotone despite the stray anchor


# A page's start is pinned to its first *anchorable* text — a unique element of
# 20+ characters. Whatever the page opens with before that (a table continued
# from the page before, a short heading, a legend) used to stay in the previous
# page's slice, so a VLM re-conversion of the page — which transcribes the whole
# page — spliced in a second copy of it (Cohesity Data Security guide p.62: the
# NAS support table twice, the VLM's copy with blank cells).

def _security_guide_pages():
    lines = [
        "intro text for the cluster workloads page",              # 0  p0 anchor
        "| Source Type | Source Name | Anomaly Detection |",       # 1  p0 table
        "|---|---|---|",                                           # 2
        "| Virtual Machine | VMware vSphere | ✓ |",                # 3
        "",                                                         # 4
        "| Source Type | Source Name | Anomaly Detection |",       # 5  p1 table (opens p1)
        "|---|---|---|",                                           # 6
        "| NAS | Cohesity SmartFiles and more | ✓ |",              # 7
        "| | Pure Storage FlashBlade arrays | ✗ |",                # 8
        "",                                                         # 9
        "## Legend :",                                              # 10 p1, short
        "- l = Supported",                                          # 11 p1, short
        "",                                                         # 12
        "### Considerations for Cluster Workloads",                 # 13 p1 anchor
        "before using cluster workloads review the limits",         # 14
    ]
    json_texts = [
        _elem("intro text for the cluster workloads page", 1),
        _elem("Legend :", 2),
        _elem("Considerations for Cluster Workloads", 2),
        _elem("before using cluster workloads review the limits", 2),
    ]
    page_texts = [
        "intro text for the cluster workloads page\nSource Type\nSource Name\n"
        "Anomaly\nDetection\nVirtual Machine\nVMware vSphere",
        "Source Type\nSource Name\nAnomaly\nDetection\nNAS\nCohesity SmartFiles\nand more\n"
        "Pure Storage\nFlashBlade arrays\nLegend:\nl\n= Supported\n"
        "Considerations for Cluster Workloads\nbefore using cluster workloads\nreview the limits",
    ]
    return lines, json_texts, page_texts


def test_a_table_that_opens_a_page_starts_that_page():
    lines, json_texts, page_texts = _security_guide_pages()
    out = pc._align_page_lines(lines, json_texts, page_texts, 2, [0, 13])
    assert out == [0, 5]          # the continued table, not the first long text


def test_a_vlm_page_replaces_the_table_it_transcribes_rather_than_repeating_it():
    lines, json_texts, page_texts = _security_guide_pages()
    starts = pc._align_page_lines(lines, json_texts, page_texts, 2, [0, 13])
    conv = pc.ConvertedDoc(markdown="\n".join(lines), headings=[], page_texts=page_texts,
                           table_pages=set(), images=[], engine="docling",
                           page_line_starts=starts)
    pages = pc.split_pages(conv)
    pages[1] = "| NAS | Cohesity SmartFiles and more | ✔️ |\n\nconsiderations (vlm)"
    md, _ = pc.rebuild_from_pages(pages)
    assert md.count("Cohesity SmartFiles") == 1
    assert "VMware vSphere" in md  # page 0's own table is untouched


def test_a_short_heading_that_opens_a_page_starts_that_page():
    lines = [
        "alpha body content that is unique aaa",   # 0 p0 anchor
        "closing words of page zero text",          # 1 p0
        "",                                          # 2
        "## Beta Section",                          # 3 p1 heading (short)
        "beta body content that is unique bbb",     # 4 p1 anchor
    ]
    json_texts = [_elem(lines[0], 1), _elem("Beta Section", 2), _elem(lines[4], 2)]
    page_texts = ["alpha body content that is unique aaa closing words of page zero text",
                  "Beta Section beta body content that is unique bbb"]
    assert pc._align_page_lines(lines, json_texts, page_texts, 2, [0, 4]) == [0, 3]


def test_the_pull_back_stops_at_the_previous_pages_own_lines():
    # Page 0 ends with a line that is only on page 0; the walk back from page 1's
    # anchor must not cross it, even though page 1 repeats a running header.
    lines = [
        "alpha body content that is unique aaa",   # 0 p0
        "Running Header Text",                      # 1 both pages (running header)
        "last paragraph only on page zero here",    # 2 p0 only
        "Running Header Text",                      # 3 both
        "beta body content that is unique bbb",     # 4 p1 anchor
    ]
    json_texts = [_elem(lines[0], 1), _elem(lines[4], 2)]
    page_texts = ["alpha body content that is unique aaa Running Header Text "
                  "last paragraph only on page zero here",
                  "Running Header Text beta body content that is unique bbb"]
    assert pc._align_page_lines(lines, json_texts, page_texts, 2, [0, 4]) == [0, 4]


def _table(rows, page1):
    return {"prov": [{"page_no": page1}],
            "data": {"grid": [[{"text": c} for c in r] for r in rows]}}


def _compat_guide_pages():
    """A compatibility guide whose middle pages are nothing but tables (NetVault's
    Plug-in for MySQL, pp.40-43): no text there is unique enough to anchor a page,
    and a row of one page's table repeats on another page further on."""
    header = ["Application", "14.x"]
    t0 = [header, ["MySQL Community Server 8.0 (64-bit)", "X"], ["MySQL Standard Edition 8.0 (64-bit)", "X"]]
    t1 = [header, ["MySQL Enterprise Edition 8.0 (64-bit)", "X"], ["MySQL Enterprise Backup 8.0 (64-bit)", "X"]]
    t2 = [header, ["MySQL Community Server 8.0 (64-bit)", "X"], ["MariaDB 10.3 (64-bit)", "X"]]

    def md(t):
        return ["| " + " | ".join(t[0]) + " |", "| --- | --- |"] + [
            "| " + " | ".join(r) + " |" for r in t[1:]]

    lines = (["Overview of the plug-in compatibility matrix", ""] + md(t0) + [""]
             + md(t1) + [""] + md(t2) + ["", "Closing notes about the compatibility guide end"])
    json_texts = [_elem("Overview of the plug-in compatibility matrix", 1),
                  _elem("Closing notes about the compatibility guide end", 4)]
    flat = lambda t: " ".join(c for r in t for c in r)
    page_texts = ["Overview of the plug-in compatibility matrix " + flat(t0),
                  flat(t1), flat(t2), "Closing notes about the compatibility guide end"]
    tables = [_table(t0, 1), _table(t1, 2), _table(t2, 3)]
    return lines, json_texts, page_texts, tables


def test_a_page_of_only_tables_starts_at_the_table_docling_puts_on_it():
    lines, json_texts, page_texts, tables = _compat_guide_pages()
    out = pc._align_page_lines(lines, json_texts, page_texts, 4, [0, 7, 12, 17],
                               json_tables=tables)
    assert out == [0, 7, 12, 17]
    assert lines[out[2] + 2] == "| MySQL Community Server 8.0 (64-bit) | X |"


def test_a_vlm_page_replaces_its_own_table_when_only_tables_place_it():
    # The VLM transcription of page 1 must replace page 1's table, not leave it
    # under page 2 to be stored a second time.
    lines, json_texts, page_texts, tables = _compat_guide_pages()
    starts = pc._align_page_lines(lines, json_texts, page_texts, 4, [0, 7, 12, 17],
                                  json_tables=tables)
    conv = pc.ConvertedDoc(markdown="\n".join(lines), headings=[], page_texts=page_texts,
                           table_pages=set(), images=[], engine="docling",
                           page_line_starts=starts)
    pages = pc.split_pages(conv)
    pages[1] = "| Application | 14.x |\n| --- | --- |\n| MySQL Enterprise Edition 8.0 (64-bit) | X |"
    md, _ = pc.rebuild_from_pages(pages)
    assert md.count("MySQL Enterprise Edition 8.0 (64-bit)") == 1


def test_an_interpolated_start_skips_lines_only_the_previous_page_has():
    # Page 1 is image-only, so its start is interpolated between pages 0 and 2.
    # The midpoint falls on page 0's last sentence; escalating page 1 would then
    # replace that sentence with a transcription of the picture.
    lines = [
        "Alpha section opening text that is unique",   # 0 page0 anchor
        "",
        "Alpha middle paragraph that is long enough",   # 2
        "",
        "Alpha closing sentence about summaries here",  # 4 page0 only
        "",
        "<!-- image -->",                                # 6 page1 (image)
        "",
        "Gamma section opening text that is unique",   # 8 page2 anchor
    ]
    json_texts = [_elem("Alpha section opening text that is unique", 1),
                  _elem("Gamma section opening text that is unique", 3)]
    page_texts = [
        "Alpha section opening text that is unique Alpha middle paragraph that is "
        "long enough Alpha closing sentence about summaries here",
        "Running header 58",
        "Gamma section opening text that is unique",
    ]
    out = pc._align_page_lines(lines, json_texts, page_texts, 3, [0, 6, 8])
    assert out == [0, 6, 8]
