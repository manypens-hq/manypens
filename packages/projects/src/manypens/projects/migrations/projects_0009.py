"""Answers of the main session: the switch that lets a manager access answer and when it was last
there, until when a question is with the main session and when and why it went to people, and the
manager access that answered a question.

The schema matches manypens_projects.models. Questions asked before stay with people, as they were.

Revision ID: projects_0009
Revises: projects_0008
Create Date: 2026-12-13
"""

import sqlalchemy as sa
from alembic import op

revision = "projects_0009"
down_revision = "projects_0008"
branch_labels = None
depends_on = None

_LABEL = 100


def _columns() -> tuple[tuple[str, sa.Column[object]], ...]:
    """The new columns by table (made anew for every use: a column belongs to one table)."""
    return (
        (
            "projects_access",
            sa.Column("may_answer", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        ),
        ("projects_access", sa.Column("answer_seen_at", sa.DateTime(timezone=True), nullable=True)),
        (
            "projects_questions",
            sa.Column("with_manager_until", sa.DateTime(timezone=True), nullable=True),
        ),
        (
            "projects_questions",
            sa.Column("escalated_at", sa.DateTime(timezone=True), nullable=True),
        ),
        ("projects_questions", sa.Column("escalation_reason", sa.String(length=20), nullable=True)),
        (
            "projects_questions",
            sa.Column("escalation_note", sa.Text(), server_default=sa.text("''"), nullable=False),
        ),
        ("projects_questions", sa.Column("escalated_by_access", sa.Uuid(), nullable=True)),
        (
            "projects_questions",
            sa.Column(
                "escalated_by_label",
                sa.String(length=_LABEL),
                server_default=sa.text("''"),
                nullable=False,
            ),
        ),
        ("projects_answers", sa.Column("answered_by_access", sa.Uuid(), nullable=True)),
        (
            "projects_answers",
            sa.Column(
                "answered_by_label",
                sa.String(length=_LABEL),
                server_default=sa.text("''"),
                nullable=False,
            ),
        ),
    )


def upgrade() -> None:
    for table, column in _columns():
        op.add_column(table, column)


def downgrade() -> None:
    for table, column in reversed(_columns()):
        with op.batch_alter_table(table) as batch:
            batch.drop_column(column.name)


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is: the switch that lets an access answer
    where it is on, which answers the main session gave, and why and by whom questions went to
    people; until when a question is with the main session and when the main session was last there
    go as well, which is no data of people (manypens.core.migrate asks before it goes back)."""
    found = []
    for query, one, many in (
        (
            "SELECT COUNT(*) FROM projects_access WHERE may_answer",
            "access that may answer",
            "accesses that may answer",
        ),
        (
            "SELECT COUNT(*) FROM projects_answers WHERE answered_by_access IS NOT NULL OR "
            "answered_by_label <> ''",
            "answer of the main session",
            "answers of the main session",
        ),
        (
            "SELECT COUNT(*) FROM projects_questions WHERE escalated_at IS NOT NULL",
            "question sent on to people",
            "questions sent on to people",
        ),
    ):
        count = connection.execute(sa.text(query)).scalar_one()
        if count:
            found.append(f"{count} {one if count == 1 else many}")
    return found
