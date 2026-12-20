"""The chain of migrations of ManyPens Projects: it runs after that of the platform, keeps its
revision in its own version table, goes up and down again without touching the tables of the
platform, and matches the models of the tool."""

from __future__ import annotations

import uuid

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from conftest import TEST_DATABASE
from sqlalchemy import Connection, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.migrate import Chain, alembic_config, chains, upgrade

VERSION_TABLE = "projects_alembic_version"
# A time as raw SQL inserts take it on both databases.
STAMP = "2026-01-01 00:00:00"
HEAD = "projects_0016"
TABLES = {
    VERSION_TABLE,
    "projects_counters",
    "projects_projects",
    "projects_missions",
    "projects_tasks",
    "projects_imports",
    "projects_access",
    "projects_releases",
    "projects_runs",
    "projects_run_tasks",
    "projects_reports",
    "projects_questions",
    "projects_answers",
    "projects_pickups",
    "projects_run_inherits",
    "projects_messages",
    "projects_plan_changes",
    "projects_context_changes",
    "projects_workspace_settings",
    "projects_demo",
}


def projects_chain() -> Chain:
    found = {chain.name: chain for chain in chains()}
    return found["projects"]


def database_state(settings: Settings) -> tuple[set[str], list[str]]:
    """The tables of the database and the revisions in the version table of the tool."""
    engine = make_engine(settings.database_url)
    try:
        with engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
            revisions = (
                list(conn.execute(text(f"SELECT version_num FROM {VERSION_TABLE}")).scalars())
                if VERSION_TABLE in tables
                else []
            )
    finally:
        engine.dispose()
    return tables, revisions


def test_the_chain_has_its_own_version_table_and_start_revision() -> None:
    chain = projects_chain()
    assert chain.version_table == VERSION_TABLE
    assert chains()[0].name == "core"
    script = ScriptDirectory.from_config(alembic_config(chain=chain))
    assert script.get_current_head() == HEAD
    assert [r.revision for r in script.walk_revisions()] == [
        HEAD,
        "projects_0015",
        "projects_0014",
        "projects_0013",
        "projects_0012",
        "projects_0011",
        "projects_0010",
        "projects_0009",
        "projects_0008",
        "projects_0007",
        "projects_0006",
        "projects_0005",
        "projects_0004",
        "projects_0003",
        "projects_0002",
        "projects_0001",
    ]


def test_upgrade_and_downgrade(settings: Settings) -> None:
    # The run tests the database it was asked for (MP_TEST_DATABASE).
    assert make_url(settings.database_url).get_backend_name() == TEST_DATABASE
    chain = projects_chain()
    upgrade(settings)
    tables, revisions = database_state(settings)
    assert revisions == [HEAD]
    assert {"accounts", "workspaces", "draw_boards"} <= tables
    assert {t for t in tables if t.startswith("projects_")} == TABLES

    # The start revision creates no tables besides its version table.
    command.downgrade(alembic_config(settings, chain), "projects_0001")
    after_start, revisions = database_state(settings)
    assert revisions == ["projects_0001"]
    assert {t for t in after_start if t.startswith("projects_")} == {VERSION_TABLE}

    command.downgrade(alembic_config(settings, chain), "base")
    after_downgrade, revisions = database_state(settings)
    assert revisions == []
    assert after_downgrade == after_start

    upgrade(settings)
    assert database_state(settings) == (tables, [HEAD])


def test_the_models_create_their_tables(settings: Settings) -> None:
    # The models alone make valid tables too (their checks are valid SQL on both databases).
    import manypens.projects.models  # noqa: F401
    from manypens.extensions import Base

    engine = make_engine(settings.database_url)
    try:
        Base.metadata.create_all(engine)
        with engine.connect() as conn:
            assert {"projects_pickups", "projects_run_inherits", "projects_messages"} <= set(
                inspect(conn).get_table_names()
            )
    finally:
        engine.dispose()


def test_the_models_match_the_migrations(settings: Settings) -> None:
    upgrade(settings)
    # Raises if the tables of the models differ from those of the migrations.
    command.check(alembic_config(settings, projects_chain()))


def test_pickups_name_messages_and_the_way_back_removes_them(settings: Settings) -> None:
    # The check of the kinds of pickups takes messages from projects_0007 on; going back removes
    # the pickups of messages with the messages, so that the older check holds again.
    upgrade(settings)
    chain = projects_chain()
    engine = make_engine(settings.database_url)
    insert = text(
        "INSERT INTO projects_pickups (item_kind, item_id, run_id, workspace_id, picked_up_at) "
        "VALUES (:kind, :item, :run, :workspace, CURRENT_TIMESTAMP)"
    )
    try:
        with engine.begin() as conn:
            if engine.dialect.name == "sqlite":
                conn.execute(text("PRAGMA foreign_keys=OFF"))
            values = {"item": uuid.uuid4().hex, "run": uuid.uuid4().hex, "workspace": "w"}
            if engine.dialect.name == "postgresql":
                conn.execute(text("SET session_replication_role = replica"))
                values = {k: str(uuid.uuid4()) for k in values}
            conn.execute(insert, {"kind": "message", **values})
            with pytest.raises(IntegrityError), conn.begin_nested():
                conn.execute(insert, {"kind": "note", **values})
    finally:
        engine.dispose()
    command.downgrade(alembic_config(settings, chain), "projects_0006")
    engine = make_engine(settings.database_url)
    try:
        with engine.connect() as conn:
            kinds = list(conn.execute(text("SELECT item_kind FROM projects_pickups")).scalars())
            assert kinds == []
            assert "projects_messages" not in inspect(conn).get_table_names()
    finally:
        engine.dispose()
    upgrade(settings)


def test_existing_accesses_may_not_plan_and_the_way_back_removes_the_plan(
    settings: Settings,
) -> None:
    # An access from before projects_0008 gets the switch off; going back removes the switch,
    # the authors of the plan, and the recorded changes.
    chain = projects_chain()
    upgrade(settings)
    command.downgrade(alembic_config(settings, chain), "projects_0007")
    engine = make_engine(settings.database_url)
    ids = [str(uuid.uuid4()) for _ in range(4)]
    try:
        with engine.begin() as conn:
            if engine.dialect.name == "sqlite":
                conn.execute(text("PRAGMA foreign_keys=OFF"))
                ids = [uuid.UUID(i).hex for i in ids]
            else:
                conn.execute(text("SET session_replication_role = replica"))
            conn.execute(
                text(
                    "INSERT INTO projects_access (id, workspace_id, project_id, key_id, role, "
                    "label, created_at) VALUES (:id, :w, :p, :k, 'manager', '', CURRENT_TIMESTAMP)"
                ),
                {"id": ids[0], "w": ids[1], "p": ids[2], "k": ids[3]},
            )
    finally:
        engine.dispose()
    upgrade(settings)
    engine = make_engine(settings.database_url)
    try:
        with engine.connect() as conn:
            assert list(conn.execute(text("SELECT may_plan FROM projects_access")).scalars()) == [
                False
            ]
    finally:
        engine.dispose()
    command.downgrade(alembic_config(settings, chain), "projects_0007")
    engine = make_engine(settings.database_url)
    try:
        with engine.connect() as conn:
            inspector = inspect(conn)
            assert "projects_plan_changes" not in inspector.get_table_names()
            assert "may_plan" not in {c["name"] for c in inspector.get_columns("projects_access")}
            for table in ("projects_missions", "projects_tasks", "projects_releases"):
                columns = {c["name"] for c in inspector.get_columns(table)}
                assert not {"created_by_access", "revoked_by_access"} & columns
    finally:
        engine.dispose()
    upgrade(settings)


def test_existing_accesses_may_not_answer_and_the_way_back_removes_the_answers(
    settings: Settings,
) -> None:
    # An access from before projects_0009 gets the switch off and is not there for new questions;
    # going back removes the switch, the time of the main session, and the escalations.
    chain = projects_chain()
    upgrade(settings)
    command.downgrade(alembic_config(settings, chain), "projects_0008")
    engine = make_engine(settings.database_url)
    ids = [str(uuid.uuid4()) for _ in range(4)]
    try:
        with engine.begin() as conn:
            if engine.dialect.name == "sqlite":
                conn.execute(text("PRAGMA foreign_keys=OFF"))
                ids = [uuid.UUID(i).hex for i in ids]
            else:
                conn.execute(text("SET session_replication_role = replica"))
            conn.execute(
                text(
                    "INSERT INTO projects_access (id, workspace_id, project_id, key_id, role, "
                    "label, created_at) VALUES (:id, :w, :p, :k, 'manager', '', CURRENT_TIMESTAMP)"
                ),
                {"id": ids[0], "w": ids[1], "p": ids[2], "k": ids[3]},
            )
    finally:
        engine.dispose()
    upgrade(settings)
    engine = make_engine(settings.database_url)
    try:
        with engine.connect() as conn:
            row = conn.execute(text("SELECT may_answer, answer_seen_at FROM projects_access")).one()
            assert (bool(row[0]), row[1]) == (False, None)
    finally:
        engine.dispose()
    command.downgrade(alembic_config(settings, chain), "projects_0008")
    engine = make_engine(settings.database_url)
    try:
        with engine.connect() as conn:
            inspector = inspect(conn)
            columns = {c["name"] for c in inspector.get_columns("projects_access")}
            assert not {"may_answer", "answer_seen_at"} & columns
            columns = {c["name"] for c in inspector.get_columns("projects_questions")}
            assert not {"with_manager_until", "escalated_at", "escalation_reason"} & columns
            columns = {c["name"] for c in inspector.get_columns("projects_answers")}
            assert not {"answered_by_access", "answered_by_label"} & columns
    finally:
        engine.dispose()
    upgrade(settings)


def test_missions_stay_open_and_the_way_back_removes_their_state_and_the_notes(
    settings: Settings,
) -> None:
    # A mission from before projects_0010 is open and without notes, as is every task; a state
    # other than open or done is refused; going back removes the state and the notes.
    chain = projects_chain()
    upgrade(settings)
    command.downgrade(alembic_config(settings, chain), "projects_0009")
    engine = make_engine(settings.database_url)
    ids = [str(uuid.uuid4()) for _ in range(4)]
    try:
        with engine.begin() as conn:
            if engine.dialect.name == "sqlite":
                conn.execute(text("PRAGMA foreign_keys=OFF"))
                ids = [uuid.UUID(i).hex for i in ids]
            else:
                conn.execute(text("SET session_replication_role = replica"))
            conn.execute(
                text(
                    "INSERT INTO projects_missions (id, workspace_id, project_id, number, title, "
                    "goal, created_at) VALUES (:id, :w, :p, 1, 'Launch', '', CURRENT_TIMESTAMP)"
                ),
                {"id": ids[0], "w": ids[1], "p": ids[2]},
            )
            conn.execute(
                text(
                    "INSERT INTO projects_tasks (id, workspace_id, project_id, number, title, "
                    "description, state, created_at, updated_at) VALUES (:id, :w, :p, 1, "
                    "'Write', '', 'open', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {"id": ids[3], "w": ids[1], "p": ids[2]},
            )
    finally:
        engine.dispose()
    upgrade(settings)
    engine = make_engine(settings.database_url)
    try:
        with engine.begin() as conn:
            if engine.dialect.name == "sqlite":
                conn.execute(text("PRAGMA foreign_keys=OFF"))
            else:
                conn.execute(text("SET session_replication_role = replica"))
            row = conn.execute(
                text("SELECT state, state_by, state_at, worker_notes FROM projects_missions")
            ).one()
            assert tuple(row) == ("open", None, None, "")
            assert conn.execute(text("SELECT worker_notes FROM projects_tasks")).scalar() == ""
            conn.execute(text("UPDATE projects_missions SET state = 'done'"))
            with pytest.raises(IntegrityError), conn.begin_nested():
                conn.execute(text("UPDATE projects_missions SET state = 'closed'"))
    finally:
        engine.dispose()
    command.downgrade(alembic_config(settings, chain), "projects_0009")
    engine = make_engine(settings.database_url)
    try:
        with engine.connect() as conn:
            inspector = inspect(conn)
            columns = {c["name"] for c in inspector.get_columns("projects_missions")}
            assert not {"state", "state_by", "state_at", "worker_notes"} & columns
            assert "worker_notes" not in {
                c["name"] for c in inspector.get_columns("projects_tasks")
            }
            assert conn.execute(text("SELECT title FROM projects_missions")).scalar() == "Launch"
    finally:
        engine.dispose()
    upgrade(settings)


def test_accesses_start_without_a_place_in_the_inbox_and_the_way_back_removes_it(
    settings: Settings,
) -> None:
    # An access from before projects_0011 has read nothing of its inbox yet; going back removes the
    # place and keeps the access.
    chain = projects_chain()
    upgrade(settings)
    command.downgrade(alembic_config(settings, chain), "projects_0010")
    engine = make_engine(settings.database_url)
    ids = [str(uuid.uuid4()) for _ in range(4)]
    try:
        with engine.begin() as conn:
            if engine.dialect.name == "sqlite":
                conn.execute(text("PRAGMA foreign_keys=OFF"))
                ids = [uuid.UUID(i).hex for i in ids]
            else:
                conn.execute(text("SET session_replication_role = replica"))
            conn.execute(
                text(
                    "INSERT INTO projects_access (id, workspace_id, project_id, key_id, role, "
                    "label, created_at) VALUES (:id, :w, :p, :k, 'manager', '', CURRENT_TIMESTAMP)"
                ),
                {"id": ids[0], "w": ids[1], "p": ids[2], "k": ids[3]},
            )
    finally:
        engine.dispose()
    upgrade(settings)
    engine = make_engine(settings.database_url)
    try:
        with engine.begin() as conn:
            assert conn.execute(text("SELECT inbox_read_to FROM projects_access")).one()[0] is None
            conn.execute(text("UPDATE projects_access SET inbox_read_to = 'somewhere'"))
    finally:
        engine.dispose()
    command.downgrade(alembic_config(settings, chain), "projects_0010")
    engine = make_engine(settings.database_url)
    try:
        with engine.connect() as conn:
            columns = {c["name"] for c in inspect(conn).get_columns("projects_access")}
            assert "inbox_read_to" not in columns
            assert conn.execute(text("SELECT count(*) FROM projects_access")).scalar() == 1
    finally:
        engine.dispose()
    upgrade(settings)


def test_branches_and_changes_are_added_and_the_way_back_removes_them(settings: Settings) -> None:
    # A mission and a task from before projects_0012 have no branch and no pull request; going back
    # removes the columns and the table of the changes and keeps the mission and the task.
    chain = projects_chain()
    upgrade(settings)
    command.downgrade(alembic_config(settings, chain), "projects_0011")
    engine = make_engine(settings.database_url)
    ids = [str(uuid.uuid4()) for _ in range(4)]
    try:
        with engine.begin() as conn:
            if engine.dialect.name == "sqlite":
                conn.execute(text("PRAGMA foreign_keys=OFF"))
                ids = [uuid.UUID(i).hex for i in ids]
            else:
                conn.execute(text("SET session_replication_role = replica"))
            conn.execute(
                text(
                    "INSERT INTO projects_missions (id, workspace_id, project_id, number, title, "
                    "goal, created_at) VALUES (:id, :w, :p, 1, 'Launch', '', CURRENT_TIMESTAMP)"
                ),
                {"id": ids[0], "w": ids[1], "p": ids[2]},
            )
            conn.execute(
                text(
                    "INSERT INTO projects_tasks (id, workspace_id, project_id, number, title, "
                    "description, state, created_at, updated_at) VALUES (:id, :w, :p, 1, "
                    "'Write', '', 'open', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {"id": ids[3], "w": ids[1], "p": ids[2]},
            )
    finally:
        engine.dispose()
    upgrade(settings)
    engine = make_engine(settings.database_url)
    try:
        with engine.begin() as conn:
            for table in ("projects_missions", "projects_tasks"):
                row = conn.execute(text(f"SELECT branch, pr_url FROM {table}")).one()
                assert tuple(row) == (None, None)
                conn.execute(text(f"UPDATE {table} SET branch = 'feat/shop'"))
            assert conn.execute(text("SELECT count(*) FROM projects_context_changes")).scalar() == 0
    finally:
        engine.dispose()
    command.downgrade(alembic_config(settings, chain), "projects_0011")
    engine = make_engine(settings.database_url)
    try:
        with engine.connect() as conn:
            inspector = inspect(conn)
            assert "projects_context_changes" not in inspector.get_table_names()
            for table in ("projects_missions", "projects_tasks"):
                columns = {c["name"] for c in inspector.get_columns(table)}
                assert not {"branch", "pr_url"} & columns
                assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar() == 1
    finally:
        engine.dispose()
    upgrade(settings)


def test_runs_releases_and_changes_keep_labels_and_numbers_and_the_way_back_cleans_up(
    settings: Settings,
) -> None:
    # Releases and runs from before projects_0013 take the label of their access, changes the
    # numbers of their missions. Going back deletes what the old schema cannot hold (rows without
    # an access, runs without a context, changes of the new kinds or of deleted missions) with what
    # names them, and keeps the rest.
    chain = projects_chain()
    upgrade(settings)
    command.downgrade(alembic_config(settings, chain), "projects_0012")
    engine = make_engine(settings.database_url)
    sqlite = engine.dialect.name == "sqlite"

    def new_id() -> str:
        return uuid.uuid4().hex if sqlite else str(uuid.uuid4())

    def insert(conn: Connection, table: str, **values: object) -> None:
        names = ", ".join(values)
        marks = ", ".join(f":{name}" for name in values)
        conn.execute(text(f"INSERT INTO {table} ({names}) VALUES ({marks})"), values)

    def unlinked(conn: Connection) -> None:
        if sqlite:
            conn.execute(text("PRAGMA foreign_keys=OFF"))
        else:
            conn.execute(text("SET session_replication_role = replica"))

    def count(conn: Connection, table: str) -> int:
        return int(conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one())

    w, p, key, access, mission, task = (new_id() for _ in range(6))
    kept_run, kept_release, kept_change, moved = (new_id() for _ in range(4))
    try:
        with engine.begin() as conn:
            unlinked(conn)
            insert(conn, "workspaces", id=w, name="Shop", created_at=STAMP)
            insert(conn, "projects_projects", id=p, workspace_id=w, name="Website", description="")
            insert(
                conn,
                "projects_access",
                id=access,
                workspace_id=w,
                project_id=p,
                key_id=key,
                role="worker",
                label="Writer",
            )
            insert(
                conn,
                "projects_missions",
                id=mission,
                workspace_id=w,
                project_id=p,
                number=4,
                title="Launch",
                goal="",
            )
            insert(
                conn,
                "projects_tasks",
                id=task,
                workspace_id=w,
                project_id=p,
                number=1,
                title="Write",
                description="",
                state="open",
                created_at=STAMP,
                updated_at=STAMP,
            )
            insert(
                conn,
                "projects_releases",
                id=kept_release,
                workspace_id=w,
                mission_id=mission,
                access_id=access,
            )
            insert(
                conn,
                "projects_runs",
                id=kept_run,
                workspace_id=w,
                access_id=access,
                key_id=key,
                mission_id=mission,
                token_hash="a" * 64,
            )
            insert(
                conn,
                "projects_plan_changes",
                id=kept_change,
                workspace_id=w,
                project_id=p,
                change="task_removed",
                from_mission_id=mission,
                task_id=task,
                access_id=access,
                key_id=key,
                label="Main session",
                worker_label="",
            )
            insert(
                conn,
                "projects_context_changes",
                id=moved,
                workspace_id=w,
                project_id=p,
                change="task_moved",
                task_id=task,
                from_mission_id=mission,
                by_kind="person",
                by_label="Owner",
            )
    finally:
        engine.dispose()

    upgrade(settings)
    engine = make_engine(settings.database_url)
    gone_run, other_gone_run = new_id(), new_id()
    question, answer = new_id(), new_id()
    try:
        with engine.begin() as conn:
            assert conn.execute(text("SELECT access_label FROM projects_releases")).scalar() == (
                "Writer"
            )
            assert conn.execute(text("SELECT access_label FROM projects_runs")).scalar() == "Writer"
            numbers = conn.execute(
                text("SELECT mission_number, from_mission_number FROM projects_plan_changes")
            ).one()
            assert tuple(numbers) == (None, 4)
            assert (
                conn.execute(
                    text("SELECT from_mission_number FROM projects_context_changes")
                ).scalar()
                == 4
            )
            assert list(conn.execute(text("SELECT may_close FROM projects_access")).scalars()) == [
                False
            ]
            # What only the new schema holds: a run and a release without an access, a run
            # without a context, changes of a new kind and of a deleted mission.
            unlinked(conn)
            insert(conn, "projects_releases", id=new_id(), workspace_id=w, task_id=task)
            insert(
                conn,
                "projects_runs",
                id=gone_run,
                workspace_id=w,
                key_id=key,
                task_id=task,
                token_hash="b" * 64,
            )
            insert(
                conn,
                "projects_runs",
                id=other_gone_run,
                workspace_id=w,
                access_id=access,
                key_id=key,
                token_hash="c" * 64,
            )
            insert(
                conn,
                "projects_reports",
                id=new_id(),
                workspace_id=w,
                run_id=gone_run,
                task_id=task,
                kind="progress",
                text="Half way",
            )
            insert(
                conn,
                "projects_reports",
                id=new_id(),
                workspace_id=w,
                run_id=kept_run,
                mission_id=mission,
                kind="progress",
                text="Kept",
            )
            insert(
                conn,
                "projects_questions",
                id=question,
                workspace_id=w,
                number=1,
                run_id=gone_run,
                task_id=task,
                text="Which?",
                options="[]",
            )
            insert(
                conn,
                "projects_answers",
                id=answer,
                workspace_id=w,
                question_id=question,
                text="This one",
            )
            for run in (gone_run, kept_run):
                insert(
                    conn,
                    "projects_pickups",
                    item_kind="answer",
                    item_id=answer,
                    run_id=run,
                    workspace_id=w,
                )
            for later, earlier in ((kept_run, other_gone_run), (other_gone_run, kept_run)):
                insert(
                    conn,
                    "projects_run_inherits",
                    run_id=later,
                    from_run_id=earlier,
                    workspace_id=w,
                    until=STAMP,
                )
            insert(conn, "projects_run_tasks", run_id=gone_run, task_id=task)
            insert(conn, "projects_run_tasks", run_id=kept_run, task_id=task)
            for change, mission_id, number in (
                ("task_closed", None, None),
                ("task_assigned", None, 7),
            ):
                insert(
                    conn,
                    "projects_plan_changes",
                    id=new_id(),
                    workspace_id=w,
                    project_id=p,
                    change=change,
                    mission_id=mission_id,
                    mission_number=number,
                    task_id=task,
                    access_id=access,
                    key_id=key,
                    label="Main session",
                    worker_label="",
                )
    finally:
        engine.dispose()

    command.downgrade(alembic_config(settings, chain), "projects_0012")
    engine = make_engine(settings.database_url)
    try:
        with engine.connect() as conn:
            inspector = inspect(conn)
            ids = {
                table: {
                    str(uuid.UUID(str(v)))
                    for v in conn.execute(text(f"SELECT id FROM {table}")).scalars()
                }
                for table in ("projects_runs", "projects_releases", "projects_plan_changes")
            }
            assert ids["projects_runs"] == {str(uuid.UUID(kept_run))}
            assert ids["projects_releases"] == {str(uuid.UUID(kept_release))}
            assert ids["projects_plan_changes"] == {str(uuid.UUID(kept_change))}
            reports = conn.execute(text("SELECT text FROM projects_reports")).scalars()
            assert list(reports) == ["Kept"]
            for table in (
                "projects_questions",
                "projects_answers",
                "projects_pickups",
                "projects_run_inherits",
            ):
                assert count(conn, table) == 0, table
            assert count(conn, "projects_run_tasks") == 1
            assert count(conn, "projects_context_changes") == 1
            for table, gone in (
                ("projects_access", {"may_close"}),
                ("projects_missions", {"state_by_access"}),
                ("projects_tasks", {"state_by_access"}),
                ("projects_releases", {"access_label"}),
                ("projects_runs", {"access_label"}),
                ("projects_plan_changes", {"mission_number", "from_mission_number"}),
                ("projects_context_changes", {"from_mission_number"}),
            ):
                columns = {c["name"]: c for c in inspector.get_columns(table)}
                assert not gone & set(columns), table
                if "access_id" in columns and table != "projects_plan_changes":
                    assert columns["access_id"]["nullable"] is False, table
    finally:
        engine.dispose()
    upgrade(settings)


def test_quiet_hours_and_kept_intervals_are_added_and_the_way_back_removes_them(
    settings: Settings,
) -> None:
    # A workspace without a row keeps the defaults, so the table starts empty; its window is
    # checked by the database as well. Runs get the column of the interval they were last given.
    # Going back drops both and nothing else.
    chain = projects_chain()
    upgrade(settings)
    engine = make_engine(settings.database_url)
    insert = text(
        "INSERT INTO projects_workspace_settings (workspace_id, timezone, quiet_start, quiet_end, "
        "updated_at) VALUES (:workspace, 'Europe/Berlin', :start, :end, CURRENT_TIMESTAMP)"
    )
    try:
        with engine.begin() as conn:
            rows = text("SELECT count(*) FROM projects_workspace_settings")
            assert conn.execute(rows).scalar() == 0
            if engine.dialect.name == "sqlite":
                conn.execute(text("PRAGMA foreign_keys=OFF"))
            else:
                conn.execute(text("SET session_replication_role = replica"))

            def workspace() -> str:
                new = uuid.uuid4()
                return new.hex if engine.dialect.name == "sqlite" else str(new)

            conn.execute(insert, {"workspace": workspace(), "start": 1380, "end": 420})
            for start, end in ((1440, 420), (1380, -1)):
                with pytest.raises(IntegrityError), conn.begin_nested():
                    conn.execute(insert, {"workspace": workspace(), "start": start, "end": end})
            assert conn.execute(rows).scalar() == 1
    finally:
        engine.dispose()
    tables, _ = database_state(settings)
    engine = make_engine(settings.database_url)
    try:
        with engine.connect() as conn:
            columns = {c["name"] for c in inspect(conn).get_columns("projects_runs")}
            assert "poll_interval_s" in columns
    finally:
        engine.dispose()
    command.downgrade(alembic_config(settings, chain), "projects_0013")
    after, revisions = database_state(settings)
    assert revisions == ["projects_0013"]
    assert tables - after == {"projects_workspace_settings", "projects_demo"}
    engine = make_engine(settings.database_url)
    try:
        with engine.connect() as conn:
            columns = {c["name"] for c in inspect(conn).get_columns("projects_runs")}
            assert "poll_interval_s" not in columns
    finally:
        engine.dispose()
    upgrade(settings)
