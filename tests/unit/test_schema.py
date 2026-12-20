"""The migrations create exactly the schema of the models, on PostgreSQL and on SQLite: after migrating an empty
database (every chain: the platform, then the tools) autogenerate finds no difference (types and server defaults
included), and the properties autogenerate does not compare are checked directly: check constraints, server defaults
written by a raw INSERT, keys that count up without reusing an id. `alembic check` itself agrees for every chain,
also after a downgrade of every chain to an empty database and a new upgrade. Timestamps come back as aware UTC
datetimes on both databases."""

import os
import secrets
import subprocess
import sys
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from manypens.projects import models as projects_models  # noqa: F401  (registers the tables of Projects)
from sqlalchemy import Engine, bindparam, delete, inspect, select, text
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.types import DateTime, Uuid

from conftest import ROOT, TEST_DATABASE, _admin_execute, _db_url, _migrate, drop_database
from leftovers import database_name
from manypens.core.db import Base, make_engine
from manypens.core.models import Account, AgentAction, Invitation, Membership, Session, SetupState, Workspace, utcnow
from manypens.draw.models import Board, BoardUpdate, Image

# The tables of each chain of migrations, and the version table of the chain (manypens.core.migrate).
CHAINS = {
    "core": {"accounts", "sessions", "setup_state", "invitations", "workspaces", "memberships", "password_resets",
             "api_keys", "agent_actions", "admin_actions", "api_oauth_clients", "api_oauth_requests", "api_oauth_codes",
             "api_oauth_tokens", "agents", "agent_instructions", "agent_keys", "agent_sessions",
             "core_search_documents", "core_search_scopes", "core_search_sources", "core_demo"},
    "draw": {"draw_boards", "draw_board_updates", "draw_images", "draw_board_images", "draw_read_links",
             "draw_board_previews", "draw_folders", "draw_workspace_settings", "draw_demo_folders",
             "draw_demo_boards", "draw_demo_images", "draw_board_settings", "draw_suggestions"},
    "projects": {"projects_access", "projects_answers", "projects_context_changes", "projects_counters",
                 "projects_imports", "projects_messages", "projects_missions", "projects_pickups",
                 "projects_plan_changes", "projects_projects", "projects_questions", "projects_releases",
                 "projects_reports", "projects_run_inherits", "projects_run_tasks", "projects_runs", "projects_tasks",
                 "projects_workspace_settings", "projects_demo"},
}
VERSION_TABLES = {"core": "alembic_version", "draw": "draw_alembic_version", "projects": "projects_alembic_version"}
# The full text of the search depends on the database and only the migration of the platform makes it: on SQLite the
# FTS5 table core_search_index (with the tables FTS5 keeps for it), on PostgreSQL a GIN index (manypens.core.search).
FULL_TEXT_TABLES = "core_search_index"
FULL_TEXT_INDEXES = {"ix_core_search_documents_terms"}


def migrations(chain: str):
    """The directory of the migrations of a chain, in the package of its tool."""
    return ROOT / "packages" / chain / "src" / "manypens" / chain / "migrations"


@pytest.fixture(params=[TEST_DATABASE])
def engine(request, tmp_path) -> Iterator[Engine]:
    """An empty database of the kind the tests run on (MP_TEST_DATABASE; the run with the other database covers the
    other kind), migrated with `manypens migrate` (every chain)."""
    if request.param == "postgresql":
        name = database_name("test", secrets.token_hex(4))
        _admin_execute(f'CREATE DATABASE "{name}"')
        url = _db_url(name)
    else:
        url = f"sqlite:///{tmp_path / 'schema.db'}"
    try:
        _migrate(url)
        eng = make_engine(url)
        yield eng
        eng.dispose()
    finally:
        if request.param == "postgresql":
            drop_database(url)


def not_a_version_table(name, type_, parent_names) -> bool:
    """The version tables of the chains and the full text of the search are not part of the models."""
    if type_ == "table":
        return name not in VERSION_TABLES.values() and not name.startswith(FULL_TEXT_TABLES)
    return not (type_ == "index" and name in FULL_TEXT_INDEXES)


def test_migrations_match_the_models(engine):
    with engine.connect() as conn:
        context = MigrationContext.configure(conn, opts={"compare_type": True, "compare_server_default": True,
                                                         "include_name": not_a_version_table})
        assert compare_metadata(context, Base.metadata) == []
    assert application_tables(engine) == set(Base.metadata.tables)
    assert set(Base.metadata.tables) == CHAINS["core"] | CHAINS["draw"] | CHAINS["projects"]


def alembic(engine: Engine, chain: str, *args: str) -> str:
    """Runs an alembic command for a chain of migrations (its section in alembic.ini) against the database of `engine`
    the way an operator does (a process of its own, the URL in MP_DATABASE_URL); fails the test unless the command
    succeeds. Returns its output."""
    url = engine.url.render_as_string(hide_password=False)
    proc = subprocess.run([sys.executable, "-m", "alembic", "-n", chain, *args], cwd=ROOT, capture_output=True,
                          text=True, env={**os.environ, "MP_DATABASE_URL": url})
    assert proc.returncode == 0, f"alembic -n {chain} {' '.join(args)}:\n{proc.stdout}{proc.stderr}"
    return proc.stdout + proc.stderr


def application_tables(engine: Engine) -> set[str]:
    """The tables of the models in the database: without the version tables and the full text of the search."""
    with engine.connect() as conn:
        names = set(inspect(conn).get_table_names()) - {"sqlite_sequence", *VERSION_TABLES.values()}
    return {name for name in names if not name.startswith(FULL_TEXT_TABLES)}


def versions(engine: Engine) -> dict[str, list]:
    with engine.connect() as conn:
        return {chain: conn.execute(text(f"SELECT version_num FROM {table}")).scalars().all()
                for chain, table in VERSION_TABLES.items()}


@pytest.mark.parametrize("chain", CHAINS)
def test_alembic_check_finds_no_difference_after_upgrade(engine, chain):
    assert "No new upgrade operations detected" in alembic(engine, chain, "check")


def test_every_chain_has_its_own_start_migration_and_version_table(engine):
    assert versions(engine) == {"core": ["core_0006"], "draw": ["draw_0006"], "projects": ["projects_0016"]}


def test_downgrade_removes_every_table_and_upgrade_restores_them(engine):
    """The tables of the tools refer to those of the platform: their chains go down first and up last."""
    alembic(engine, "projects", "downgrade", "base")
    assert application_tables(engine) == CHAINS["core"] | CHAINS["draw"]
    alembic(engine, "draw", "downgrade", "base")
    assert application_tables(engine) == CHAINS["core"]
    alembic(engine, "core", "downgrade", "base")
    with engine.connect() as conn:  # the full text of the search is gone as well
        assert set(inspect(conn).get_table_names()) <= {"sqlite_sequence", *VERSION_TABLES.values()}
    assert versions(engine) == {"core": [], "draw": [], "projects": []}
    alembic(engine, "core", "upgrade", "head")
    assert application_tables(engine) == CHAINS["core"]
    assert "No new upgrade operations detected" in alembic(engine, "core", "check")
    alembic(engine, "draw", "upgrade", "head")
    assert application_tables(engine) == CHAINS["core"] | CHAINS["draw"]
    alembic(engine, "projects", "upgrade", "head")
    assert application_tables(engine) == set(Base.metadata.tables)
    for chain in CHAINS:
        assert "No new upgrade operations detected" in alembic(engine, chain, "check")


def workspace_and_account(db: DbSession) -> tuple[Workspace, Account]:
    ws = Workspace(name="Team")
    account = Account(email=f"{secrets.token_hex(4)}@example.test", name="Anna", password_hash="x")
    db.add_all([ws, account])
    db.flush()
    return ws, account


def test_check_constraints_are_in_the_database(engine):
    with DbSession(engine) as db, db.begin():
        ws, account = workspace_and_account(db)
        db.add(Membership(workspace_id=ws.id, account_id=account.id, role="owner"))
        db.add(SetupState(id=1))
        ben = Account(email="ben@example.test", name="Ben", password_hash="x")
        db.add(ben)
        db.flush()
        ws_id, ben_id = ws.id, ben.id
    with pytest.raises(IntegrityError, match="memberships_role"), DbSession(engine) as db, db.begin():
        db.add(Membership(workspace_id=ws_id, account_id=ben_id, role="boss"))
    with pytest.raises(IntegrityError, match="setup_state_single_row"), DbSession(engine) as db, db.begin():
        db.add(SetupState(id=2))


def test_the_actor_of_an_entry_of_the_action_log_is_of_a_known_kind(engine):
    """Who acted is an access key, an account, or the platform itself (system); the database refuses anything
    else."""
    with DbSession(engine) as db, db.begin():
        ws, _ = workspace_and_account(db)
        ws_id = ws.id
        for kind in ("key", "account", "system"):
            db.add(AgentAction(workspace_id=ws_id, actor_kind=kind, key_name="Agent", key_prefix="mp_", tool="core",
                               action="key_revoked", item_ids=[], result="revoked"))
    with pytest.raises(IntegrityError, match="agent_actions_actor_kind"), DbSession(engine) as db, db.begin():
        db.add(AgentAction(workspace_id=ws_id, actor_kind="robot", key_name="Agent", key_prefix="mp_", tool="core",
                           action="key_revoked", item_ids=[], result="revoked"))


def test_an_entry_of_the_action_log_outlives_its_deleted_key(engine):
    """key_id refers to the key with ON DELETE SET NULL; who acted (actor_kind, actor_id) and the name and prefix of the
    key at that time stay, and actor_id has no foreign key."""
    from manypens.core.models import ApiKey

    with DbSession(engine) as db, db.begin():
        ws, _ = workspace_and_account(db)
        key = ApiKey(workspace_id=ws.id, name="Build agent", role="editor", key_hash=secrets.token_hex(32),
                     prefix="mp_AbC123", expires_at=utcnow() + timedelta(days=1))
        db.add(key)
        db.flush()
        entry = AgentAction(workspace_id=ws.id, actor_kind="key", actor_id=str(key.id), key_id=key.id,
                            key_name=key.name, key_prefix=key.prefix, tool="draw", action="draw_read_board",
                            item_ids=[], result="ok")
        db.add(entry)
        db.flush()
        key_id, entry_id = key.id, entry.id
    with engine.begin() as conn:
        conn.execute(delete(ApiKey).where(ApiKey.id == key_id))
    with DbSession(engine) as db:
        kept = db.get(AgentAction, entry_id)
        assert kept is not None
        assert (kept.key_id, kept.actor_kind, kept.actor_id, kept.key_name, kept.key_prefix) == (
            None, "key", str(key_id), "Build agent", "mp_AbC123")
    with engine.connect() as conn:
        keys = {tuple(fk["constrained_columns"]): fk for fk in inspect(conn).get_foreign_keys("agent_actions")}
    assert set(keys) == {("key_id",), ("workspace_id",), ("agent_id",)}  # none on actor_id
    assert keys[("key_id",)]["referred_table"] == "api_keys"
    assert keys[("key_id",)]["options"].get("ondelete") == "SET NULL"
    assert keys[("agent_id",)]["referred_table"] == "agents"
    assert keys[("agent_id",)]["options"].get("ondelete") == "SET NULL"


def test_the_setup_state_id_has_no_counter(engine):
    """The single row of setup_state has the id 1, written by the application. Nothing generates the id: no
    sequence and no column default on PostgreSQL, no AUTOINCREMENT on SQLite."""
    assert SetupState.__table__.c.id.autoincrement is False
    with engine.connect() as conn:
        id_column = next(c for c in inspect(conn).get_columns("setup_state") if c["name"] == "id")
        assert id_column["default"] is None
        if engine.dialect.name == "postgresql":
            assert "setup_state_id_seq" not in inspect(conn).get_sequence_names()
            assert conn.scalar(text("SELECT pg_get_serial_sequence('setup_state', 'id')")) is None
        else:
            sql = conn.scalar(text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'setup_state'"))
            assert "AUTOINCREMENT" not in sql.upper()


def test_server_defaults_fill_a_raw_insert(engine):
    """A row written without the models (no Python defaults) gets English as its language, no admin rights, not
    disabled, and a creation time."""
    account_id, invitation_id = uuid.uuid4(), uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO accounts (id, email, name, password_hash) VALUES (:id, 'a@example.test', "
                          "'Anna', 'x')").bindparams(bindparam("id", type_=Uuid())), {"id": account_id})
        conn.execute(text("INSERT INTO invitations (id, email, token_hash, expires_at) VALUES (:id, "
                          "'b@example.test', 'hash', :expires)")
                     .bindparams(bindparam("id", type_=Uuid()), bindparam("expires", type_=DateTime(timezone=True))),
                     {"id": invitation_id, "expires": datetime(2030, 1, 1, tzinfo=UTC)})
    with DbSession(engine) as db:
        account = db.get(Account, account_id)
        assert (account.language, account.is_admin, account.disabled) == ("en", False, False)
        assert abs(account.created_at - utcnow()) < timedelta(minutes=5)
        assert db.get(Invitation, invitation_id).language == "en"


def test_server_defaults_of_the_whiteboard_fill_a_raw_insert(engine):
    """The same for the tables of the whiteboard: creation and change times of a board, creation time of an image."""
    workspace_id, board_id = uuid.uuid4(), uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO workspaces (id, name) VALUES (:id, 'Team')")
                     .bindparams(bindparam("id", type_=Uuid())), {"id": workspace_id})
        conn.execute(text("INSERT INTO draw_boards (id, workspace_id, name) VALUES (:id, :ws, 'Board')")
                     .bindparams(bindparam("id", type_=Uuid()), bindparam("ws", type_=Uuid())),
                     {"id": board_id, "ws": workspace_id})
        conn.execute(text("INSERT INTO draw_images (id, mime_type, width, height, size) VALUES "
                          "('a', 'image/png', 1, 1, 1)"))
    with DbSession(engine) as db:
        board = db.get(Board, board_id)
        assert abs(board.created_at - utcnow()) < timedelta(minutes=5)
        assert abs(board.updated_at - utcnow()) < timedelta(minutes=5)
        assert abs(db.get(Image, "a").created_at - utcnow()) < timedelta(minutes=5)


def test_python_defaults_are_english_too(engine):
    with DbSession(engine) as db, db.begin():
        _, account = workspace_and_account(db)
        invitation = Invitation(email="b@example.test", token_hash="hash", expires_at=utcnow())
        db.add(invitation)
        db.flush()
        assert (account.language, invitation.language) == ("en", "en")


def test_timestamps_are_read_back_as_utc(engine):
    berlin_noon = datetime(2030, 1, 1, 12, 0, tzinfo=timezone(timedelta(hours=1)))
    with DbSession(engine) as db, db.begin():
        _, account = workspace_and_account(db)
        db.add(Session(token_hash="t" * 64, account_id=account.id, csrf_token="c", expires_at=berlin_noon))
        account_id = account.id
    with DbSession(engine) as db:
        stored = db.get(Session, "t" * 64)
        assert stored.expires_at == berlin_noon
        assert stored.expires_at.tzinfo == UTC and stored.expires_at.hour == 11
        # written by the server default, compared with an aware value
        created = db.get(Account, account_id).created_at
        assert created.tzinfo == UTC and abs(created - utcnow()) < timedelta(minutes=5)
        assert db.scalars(select(Session.token_hash).where(Session.expires_at > utcnow())).all() == ["t" * 64]
        assert db.scalars(select(Session.token_hash).where(Session.expires_at < utcnow())).all() == []


def test_naive_timestamps_are_rejected(engine):
    with pytest.raises(StatementError, match="naive datetime"), DbSession(engine) as db, db.begin():
        _, account = workspace_and_account(db)
        db.add(Session(token_hash="n" * 64, account_id=account.id, csrf_token="c", expires_at=datetime(2030, 1, 1)))


def test_row_ids_count_up_and_are_never_reused(engine):
    with DbSession(engine) as db, db.begin():
        ws, _ = workspace_and_account(db)
        board = Board(workspace_id=ws.id, name="Board")
        db.add(board)
        db.flush()
        first, second = BoardUpdate(board_id=board.id, data=b"\x00\x01"), BoardUpdate(board_id=board.id, data=b"")
        db.add_all([first, second])
        db.flush()
        assert second.id > first.id
        newest = second.id
        db.execute(delete(BoardUpdate).where(BoardUpdate.id == newest))
        third = BoardUpdate(board_id=board.id, data=b"\xff")
        db.add(third)
        db.flush()
        assert third.id > newest
        actions = [AgentAction(workspace_id=ws.id, actor_kind="key", key_name="Agent", key_prefix="mp_", tool="draw",
                               action="draw_list_boards", item_ids=["a", "b"], result="ok") for _ in range(2)]
        db.add_all(actions)
        db.flush()
        assert actions[1].id > actions[0].id
        ids = (first.id, actions[0].id, board.id, ws.id)
    with DbSession(engine) as db:  # binary data, JSON, and UUIDs come back unchanged
        assert db.get(BoardUpdate, ids[0]).data == b"\x00\x01"
        assert db.get(AgentAction, ids[1]).item_ids == ["a", "b"]
        assert db.get(Board, ids[2]).workspace_id == ids[3]


def test_migrations_in_the_process_leave_the_engine_of_the_application_alone(engine, monkeypatch):
    """Migrations run in the process (as a command of the application may do) use a connection of their own: none of
    it stays in the pool of an engine of the application (manypens.core.db.make_engine). On SQLite that connection has
    foreign keys switched off; the application gets connections with foreign keys on. Every chain is run, each with
    its section of alembic.ini."""
    from alembic import command
    from alembic.config import Config

    from manypens.core import db as mdb
    from manypens.core.config import get_settings

    monkeypatch.setenv("MP_DATABASE_URL", engine.url.render_as_string(hide_password=False))
    get_settings.cache_clear()
    try:
        for chain in CHAINS:
            config = Config(str(ROOT / "alembic.ini"), ini_section=chain)
            config.set_main_option("script_location", str(migrations("core")))
            if chain != "core":
                config.set_main_option("version_locations", str(migrations(chain)))
            command.upgrade(config, "head")
        app_engine = mdb.make_engine(get_settings().database_url)
        assert app_engine.pool.checkedin() == 0, "a connection of the migrations is in the pool of the application"
        with app_engine.connect() as conn:
            if TEST_DATABASE == "sqlite":
                assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
            else:
                assert conn.exec_driver_sql("SELECT 1").scalar() == 1
        app_engine.dispose()
    finally:
        get_settings.cache_clear()
