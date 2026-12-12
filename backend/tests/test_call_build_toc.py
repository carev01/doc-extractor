"""``call_build_toc`` hands the source only to a profile whose build_toc asks
for it, so per-source settings (``profile_config``) reach that profile while
every other profile keeps its two-argument shape."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.profiles.base import call_build_toc

pytestmark = pytest.mark.asyncio


class Plain:
    async def build_toc(self, root_url, scraper):
        return [("plain", root_url)]


class WantsSource:
    async def build_toc(self, root_url, scraper, source=None):
        return [("source", source)]


async def test_a_profile_that_asks_gets_the_source():
    assert await call_build_toc(WantsSource(), "u", None, "SRC") == [("source", "SRC")]


async def test_other_profiles_keep_their_shape():
    assert await call_build_toc(Plain(), "u", None, "SRC") == [("plain", "u")]
