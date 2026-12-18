"""A VLM page transcription that writes a table as LaTeX becomes a Markdown table."""
from app.services.latex_tables import latex_tables_to_markdown


def test_one_line_tabular_with_a_two_row_header_becomes_a_markdown_table():
    # Verbatim shape from a NetVault compatibility page (the VLM writes `\\` as
    # `\ ` and `&` as `&amp;` on one line).
    md = (
        "Table 39. Plug-in for MySQL version 12.2\n\n"
        r"\begin{tabular}{|l|c|c|l|} \hline \textbf{Application version} &amp; "
        r"\multicolumn{2}{c|}{\textbf{Supported NetVault releases}} &amp; "
        r"\textbf{OS versions supported} \ \cline{2-3} &amp; \textbf{14.x} &amp; "
        r"\textbf{13.x} &amp; \ \hline MySQL Community Server 8.0 (64-bit) &amp; X "
        r"&amp; X &amp; Linux pure 64-bit \ MySQL 5.5 (32/64-bit) &amp; &amp; X &amp; "
        r"Solaris 10 x86 (32/64) \ \hline \end{tabular}"
        "\n\nNext paragraph."
    )
    out = latex_tables_to_markdown(md)
    assert "\\begin" not in out and "\\hline" not in out
    assert out.split("\n")[2:6] == [
        "| **Application version** | **Supported NetVault releases** **14.x** "
        "| **Supported NetVault releases** **13.x** | **OS versions supported** |",
        "| --- | --- | --- | --- |",
        "| MySQL Community Server 8.0 (64-bit) | X | X | Linux pure 64-bit |",
        "| MySQL 5.5 (32/64-bit) |  | X | Solaris 10 x86 (32/64) |",
    ]
    assert out.startswith("Table 39. Plug-in for MySQL version 12.2\n\n")
    assert out.endswith("\n\nNext paragraph.")


def test_multi_line_tabular_in_a_code_fence_loses_the_fence():
    md = (
        "Permissions:\n\n```latex\n"
        "\\begin{tabular}{|l|l|l|}\n\\hline\n"
        "Resource & Permissions & Used for \\\\\n\\hline\n"
        "routes & get, create, patch, delete & Creating the route \\\\\n\\hline\n"
        "\\end{tabular}\n```\n\nAfter."
    )
    out = latex_tables_to_markdown(md)
    assert "```" not in out
    assert "| Resource | Permissions | Used for |" in out
    assert "| routes | get, create, patch, delete | Creating the route |" in out
    assert out.endswith("After.")


def test_a_windows_path_and_unknown_backslashes_are_kept():
    md = (r"\begin{tabular}{ll} Path &amp; Use \ C:\Program Files\Quest\NetVault\logs "
          r"&amp; logs \ \end{tabular}")
    out = latex_tables_to_markdown(md)
    assert "| C:\\Program Files\\Quest\\NetVault\\logs | logs |" in out


def test_symbols_lists_multirow_and_escapes():
    md = (r"\begin{tabular}{|l|p{12cm}|} \hline \textbf{Icon} &amp; Meaning \ \hline "
          r"$\otimes$ &amp; Failed \ \multirow{2}{*}{\textbf{Selective}} &amp; "
          r"\begin{itemize} \item Pick 50\% \item Click \textbf{Next} \end{itemize} \ "
          r"&amp; a|b \ \hline \end{tabular}")
    out = latex_tables_to_markdown(md)
    lines = out.split("\n")
    assert lines[0] == "| **Icon** | Meaning |"
    assert "| ⊗ | Failed |" in lines
    assert "| **Selective** | • Pick 50% • Click **Next** |" in lines
    assert "|  | a\\|b |" in lines


def test_a_tabular_cut_off_before_its_end_is_converted_up_to_the_paragraph_end():
    md = (r"\begin{tabular}{ll} A &amp; B \ 1 &amp; 2 \ 3 &amp; 4" "\n\n## Next heading")
    out = latex_tables_to_markdown(md)
    assert out == "| A | B |\n| --- | --- |\n| 1 | 2 |\n| 3 | 4 |\n\n## Next heading"


def test_markdown_without_latex_is_returned_unchanged():
    md = "# Title\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\nC:\\Program Files\\x \\ y"
    assert latex_tables_to_markdown(md) == md


def test_ampersands_in_entities_and_groups_stay_in_their_cell():
    md = (r"\begin{tabular}{lll} \textbf{MITRE ATT &amp; CK} &amp; Path &amp; Kind \ "
          r"\multirow{3}{*}{SEARCH &amp; RETRIEVE} &amp; Infrastructure &gt; Storage "
          r"&amp; x \ \end{tabular}")
    lines = latex_tables_to_markdown(md).split("\n")
    assert lines[0] == "| **MITRE ATT & CK** | Path | Kind |"
    assert lines[2] == "| SEARCH & RETRIEVE | Infrastructure &gt; Storage | x |"


def test_a_nested_line_break_tabular_and_a_spaced_cline_and_a_note_box():
    md = (r"\begin{tabular}{|l|l|} \hline \textbf{\begin{tabular}[c]{@{}l@{}}CPU \\ "
          r"Architecture\end{tabular}} &amp; Notes \ \cline { 2 - 2 } &amp; more \ "
          r"\hline x64 &amp; \begin{tcolorbox}[colback=gray!10, title=Note] Mind "
          r"the region. \end{tcolorbox} \ \hline \end{tabular}")
    lines = latex_tables_to_markdown(md).split("\n")
    assert lines[0] == "| **CPU Architecture** | Notes more |"
    assert lines[2] == "| x64 | Mind the region. |"
