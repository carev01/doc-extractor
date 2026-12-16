"""Suite-wide settings, applied before any test module imports ``app``.

Environment variables override ``backend/.env``, so a local run gets the same
isolation as CI: the developer's .env points at the live Firecrawl, and a test
that leaked a request would otherwise reach the shared scraping stack.
"""
import os

os.environ["DOCEXTRACTOR_FIRECRAWL_API_URL"] = "http://firecrawl.invalid"
# Fail over at once if a test reaches the real docling convert path, instead of
# waiting out the default 120s transient window per call.
os.environ.setdefault("DOCEXTRACTOR_DOCLING_SERVE_TRANSIENT_WINDOW", "0")
# bcrypt's minimum work factor; production keeps the default of 12.
os.environ.setdefault("DOCEXTRACTOR_AUTH_BCRYPT_ROUNDS", "4")

import pytest


@pytest.fixture(autouse=True)
def _no_availability_probe(monkeypatch):
    """A version bump probes each {version}-only source's new URL (version_hold).
    Tests never reach the network: the probe answers "can't tell" unless a test
    sets its own."""
    from app.services import version_hold

    async def _unknown(url, user_agent=None):
        return None

    monkeypatch.setattr(version_hold, "probe_url", _unknown)


@pytest.fixture(autouse=True)
def _no_status_icon_vlm(monkeypatch):
    """PDF conversion classifies table icons with the vision model
    (pdf_table_icons); tests never call it unless they pass their own."""
    from app.services import pdf_table_icons

    async def _unknown(uri, client=None):
        return None

    monkeypatch.setattr(pdf_table_icons, "classify_status_icon", _unknown)
