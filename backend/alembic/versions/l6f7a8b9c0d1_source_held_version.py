"""documentation_sources.held_version — a source kept on an older release.

A vendor that re-publishes only some guides in a minor release (NetBackup
11.2.0.1 had no Kubernetes guide) leaves those guides on the release before;
the bump records it here instead of pointing them at a release they don't
exist in. NULL = follows the product's version. See app/services/version_hold.py.

Revision ID: l6f7a8b9c0d1
Revises: k5e6f7a8b9c0
"""
import sqlalchemy as sa
from alembic import op

revision = "l6f7a8b9c0d1"
down_revision = "k5e6f7a8b9c0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "documentation_sources",
        sa.Column("held_version", sa.String(length=128), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("documentation_sources", "held_version")
