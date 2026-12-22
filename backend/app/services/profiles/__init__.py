"""Extraction profiles package.

Importing this package registers all built-in profiles (each profile module
calls registry.register at import). New profile modules are added to the
imports below as they are implemented.
"""

from app.services.profiles import registry  # noqa: F401
from app.services.profiles.base import ExtractionProfile, TocEntry  # noqa: F401

# Import profile modules so they self-register. Order = detection priority.
from app.services.profiles import lazy_tree  # noqa: F401,E402
from app.services.profiles import collapsible_sidebar  # noqa: F401,E402
from app.services.profiles import docusaurus  # noqa: F401,E402
from app.services.profiles import mkdocs  # noqa: F401,E402
from app.services.profiles import gitbook  # noqa: F401,E402
from app.services.profiles import flare_webhelp  # noqa: F401,E402
from app.services.profiles import flare_html5  # noqa: F401,E402
from app.services.profiles import intercom  # noqa: F401,E402
from app.services.profiles import intercom_docs  # noqa: F401,E402
from app.services.profiles import freshdesk  # noqa: F401,E402
from app.services.profiles import confluence  # noqa: F401,E402
from app.services.profiles import aria_tree  # noqa: F401,E402
from app.services.profiles import warmup_listgroup  # noqa: F401,E402
from app.services.profiles import category_accordion  # noqa: F401,E402
from app.services.profiles import release_notes  # noqa: F401,E402
from app.services.profiles import devsite  # noqa: F401,E402
from app.services.profiles import json_toc  # noqa: F401,E402
from app.services.profiles import docfx  # noqa: F401,E402
from app.services.profiles import zoomin  # noqa: F401,E402
from app.services.profiles import doc_display  # noqa: F401,E402
# Before zendesk: Document360 pages can mention "zendesk" (e.g. an article about
# a Zendesk integration), so the specific Document360 marker must win first.
from app.services.profiles import document360  # noqa: F401,E402
from app.services.profiles import mindtouch  # noqa: F401,E402
from app.services.profiles import zendesk  # noqa: F401,E402
from app.services.profiles import help_tree  # noqa: F401,E402
from app.services.profiles import helpjuice  # noqa: F401,E402
from app.services.profiles import dita_api  # noqa: F401,E402
from app.services.profiles import sphinx  # noqa: F401,E402
from app.services.profiles import grouped_nav  # noqa: F401,E402
from app.services.profiles import gitbook_llms  # noqa: F401,E402
from app.services.profiles import warmup_book  # noqa: F401,E402
from app.services.profiles import prerendered_toc  # noqa: F401,E402
from app.services.profiles import aem_guides  # noqa: F401,E402
from app.services.profiles import rspress  # noqa: F401,E402
from app.services.profiles import fern  # noqa: F401,E402
from app.services.profiles import oxygen_webhelp  # noqa: F401,E402
from app.services.profiles import manual_page_pdf  # noqa: F401,E402
from app.services.profiles import sidebar_menu  # noqa: F401,E402
from app.services.profiles import zoho_desk  # noqa: F401,E402
from app.services.profiles import sidebar_fragment  # noqa: F401,E402
from app.services.profiles import edition_matrix  # noqa: F401,E402
from app.services.profiles import children_endpoint_tree  # noqa: F401,E402
from app.services.profiles import generic  # noqa: F401,E402
from app.services.profiles import llm  # noqa: F401,E402

__all__ = ["registry", "ExtractionProfile", "TocEntry"]
