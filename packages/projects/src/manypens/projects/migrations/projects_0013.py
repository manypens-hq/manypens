"""The main session closes and opens again missions and tasks, and runs, releases, and changes to
the plan no longer go with the access or the mission they name.

- `may_close` of an access (off for every existing access), and the manager access of the main
  session when it set the state of a mission or a task last (`state_by_access`).
- Runs and releases keep the label of their access (taken from the access for the existing ones)
  and stay when the access is deleted (`access_id` set to NULL); a mission run stays when its
  mission is deleted (`mission_id` set to NULL, so a run has at most one context).
- Changes to the plan keep the readable numbers of the missions they name (taken from the missions
  for the existing ones) and stay when those missions are deleted; they take the four kinds of
  closing and opening again. A move of a task keeps the number of the mission it left as well.

The way back cannot keep what only the new schema holds. Before it changes the tables back, it
deletes: the changes of the four new kinds; the changes to the plan whose missions are gone; the
releases without an access; and the runs without an access or without a context, with everything
that names them (their reports, their questions with the answers to them and the pickups of those
answers, their own pickups, what they took over from earlier runs and what later runs took over
from them, and the tasks they worked on). The state of a mission or a task the main session set
stays, without naming the main session.

The schema matches manypens.projects.models.

Revision ID: projects_0013
Revises: projects_0012
Create Date: 2026-12-14
"""

from typing import Any

import sqlalchemy as sa
from alembic import context, op

revision = "projects_0013"
down_revision = "projects_0012"
branch_labels = None
depends_on = None

_KINDS_BEFORE = (
    "change IN ('mission_created', 'mission_changed', 'task_created', 'task_changed', "
    "'task_assigned', 'task_removed', 'released', 'withdrawn')"
)
_KINDS = (
    "change IN ('mission_created', 'mission_changed', 'task_created', 'task_changed', "
    "'task_assigned', 'task_removed', 'released', 'withdrawn', 'mission_closed', "
    "'mission_reopened', 'task_closed', 'task_reopened')"
)
_ONE_CONTEXT = "(mission_id IS NULL) <> (task_id IS NULL)"
_AT_MOST_ONE_CONTEXT = "mission_id IS NULL OR task_id IS NULL"
# The name a foreign key gets on SQLite, where batch mode copies the table and the keys have no
# name of their own.
_NAMING = {"fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s"}

_UPGRADE = (
    "UPDATE projects_releases SET access_label = COALESCE((SELECT projects_access.label "
    "FROM projects_access WHERE projects_access.id = projects_releases.access_id), '')",
    "UPDATE projects_runs SET access_label = COALESCE((SELECT projects_access.label "
    "FROM projects_access WHERE projects_access.id = projects_runs.access_id), '')",
    "UPDATE projects_plan_changes SET mission_number = (SELECT projects_missions.number "
    "FROM projects_missions WHERE projects_missions.id = projects_plan_changes.mission_id)",
    "UPDATE projects_plan_changes SET from_mission_number = (SELECT projects_missions.number "
    "FROM projects_missions WHERE projects_missions.id = projects_plan_changes.from_mission_id)",
    "UPDATE projects_context_changes SET from_mission_number = (SELECT projects_missions.number "
    "FROM projects_missions WHERE projects_missions.id = projects_context_changes.from_mission_id)",
)


def _table(name: str, *columns: str) -> Any:
    return sa.table(name, *(sa.column(c) for c in columns))


def _removed() -> list[tuple[Any, Any, str, str]]:
    """What the way back deletes because the old schema cannot hold it, in the order it deletes it
    (foreign keys are off on SQLite while migrations run, so nothing cascades there, and a row goes
    before the rows it is found through): per entry the table, the condition of its rows, and how
    downgrade_loses names one and many of them. The downgrade deletes these rows and
    downgrade_loses counts them, so the two cannot differ."""
    changes = _table(
        "projects_plan_changes",
        "change",
        "mission_id",
        "mission_number",
        "from_mission_id",
        "from_mission_number",
    )
    releases = _table("projects_releases", "access_id")
    runs = _table("projects_runs", "id", "access_id", "mission_id", "task_id")
    questions = _table("projects_questions", "id", "run_id")
    answers = _table("projects_answers", "id", "question_id")
    pickups = _table("projects_pickups", "item_kind", "item_id", "run_id")
    reports = _table("projects_reports", "run_id")
    inherits = _table("projects_run_inherits", "run_id", "from_run_id")
    run_tasks = _table("projects_run_tasks", "run_id")

    # The runs without an access or without a context, and the answers to their questions.
    gone = sa.select(runs.c.id).where(
        sa.or_(
            runs.c.access_id.is_(None),
            sa.and_(runs.c.mission_id.is_(None), runs.c.task_id.is_(None)),
        )
    )
    their_answers = sa.select(answers.c.id).where(
        answers.c.question_id.in_(sa.select(questions.c.id).where(questions.c.run_id.in_(gone)))
    )
    return [
        (
            changes,
            sa.or_(
                changes.c.change.in_(
                    ("mission_closed", "mission_reopened", "task_closed", "task_reopened")
                ),
                # A change whose mission is gone: before, it went with its mission.
                sa.and_(changes.c.mission_number.is_not(None), changes.c.mission_id.is_(None)),
                sa.and_(
                    changes.c.from_mission_number.is_not(None),
                    changes.c.from_mission_id.is_(None),
                ),
            ),
            "change to the plan",
            "changes to the plan",
        ),
        (
            releases,
            releases.c.access_id.is_(None),
            "release without an access",
            "releases without an access",
        ),
        (
            pickups,
            sa.or_(
                pickups.c.run_id.in_(gone),
                sa.and_(pickups.c.item_kind == "answer", pickups.c.item_id.in_(their_answers)),
            ),
            "pickup of such a run or answer",
            "pickups of such runs or answers",
        ),
        (
            answers,
            answers.c.id.in_(their_answers),
            "answer to such a question",
            "answers to such questions",
        ),
        (
            questions,
            questions.c.run_id.in_(gone),
            "question of such a run",
            "questions of such runs",
        ),
        (reports, reports.c.run_id.in_(gone), "report of such a run", "reports of such runs"),
        (
            inherits,
            sa.or_(inherits.c.run_id.in_(gone), inherits.c.from_run_id.in_(gone)),
            "takeover of or by such a run",
            "takeovers of or by such runs",
        ),
        (
            run_tasks,
            run_tasks.c.run_id.in_(gone),
            "task such a run worked on",
            "tasks such runs worked on",
        ),
        (
            runs,
            runs.c.id.in_(gone),
            "run without an access or a context",
            "runs without an access or a context",
        ),
    ]


def _downgrade_rows() -> None:
    """Delete what the old schema cannot hold, one table after the other."""
    for table, condition, _, _ in _removed():
        op.execute(sa.delete(table).where(condition))


def _foreign_key(table: str, column: str, referred: str) -> str:
    """The name of the foreign key of `column`: the one the database gave it (PostgreSQL), or the
    one of _NAMING (SQLite, whose keys are unnamed). Written as SQL without a database (alembic
    --sql), there is nothing to look up: PostgreSQL names a foreign key that was created without
    a name <table>_<column>_fkey."""
    if context.is_offline_mode():
        if op.get_context().dialect.name == "postgresql":
            return f"{table}_{column}_fkey"
        return f"fk_{table}_{column}_{referred}"
    for key in sa.inspect(op.get_bind()).get_foreign_keys(table):
        if key["constrained_columns"] == [column] and key.get("name"):
            return str(key["name"])
    return f"fk_{table}_{column}_{referred}"


def _refer(batch: Any, table: str, column: str, referred: str, ondelete: str) -> None:
    """Let the foreign key of `column` to the ID of `referred` act on delete as `ondelete`."""
    name = _foreign_key(table, column, referred)
    batch.drop_constraint(name, type_="foreignkey")
    batch.create_foreign_key(name, referred, [column], ["id"], ondelete=ondelete)


def _check(batch: Any, name: str, condition: str) -> None:
    batch.drop_constraint(name, type_="check")
    batch.create_check_constraint(name, condition)


def upgrade() -> None:
    op.add_column(
        "projects_access",
        sa.Column("may_close", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    for table in ("projects_missions", "projects_tasks"):
        op.add_column(table, sa.Column("state_by_access", sa.Uuid(), nullable=True))
    for table in ("projects_releases", "projects_runs"):
        op.add_column(
            table,
            sa.Column(
                "access_label", sa.String(length=100), server_default=sa.text("''"), nullable=False
            ),
        )
    for column in ("mission_number", "from_mission_number"):
        op.add_column("projects_plan_changes", sa.Column(column, sa.Integer(), nullable=True))
    op.add_column(
        "projects_context_changes",
        sa.Column("from_mission_number", sa.Integer(), nullable=True),
    )
    for statement in _UPGRADE:
        op.execute(statement)

    with op.batch_alter_table("projects_releases", naming_convention=_NAMING) as batch:
        batch.alter_column("access_id", existing_type=sa.Uuid(), nullable=True)
        _refer(batch, "projects_releases", "access_id", "projects_access", "SET NULL")
    with op.batch_alter_table("projects_runs", naming_convention=_NAMING) as batch:
        batch.alter_column("access_id", existing_type=sa.Uuid(), nullable=True)
        _refer(batch, "projects_runs", "access_id", "projects_access", "SET NULL")
        _refer(batch, "projects_runs", "mission_id", "projects_missions", "SET NULL")
        _check(batch, "projects_runs_one_context", _AT_MOST_ONE_CONTEXT)
    with op.batch_alter_table("projects_plan_changes", naming_convention=_NAMING) as batch:
        _refer(batch, "projects_plan_changes", "mission_id", "projects_missions", "SET NULL")
        _refer(batch, "projects_plan_changes", "from_mission_id", "projects_missions", "SET NULL")
        _check(batch, "projects_plan_changes_change", _KINDS)


def downgrade() -> None:
    _downgrade_rows()
    with op.batch_alter_table("projects_plan_changes", naming_convention=_NAMING) as batch:
        _check(batch, "projects_plan_changes_change", _KINDS_BEFORE)
        _refer(batch, "projects_plan_changes", "from_mission_id", "projects_missions", "CASCADE")
        _refer(batch, "projects_plan_changes", "mission_id", "projects_missions", "CASCADE")
        batch.drop_column("from_mission_number")
        batch.drop_column("mission_number")
    with op.batch_alter_table("projects_runs", naming_convention=_NAMING) as batch:
        _check(batch, "projects_runs_one_context", _ONE_CONTEXT)
        _refer(batch, "projects_runs", "mission_id", "projects_missions", "CASCADE")
        _refer(batch, "projects_runs", "access_id", "projects_access", "CASCADE")
        batch.alter_column("access_id", existing_type=sa.Uuid(), nullable=False)
        batch.drop_column("access_label")
    with op.batch_alter_table("projects_releases", naming_convention=_NAMING) as batch:
        _refer(batch, "projects_releases", "access_id", "projects_access", "CASCADE")
        batch.alter_column("access_id", existing_type=sa.Uuid(), nullable=False)
        batch.drop_column("access_label")
    with op.batch_alter_table("projects_context_changes") as batch:
        batch.drop_column("from_mission_number")
    for table in ("projects_tasks", "projects_missions"):
        with op.batch_alter_table(table) as batch:
            batch.drop_column("state_by_access")
    with op.batch_alter_table("projects_access") as batch:
        batch.drop_column("may_close")


def downgrade_loses(connection: sa.Connection) -> list[str]:
    """What the downgrade deletes from the database as it is: the rows the way back deletes
    (`_removed`), the switch that lets an access close where it is on, that the main session set
    the state of a mission or a task, and the number of the mission a task moved out of once that
    mission is deleted. The other labels of accesses and numbers of missions go as well; the
    earlier schema takes them from the access and the mission (manypens.core.migrate asks before
    it goes back)."""
    counts = {
        one: (
            connection.execute(
                sa.select(sa.func.count()).select_from(table).where(condition)
            ).scalar_one(),
            one,
            many,
        )
        for table, condition, one, many in _removed()
    }
    for query, one, many in (
        (
            "SELECT COUNT(*) FROM projects_context_changes WHERE from_mission_number IS NOT"
            " NULL AND from_mission_id IS NULL",
            "number of a deleted mission a task moved out of",
            "numbers of deleted missions tasks moved out of",
        ),
        (
            "SELECT COUNT(*) FROM projects_access WHERE may_close",
            "access that may close",
            "accesses that may close",
        ),
        (
            "SELECT (SELECT COUNT(*) FROM projects_missions WHERE state_by_access IS NOT "
            "NULL) + (SELECT COUNT(*) FROM projects_tasks WHERE state_by_access IS NOT NULL)",
            "state set by the main session",
            "states set by the main session",
        ),
    ):
        counts[one] = (connection.execute(sa.text(query)).scalar_one(), one, many)
    # Named with the runs first, then what names them, then the columns that go.
    order = (
        "change to the plan",
        "release without an access",
        "run without an access or a context",
        "report of such a run",
        "question of such a run",
        "answer to such a question",
        "pickup of such a run or answer",
        "takeover of or by such a run",
        "task such a run worked on",
        "number of a deleted mission a task moved out of",
        "access that may close",
        "state set by the main session",
    )
    found = []
    for name in order:
        count, one, many = counts[name]
        if count:
            found.append(f"{count} {one if count == 1 else many}")
    return found
