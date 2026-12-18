"""manypens.core.migrate.upgrade: migrates the database of the given settings to the newest revision of every chain
(the platform, then the tools), without alembic.ini and from any working directory; a second call changes
nothing."""

import secrets
from pathlib import Path

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text

from conftest import _db_url, create_named_database, drop_named_database
from leftovers import database_name
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.migrate import alembic_config, chains, upgrade

ROOT = Path(__file__).resolve().parents[2]
SECRET_KEY = "k" * 10 + "Random-1234567890-abcdefghijklmnop"


@pytest.fixture
def empty_database():
    name = database_name("test", secrets.token_hex(4))
    create_named_database(name)
    try:
        yield _db_url(name)
    finally:
        drop_named_database(name)


def state(url: str, version_table: str = "alembic_version") -> tuple[list, set[str]]:
    engine = make_engine(url)
    try:
        with engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
            versions = conn.execute(text(f"SELECT version_num FROM {version_table}")).fetchall() if (
                version_table in tables) else []
    finally:
        engine.dispose()
    return [tuple(v) for v in versions], tables


def test_upgrade_migrates_the_database_of_the_settings_without_alembic_ini(empty_database, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # no alembic.ini here
    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    migrations = ROOT / "packages" / "core" / "src" / "manypens" / "core" / "migrations"
    assert head == ScriptDirectory(str(migrations)).get_current_head()
    core, draw, projects = chains()
    draw_head = ScriptDirectory.from_config(alembic_config(chain=draw)).get_current_head()
    assert core.name == "core" and draw.name == "draw" and draw.version_table == "draw_alembic_version"
    assert draw.versions == ROOT / "packages" / "draw" / "src" / "manypens" / "draw" / "migrations"
    assert projects.name == "projects" and projects.version_table == "projects_alembic_version"
    assert projects.versions == ROOT / "packages" / "projects" / "src" / "manypens" / "projects" / "migrations"
    projects_head = ScriptDirectory.from_config(alembic_config(chain=projects)).get_current_head()
    assert state(empty_database) == ([], set())
    settings = Settings(database_url=empty_database, secret_key=SECRET_KEY)
    upgrade(settings)
    versions, tables = state(empty_database)
    assert versions == [(head,)]
    assert state(empty_database, "draw_alembic_version")[0] == [(draw_head,)]
    assert state(empty_database, "projects_alembic_version")[0] == [(projects_head,)]
    assert {"accounts", "workspaces", "draw_boards", "projects_projects", "api_keys"} <= tables, tables
    upgrade(settings)  # up to date: nothing happens
    assert state(empty_database) == (versions, tables)


def test_offline_the_migrations_are_written_for_the_database_of_the_settings_passed_on(tmp_path, monkeypatch):
    """`alembic upgrade --sql` through alembic_config(settings): env.py takes the URL of the settings passed on,
    not the one of the configuration, and writes the SQL of its dialect into the version table of each chain. The
    configuration names an SQLite database here, the settings a PostgreSQL server that is never reached."""
    import io

    from alembic import command

    from manypens.core.config import get_settings

    monkeypatch.setenv("MP_DATABASE_URL", f"sqlite:///{tmp_path / 'configured.sqlite3'}")
    get_settings.cache_clear()
    try:
        settings = Settings(database_url="postgresql+psycopg://nobody:none@127.0.0.1:9/nowhere",
                            secret_key=SECRET_KEY)
        for chain in chains():
            config = alembic_config(settings, chain)
            config.output_buffer = io.StringIO()
            command.upgrade(config, "head", sql=True)
            sql = config.output_buffer.getvalue()
            assert f"CREATE TABLE {chain.version_table} (" in sql, chain.name
            assert "TIMESTAMP WITH TIME ZONE" in sql, chain.name  # PostgreSQL; SQLite would have DATETIME
            assert "DATETIME" not in sql, chain.name
        assert not (tmp_path / "configured.sqlite3").exists()
    finally:
        get_settings.cache_clear()


def test_what_migrations_say_about_the_data_stands_indented_under_their_chain():
    """A migration appends lines to the notes of its configuration (NOTES); the summary of the chain
    names them under its own line, and a chain without notes keeps one line."""
    from alembic.config import Config

    from manypens.core.migrate import NOTES, Step, notes_of

    config = Config()
    assert notes_of(config) == []
    config.attributes[NOTES] = ["Projects: 2 agents created."]
    step = Step("projects", "projects_0014", "projects_0015", 1, notes_of(config))
    assert step.summary().splitlines() == [
        "The tables of the tool projects were migrated from revision projects_0014 to revision projects_0015 "
        "(1 migration).",
        "  Projects: 2 agents created.",
    ]
    assert Step("projects", "projects_0015", "projects_0015", 0).summary() == (
        "The tables of the tool projects are up to date (revision projects_0015)."
    )
