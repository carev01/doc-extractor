"""Vendor-neutral profile names: rename stored platform values and a config key.

Profiles are named after the site mechanism, never a vendor. Renames:
skyvia -> sidebar_menu, netapp_docs -> sidebar_fragment,
dell_manuals -> manual_page_pdf, salesforce -> aria_tree; and
profile_config["dell_manual_page"] -> profile_config["manual_page"].

Revision ID: k5e6f7a8b9c0
Revises: j4d5e6f7a8b9
"""
from typing import Sequence, Union

from alembic import op

revision: str = "k5e6f7a8b9c0"
down_revision: Union[str, None] = "j4d5e6f7a8b9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

RENAMES = {
    "skyvia": "sidebar_menu",
    "netapp_docs": "sidebar_fragment",
    "dell_manuals": "manual_page_pdf",
    "salesforce": "aria_tree",
}


def _rename(pairs, old_key, new_key):
    for old, new in pairs.items():
        op.execute(
            f"UPDATE documentation_sources SET platform = '{new}' WHERE platform = '{old}'"
        )
    op.execute(
        f"""UPDATE documentation_sources
            SET profile_config = (profile_config - '{old_key}')
                || jsonb_build_object('{new_key}', profile_config -> '{old_key}')
            WHERE jsonb_typeof(profile_config) = 'object' AND profile_config ? '{old_key}'"""
    )


def upgrade() -> None:
    _rename(RENAMES, "dell_manual_page", "manual_page")


def downgrade() -> None:
    _rename({v: k for k, v in RENAMES.items()}, "manual_page", "dell_manual_page")
