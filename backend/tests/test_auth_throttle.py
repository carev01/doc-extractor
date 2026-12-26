"""Login-walled sources are fetched at a deliberately gentle pace.

Every request on an authenticated source carries one person's session, so the
vendor's logs attribute the whole run to that account, which can be suspended.
Public sources keep their profile's pace: throttling them buys nothing and
would only make runs slower.
"""
import asyncio
import os
import sys
import uuid

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import app.services.browserless as browserless_mod
from app.core.config import settings
from app.services.firecrawl import FirecrawlService, firecrawl_service

_COOKIES = [{"name": "SAML_TOKEN", "value": "x", "domain": "docs.example.com", "path": "/"}]


class _FakeCheckpoint:
    async def load_content_done(self):
        return set()

    async def add_content_done(self, urls):
        pass


class _FastProfile:
    raw_http_concurrency = 8
    raw_http_request_delay = 0

    def extract_content_html(self, raw, url):
        return "<p>Body.</p>"


class _FakeDB:
    async def get(self, *args, **kwargs):
        return None


class _InFlight:
    def __init__(self):
        self.now = 0
        self.peak = 0

    async def hold(self):
        self.now += 1
        self.peak = max(self.peak, self.now)
        await _real_sleep(0.01)
        self.now -= 1


_real_sleep = asyncio.sleep


@pytest.fixture
def sleeps(monkeypatch):
    recorded = []

    async def fake_sleep(delay, *a, **k):
        recorded.append(delay)
        await _real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    return recorded


@pytest.fixture
def pacing(monkeypatch):
    monkeypatch.setattr(settings, "realm_max_concurrency", 1)
    monkeypatch.setattr(settings, "realm_request_delay", 1.5)
    monkeypatch.setattr(settings, "realm_image_concurrency", 2)


async def _run_raw(monkeypatch, auth_cookies):
    flight = _InFlight()

    async def fake_fetch(self, url, cookies=None, retry_statuses=None, user_agent=None, session=None):
        await flight.hold()
        return "<html><body><p>Body.</p></body></html>"

    async def fake_process(self, **kwargs):
        return "new"

    async def no_control(self, *a, **k):
        return None

    monkeypatch.setattr(FirecrawlService, "fetch_raw", fake_fetch)
    monkeypatch.setattr(FirecrawlService, "process_article_result", fake_process)
    monkeypatch.setattr(FirecrawlService, "_raise_if_controlled", no_control)

    pages = [f"https://docs.example.com/p/{i}" for i in range(6)]
    await firecrawl_service._scrape_via_raw_http(
        db=_FakeDB(), source_id=uuid.uuid4(), run_id=uuid.uuid4(),
        url_to_entry={u: {"title": u, "toc_entry_id": None, "sort_order": 0} for u in pages},
        profile=_FastProfile(), checkpoint=_FakeCheckpoint(), auth_cookies=auth_cookies,
    )
    return flight


@pytest.mark.asyncio
async def test_authenticated_raw_http_fetches_one_page_at_a_time_with_a_pause(
        monkeypatch, sleeps, pacing):
    flight = await _run_raw(monkeypatch, _COOKIES)

    assert flight.peak == 1
    assert sleeps.count(1.5) == 6  # one pause before every page


@pytest.mark.asyncio
async def test_public_raw_http_keeps_its_profile_pace(monkeypatch, sleeps, pacing):
    flight = await _run_raw(monkeypatch, None)

    assert flight.peak == 6  # all six pages in one chunk (profile allows 8)
    assert 1.5 not in sleeps


@pytest.mark.asyncio
async def test_a_source_can_set_its_own_pace(monkeypatch, sleeps, pacing):
    """One strict host behind a shared profile is slowed on its row alone."""
    class _Row:
        auth_realm_id = None
        profile_config = {"raw_http_concurrency": 2, "raw_http_request_delay": 0.5}

    async def get(self, *a, **k):
        return _Row()
    monkeypatch.setattr(_FakeDB, "get", get)
    flight = await _run_raw(monkeypatch, None)

    assert flight.peak == 2
    assert sleeps.count(0.5) == 6


@pytest.mark.asyncio
async def test_a_slower_profile_delay_wins_over_the_auth_default(monkeypatch, sleeps, pacing):
    monkeypatch.setattr(_FastProfile, "raw_http_request_delay", 3.0)
    await _run_raw(monkeypatch, _COOKIES)

    assert sleeps.count(3.0) == 6
    assert 1.5 not in sleeps


@pytest.mark.asyncio
async def test_authenticated_browserless_renders_one_page_at_a_time(monkeypatch, sleeps, pacing):
    monkeypatch.setattr(settings, "browserless_concurrency", 4)
    flight = _InFlight()

    async def fake_render(url, client=None, auth_state=None):
        await flight.hold()
        return None  # nothing to persist; the pace is what's under test

    async def no_control(self, *a, **k):
        return None

    monkeypatch.setattr(browserless_mod.browserless_client, "render", fake_render)
    monkeypatch.setattr(FirecrawlService, "_raise_if_controlled", no_control)
    monkeypatch.setattr(FirecrawlService, "_note_unread", no_control)  # needs a real DB

    pages = [f"https://docs.example.com/p/{i}" for i in range(4)]
    await firecrawl_service._scrape_via_browserless(
        _FakeDB(), uuid.uuid4(), uuid.uuid4(),
        {u: {"title": u, "toc_entry_id": None, "sort_order": 0} for u in pages},
        auth_state={"cookies": _COOKIES, "origins": []},
    )

    assert flight.peak == 1
    assert sleeps.count(1.5) == 4


@pytest.mark.asyncio
async def test_authenticated_image_downloads_are_capped(monkeypatch, pacing, tmp_path):
    flight = _InFlight()

    async def fake_download(self, url, d, auth_cookies=None, user_agent=None, page_session=None):
        await flight.hold()
        return url.rsplit("/", 1)[1]

    monkeypatch.setattr(FirecrawlService, "_download_image", fake_download)
    urls = [f"https://docs.example.com/img/{i}.png" for i in range(7)]

    names = await firecrawl_service._download_images(urls, tmp_path, auth_cookies=_COOKIES)

    assert names == [f"{i}.png" for i in range(7)]  # order preserved
    assert flight.peak == 2


@pytest.mark.asyncio
async def test_public_image_downloads_stay_parallel(monkeypatch, pacing, tmp_path):
    flight = _InFlight()

    async def fake_download(self, url, d, auth_cookies=None, user_agent=None, page_session=None):
        await flight.hold()
        return "f"

    monkeypatch.setattr(FirecrawlService, "_download_image", fake_download)
    await firecrawl_service._download_images(
        [f"https://docs.example.com/img/{i}.png" for i in range(7)], tmp_path)

    assert flight.peak == 7


@pytest.mark.asyncio
async def test_defaults_leave_authenticated_sources_at_their_profile_pace(monkeypatch, sleeps):
    # Off until the operator turns it on: shipping the code changes nothing.
    assert (settings.realm_max_concurrency, settings.realm_request_delay,
            settings.realm_image_concurrency) == (0, 0.0, 0)
    flight = await _run_raw(monkeypatch, _COOKIES)

    assert flight.peak == 6
    assert sleeps == [] or all(d == 0 for d in sleeps)
