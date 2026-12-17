"""Reports and questions of runs, and the answers of people to the questions.

The schema matches manypens.projects.models.

Revision ID: projects_0005
Revises: projects_0004
Create Date: 2026-12-12
"""

import sqlalchemy as sa
from alembic import op

revision = "projects_0005"
down_revision = "projects_0004"
branch_labels = None
depends_on = None

_ONE_CONTEXT = "(mission_id IS NULL) <> (task_id IS NULL)"
_REPORT_KINDS = "kind IN ('start', 'progress', 'blocker', 'resume', 'done')"


def _created_at(name: str) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _run_and_context() -> list[sa.Column]:  # type: ignore[type-arg]
    return [
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("mission_id", sa.Uuid(), nullable=True),
        sa.Column("task_id", sa.Uuid(), nullable=True),
    ]


def _run_and_context_keys() -> list[sa.ForeignKeyConstraint]:
    return [
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["run_id"], ["projects_runs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["mission_id"], ["projects_missions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["task_id"], ["projects_tasks.id"], ondelete="CASCADE"),
    ]


def upgrade() -> None:
    op.create_table(
        "projects_reports",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        *_run_and_context(),
        sa.Column("kind", sa.String(length=10), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        _created_at("created_at"),
        *_run_and_context_keys(),
        sa.CheckConstraint(_ONE_CONTEXT, name="projects_reports_one_context"),
        sa.CheckConstraint(_REPORT_KINDS, name="projects_reports_kind"),
        sa.PrimaryKeyConstraint("id"),
    )
    for column in ("workspace_id", "run_id", "mission_id", "task_id"):
        op.create_index(f"ix_projects_reports_{column}", "projects_reports", [column], unique=False)

    op.create_table(
        "projects_questions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        *_run_and_context(),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("options", sa.JSON(), nullable=False),
        _created_at("created_at"),
        sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
        *_run_and_context_keys(),
        sa.CheckConstraint(_ONE_CONTEXT, name="projects_questions_one_context"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "number"),
    )
    for column in ("workspace_id", "run_id", "mission_id", "task_id"):
        op.create_index(
            f"ix_projects_questions_{column}", "projects_questions", [column], unique=False
        )

    op.create_table(
        "projects_answers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("question_id", sa.Uuid(), nullable=False),
        sa.Column("option", sa.Integer(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("answered_by", sa.Uuid(), nullable=True),
        _created_at("answered_at"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["question_id"], ["projects_questions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["answered_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.CheckConstraint(
            "option IS NULL OR (option >= 0 AND option < 3)", name="projects_answers_option"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("question_id"),
    )
    op.create_index(
        "ix_projects_answers_workspace_id", "projects_answers", ["workspace_id"], unique=False
    )


def downgrade() -> None:
    op.drop_table("projects_answers")
    op.drop_table("projects_questions")
    op.drop_table("projects_reports")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is: every report, question, and answer
    (manypens.core.migrate asks before it goes back)."""
    found = []
    for query, one, many in (
        (
            "SELECT COUNT(*) FROM projects_reports",
            "report",
            "reports",
        ),
        (
            "SELECT COUNT(*) FROM projects_questions",
            "question",
            "questions",
        ),
        (
            "SELECT COUNT(*) FROM projects_answers",
            "answer",
            "answers",
        ),
    ):
        count = connection.execute(sa.text(query)).scalar_one()
        if count:
            found.append(f"{count} {one if count == 1 else many}")
    return found
