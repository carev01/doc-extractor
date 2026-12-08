"""Find specific tags in a large HTML document without building a tree of it.

Building a BeautifulSoup tree is ~1 s for a 1.4 MB page (a Veeam Help Center
page carries its whole pre-rendered nav, 10k links), and a caller that needs a
handful of tags — <meta>/JSON-LD for the revision date, the one <article> to
scope — paid that per page, twice. One regex pass finds them instead.

The scan reads tags where the parser would: in document order it skips comments
and the content of raw-text elements (script/style/… — the list is taken from
``html.parser`` itself, so it tracks the Python version), and an attribute value
may contain ``>``. Callers that turn a match back into markup parse only that
markup with the same parser, so the result is what the full parse would give.
"""
import re
from collections.abc import Iterator
from html.parser import HTMLParser

_ATTRS = r"""(?:[^>"']|"[^"]*"|'[^']*')*"""
_RAW_TEXT = tuple(
    getattr(HTMLParser, "CDATA_CONTENT_ELEMENTS", ("script", "style"))
    + getattr(HTMLParser, "RCDATA_CONTENT_ELEMENTS", ())
)
_RAW_RE = "|".join(_RAW_TEXT)


def _scanner(tags: tuple[str, ...]) -> re.Pattern:
    names = "|".join(re.escape(t) for t in tags)
    return re.compile(
        r"<!--.*?(?:-->|\Z)"
        rf"|(?P<raw><(?P<raw_name>{_RAW_RE})\b{_ATTRS}>.*?(?:</(?P=raw_name)\s*>|\Z))"
        rf"|(?P<tag><(?:{names})\b{_ATTRS}>)",
        re.IGNORECASE | re.DOTALL,
    )


_CACHE: dict[tuple[str, ...], re.Pattern] = {}


def scan(document: str, tags: tuple[str, ...]) -> Iterator[re.Match]:
    """Yield, in document order, each raw-text element (whole, group ``raw``,
    its name in ``raw_name``) and each opening tag named in *tags* (group
    ``tag``) that the parser would read as markup. Comments are skipped."""
    pattern = _CACHE.get(tags)
    if pattern is None:
        pattern = _CACHE[tags] = _scanner(tags)
    for m in pattern.finditer(document):
        if m.group("raw") is not None or m.group("tag") is not None:
            yield m


def first_tag_offset(document: str, tag: str, contains: str) -> int | None:
    """Offset of the first real ``<tag …>`` whose opening markup contains
    *contains*, or None. Raw-text elements never match (their content isn't
    markup)."""
    for m in scan(document, (tag,)):
        text = m.group("tag")
        if text is not None and contains in text:
            return m.start()
    return None
