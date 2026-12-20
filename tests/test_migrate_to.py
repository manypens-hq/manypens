"""`manypens migrate --to REVISION`: one chain of migrations (the platform, the whiteboard, or an
extension) to a given revision, forward or back.

Going back undoes the migrations above the revision with their downgrades, after a confirmation
(the name of the chain typed in a terminal, or --yes) and the advice to make a backup first. It is
refused, and nothing changes, when a migration to undo does not say what its downgrade deletes, or
when the downgrades would delete data that the earlier revision cannot keep, unless --discard
accepts that. Runs on the kind of database of the test run (MP_TEST_DATABASE).
"""

from __future__ import annotations

import secrets
import shutil
import subprocess
import uuid
from collections.abc import Iterator
from datetime import timedelta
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
from sqlalchemy import Column, MetaData, String, Table, Uuid, insert, inspect, select, text
from sqlalchemy.orm import Session
from tool_site import NOTES, distribution

from manypens import cli
from manypens.core import migrate
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.models import (
    Account,
    Agent,
    AgentAction,
    AgentInstruction,
    AgentKey,
    ApiKey,
    OAuthClient,
    PasswordReset,
    Workspace,
    utcnow,
)
from manypens.draw.models import (
    Board,
    BoardSettings,
    Folder,
    ReadLink,
    Suggestion,
    WorkspaceSettings,
)

SECRET_KEY = "k" * 10 + "Random-1234567890-abcdefghijklmnop"
CONFIRM = "Going back needs a confirmation: run the command in a terminal, or add --yes."
LOSS = (
    "manypens migrate: Going back would delete data that the earlier revision cannot keep (listed "
    "above). Nothing changed. Restore a backup from before the update instead, or add --discard to "
    "delete it.\n"
)


@pytest.fixture
def database() -> Iterator[str]:
    """A database migrated to the newest revision of every chain."""
    name = database_name("test", secrets.token_hex(4))
    create_named_database(name)
    url = _db_url(name)
    try:
        migrate.upgrade(Settings(database_url=url, secret_key=SECRET_KEY))
        yield url
    finally:
        drop_named_database(name)


def manypens(
    url: str, tmp_path: Path, *args: str, **extra: str
) -> subprocess.CompletedProcess[str]:
    env = {
        **cli_environment(tmp_path / "home"),
        "MP_SECRET_KEY": SECRET_KEY,
        "MP_DATABASE_URL": url,
        **extra,
    }
    return subprocess.run(
        [str(MANYPENS_COMMAND), "migrate", "--data-dir", str(tmp_path / "data"), *args],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        stdin=subprocess.DEVNULL,
        check=False,
    )


PROJECTS_NEED_AGENTS = (
    "manypens migrate: The migration projects_0015 of the tool projects needs the revision "
    "core_0004 of the platform: take the chain projects back to projects_0014 first (manypens "
    "migrate --chain projects --to projects_0014). Nothing changed.\n"
)


def projects_before_agents(url: str, tmp_path: Path) -> None:
    """Take the tables of Projects back to projects_0014: from projects_0015 on they need the
    agents of the platform (core_0004), which holds the platform at that revision."""
    done = manypens(url, tmp_path, "--chain", "projects", "--to", "projects_0014", "--yes")
    assert done.returncode == 0, done.stdout + done.stderr
    assert versions(url)["projects_alembic_version"] == ["projects_0014"]


def versions(url: str) -> dict[str, list[str]]:
    """The revision of every chain, and the tables."""
    engine = make_engine(url)
    try:
        with engine.connect() as conn:
            names = set(inspect(conn).get_table_names()) - {"sqlite_sequence"}
            found = {
                name: conn.execute(text(f"SELECT version_num FROM {name}")).scalars().all()
                for name in sorted(names)
                if name.endswith("alembic_version")
            }
            found["tables"] = sorted(n for n in names if not n.endswith("alembic_version"))
            return found
    finally:
        engine.dispose()


def columns(url: str, table: str) -> set[str]:
    engine = make_engine(url)
    try:
        with engine.connect() as conn:
            return {column["name"] for column in inspect(conn).get_columns(table)}
    finally:
        engine.dispose()


def add(url: str, *make) -> None:
    """Rows made by the functions `make`, each given the account and the workspace, in order."""
    engine = make_engine(url)
    try:
        with Session(engine) as db, db.begin():
            account = Account(email=f"{uuid.uuid4().hex}@example.test", name="Anna")
            workspace = Workspace(name="Team")
            db.add_all([account, workspace])
            db.flush()
            for item in make:
                db.add(item(account, workspace))
                db.flush()
    finally:
        engine.dispose()


def admin_link(account, workspace):
    return PasswordReset(
        account_id=account.id,
        token_hash=secrets.token_hex(32),
        expires_at=utcnow() + timedelta(hours=1),
        by_admin=True,
    )


def oauth_client(account, workspace):
    return OAuthClient(client_id=secrets.token_hex(8), auth_method="none", name="Client")


def oauth_connection(account, workspace):
    return ApiKey(
        workspace_id=workspace.id,
        name="Connection",
        role="editor",
        key_hash=secrets.token_hex(32),
        prefix="mp_x",
        created_by=account.id,
        expires_at=utcnow() + timedelta(days=1),
        resource="http://testserver/mcp",
    )


def board(account, workspace):
    return Board(workspace_id=workspace.id, name="Plan", created_by=account.id)


def test_the_whiteboard_goes_back_and_forward_again_and_keeps_its_boards(database, tmp_path):
    add(database, board)
    back = manypens(database, tmp_path, "--to", "draw_0001", "--yes")
    assert back.returncode == 0, back.stdout + back.stderr
    lines = back.stdout.splitlines()
    assert lines[1:7] == [
        "Going back with the chain draw from revision draw_0006 to draw_0001 undoes:",
        "  draw_0006: deletes nothing the earlier revision cannot keep",
        "  draw_0005: deletes nothing the earlier revision cannot keep",
        "  draw_0004: deletes nothing the earlier revision cannot keep",
        "  draw_0003: deletes nothing the earlier revision cannot keep",
        "  draw_0002: deletes nothing the earlier revision cannot keep",
    ]
    assert lines[7].startswith("Stop the server first and make a backup of the database: ")
    assert lines[-1] == (
        "The tables of the tool draw went back from revision draw_0006 to revision draw_0001 "
        "(5 migrations undone)."
    )
    after = versions(database)
    assert after["draw_alembic_version"] == ["draw_0001"]
    assert after["alembic_version"] == ["core_0006"]
    assert "draw_board_previews" not in after["tables"]
    assert "draw_folders" not in after["tables"]
    assert "folder_id" not in columns(database, "draw_boards")
    assert "draw_boards" in after["tables"]
    again = manypens(database, tmp_path, "--to", "draw_0006")
    assert again.returncode == 0, again.stdout + again.stderr
    assert again.stdout.splitlines()[-1] == (
        "The tables of the tool draw went from revision draw_0001 to revision draw_0006 "
        "(5 migrations)."
    )
    assert versions(database)["draw_alembic_version"] == ["draw_0006"]
    same = manypens(database, tmp_path, "--to", "draw_0006")
    assert same.stdout.splitlines()[-1] == (
        "The chain draw is at revision draw_0006 already. Nothing changed."
    )
    engine = make_engine(database)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SELECT name FROM draw_boards")).scalars().all() == ["Plan"]
    finally:
        engine.dispose()


def test_going_back_below_the_folders_names_them_and_keeps_the_boards(database, tmp_path):
    folder_id = uuid.uuid4()

    def folder(account, workspace):
        return Folder(id=folder_id, workspace_id=workspace.id, name="Plans")

    def filed(account, workspace):
        return Board(workspace_id=workspace.id, name="Plan", folder_id=folder_id)

    add(database, folder, filed)
    refused = manypens(database, tmp_path, "--to", "draw_0002", "--yes")
    assert refused.returncode == 2, refused.stdout + refused.stderr
    assert refused.stdout.splitlines()[1:6] == [
        "Going back with the chain draw from revision draw_0006 to draw_0002 undoes:",
        "  draw_0006: deletes nothing the earlier revision cannot keep",
        "  draw_0005: deletes nothing the earlier revision cannot keep",
        "  draw_0004: deletes nothing the earlier revision cannot keep",
        "  draw_0003: deletes 1 folder of boards (its board stays, in no folder)",
    ]
    assert refused.stderr == LOSS
    assert versions(database)["draw_alembic_version"] == ["draw_0006"]
    back = manypens(database, tmp_path, "--to", "draw_0002", "--yes", "--discard")
    assert back.returncode == 0, back.stdout + back.stderr
    assert "draw_folders" not in versions(database)["tables"]
    again = manypens(database, tmp_path, "--to", "draw_0006")
    assert again.returncode == 0, again.stdout + again.stderr
    engine = make_engine(database)
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT name, folder_id FROM draw_boards")).all()
            assert [tuple(r) for r in rows] == [("Plan", None)]
            assert conn.execute(text("SELECT COUNT(*) FROM draw_folders")).scalar_one() == 0
    finally:
        engine.dispose()


def test_going_back_below_the_read_link_options_revokes_the_links_that_have_them(
    database, tmp_path
):
    board_id = uuid.uuid4()

    def shared(account, workspace):
        return Board(id=board_id, workspace_id=workspace.id, name="Plan")

    def link(prefix, **options):
        def make(account, workspace):
            return ReadLink(
                board_id=board_id, token_hash=secrets.token_hex(32), prefix=prefix, **options
            )

        return make

    def allowed(account, workspace):
        return WorkspaceSettings(workspace_id=workspace.id, agents_read_links=True)

    later = utcnow() + timedelta(days=7)
    add(
        database,
        shared,
        link("plain"),
        link("dated", expires_at=later),
        link("secret", password_hash="$argon2id$x"),
        allowed,
    )
    refused = manypens(database, tmp_path, "--to", "draw_0003", "--yes")
    assert refused.returncode == 2, refused.stdout + refused.stderr
    assert refused.stdout.splitlines()[1:5] == [
        "Going back with the chain draw from revision draw_0006 to draw_0003 undoes:",
        "  draw_0006: deletes nothing the earlier revision cannot keep",
        "  draw_0005: deletes nothing the earlier revision cannot keep",
        "  draw_0004: deletes 2 read links with an expiry time or a password (they are revoked), "
        "the permission of agents to manage read links in 1 workspace",
    ]
    assert refused.stderr == LOSS
    assert versions(database)["draw_alembic_version"] == ["draw_0006"]
    back = manypens(database, tmp_path, "--to", "draw_0003", "--yes", "--discard")
    assert back.returncode == 0, back.stdout + back.stderr
    assert "draw_workspace_settings" not in versions(database)["tables"]
    assert {"expires_at", "password_hash", "created_via"} & columns(
        database, "draw_read_links"
    ) == set()
    again = manypens(database, tmp_path, "--to", "draw_0006")
    assert again.returncode == 0, again.stdout + again.stderr
    engine = make_engine(database)
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                text("SELECT prefix, revoked_at IS NULL FROM draw_read_links ORDER BY prefix")
            ).all()
            expected = [("dated", False), ("plain", True), ("secret", False)]
            assert [tuple(r) for r in rows] == expected
            assert (
                conn.execute(text("SELECT COUNT(*) FROM draw_workspace_settings")).scalar_one() == 0
            )
    finally:
        engine.dispose()


def test_going_back_below_the_suggestion_mode_names_open_suggestions_and_switches(
    database, tmp_path
):
    board_id = uuid.uuid4()

    def suggested(account, workspace):
        return Board(id=board_id, workspace_id=workspace.id, name="Plan")

    def suggestion(status):
        def make(account, workspace):
            return Suggestion(
                board_id=board_id,
                workspace_id=workspace.id,
                key_name="Desk",
                tool="draw_create_elements",
                changes=[],
                status=status,
            )

        return make

    def switched(account, workspace):
        return WorkspaceSettings(workspace_id=workspace.id, agents_suggest=True)

    def board_switch(account, workspace):
        return BoardSettings(board_id=board_id, suggestions=False)

    add(
        database,
        suggested,
        suggestion("open"),
        suggestion("open"),
        suggestion("rejected"),
        switched,
        board_switch,
    )
    refused = manypens(database, tmp_path, "--to", "draw_0005", "--yes")
    assert refused.returncode == 2, refused.stdout + refused.stderr
    assert refused.stdout.splitlines()[1:3] == [
        "Going back with the chain draw from revision draw_0006 to draw_0005 undoes:",
        "  draw_0006: deletes 2 open suggestions, 2 switches of the suggestion mode",
    ]
    assert refused.stderr == LOSS
    back = manypens(database, tmp_path, "--to", "draw_0005", "--yes", "--discard")
    assert back.returncode == 0, back.stdout + back.stderr
    found = versions(database)["tables"]
    assert "draw_suggestions" not in found
    assert "draw_board_settings" not in found
    assert "agents_suggest" not in columns(database, "draw_workspace_settings")
    again = manypens(database, tmp_path, "--to", "draw_0006")
    assert again.returncode == 0, again.stdout + again.stderr
    engine = make_engine(database)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM draw_suggestions")).scalar_one() == 0
            assert conn.execute(
                text("SELECT agents_suggest FROM draw_workspace_settings")
            ).scalars().all() == [False]
    finally:
        engine.dispose()


def test_going_back_over_data_the_earlier_revision_cannot_keep_is_refused(database, tmp_path):
    add(database, admin_link, oauth_client, oauth_connection)
    held = manypens(database, tmp_path, "--to", "core_0001", "--yes", "--discard")
    assert held.returncode == 2
    assert held.stderr == PROJECTS_NEED_AGENTS
    projects_before_agents(database, tmp_path)
    before = versions(database)
    for extra in ([], ["--yes"]):
        refused = manypens(database, tmp_path, "--to", "core_0001", *extra)
        assert refused.returncode == 2, refused.stdout + refused.stderr
        assert refused.stdout.splitlines()[1:7] == [
            "Going back with the chain core from revision core_0006 to core_0001 undoes:",
            "  core_0006: deletes nothing the earlier revision cannot keep",
            "  core_0005: deletes nothing the earlier revision cannot keep",
            "  core_0004: deletes nothing the earlier revision cannot keep",
            "  core_0003: deletes the mark of 1 unused password reset link created by an "
            "administrator",
            "  core_0002: deletes 1 OAuth connection, 1 registered OAuth client",
        ]
        assert refused.stderr == LOSS
        assert "Traceback" not in refused.stdout + refused.stderr
        assert versions(database) == before
    assert "by_admin" in columns(database, "password_resets")
    discarded = manypens(database, tmp_path, "--to", "core_0002", "--yes", "--discard")
    assert discarded.returncode == 0, discarded.stdout + discarded.stderr
    assert versions(database)["alembic_version"] == ["core_0002"]
    assert "by_admin" not in columns(database, "password_resets")
    assert "api_oauth_clients" in versions(database)["tables"]


def test_discard_alone_still_asks(database, tmp_path):
    add(database, admin_link)
    projects_before_agents(database, tmp_path)
    proc = manypens(database, tmp_path, "--to", "core_0002", "--discard")
    assert proc.returncode == 2
    assert proc.stderr == f"manypens migrate: {CONFIRM} Nothing changed.\n"
    assert versions(database)["alembic_version"] == ["core_0006"]


def test_without_a_terminal_and_without_yes_nothing_changes(database, tmp_path):
    proc = manypens(database, tmp_path, "--to", "draw_0001")
    assert proc.returncode == 2
    assert proc.stderr == f"manypens migrate: {CONFIRM} Nothing changed.\n"
    assert versions(database)["draw_alembic_version"] == ["draw_0006"]


@pytest.mark.parametrize(
    ("typed", "code", "revision"),
    [("draw", 0, "draw_0001"), ("core", 1, "draw_0006"), ("", 1, "draw_0006")],
)
def test_in_a_terminal_going_back_needs_the_name_of_the_chain(
    database, monkeypatch, capsys, typed, code, revision
):
    monkeypatch.setenv("MP_DATABASE_URL", database)
    monkeypatch.setenv("MP_SECRET_KEY", SECRET_KEY)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    asked = []

    def answer(prompt: str) -> str:
        asked.append(prompt)
        return typed

    monkeypatch.setattr("builtins.input", answer)
    assert cli.main(["migrate", "--to", "draw_0001"]) == code
    assert asked == ["Type the name of the chain (draw) to go back: "]
    assert versions(database)["draw_alembic_version"] == [revision]
    if code:
        assert capsys.readouterr().out.splitlines()[-1] == "Nothing changed."


def test_the_platform_goes_to_base_only_after_the_tools(database, tmp_path):
    refused = manypens(database, tmp_path, "--to", "base", "--chain", "core", "--yes", "--discard")
    assert refused.returncode == 2
    assert refused.stderr == (
        "manypens migrate: The tables of the tools refer to those of the platform: take the chain "
        "of draw, projects to base first. Nothing changed.\n"
    )
    projects = manypens(database, tmp_path, "--to", "base", "--chain", "projects", "--yes")
    assert projects.returncode == 0, projects.stdout + projects.stderr
    still = manypens(database, tmp_path, "--to", "base", "--chain", "core", "--yes")
    assert still.returncode == 2
    assert still.stderr == (
        "manypens migrate: The tables of the tools refer to those of the platform: take the chain "
        "of draw to base first. Nothing changed.\n"
    )
    draw = manypens(database, tmp_path, "--to", "base", "--chain", "draw", "--yes")
    assert draw.returncode == 0, draw.stdout + draw.stderr
    assert draw.stdout.splitlines()[1:8] == [
        "Going back with the chain draw from revision draw_0006 to base (none of its tables) "
        "undoes:",
        "  draw_0006: deletes nothing the earlier revision cannot keep",
        "  draw_0005: deletes nothing the earlier revision cannot keep",
        "  draw_0004: deletes nothing the earlier revision cannot keep",
        "  draw_0003: deletes nothing the earlier revision cannot keep",
        "  draw_0002: deletes nothing the earlier revision cannot keep",
        "  draw_0001: deletes nothing the earlier revision cannot keep",
    ]
    core = manypens(database, tmp_path, "--to", "base", "--chain", "core", "--yes")
    assert core.returncode == 0, core.stdout + core.stderr
    assert core.stdout.splitlines()[-1] == (
        "The database went back from revision core_0006 to no tables (base) (6 migrations undone)."
    )
    assert versions(database) == {
        "alembic_version": [],
        "draw_alembic_version": [],
        "projects_alembic_version": [],
        "tables": [],
    }
    forward = manypens(database, tmp_path)
    assert forward.returncode == 0, forward.stdout + forward.stderr
    assert versions(database)["alembic_version"] == ["core_0006"]


def test_every_account_and_board_is_named_before_the_start_revisions_go(database, tmp_path):
    add(database, board)
    draw = manypens(database, tmp_path, "--to", "base", "--chain", "draw", "--yes")
    assert draw.returncode == 2
    assert "  draw_0001: deletes 1 board" in draw.stdout.splitlines()
    assert draw.stderr == LOSS
    assert (
        manypens(
            database, tmp_path, "--to", "base", "--chain", "draw", "--yes", "--discard"
        ).returncode
        == 0
    )
    projects = manypens(database, tmp_path, "--to", "base", "--chain", "projects", "--yes")
    assert projects.returncode == 0, projects.stdout + projects.stderr
    core = manypens(database, tmp_path, "--to", "base", "--chain", "core", "--yes")
    assert core.returncode == 2
    assert "  core_0001: deletes 1 account, 1 workspace" in core.stdout.splitlines()


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (
            ["--to", "core_0009"],
            "No chain of migrations has the revision core_0009 (core: core_0001, "
            "core_0002, core_0003, core_0004, core_0005, core_0006; "
            "draw: draw_0001, draw_0002, draw_0003, draw_0004, draw_0005, draw_0006; "
            "projects: "
            "projects_0001, projects_0002, projects_0003, projects_0004, projects_0005, "
            "projects_0006, projects_0007, projects_0008, projects_0009, projects_0010, "
            "projects_0011, projects_0012, projects_0013, projects_0014, projects_0015, "
            "projects_0016)",
        ),
        (
            ["--to", "core_0001", "--chain", "draw"],
            "The chain draw has no revision core_0001 (revisions: draw_0001, draw_0002, "
            "draw_0003, draw_0004, draw_0005, draw_0006, or base)",
        ),
        (
            ["--to", "base"],
            "--to base needs --chain with the name of the chain whose tables go "
            "(chains: core, draw, projects)",
        ),
        (
            ["--to", "base", "--chain", "boards"],
            "There is no chain of migrations named boards (chains: core, draw, projects)",
        ),
        (["--chain", "draw"], "--chain, --yes, and --discard go with --to"),
        (["--yes"], "--chain, --yes, and --discard go with --to"),
    ],
)
def test_a_wrong_chain_or_revision_is_named(database, tmp_path, args, message):
    before = versions(database)
    proc = manypens(database, tmp_path, *args)
    assert proc.returncode == 2
    assert proc.stderr == f"manypens migrate: {message}\n"
    assert versions(database) == before


NOTES_LOSES = """

def downgrade_loses(connection):
    count = connection.execute(sa.text("SELECT COUNT(*) FROM notes_notes")).scalar_one()
    return [f"{count} notes"] if count else []
"""


def notes_site(tmp_path: Path, declared: bool) -> Path:
    """The notes of the tests as an installed extension; with `declared`, its start migration says
    what its downgrade deletes."""
    package = tmp_path / "packages" / "notes"
    package.parent.mkdir(parents=True)
    shutil.copytree(NOTES, package, ignore=shutil.ignore_patterns("__pycache__"))
    if declared:
        migration = package / "migrations" / "notes_0001.py"
        migration.write_text(migration.read_text() + NOTES_LOSES)
    return distribution(
        tmp_path / "site", "manypens-notes", {"tool.notes": "notes.tool:tool"}, [package]
    )


def test_a_migration_of_an_extension_that_does_not_say_what_it_deletes_is_not_undone(
    database, tmp_path
):
    site = str(notes_site(tmp_path, declared=False))
    assert manypens(database, tmp_path, PYTHONPATH=site).returncode == 0
    for extra in (["--yes"], ["--yes", "--discard"]):
        proc = manypens(
            database, tmp_path, "--to", "base", "--chain", "notes", *extra, PYTHONPATH=site
        )
        assert proc.returncode == 2, proc.stdout + proc.stderr
        assert "  notes_0001: does not say what its downgrade deletes" in proc.stdout.splitlines()
        assert proc.stderr == (
            "manypens migrate: Going back over notes_0001 is refused: what it would delete cannot "
            "be checked. Nothing changed. Restore a backup from before the update instead.\n"
        )
        assert versions(database)["notes_alembic_version"] == ["notes_0001"]


def test_an_extension_that_says_what_it_deletes_goes_back(database, tmp_path):
    site = str(notes_site(tmp_path, declared=True))
    assert manypens(database, tmp_path, PYTHONPATH=site).returncode == 0
    add(database)
    notes = Table(
        "notes_notes",
        MetaData(),
        Column("id", Uuid()),
        Column("workspace_id", Uuid()),
        Column("title", String(100)),
        Column("text", String(2000)),
    )
    engine = make_engine(database)
    try:
        with engine.begin() as conn:
            workspace = conn.execute(select(Workspace.id)).scalar_one()
            conn.execute(
                insert(notes).values(id=uuid.uuid4(), workspace_id=workspace, title="A", text="B")
            )
    finally:
        engine.dispose()
    args = ("--to", "base", "--chain", "notes", "--yes")
    refused = manypens(database, tmp_path, *args, PYTHONPATH=site)
    assert refused.returncode == 2, refused.stdout + refused.stderr
    assert "  notes_0001: deletes 1 notes" in refused.stdout.splitlines()
    assert refused.stderr == LOSS
    proc = manypens(database, tmp_path, *args, "--discard", PYTHONPATH=site)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert versions(database)["notes_alembic_version"] == []
    assert "notes_notes" not in versions(database)["tables"]


def test_a_chain_without_tables_and_a_revision_between_from_base(database, tmp_path):
    for args in (("--chain", "draw"), ("--chain", "projects"), ("--chain", "core")):
        assert manypens(database, tmp_path, "--to", "base", *args, "--yes").returncode == 0
    same = manypens(database, tmp_path, "--to", "base", "--chain", "draw")
    assert (
        same.stdout.splitlines()[-1] == "The chain draw is without tables already. Nothing changed."
    )
    between = manypens(database, tmp_path, "--to", "core_0002")
    assert between.returncode == 0, between.stdout + between.stderr
    assert between.stdout.splitlines()[-1] == (
        "The database went from no tables to revision core_0002 (2 migrations)."
    )
    assert versions(database)["alembic_version"] == ["core_0002"]


def test_a_tool_is_not_migrated_before_the_platform_has_tables(database, tmp_path):
    for args in (("--chain", "draw"), ("--chain", "projects"), ("--chain", "core")):
        assert manypens(database, tmp_path, "--to", "base", *args, "--yes").returncode == 0
    proc = manypens(database, tmp_path, "--to", "draw_0001")
    assert proc.returncode == 2
    assert proc.stderr == (
        "manypens migrate: The tables of the tool draw refer to those of the platform, which has "
        "none: migrate the platform first (manypens migrate). Nothing changed.\n"
    )
    assert versions(database)["tables"] == []


def test_the_platform_stays_while_a_tool_that_is_not_installed_has_tables(database, tmp_path):
    site = str(notes_site(tmp_path, declared=True))
    assert manypens(database, tmp_path, PYTHONPATH=site).returncode == 0
    for chain in ("draw", "projects"):
        assert (
            manypens(database, tmp_path, "--to", "base", "--chain", chain, "--yes").returncode == 0
        )
    proc = manypens(
        database, tmp_path, "--to", "base", "--chain", "core", "--yes"
    )  # without the notes
    assert proc.returncode == 2
    assert proc.stderr == (
        "manypens migrate: The tables of the tools refer to those of the platform: take the chain "
        "of notes to base first. Nothing changed.\n"
    )
    assert versions(database)["alembic_version"] == ["core_0006"]


BROKEN_DOWNGRADE = """

def downgrade():
    raise RuntimeError("broken downgrade")
"""
BROKEN_CHECK = """

def downgrade_loses(connection):
    raise ValueError("broken check")
"""


@pytest.mark.parametrize(
    ("added", "message"),
    [
        (
            NOTES_LOSES + BROKEN_DOWNGRADE,
            "The migrations of the tool notes failed (chain notes, version table "
            "notes_alembic_version, at revision notes_0001): RuntimeError: broken downgrade.",
        ),
        (
            BROKEN_CHECK,
            "The migration notes_0001 of the chain notes could not say what its downgrade deletes "
            "(ValueError: broken check). Nothing changed.",
        ),
    ],
    ids=["downgrade", "check"],
)
def test_a_failing_downgrade_or_check_changes_nothing_and_says_why(
    database, tmp_path, added, message
):
    site = str(notes_site(tmp_path, declared=False))
    migration = Path(site) / "notes" / "migrations" / "notes_0001.py"
    migration.write_text(migration.read_text() + added)
    assert manypens(database, tmp_path, PYTHONPATH=site).returncode == 0
    before = versions(database)
    proc = manypens(
        database, tmp_path, "--to", "base", "--chain", "notes", "--yes", PYTHONPATH=site
    )
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert proc.stderr == f"manypens migrate: {message}\n"
    assert "Traceback" not in proc.stdout + proc.stderr
    assert versions(database) == before


def agent_at_work(url: str) -> str:
    """An agent with instructions, a key that may act as it, and an entry of the action log of a
    call as the agent; returns the ID of the key."""
    engine = make_engine(url)
    try:
        with Session(engine) as db, db.begin():
            account = Account(email=f"{uuid.uuid4().hex}@example.test", name="Anna")
            workspace = Workspace(name="Team")
            db.add_all([account, workspace])
            db.flush()
            key = oauth_connection(account, workspace)
            agent = Agent(
                workspace_id=workspace.id,
                handle="writer",
                name="Writer",
                color="#336699",
                role="editor",
                created_by_kind="account",
                created_by_id=str(account.id),
            )
            db.add_all([key, agent])
            db.flush()
            db.add_all(
                [
                    AgentInstruction(
                        agent_id=agent.id,
                        version=1,
                        text="Write.",
                        author_kind="account",
                        author_id=str(account.id),
                        author_name="Anna",
                    ),
                    AgentKey(key_id=key.id, agent_id=agent.id),
                    AgentAction(
                        workspace_id=workspace.id,
                        actor_kind="agent",
                        actor_id=str(agent.id),
                        key_id=key.id,
                        key_name=key.name,
                        key_prefix=key.prefix,
                        tool="draw",
                        action="draw_list_boards",
                        result="ok",
                        agent_id=agent.id,
                        agent_name=agent.name,
                    ),
                ]
            )
            return str(key.id)
    finally:
        engine.dispose()


def test_the_agents_go_back_only_with_discard_and_their_entries_stay_with_the_key(
    database, tmp_path
):
    key_id = agent_at_work(database)
    projects_before_agents(database, tmp_path)
    refused = manypens(database, tmp_path, "--to", "core_0003", "--yes")
    assert refused.returncode == 2, refused.stdout + refused.stderr
    assert refused.stdout.splitlines()[1:5] == [
        "Going back with the chain core from revision core_0006 to core_0003 undoes:",
        "  core_0006: deletes nothing the earlier revision cannot keep",
        "  core_0005: deletes nothing the earlier revision cannot keep",
        "  core_0004: deletes 1 agent, 1 version of the instructions of an agent, 1 agent an "
        "access key or OAuth connection may act as, 1 entry of the action log that loses its agent",
    ]
    assert refused.stderr == LOSS
    assert versions(database)["alembic_version"] == ["core_0006"]
    done = manypens(database, tmp_path, "--to", "core_0003", "--yes", "--discard")
    assert done.returncode == 0, done.stdout + done.stderr
    assert versions(database)["alembic_version"] == ["core_0003"]
    assert not {"agents", "agent_instructions", "agent_keys", "agent_sessions"} & set(
        versions(database)["tables"]
    )
    assert "agents_all" not in columns(database, "api_keys")
    assert not {"agent_id", "agent_name"} & columns(database, "agent_actions")
    engine = make_engine(database)
    try:
        with engine.connect() as conn:
            entry = conn.execute(text("SELECT actor_kind, actor_id FROM agent_actions")).one()
    finally:
        engine.dispose()
    assert tuple(entry) == ("key", key_id)  # the call is kept as one of the key
    again = manypens(database, tmp_path)
    assert again.returncode == 0, again.stdout + again.stderr
    assert versions(database)["alembic_version"] == ["core_0006"]


NOTES_NEED_AGENTS = """

requires_core = "core_0004"
"""


def test_a_migration_of_a_tool_holds_the_platform_at_the_revision_it_needs(database, tmp_path):
    site = notes_site(tmp_path, declared=True)
    migration = site / "notes" / "migrations" / "notes_0001.py"  # the copy that is installed
    migration.write_text(migration.read_text() + NOTES_NEED_AGENTS)
    env = {"PYTHONPATH": str(site)}
    assert manypens(database, tmp_path, **env).returncode == 0
    assert versions(database)["notes_alembic_version"] == ["notes_0001"]
    projects_before_agents(database, tmp_path)
    below = manypens(database, tmp_path, "--to", "core_0003", "--yes", "--discard", **env)
    assert below.returncode == 2
    assert below.stderr == (
        "manypens migrate: The migration notes_0001 of the tool notes needs the revision core_0004 "
        "of the platform: take the chain notes back to base first (manypens migrate --chain notes "
        "--to base). Nothing changed.\n"
    )
    assert versions(database)["alembic_version"] == ["core_0006"]
    notes = manypens(database, tmp_path, "--to", "base", "--chain", "notes", "--yes", **env)
    assert notes.returncode == 0, notes.stdout + notes.stderr
    core = manypens(database, tmp_path, "--to", "core_0003", "--yes", **env)
    assert core.returncode == 0, core.stdout + core.stderr
    early = manypens(database, tmp_path, "--to", "notes_0001", **env)
    assert early.returncode == 2
    assert early.stderr == (
        "manypens migrate: The migration notes_0001 of the tool notes needs the revision core_0004 "
        "of the platform, which is at revision core_0003: migrate the platform first (manypens "
        "migrate). Nothing changed.\n"
    )
    assert versions(database)["notes_alembic_version"] == []
    everything = manypens(database, tmp_path, **env)  # the platform first, then the notes
    assert everything.returncode == 0, everything.stdout + everything.stderr
    assert versions(database)["alembic_version"] == ["core_0006"]
    assert versions(database)["notes_alembic_version"] == ["notes_0001"]
