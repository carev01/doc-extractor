"""Turn LaTeX ``tabular`` tables in a VLM page transcription into Markdown tables.

The page-escalation model is asked for Markdown, yet now and then it writes a table
as LaTeX — usually on one line, with ``\\\\`` collapsed to ``\\ `` and ``&`` escaped
as ``&amp;``, sometimes inside a code fence. Stored as is, a reader gets
``\\begin{tabular}{|l|c|} \\hline \\textbf{…} &amp; …`` instead of a table (277
tables in 85 articles across 30 PDF guides when this was written).

Only the LaTeX a table actually uses is interpreted — rules, ``\\multicolumn``,
``\\multirow``, font commands, list items, a few symbols and escapes. Any other
backslash is left alone, because table cells are full of Windows paths
(``C:\\Program Files\\…``). Rows of a header joined by ``\\cline`` (a heading
spanning sub-columns) merge into one Markdown header row, as docling renders them.
"""
from __future__ import annotations

import re

_BEGIN = re.compile(r"\\begin\{tabular\}")
_END = re.compile(r"\\end\{tabular\}")
_FENCE_OPEN = re.compile(r"```[A-Za-z]*[ \t]*\n[ \t]*\Z")
_FENCE_CLOSE = re.compile(r"[ \t]*\n```[ \t]*(?=\n|\Z)")

# A row ends at `\\`, or at a lone `\` between whitespace (the one-line form).
_ROW_SEP = re.compile(r"\\\\|(?<=\s)\\(?=\s|$)")
_ENTITY = re.compile(r"&(?:[A-Za-z]+|#\d+);")
_RULES = re.compile(r"\\(?:hline|toprule|midrule|bottomrule)(?![A-Za-z])|\\cline\s*\{[^{}]*\}")
_CLINE = re.compile(r"\\cline\s*\{")
# A one-cell tabular nested in a cell (the line-break idiom, always with a
# position option: `\begin{tabular}[c]{@{}l@{}}CPU \\ Architecture\end{tabular}`).
_INNER = re.compile(r"\\begin\{tabular\}\[[a-z]\]\{(?:[^{}]|\{[^{}]*\})*\}(.*?)\\end\{tabular\}", re.S)

_SYMBOLS = {
    "otimes": "⊗", "checkmark": "✓", "times": "×", "rightarrow": "→",
    "Rightarrow": "⇒", "leftarrow": "←", "bullet": "•", "textbullet": "•",
    "circ": "○", "cdot": "·", "leq": "≤", "geq": "≥", "pm": "±",
    "textgreater": ">", "textless": "<", "ldots": "…", "dots": "…",
    "textregistered": "®", "texttrademark": "™", "copyright": "©",
}
_SYM = "|".join(sorted(_SYMBOLS, key=len, reverse=True))
_MATH_SYMBOL = re.compile(r"\$\s*\\(" + _SYM + r")\s*\$")
_BARE_SYMBOL = re.compile(r"\\(" + _SYM + r")(?![A-Za-z])(?:\{\})?")
_SPACING = re.compile(
    r"\\(?:quad|qquad|hfill|par|newline|small|footnotesize|scriptsize|tiny|"
    r"normalsize|large|centering|raggedright|noindent)(?![A-Za-z])(?:\{\})?"
    r"|\\[vh]space\*?\{[^{}]*\}")
_WRAPPERS = [
    (re.compile(r"\\(?:textbf|bfseries)\{([^{}]*)\}"), lambda m: f"**{m[1].strip()}**" if m[1].strip() else ""),
    (re.compile(r"\\(?:textit|emph)\{([^{}]*)\}"), lambda m: f"*{m[1].strip()}*" if m[1].strip() else ""),
    (re.compile(r"\\texttt\{([^{}]*)\}"), lambda m: f"`{m[1].strip()}`" if m[1].strip() else ""),
    (re.compile(r"\\textcolor\{[^{}]*\}\{([^{}]*)\}"), lambda m: m[1]),
    (re.compile(r"\\(?:text|textrm|textsf|textnormal|textcircled|underline|mbox)\{([^{}]*)\}"),
     lambda m: m[1]),
]
# Any other environment inside a cell (itemize, a tcolorbox note) keeps its text.
_ENV = re.compile(r"\\(?:begin|end)\{(?!tabular\})[A-Za-z*]+\}(?:\[[^\]]*\])?")
_ITEM = re.compile(r"\\item(?![A-Za-z])")
_ESCAPE = re.compile(r"\\([&%_#$])")
_MULTICOLUMN = re.compile(r"\A\s*\\multicolumn\{(\d+)\}\{[^{}]*\}\{(.*)\}\s*\Z", re.S)
_MULTIROW = re.compile(r"\\multirow\{[^{}]*\}\{[^{}]*\}\{(.*)\}", re.S)


def _skip_group(text: str, i: int) -> int:
    """Index just past the balanced ``{…}`` group that starts at ``text[i]``."""
    if i >= len(text) or text[i] != "{":
        return i
    depth = 0
    for j in range(i, len(text)):
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                return j + 1
    return len(text)


def _clean(cell: str) -> str:
    s = _ENV.sub(" ", cell)
    s = _ITEM.sub(" • ", s)
    s = _MULTIROW.sub(lambda m: m[1], s)
    for _ in range(8):  # innermost first, until nothing nested is left
        before = s
        for rx, repl in _WRAPPERS:
            s = rx.sub(repl, s)
        if s == before:
            break
    s = _MATH_SYMBOL.sub(lambda m: _SYMBOLS[m[1]], s)
    s = _BARE_SYMBOL.sub(lambda m: _SYMBOLS[m[1]], s)
    s = _SPACING.sub(" ", s)
    s = _ESCAPE.sub(lambda m: m[1], s)
    s = s.replace(r"\{", "{").replace(r"\}", "}")
    s = " ".join(s.split())
    return s.replace("|", "\\|")


def _split_cells(row: str) -> list[str]:
    """Split at `&` outside braces — not an escaped `\\&`, an HTML entity
    (`&gt;`), or one inside a group (`\\textbf{ATT & CK}`)."""
    parts, depth, start, i = [], 0, 0, 0
    while i < len(row):
        ch = row[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
        elif ch == "&" and depth == 0 and not _ENTITY.match(row, i):
            parts.append(row[start:i])
            start = i + 1
        i += 1
    parts.append(row[start:])
    return parts


def _cells(row: str) -> list[tuple[str, int]]:
    out = []
    for raw in _split_cells(row):
        m = _MULTICOLUMN.match(raw)
        if m:
            out.append((_clean(m[2]), max(1, int(m[1]))))
        else:
            out.append((_clean(raw), 1))
    return out


def _to_markdown(body: str) -> "str | None":
    body = body.replace("&amp;", "&")
    header_rows: list[list[str]] = []
    rows: list[list[str]] = []
    in_header = True
    for i, raw in enumerate(_ROW_SEP.split(body)):
        head = raw.lstrip()
        continues_header = i > 0 and bool(_CLINE.match(head)) and not re.search(r"\\hline", raw)
        if i > 0 and not continues_header:
            in_header = False
        cells = _cells(_RULES.sub(" ", raw))
        if not any(text for text, _ in cells):
            continue
        expanded: list[str] = []
        for text, span in cells:
            if in_header:
                expanded += [text] * span
            else:
                expanded += [text] + [""] * (span - 1)
        (header_rows if in_header and (i == 0 or continues_header) else rows).append(expanded)
    if not header_rows:
        if not rows:
            return None
        header_rows, rows = [rows[0]], rows[1:]
    width = max(len(r) for r in header_rows + rows)
    header = []
    for c in range(width):
        parts: list[str] = []
        for r in header_rows:
            if c < len(r) and r[c] and r[c] not in parts:
                parts.append(r[c])
        header.append(" ".join(parts))
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join(["---"] * width) + " |"]
    for r in rows:
        lines.append("| " + " | ".join(r + [""] * (width - len(r))) + " |")
    return "\n".join(lines)


def latex_tables_to_markdown(md: str) -> str:
    """Replace every LaTeX ``tabular`` in ``md`` with a Markdown table.

    A tabular with no ``\\end{tabular}`` (a transcription cut short) runs to the end
    of its paragraph. One that yields no cells is left exactly as it was."""
    if "\\begin{tabular}" not in md:
        return md
    # Nested one-cell tabulars first, so an outer table's end is its own.
    md = _INNER.sub(lambda m: " ".join(_ROW_SEP.split(m[1])), md)
    out: list[str] = []
    pos = 0
    for m in _BEGIN.finditer(md):
        if m.start() < pos:
            continue
        spec_end = _skip_group(md, m.end())
        end = _END.search(md, spec_end)
        para = md.find("\n\n", spec_end)
        para = len(md) if para < 0 else para
        if end is not None and end.start() <= para:
            body, stop = md[spec_end:end.start()], end.end()
        else:
            body, stop = md[spec_end:para], para
        table = _to_markdown(body)
        if table is None:
            continue
        start = m.start()
        before = md[pos:start]
        fence = _FENCE_OPEN.search(before)
        close = _FENCE_CLOSE.match(md, stop) if fence else None
        if fence and close:
            before, stop = before[:fence.start()], close.end()
        out.append(before)
        out.append(table)
        pos = stop
    out.append(md[pos:])
    return "".join(out)
