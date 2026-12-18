"""Start migration of ManyPens Projects.

The chain of the tool runs after that of the platform and keeps its revision in its own version
table, projects_alembic_version (manypens.core.migrate). It creates no tables yet; the tables of
the tool come with later revisions of this chain and start with projects_.

Revision ID: projects_0001
Revises:
Create Date: 2026-12-12
"""

import sqlalchemy as sa

revision = "projects_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is (manypens.core.migrate asks before it
    goes back). Nothing: the start migration creates no tables."""
    return []
