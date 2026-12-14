"""Edition-comparison viewers backed by an embedded JSON catalog.

The page is a client-side viewer: every filter (product, license model, edition
columns, category, search) re-renders one table from a ``<script
type="application/json" id="catalog-data">`` block holding the whole comparison
— ``products`` (each listing its editions), ``editions`` (each in one
``license_model``, or shown beside one via ``comparison_models``),
``licenseModels`` (one may be ``same_as`` another), ``categories`` and
``features``, each feature with an ``availability`` status per edition plus an
optional ``noteText`` qualification. Scraping the rendered page would store one
filter state of a 4 MB document, and its per-feature pages fill their matrix in
the browser too, so the catalog is the only complete source.

Measured on helpcenter.veeam.com/docs/vdp/ (2026-12-14): 237 features across 4
products, 13 editions, 4 license models, 140 cell notes; the old PDF this page
replaced now redirects to it.

One article per category of the source's product (``?product=<id>`` in the
base URL; absent or ``all`` keeps every product): a feature x edition table per
license model, each table's notes numbered beneath it, then each feature's
description (with its license-specific wording). The article URL is the viewer
filtered to that category, which is a real, shareable view. The static
licensing-notes page (``meta.reader.guidancePath``) comes first.

Left out on purpose: per-platform support (``platformCapabilities``), which the
catalog marks as a draft pending confirmation. Statuses are labelled exactly as
the viewer labels them (``not_specified`` is shown as "Not available").
"""
import html
import json
import re
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

from bs4 import BeautifulSoup

from app.services.profiles import registry
from app.services.profiles.base import TocEntry

_CATALOG_RE = re.compile(
    r"""<script\b[^>]*\bid=["']catalog-data["'][^>]*>(.*?)</script>""", re.S | re.I)

# The viewer's own labels (its availabilityLabels), with not_specified
# displayed as not_available.
_LABELS = {
    "full": "Full support", "partial": "Partial support", "tech_preview": "Tech preview",
    "coming_soon": "Coming soon", "unknown": "Not confirmed", "not_available": "Not available",
    "not_specified": "Not available", "not_supported": "Not supported",
    "not_listed": "Not listed for product",
}

_e = html.escape


def _catalog(raw: str | None) -> dict | None:
    m = _CATALOG_RE.search(raw or "")
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("features"), list):
        return None
    return data


def _products(url: str, cat: dict) -> list[dict]:
    """The products a URL scopes to: ``?product=`` (comma-separated ids), else all."""
    q = parse_qs(urlparse(url).query)
    wanted = {p for v in q.get("product", []) + q.get("products", []) for p in v.split(",") if p}
    products = cat.get("products") or []
    if not wanted or "all" in wanted:
        return products
    return [p for p in products if p.get("id") in wanted]


def _features(cat: dict, products: list[dict], category: str | None = None) -> list[dict]:
    ids = {p["id"] for p in products}
    return [f for f in cat["features"]
            if ids.intersection(f.get("products") or [])
            and (category is None or category in (f.get("categories") or []))]


class EditionMatrixProfile:
    name = "edition_matrix"
    content_engine = "raw_http"
    # TOC and content are plain HTTP: eligible for the worker's side lane.
    browser_free = True
    # The viewer carries no per-page revision date; nothing in <head> to trust.
    vendor_page_dates = False

    def detect(self, root_html: str, root_url: str) -> bool:
        return (re.search(r"""\bid=["']catalog-data["']""", root_html) is not None
                and '"licenseModels"' in root_html and '"features"' in root_html)

    async def build_toc(self, root_url: str, scraper) -> list[TocEntry]:
        try:
            raw = await scraper.get_raw(root_url)
        except Exception:
            return []
        cat = _catalog(raw)
        if cat is None:
            return []
        reader = (cat.get("meta") or {}).get("reader") or {}
        base = urljoin(root_url, reader.get("homePath") or urlparse(root_url).path)
        base = base.split("?", 1)[0].split("#", 1)[0]
        products = _products(root_url, cat)
        scoped = (products != (cat.get("products") or []))
        out: list[TocEntry] = []
        if reader.get("guidancePath"):
            out.append(TocEntry(title="Licensing notes", url=urljoin(base, reader["guidancePath"]), level=0))
        features = _features(cat, products)
        for c in cat.get("categories") or []:
            if not any(c["id"] in (f.get("categories") or []) for f in features):
                continue
            query = {"product": ",".join(p["id"] for p in products)} if scoped else {}
            query["category"] = c["id"]
            out.append(TocEntry(title=c.get("name") or c["id"], url=f"{base}?{urlencode(query, safe=',')}", level=0))
        return out

    def extract_content_html(self, raw: str, url: str) -> str | None:
        category = parse_qs(urlparse(url).query).get("category", [None])[0]
        if category is None:
            return self._guidance(raw)
        cat = _catalog(raw)
        if cat is None:
            return None
        names = {c["id"]: c.get("name") or c["id"] for c in cat.get("categories") or []}
        products = _products(url, cat)
        features = _features(cat, products, category)
        if category not in names or not features:
            return None
        return self._category_html(cat, names[category], products, features)

    def _guidance(self, raw: str) -> str | None:
        soup = BeautifulSoup(raw or "", "html.parser")
        main = soup.find("main") or soup.body
        body = main.find(class_="guidance-content") if main else None
        if body is None or not body.get_text(strip=True):
            return None
        kept = soup.new_tag("div")
        for el in (main.find("h1"), main.find(class_="intro")):
            if el is not None:
                kept.append(el.extract())
        kept.append(body.extract())
        return str(kept)

    def _category_html(self, cat, title, products, features) -> str:
        editions = {e["id"]: e for e in cat.get("editions") or []}
        offered = []  # the products' editions, in catalog order, de-duplicated
        for p in products:
            offered += [e for e in p.get("editions") or [] if e in editions and e not in offered]
        offered.sort(key=list(editions).index)
        models = cat.get("licenseModels") or []

        def in_model(eid, mid):
            e = editions[eid]
            return e.get("license_model") == mid or mid in (e.get("comparison_models") or [])

        def cell(f, eid):
            if not any(eid in (p.get("editions") or []) for p in products if p["id"] in f.get("products", [])):
                return {"status": "not_listed"}
            return (f.get("availability") or {}).get(eid) or {"status": "unknown"}

        def feature_title(f):
            tags = ", ".join(t.replace("_", " ").replace("-", " ").capitalize() for t in f.get("tags") or [])
            return f"{f['title']} ({tags})" if tags else f["title"]

        catalog_title = cat.get("meta", {}).get("title") or ""
        parts = [f"<h1>{_e(title)}</h1>",
                 f"<p>{_e(catalog_title)} edition comparison: {_e(', '.join(p.get('name') or p['id'] for p in products))}.</p>"]
        shown_models = []
        for m in models:
            if m.get("same_as"):
                continue
            cols = [eid for eid in offered if in_model(eid, m["id"])]
            if not cols:
                continue
            shown_models.append(m)
            twins = [t.get("name") for t in models if t.get("same_as") == m["id"] and t.get("name")]
            heading = m.get("name") or m["id"]
            if twins:
                heading += f" (also {', '.join(twins)})"
            parts.append(f"<h2>{_e(heading)}</h2>")
            notes: list[str] = []
            rows = []
            for f in features:
                tds = []
                for eid in cols:
                    c = cell(f, eid)
                    label = _LABELS.get(c.get("status"), c.get("status") or "Not confirmed")
                    note = (c.get("noteText") or "").strip()
                    if note:
                        if note not in notes:
                            notes.append(note)
                        label += f", see note {notes.index(note) + 1}"
                    tds.append(f"<td>{_e(label)}</td>")
                rows.append(f"<tr><td>{_e(feature_title(f))}</td>{''.join(tds)}</tr>")
            head = "".join(f"<th>{_e(editions[eid].get('name') or eid)}</th>" for eid in cols)
            parts.append(f"<table><thead><tr><th>Feature</th>{head}</tr></thead><tbody>{''.join(rows)}</tbody></table>")
            parts += [f"<p>Note {i}: {_e(n)}</p>" for i, n in enumerate(notes, 1)]
        parts.append("<h2>Features</h2>")
        for f in features:
            parts.append(f"<h3>{_e(feature_title(f))}</h3>")
            body = (f.get("bodyText") or "").strip()
            if body:
                parts.append(f"<p>{_e(body)}</p>")
            for m in shown_models:
                alt = ((f.get("licenseDescriptions") or {}).get(m["id"]) or {}).get("bodyText", "").strip()
                if alt and alt != body:
                    parts.append(f"<p><em>{_e(m.get('name') or m['id'])}:</em> {_e(alt)}</p>")
        return "<div>" + "".join(parts) + "</div>"

    def content_config(self) -> dict:
        # Unused on the raw_http path (extract_content_html builds the body).
        return {"includeTags": ["main"], "onlyMainContent": False}


PROFILE = EditionMatrixProfile()
registry.register(PROFILE)
