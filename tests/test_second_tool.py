"""A further tool docks onto the platform through the registry alone: the notes of the tests
(tests/tools/notes), installed next to the whiteboard and ManyPens Projects the way a package is,
through the metadata of a distribution with the entry point `tool.notes` on PYTHONPATH of
`manypens serve`.

- Its chain of migrations runs after those of the platform and the whiteboard, before that of
  Projects (the tools in the order of their names), and creates its table
  (with its own version table), and its models match its migration (`alembic check` of the chain).
- Its API route answers with the permissions of the platform: members read, viewers may not add, and
  for anyone else the workspace does not exist (404), as with the boards.
- Its MCP tool is listed between the board tools and those of Projects and runs with the same
  access key; a note of another workspace is not found, as a board of another workspace; the action
  log names its target, and a call that fails before it runs is recorded with the tool of its name.
- Its part of the answers of the platform comes after that of the whiteboard and before that of
  Projects; its instructions follow those of the whiteboard and precede those of Projects.
- Its search source makes its notes searchable in the workspace, in the web interface and over MCP,
  without a change of the platform.
- The whiteboard works unchanged next to it (boards over REST, board tools over MCP).
"""

from __future__ import annotations

import json
import re
import secrets
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from conftest import (
    ADMIN_PASSWORD,
    _db_url,
    _free_port,
    api_client,
    cli_environment,
    create_named_database,
    drop_named_database,
    start_serve,
    stop_serve,
)
from leftovers import database_name
from mcp_client import Agent, text_of
from sqlalchemy import inspect, text
from tool_site import NOTES, distribution

from manypens.core.agent_tools import INSTRUCTIONS as AGENT_INSTRUCTIONS
from manypens.core.db import make_engine
from manypens.core.search_tools import INSTRUCTIONS as SEARCH_INSTRUCTIONS
from manypens.draw.mcp_tools import INSTRUCTIONS as BOARD_INSTRUCTIONS
from manypens.projects.mcp_tools import INSTRUCTIONS as PROJECTS_INSTRUCTIONS

ROOT = Path(__file__).resolve().parents[1]
SECRET_KEY = "k" * 10 + "Random-1234567890-abcdefghijklmnop"
# The MCP tools of the platform, before those of every tool
AGENT_TOOLS = ["agent_list", "agent_start", "agent_create", "agent_update"]
BOARD_TOOLS = [
    "draw_get_guide",
    "draw_list_boards",
    "draw_read_board",
    "draw_create_elements",
    "draw_update_elements",
    "draw_delete_elements",
    "draw_create_mermaid",
    "draw_render_png",
    "draw_create_board",
    "draw_rename_board",
    "draw_copy_board",
    "draw_move_board",
    "draw_upload_image",
    "draw_list_tabs",
    "draw_create_tab",
    "draw_rename_tab",
    "draw_delete_tab",
    "draw_create_read_link",
    "draw_list_read_links",
    "draw_revoke_read_link",
    "draw_list_suggestions",
    "draw_withdraw_suggestion",
]
PROJECTS_TOOLS = [
    "projects_start",
    "projects_context",
    "projects_report",
    "projects_ask",
    "projects_focus",
    "projects_poll",
    "projects_ack",
    "projects_get",
    "projects_overview",
    "projects_read",
    "projects_send",
    "projects_create_mission",
    "projects_create_task",
    "projects_update_mission",
    "projects_update_task",
    "projects_move_task",
    "projects_assign",
    "projects_release",
    "projects_start_prompt",
    "projects_withdraw",
    "projects_set_state",
    "projects_inbox",
    "projects_answer",
    "projects_escalate",
]
TOOLS = [*AGENT_TOOLS, "search", *BOARD_TOOLS, "notes_read_note", *PROJECTS_TOOLS]


@dataclass
class Server:
    url: str
    database_url: str
    env: dict[str, str]
    log: Path


@pytest.fixture
def server(tmp_path) -> Iterator[Server]:
    """`manypens serve` with the whiteboard, the notes, and Projects, without a mail server
    (invitation links come with the answer), on an empty database of the kind of the test run."""
    site = distribution(
        tmp_path / "site", "manypens-notes", {"tool.notes": "notes.tool:tool"}, [NOTES]
    )
    name = database_name("test", secrets.token_hex(4))
    create_named_database(name)
    url = _db_url(name)
    port = _free_port()
    env = {
        **cli_environment(tmp_path / "home"),
        "PYTHONPATH": str(site),
        "MP_SECRET_KEY": SECRET_KEY,
        "MP_DATABASE_URL": url,
        "MP_SMTP_HOST": "",
    }
    log = tmp_path / "serve.log"
    proc, base = start_serve(
        ["--data-dir", str(tmp_path / "data"), "--port", str(port)], env, log, port
    )
    try:
        assert proc.poll() is None, log.read_text()[-3000:]
        yield Server(base, url, env, log)
    finally:
        stop_serve(proc)
        drop_named_database(name)


def signed_in(base: str, email: str) -> httpx.Client:
    client = api_client(base)
    r = client.post("/api/auth/login", json={"email": email, "password": ADMIN_PASSWORD})
    assert r.status_code == 200, r.text
    return client


def account(admin: httpx.Client, base: str, name: str) -> httpx.Client:
    """A new account through an invitation (the link comes with the answer), signed in."""
    email = f"{name.lower()}@example.test"
    link = admin.post("/api/admin/invitations", json={"email": email}).json()["link"]
    token = re.search(r"#token=([A-Za-z0-9_-]+)", link).group(1)
    guest = api_client(base)
    r = guest.post(
        "/api/auth/register", json={"token": token, "name": name, "password": ADMIN_PASSWORD}
    )
    assert r.status_code == 200, r.text
    guest.close()
    return signed_in(base, email)


def searched(client: httpx.Client, workspace: str, query: str, wait: bool = True) -> list[dict]:
    """The hits of a search in the workspace; with `wait`, once there are any (the index takes in
    a change shortly after it is stored), at most 10 s."""
    deadline = time.monotonic() + 10
    while True:
        r = client.get(f"/api/workspaces/{workspace}/search", params={"q": query})
        assert r.status_code == 200, r.text
        hits = r.json()["hits"]
        if hits or not wait or time.monotonic() > deadline:
            return hits
        time.sleep(0.1)


def tables(url: str) -> dict[str, list[str]]:
    engine = make_engine(url)
    try:
        with engine.connect() as conn:
            names = sorted(set(inspect(conn).get_table_names()) - {"sqlite_sequence"})
            return {
                n: conn.execute(text(f"SELECT version_num FROM {n}")).scalars().all()
                if n.endswith("alembic_version")
                else []
                for n in names
            }
    finally:
        engine.dispose()


CHECK = """
from alembic import command
from manypens.core.config import Settings
from manypens.core.migrate import alembic_config, chains
settings = Settings(database_url=__import__("sys").argv[1], secret_key="k" * 64)
print([c.name for c in chains()])
for chain in chains():
    command.check(alembic_config(settings, chain))
"""

APPLICATION = """
import asyncio, json
from manypens.app import create_app
from manypens.core.config import Settings
app = create_app(Settings(database_url=__import__("sys").argv[1], secret_key="k" * 64),
                 announce_setup_key=False)
tools = asyncio.run(app.state.mcp.list_tools())
print(json.dumps({"instructions": app.state.mcp.instructions, "tools": [t.name for t in tools],
                  "interfaces": [[t.name, t.interface.path, t.interface.entry]
                                 for t in app.state.registry.tools]}))
"""


def python(code: str, server: Server) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", code, server.database_url],
        cwd=ROOT,
        env=server.env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_a_second_tool_docks_onto_the_platform_through_the_registry(server):
    log = server.log.read_text()
    assert "manypens: The database was migrated from a new database to revision core_0006" in log
    assert "manypens: The tables of the tool draw were created at revision draw_0006" in log
    assert "manypens: The tables of the tool notes were created at revision notes_0001" in log
    assert "manypens: The tables of the tool projects were created at revision projects_0016" in log
    assert (
        log.index("tool draw were created")
        < log.index("tool notes were created")
        < log.index("tool projects were created")
    )
    found = tables(server.database_url)
    assert found["alembic_version"] == ["core_0006"]
    assert found["draw_alembic_version"] == ["draw_0006"]
    assert found["notes_alembic_version"] == ["notes_0001"]
    assert found["projects_alembic_version"] == ["projects_0016"]
    assert {"notes_notes", "draw_boards", "projects_projects", "accounts"} <= set(found)
    check = python(CHECK, server)
    assert check.returncode == 0, check.stderr[-3000:]
    assert check.stdout.splitlines()[0] == "['core', 'draw', 'notes', 'projects']"

    built = python(APPLICATION, server)
    assert built.returncode == 0, built.stderr[-3000:]
    application = json.loads(built.stdout.splitlines()[-1])
    notes_instructions = (
        "Notes: notes_read_note gives the title and the text of a note of the same workspace."
    )
    assert application["instructions"] == "\n\n".join(
        [
            AGENT_INSTRUCTIONS,
            SEARCH_INSTRUCTIONS,
            BOARD_INSTRUCTIONS,
            notes_instructions,
            PROJECTS_INSTRUCTIONS,
        ]
    )
    assert application["tools"] == TOOLS
    assert application["interfaces"] == [
        ["draw", "/draw", "static/draw.js"],
        ["notes", "/notes", "web/index.js"],
        ["projects", "/projects", "static/projects.js"],
    ]

    key = re.search(r"Setup key[^:]*: (\S+)", log).group(1)
    admin = api_client(server.url)
    r = admin.post(
        "/api/setup",
        json={
            "setupKey": key,
            "email": "admin@example.test",
            "name": "Ada",
            "password": ADMIN_PASSWORD,
        },
    )
    assert r.status_code == 200, r.text
    ws = admin.post("/api/workspaces", json={"name": "Team"}).json()["id"]
    other = admin.post("/api/workspaces", json={"name": "Other"}).json()["id"]
    board = admin.post(f"/api/workspaces/{ws}/boards", json={"name": "Plan"}).json()
    note = admin.post(f"/api/workspaces/{ws}/notes", json={"title": "Agenda", "text": "1. Coffee"})
    assert note.status_code == 201, note.text
    note = note.json()
    foreign = admin.post(f"/api/workspaces/{other}/notes", json={"title": "Secret"}).json()

    # The answers of the platform: the boards and their folders, then the notes and the projects.
    workspace = admin.get(f"/api/workspaces/{ws}").json()
    keys = ["id", "name", "role", "members", "boards", "folders", "notes", "projects"]
    assert list(workspace) == keys
    assert [b["name"] for b in workspace["boards"]] == ["Plan"]
    assert workspace["notes"] == [{"id": note["id"], "title": "Agenda"}]
    assert workspace["projects"] == []
    listed = {w["name"]: w for w in admin.get("/api/admin/workspaces").json()["workspaces"]}
    assert list(listed["Team"]) == [
        "id",
        "name",
        "createdAt",
        "boardCount",
        "noteCount",
        "projectCount",
        "counts",
        "members",
    ]
    counts = ("boardCount", "noteCount", "projectCount")
    assert tuple(listed["Team"][c] for c in counts) == (1, 1, 0)
    assert tuple(listed["Other"][c] for c in counts) == (0, 1, 0)
    # The same per tool, with its name and display name, in the order of the tools
    per_tool = [(c["tool"], c["title"]["en"], c["count"]) for c in listed["Team"]["counts"]]
    assert [(tool, count) for tool, _, count in per_tool] == [
        ("draw", 1),
        ("notes", 1),
        ("projects", 0),
    ]
    assert per_tool[0][1] == "Draw"

    # The permissions of the platform, as for the boards.
    ben = account(admin, server.url, "Ben")
    for path in (f"/api/workspaces/{ws}/notes", f"/api/workspaces/{ws}"):
        assert ben.get(path).status_code == 404, path
    assert ben.post(f"/api/workspaces/{ws}/notes", json={"title": "Mine"}).status_code == 404
    assert ben.post(f"/api/workspaces/{ws}/boards", json={"name": "Mine"}).status_code == 404
    added = admin.post(
        f"/api/workspaces/{ws}/members", json={"email": "ben@example.test", "role": "viewer"}
    )
    assert added.status_code == 201, added.text
    assert ben.get(f"/api/workspaces/{ws}/notes").json()["notes"][0]["title"] == "Agenda"
    assert ben.post(f"/api/workspaces/{ws}/notes", json={"title": "Mine"}).status_code == 403
    assert ben.post(f"/api/workspaces/{ws}/boards", json={"name": "Mine"}).status_code == 403
    assert httpx.get(f"{server.url}/api/workspaces/{ws}/notes").status_code == 401

    # One access key for the tools of both tools.
    created = admin.post(
        f"/api/workspaces/{ws}/keys", json={"name": "Bot", "role": "editor", "expiresInDays": 1}
    )
    assert created.status_code == 201, created.text
    agent = Agent(server.url, created.json()["key"])
    assert agent.tools() == TOOLS
    read = agent.call("notes_read_note", {"note_id": note["id"]})
    assert not read.is_error, text_of(read)
    assert read.structured_content == {"id": note["id"], "title": "Agenda", "text": "1. Coffee"}
    hidden = agent.call("notes_read_note", {"note_id": foreign["id"]})
    assert hidden.is_error
    assert text_of(hidden) == f"Note {foreign['id']} not found"
    other_board = admin.post(f"/api/workspaces/{other}/boards", json={"name": "Hidden"}).json()
    assert text_of(agent.call("draw_read_board", {"board_id": other_board["id"]})) == (
        f"Board {other_board['id']} not found"
    )
    unknown = agent.call("forget_note", {"note_id": note["id"]})
    assert unknown.is_error
    # Calls that fail before they run (invalid arguments) belong to the tool of their name: no
    # target, although the argument of the other tool's target is given.
    assert agent.call("notes_read_note", {"board_id": board["id"]}).is_error
    assert agent.call("draw_read_board", {"note_id": note["id"]}).is_error

    # The whiteboard next to it, unchanged.
    boards = agent.call("draw_list_boards")
    assert not boards.is_error
    assert boards.structured_content["boards"][0]["name"] == "Plan"
    drawn = agent.call(
        "draw_create_elements",
        {
            "board_id": board["id"],
            "elements": [{"type": "rectangle", "x": 0, "y": 0, "width": 10, "height": 10}],
        },
    )
    assert not drawn.is_error, text_of(drawn)
    assert len(drawn.structured_content["ids"]) == 1
    assert admin.get(f"/api/boards/{board['id']}").json()["name"] == "Plan"
    exported = admin.get(f"/api/boards/{board['id']}/export").json()
    assert [e["type"] for e in exported["elements"]] == ["rectangle"]

    # Its notes are found in the search of the workspace, through its search source alone: by the
    # members in the web interface and by the access key over MCP, never those of another
    # workspace.
    hits = searched(admin, ws, "coffee")
    assert [(h["app"], h["kind"], h["title"], h["excerpt"]) for h in hits] == [
        ("notes", "note", "Agenda", "1. Coffee")
    ]
    assert hits[0]["ref"] == {"note": {"id": note["id"], "name": "Agenda"}}
    assert hits[0]["path"] == f"/notes/w/{ws}"
    assert [h["title"] for h in searched(ben, ws, "agenda")] == ["Agenda"]
    assert [h["title"] for h in searched(admin, other, "secret")] == ["Secret"]
    assert searched(admin, ws, "secret", wait=False) == []
    assert ben.get(f"/api/workspaces/{other}/search", params={"q": "secret"}).status_code == 404
    apps = admin.get(f"/api/workspaces/{ws}/search", params={"q": "agenda"}).json()["apps"]
    assert list(apps) == ["draw", "notes", "projects"]
    assert apps["notes"] == {
        "title": {"en": "Notes", "de": "Notizen"},
        "kinds": {"note": {"en": "Note"}},
    }
    found = agent.call("search", {"query": "agenda", "app": "notes"})
    assert not found.is_error, text_of(found)
    assert [(h["app"], h["title"]) for h in found.structured_content["hits"]] == [
        ("notes", "Agenda")
    ]
    assert agent.call("search", {"query": "secret"}).structured_content["hits"] == []

    # The action log names the target of each call, as the tool of the call finds it.
    actions = admin.get(f"/api/workspaces/{ws}/agent-log").json()["actions"]
    entries = [
        (a["action"], a["result"], a["targetId"], a["targetName"]) for a in reversed(actions)
    ]
    assert entries == [
        ("notes_read_note", "ok", note["id"], "Agenda"),
        ("notes_read_note", "not_found", foreign["id"], None),
        ("draw_read_board", "not_found", other_board["id"], None),
        ("forget_note", "not_found", note["id"], "Agenda"),
        ("notes_read_note", "invalid", None, None),
        ("draw_read_board", "invalid", None, None),
        ("draw_list_boards", "ok", None, None),
        ("draw_create_elements", "ok", board["id"], "Plan"),
        ("search", "ok", None, None),
        ("search", "ok", None, None),
    ]
    assert "Traceback" not in server.log.read_text()
