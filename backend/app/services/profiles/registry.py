"""Registry of extraction profiles. Profile modules call register() on import."""

PROFILES: list = []


def register(profile) -> None:
    if profile not in PROFILES:
        PROFILES.append(profile)


def get(name: str):
    return next((p for p in PROFILES if p.name == name), None)


def browser_free_platforms() -> list[str]:
    """Profiles that never touch Firecrawl or Browserless — TOC, content and
    images are plain HTTP — so their runs may use the worker's side lane. A
    profile opts in with ``browser_free = True``; audit its ``build_toc`` (and
    any strategy helper it calls: ``sidebar_tree_toc`` renders) before adding it.
    """
    from app.services import profiles  # noqa: F401 — import registers every profile
    return [p.name for p in PROFILES if getattr(p, "browser_free", False)]
