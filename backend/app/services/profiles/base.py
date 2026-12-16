"""Extraction-profile interface and the ordered TOC entry it produces."""

import inspect
from dataclasses import dataclass
from typing import Protocol


@dataclass
class TocEntry:
    title: str
    url: str
    level: int
    is_article: bool = True
    parent_url: str | None = None
    # Optional CSS selector for this entry's content, overriding the profile's
    # run-wide selector — lets one page yield several section documents.
    content_selector: str | None = None
    # Optional URL to fetch for this entry's body on the raw_http path, when it
    # differs from the human-facing ``url`` (e.g. an API endpoint that returns
    # the article HTML as JSON). Defaults to ``url`` when None.
    content_url: str | None = None


class ExtractionProfile(Protocol):
    """A documentation platform's extraction strategy.

    Profiles only decide how the ordered TOC is built and which DOM is content;
    the rest of the pipeline (worker queue, changeTracking, images, incremental)
    is profile-agnostic.
    """

    name: str

    def detect(self, root_html: str, root_url: str) -> bool: ...

    async def build_toc(self, root_url: str, scraper) -> list[TocEntry]: ...

    def content_config(self) -> dict: ...

    # ── Optional: volatile URL tokens ({rev}) ───────────────────────────────
    # Both are looked up with getattr() and skipped when absent, so only a
    # platform whose URLs carry a per-release token besides the version needs to
    # implement them. See app/services/versioning.py for what {rev} is and why
    # key derivation deliberately does NOT depend on either of these.
    #
    # def templatize_url(self, url: str, version: str) -> str | None:
    #     """Return *url* as a url_template, with the platform's volatile token
    #     marked ``{rev}`` as well as the version marked ``{version}``. None when
    #     *url* doesn't fit the platform's URL grammar."""
    #
    # async def resolve_revision(self, template, version, scraper) -> str | None:
    #     """Return the live ``{rev}`` value for *version*, so a source's
    #     base_url can be rebuilt for a release it has never been crawled at.
    #     May hit the network; returning None must stay survivable.
    #     A resolver that needs per-source configuration (Dell's manual page
    #     lives in ``profile_config``) declares a ``source=None`` keyword and is
    #     handed the source by ``call_resolve_revision``."""


class NotPublished(Exception):
    """A ``resolve_revision`` hook's *definitive* "this publication is not in that
    release" — the release exists and lists other publications, just not this
    one. Distinct from returning None, which means the lookup could not tell
    (fetch failed, unknown release) and must stay a blocker at bump time: a held
    source is left on its old release, so holding one on a transient failure
    would silently stop it following the product."""


async def call_resolve_revision(resolver, template, version, scraper, source):
    """Call a profile's ``resolve_revision``, passing *source* only to a resolver
    that declares it — so the URL-only resolvers (Cohesity's) keep their shape."""
    if "source" in inspect.signature(resolver).parameters:
        return await resolver(template, version, scraper, source=source)
    return await resolver(template, version, scraper)


async def call_build_toc(profile, root_url, scraper, source):
    """Call a profile's ``build_toc``, passing *source* only to a profile that
    declares it (``gitbook_llms`` reads ``profile_config["llms_section"]``), so
    every other profile keeps its two-argument shape.

    A source with ``profile_config["single_page"]`` is its root page alone: no
    tree discovery (a sidebar expansion or crawl of the whole site it sits in),
    one article titled after the source. The profile still fetches and scopes
    its content, so a login realm and the site's own scoping apply as usual."""
    if ((getattr(source, "profile_config", None) or {}).get("single_page")):
        return [TocEntry(title=source.name, url=root_url, level=0)]
    if "source" in inspect.signature(profile.build_toc).parameters:
        return await profile.build_toc(root_url, scraper, source=source)
    return await profile.build_toc(root_url, scraper)
