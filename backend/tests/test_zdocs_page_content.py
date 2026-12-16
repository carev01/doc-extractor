"""zDocs pages authored in MadCap Flare keep their collapsed sections and icons readable.

Cohesity's "Initial Cluster Setup" hub hides each hardware model in a Flare
drop-down, and its Third-Party Software Support Matrix marks cells with check /
cross icons explained once in a legend. Both arrive as uploaded pages
(``page_upload``) and are scoped by ``collapsible_sidebar``.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.html_to_md import html_to_markdown
from app.services.profiles.collapsible_sidebar import PROFILE as ZDOCS

URL = "https://docs.example.com/docs/setup/Welcome/InitialClusterSetup.htm"


PAGE = """<html><body><main><article class="prose"><div role="main" id="mc-main-content">
<h1>Initial Cluster Setup</h1>
<h2>On-Premises Cluster Setup</h2>
<div class="MCDropDown MCDropDown_Closed dropDown"><span class="MCDropDownHead dropDownHead">
<a href="#" class="MCDropDownHotSpot dropDownHotspot" aria-expanded="false"><svg><circle/></svg>
<span class="mc-variable variable">C3500</span></a></span>
<div class="MCDropDownBody dropDownBody"><p>If the cluster is hosted on C3500 hardware, use the following PDFs.</p>
<ol><li><a href="../../Setup/PDFs/SetupGuideC3500.pdf">C3500 Setup Guide</a> - complete setup instructions.</li></ol></div></div>
<div class="MCDropDown MCDropDown_Closed dropDown"><a href="#" class="MCDropDownHotSpot dropDownHead" aria-expanded="false"><svg/>
<span class="mc-variable variable">DELL PowerEdge R750</span></a>
<div class="MCDropDownBody dropDownBody"><p>If hosted on R750 hardware, use the following PDFs.</p></div></div>
</div></article></main></body></html>"""


def test_collapsed_sections_are_kept_under_their_own_heading():
    # A MadCap Flare drop-down ships its body in the page and hides it with CSS,
    # so nothing needs expanding; its toggle becomes a heading, not a "#" link.
    md = html_to_markdown(ZDOCS.extract_content_html(PAGE, URL))
    assert "](#)" not in md
    assert "### C3500" in md and "### DELL PowerEdge R750" in md
    assert "hosted on C3500 hardware" in md and "hosted on R750 hardware" in md
    assert md.index("### C3500") < md.index("hosted on C3500") < md.index("### DELL PowerEdge R750")


OK_ICON = "https://docs.example.com/cdn?url=x%2FImages%2FSuccess.svg"
NO_ICON = "https://docs.example.com/cdn?url=x%2FImages%2FError.svg"
MATRIX = f"""<html><body><main><article>
<h1>Third-Party Software Support Matrix</h1>
<p>Legends:</p>
<p><img src="{OK_ICON}" alt=""> - Supported</p>
<p><img src="{NO_ICON}" alt=""> - Not Supported.</p>
<h2>Kubernetes Cluster</h2>
<table><tr><th></th><th>7.5</th><th>7.4</th></tr>
<tr><td>OpenShift 4.16</td><td><img src="{OK_ICON}" alt=""></td><td><img src="{NO_ICON}" alt=""></td></tr></table>
<p><img src="https://docs.example.com/diagram.png" alt=""></p>
</article></main></body></html>"""


def test_icon_cells_read_as_the_pages_own_legend():
    # Cohesity's support matrix marks 2,120 cells with a check or cross icon and
    # no alt text; the page's legend says what each means, so the cell carries
    # that word instead of an image link a reader can't interpret.
    md = html_to_markdown(ZDOCS.extract_content_html(MATRIX, URL))
    row = next(line for line in md.splitlines() if line.startswith("| OpenShift"))
    assert [c.strip().replace("\\", "") for c in row.strip("| ").split("|")] == ["OpenShift 4.16", "Supported", "Not Supported"]
    assert "Success.svg" not in md and "Error.svg" not in md
    assert "diagram.png" in md  # an image the legend doesn't define is left alone
