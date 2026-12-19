"""The chains of migrations (manypens.core.migrate): the platform and the whiteboard each have a
start migration and a version table of their own, and `manypens migrate` runs the chain of the
platform first, then that of the whiteboard, and says per chain what it did.

A database from a development version with the former single chain (revision 0001_initial in
alembic_version) is refused with a message instead of a traceback, before anything is changed; so is
a revision that this version does not know in the chain of a tool. A migration of a tool that fails
names the tool and its chain. Runs on the kind of database of the test run (MP_TEST_DATABASE).
"""

from __future__ import annotations

import secrets
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from conftest import (
    MANYPENS_COMMAND,
    _db_url,
    cli_environment,
    create_named_database,
    drop_named_database,
)
from leftovers import database_name
from sqlalchemy import inspect, text
from tool_site import distribution

from manypens.core import migrate
from manypens.core.config import ConfigError, Settings
from manypens.core.db import make_engine

SECRET_KEY = "k" * 10 + "Random-1234567890-abcdefghijklmnop"


@pytest.fixture
def empty_database() -> Iterator[str]:
    name = database_name("test", secrets.token_hex(4))
    create_named_database(name)
    try:
        yield _db_url(name)
    finally:
        drop_named_database(name)


def manypens(
    command: str, url: str, tmp_path: Path, **extra: str
) -> subprocess.CompletedProcess[str]:
    env = {
        **cli_environment(tmp_path / "home"),
        "MP_SECRET_KEY": SECRET_KEY,
        "MP_DATABASE_URL": url,
        **extra,
    }
    args = [str(MANYPENS_COMMAND), command, "--data-dir", str(tmp_path / "data")]
    if command == "serve":
        args += ["--port", "1"]  # never reached: the migrations come first
    return subprocess.run(
        args, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120, check=False
    )


def schema(url: str) -> dict[str, list[str]]:
    """Every table with the rows of the version tables."""
    engine = make_engine(url)
    try:
        with engine.connect() as conn:
            names = sorted(set(inspect(conn).get_table_names()) - {"sqlite_sequence"})
            return {
                name: conn.execute(text(f"SELECT version_num FROM {name}")).scalars().all()
                if name.endswith("alembic_version")
                else []
                for name in names
            }
    finally:
        engine.dispose()


def write(url: str, *statements: str) -> None:
    engine = make_engine(url)
    try:
        with engine.begin() as conn:
            for statement in statements:
                conn.execute(text(statement))
    finally:
        engine.dispose()


def test_migrate_runs_the_platform_first_then_the_tools(empty_database, tmp_path):
    first = manypens("migrate", empty_database, tmp_path)
    assert first.returncode == 0, first.stderr
    lines = first.stdout.splitlines()
    assert lines[-5:] == [
        "The database was migrated from a new database to revision core_0005 (5 migrations).",
        "The tables of the tool draw were created at revision draw_0003 (3 migrations).",
        "The tables of the tool projects were created at revision projects_0015 (15 migrations).",
        # The search index of every tool with a search source, empty in a new database
        "Search index of draw rebuilt: 0 entries",
        "Search index of projects rebuilt: 0 entries",
    ]
    tables = schema(empty_database)
    assert tables["alembic_version"] == ["core_0005"]
    assert tables["draw_alembic_version"] == ["draw_0003"]
    assert tables["projects_alembic_version"] == ["projects_0015"]
    second = manypens("migrate", empty_database, tmp_path)
    assert second.returncode == 0, second.stderr
    assert second.stdout.splitlines()[-3:] == [
        "The database is up to date (revision core_0005).",
        "The tables of the tool draw are up to date (revision draw_0003).",
        "The tables of the tool projects are up to date (revision projects_0015).",
    ]
    assert schema(empty_database) == tables


OLD = (
    "The database has the revision 0001_initial in its table alembic_version, which this version "
    "of ManyPens does not know. It was created by a development version of ManyPens from before "
    "the platform and its tools had migrations of their own, and it cannot be migrated. Start "
    "with a new database"
)
UNKNOWN = (
    "The database has the revision 0002_later in its table draw_alembic_version, which this "
    "version of ManyPens does not know. Use the version of ManyPens that migrated it last, or a "
    "new database."
)


@pytest.mark.parametrize("command", ["migrate", "serve", "init"])
def test_a_database_of_the_former_single_chain_is_refused_with_a_message(
    empty_database, tmp_path, command
):
    write(
        empty_database,
        "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)",
        "INSERT INTO alembic_version (version_num) VALUES ('0001_initial')",
        "CREATE TABLE boards (id INTEGER PRIMARY KEY)",
    )
    before = schema(empty_database)
    proc = manypens(command, empty_database, tmp_path)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert f"manypens {command}: {OLD}" in proc.stderr, proc.stderr
    assert "Traceback" not in proc.stdout + proc.stderr
    assert schema(empty_database) == before  # nothing changed


def test_an_unknown_revision_in_the_chain_of_a_tool_is_refused_before_anything_changes(
    empty_database, tmp_path
):
    settings = Settings(database_url=empty_database, secret_key=SECRET_KEY)
    migrate.upgrade(settings)
    write(empty_database, "UPDATE draw_alembic_version SET version_num = '0002_later'")
    before = schema(empty_database)
    with pytest.raises(ConfigError) as refused:
        migrate.migrate(settings)
    assert str(refused.value) == UNKNOWN
    proc = manypens("migrate", empty_database, tmp_path)
    assert proc.returncode == 2
    assert proc.stderr == f"manypens migrate: {UNKNOWN}\n"
    assert schema(empty_database) == before


def test_the_former_single_chain_is_refused_in_the_process_as_well(empty_database):
    write(
        empty_database,
        "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)",
        "INSERT INTO alembic_version (version_num) VALUES ('0001_initial')",
    )
    settings = Settings(database_url=empty_database, secret_key=SECRET_KEY)
    with pytest.raises(ConfigError, match="cannot be migrated"):
        migrate.upgrade(settings)
    assert schema(empty_database) == {"alembic_version": ["0001_initial"]}


BEFORE_THE_NAMES = (
    "The database has the revision 0001_core in its table alembic_version, which this version of "
    "ManyPens does not know. It was created by a development version of ManyPens from before the "
    "tables of the tools and the action log got their final names, and it cannot be migrated. "
    "Start with a new database (a new data directory, or an empty database in MP_DATABASE_URL)."
)


@pytest.mark.parametrize("command", ["migrate", "serve", "init"])
def test_a_database_from_before_the_final_names_is_refused_with_a_message(
    empty_database, tmp_path, command
):
    """A development version before the final names of the tables had the revisions 0001_core and
    0001_draw (version table alembic_version_draw) and the table boards: it is not taken for an up
    to date database."""
    write(
        empty_database,
        "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)",
        "INSERT INTO alembic_version (version_num) VALUES ('0001_core')",
        "CREATE TABLE alembic_version_draw (version_num VARCHAR(32) NOT NULL PRIMARY KEY)",
        "INSERT INTO alembic_version_draw (version_num) VALUES ('0001_draw')",
        "CREATE TABLE boards (id INTEGER PRIMARY KEY)",
    )
    before = schema(empty_database)
    proc = manypens(command, empty_database, tmp_path)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert f"manypens {command}: {BEFORE_THE_NAMES}\n" in proc.stderr, proc.stderr
    assert "Traceback" not in proc.stdout + proc.stderr
    assert schema(empty_database) == before  # nothing changed
    with pytest.raises(ConfigError) as refused:
        migrate.upgrade(Settings(database_url=empty_database, secret_key=SECRET_KEY))
    assert str(refused.value) == BEFORE_THE_NAMES


WRONG_TOOL = """
from pathlib import Path
from manypens.core.registry import Parts, Tool
tool = Tool(name="wrong", tool_interface=2, files=Path(__file__).parent, start=lambda app: Parts(),
            migrations="migrations")
"""
WRONG_MIGRATION = """
import sqlalchemy as sa
from alembic import op

revision = "wrong_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("workspaces", sa.Column("id", sa.Integer(), primary_key=True))


def downgrade():
    pass
"""


def test_a_failing_migration_of_a_tool_names_the_tool_not_an_unreachable_database(
    empty_database, tmp_path
):
    """A tool whose start migration creates a table of the platform: the platform and the whiteboard
    are migrated (its name comes after draw), then the chain of the tool fails with its name and the
    reason."""
    package = tmp_path / "packages" / "wrong"
    (package / "migrations").mkdir(parents=True)
    (package / "__init__.py").write_text(WRONG_TOOL)
    (package / "migrations" / "wrong_0001.py").write_text(WRONG_MIGRATION)
    site = distribution(tmp_path / "site", "wrong-tool", {"tool.wrong": "wrong:tool"}, [package])
    for command in ("migrate", "init"):
        proc = manypens(command, empty_database, tmp_path, PYTHONPATH=str(site))
        assert proc.returncode == 2, proc.stdout + proc.stderr
        assert (
            f"manypens {command}: The migrations of the tool wrong failed (chain wrong, version "
            "table wrong_alembic_version, at no tables yet): "
        ) in proc.stderr, proc.stderr
        assert "workspaces" in proc.stderr
        assert "already exists" in proc.stderr
        assert proc.stderr.rstrip().endswith("The chains before it are migrated.")
        assert "cannot be reached" not in proc.stderr
        assert "Traceback" not in proc.stdout + proc.stderr
        assert "manypens-dev" not in proc.stderr  # no password of the URL
    tables = schema(empty_database)
    assert tables["alembic_version"] == ["core_0005"]
    assert tables["draw_alembic_version"] == ["draw_0003"]
    assert tables.get("wrong_alembic_version", []) == []
