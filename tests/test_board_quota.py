"""The quota draw.boards (the number of boards in a workspace) and the source of a copy in the event
draw.board.created.

With a quota policy that sets a limit (the stand-in `quota.tight` of tests/providers/standin with
STANDIN_BOARDS), every place that creates a board stops at it, in the same form as the other
quotas and with the message of the policy: the web interface (POST .../boards), the import as a new
board (POST .../boards/import), a Mermaid diagram as a new board (POST .../boards/mermaid), the
copy of a board (POST /api/boards/{id}/copy), and the MCP tools draw_create_board, draw_copy_board,
and draw_create_mermaid. The check
is made under the lock of the workspace, in the transaction that creates the board, so boards
created at the same time cannot pass the limit together. Without a limit (the built-in policy)
nothing changes.

draw.board.created has the optional field copied_from, the ID of the original, only for a copy.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import ADMIN_PASSWORD, Instance, _instance, api_client
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mcp_client import Agent, text_of
from sqlalchemy.orm import Session as DbSession
from tool_site import STANDIN, STANDIN_ENTRY_POINTS, distribution, recorded, standin_in_process

from manypens.core import auth
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.quotas import Limit
from manypens.draw import boards
from manypens.draw.mcp_tools import BoardTools
from manypens.draw.models import Board
from manypens.main import create_app

LIMIT = 2
MESSAGE = "This plan has room for a few boards per workspace."
REFUSED = {"code": "too_many_boards", "limit": LIMIT, "message": MESSAGE}
ADMIN = "admin@example.test"
SMALL = {"format": "manypens-board/v1", "name": "Imported", "elements": []}
DIAGRAM = "flowchart LR\n  A[Start] --> B[End]\n"


@dataclass
class Site:
    instance: Instance
    admin: httpx.Client
    admin_id: str
    events: Path
    quotas: Path

    @property
    def url(self) -> str:
        return self.instance.url

    def workspace(self) -> str:
        r = self.admin.post("/api/workspaces", json={"name": f"Team {uuid.uuid4().hex[:6]}"})
        r.raise_for_status()
        return r.json()["id"]

    def create(self, ws: str, name: str) -> httpx.Response:
        return self.admin.post(f"/api/workspaces/{ws}/boards", json={"name": name})

    def boards(self, ws: str) -> dict[str, str]:
        r = self.admin.get(f"/api/workspaces/{ws}")
        r.raise_for_status()
        return {b["id"]: b["name"] for b in r.json()["boards"]}

    def agent(self, ws: str) -> Agent:
        """A new editor key: the stand-in policy allows three tool calls a minute per key."""
        body = {"name": "Agent", "role": "editor", "expiresInDays": 1}
        r = self.admin.post(f"/api/workspaces/{ws}/keys", json=body)
        r.raise_for_status()
        return Agent(self.url, r.json()["key"])

    def created(self, ws: str, at_least: int = 0) -> list[dict]:
        """The data of the events draw.board.created of the workspace, once at least `at_least`
        of them are written."""

        def of_ws(events: list[dict]) -> list[dict]:
            return [
                e["data"]
                for e in events
                if e["name"] == "draw.board.created" and e["data"]["workspace_id"] == ws
            ]

        return of_ws(recorded(self.events, lambda events: len(of_ws(events)) >= at_least))

    def asked(self, ws: str) -> list[tuple[Any, ...]]:
        """The questions for draw.boards in the workspace: (built-in value, account)."""
        lines = self.quotas.read_text(encoding="utf-8").splitlines()
        found = [json.loads(line) for line in lines]
        return [
            (q["limit"], q["account_id"])
            for q in found
            if q["name"] == "draw.boards" and q["workspace_id"] == ws
        ]

    def log(self, ws: str) -> list[dict]:
        r = self.admin.get(f"/api/workspaces/{ws}/agent-log")
        r.raise_for_status()
        return r.json()["actions"]


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    tmp = tmp_path_factory.mktemp("boardquota")
    site_dir = distribution(tmp / "site", "manypens-standin", STANDIN_ENTRY_POINTS, [STANDIN])
    events, quotas = tmp / "events.jsonl", tmp / "quotas.jsonl"
    for path in (events, quotas):
        path.touch()
    env = {
        "PYTHONPATH": os.pathsep.join(
            p for p in (str(site_dir), os.environ.get("PYTHONPATH")) if p
        ),
        "MP_DATA_DIR": str(tmp / "data"),
        "MP_SMTP_HOST": "",
        "MP_QUOTA": "tight",
        "MP_EVENTS": "recorder",
        "MP_API_RATE_LIMIT": "100000",
        "STANDIN_BOARDS": str(LIMIT),
        "STANDIN_EVENTS": str(events),
        "STANDIN_QUOTAS": str(quotas),
    }
    for instance in _instance(tmp, env):
        admin = api_client(instance.url)
        setup = {
            "setupKey": instance.setup_key,
            "email": ADMIN,
            "name": "Ada Admin",
            "password": ADMIN_PASSWORD,
        }
        r = admin.post("/api/setup", json=setup)
        r.raise_for_status()
        yield Site(instance, admin, r.json()["account"]["id"], events, quotas)
        admin.close()


def full(site: Site) -> tuple[str, list[str]]:
    """A workspace with as many boards as the limit allows."""
    ws = site.workspace()
    made = []
    for n in range(LIMIT):
        r = site.create(ws, f"Board {n}")
        assert r.status_code == 201, r.text
        made.append(r.json()["id"])
    return ws, made


# --- The web interface and the import as a new board ------------------------------------------


def test_the_web_interface_creates_boards_up_to_the_limit(site: Site) -> None:
    ws, made = full(site)
    r = site.create(ws, "One too many")
    assert (r.status_code, r.json()) == (409, {"detail": REFUSED})
    assert sorted(site.boards(ws)) == sorted(made)
    assert [e["board"]["name"] for e in site.created(ws, 2)] == ["Board 0", "Board 1"]
    # The policy was asked with the workspace and the account, with the built-in value
    assert site.asked(ws) == [(boards.UNLIMITED_BOARDS, site.admin_id)] * (LIMIT + 1)

    # The limit is per workspace
    other = site.workspace()
    assert site.create(other, "Elsewhere").status_code == 201
    # A deleted board makes room again
    assert site.admin.delete(f"/api/boards/{made[0]}").is_success
    again = site.create(ws, "Again")
    assert again.status_code == 201, again.text
    assert site.create(ws, "Too many again").status_code == 409


def test_an_import_as_a_new_board_stops_at_the_limit(site: Site) -> None:
    ws = site.workspace()
    r = site.admin.post(f"/api/workspaces/{ws}/boards/import", json=SMALL)
    assert r.status_code == 201, r.text
    assert site.create(ws, "Second").status_code == 201
    r = site.admin.post(f"/api/workspaces/{ws}/boards/import", json=SMALL)
    assert (r.status_code, r.json()) == (409, {"detail": REFUSED})
    # Before the file is read: a file that is no board gets the same answer
    r = site.admin.post(
        f"/api/workspaces/{ws}/boards/import",
        content=b"not a board",
        headers={"Content-Type": "application/json"},
    )
    assert (r.status_code, r.json()) == (409, {"detail": REFUSED})
    assert sorted(site.boards(ws).values()) == ["Imported", "Second"]
    created = site.created(ws, 2)
    assert [e["board"]["name"] for e in created] == ["Imported", "Second"]
    assert all("copied_from" not in e for e in created)


def test_the_web_interface_copies_a_board_up_to_the_limit_and_names_the_original(
    site: Site,
) -> None:
    ws = site.workspace()
    original = site.create(ws, "Original").json()["id"]
    copy = site.admin.post(f"/api/boards/{original}/copy", json={"name": "Copy"})
    assert copy.status_code == 201, copy.text
    copy_id = copy.json()["id"]
    refused = site.admin.post(f"/api/boards/{original}/copy", json={"name": "Copy 2"})
    assert (refused.status_code, refused.json()) == (409, {"detail": REFUSED})
    assert site.boards(ws) == {original: "Original", copy_id: "Copy"}
    created = {e["board"]["id"]: e for e in site.created(ws, 2)}
    assert set(created) == {original, copy_id}
    assert "copied_from" not in created[original]
    assert created[copy_id]["copied_from"] == original
    # The policy was asked for the workspace and the account that copies
    assert set(site.asked(ws)) == {(boards.UNLIMITED_BOARDS, site.admin_id)}


def test_a_mermaid_diagram_as_a_new_board_stops_at_the_limit(site: Site) -> None:
    ws = site.workspace()
    r = site.admin.post(f"/api/workspaces/{ws}/boards/mermaid?name=Diagram", content=DIAGRAM)
    assert r.status_code == 201, r.text
    assert site.create(ws, "Second").status_code == 201
    r = site.admin.post(f"/api/workspaces/{ws}/boards/mermaid?name=Third", content=DIAGRAM)
    assert (r.status_code, r.json()) == (409, {"detail": REFUSED})
    # Before the text is read: a text that is no diagram gets the same answer
    r = site.admin.post(f"/api/workspaces/{ws}/boards/mermaid", content="pie title Pets")
    assert (r.status_code, r.json()) == (409, {"detail": REFUSED})
    assert sorted(site.boards(ws).values()) == ["Diagram", "Second"]


# --- MCP ---------------------------------------------------------------------------------------


def test_draw_create_board_stops_at_the_limit_with_the_message_of_the_policy(site: Site) -> None:
    ws = site.workspace()
    agent = site.agent(ws)
    first = agent.call("draw_create_board", {"name": "First"})
    assert not first.is_error, text_of(first)
    assert site.create(ws, "Second").status_code == 201
    refused = agent.call("draw_create_board", {"name": "Third"})
    assert refused.is_error
    assert text_of(refused) == MESSAGE
    assert sorted(site.boards(ws).values()) == ["First", "Second"]
    logged = [(a["action"], a["result"]) for a in site.log(ws)]
    assert logged == [("draw_create_board", "invalid"), ("draw_create_board", "ok")]
    created = site.created(ws, 2)
    assert [e["board"]["name"] for e in created] == ["First", "Second"]
    assert all("copied_from" not in e for e in created)
    # Asked for the workspace of the key, which is no account
    assert site.asked(ws)[0] == (boards.UNLIMITED_BOARDS, None)


def test_draw_copy_board_stops_at_the_limit_and_names_the_original(site: Site) -> None:
    ws = site.workspace()
    original = site.create(ws, "Original").json()["id"]
    agent = site.agent(ws)
    copy = agent.call("draw_copy_board", {"board_id": original, "name": "Copy"})
    assert not copy.is_error, text_of(copy)
    copy_id = copy.structured_content["id"]
    refused = agent.call("draw_copy_board", {"board_id": original, "name": "Copy 2"})
    assert refused.is_error
    assert text_of(refused) == MESSAGE
    assert site.boards(ws) == {original: "Original", copy_id: "Copy"}
    logged = [(a["action"], a["result"]) for a in site.log(ws)]
    assert logged == [("draw_copy_board", "invalid"), ("draw_copy_board", "ok")]
    # Only the copy names its original
    created = {e["board"]["id"]: e for e in site.created(ws, 2)}
    assert set(created) == {original, copy_id}
    assert "copied_from" not in created[original]
    assert created[copy_id]["copied_from"] == original


def test_draw_create_mermaid_stops_at_the_limit_and_still_draws_into_a_board(site: Site) -> None:
    ws = site.workspace()
    agent = site.agent(ws)
    first = agent.call("draw_create_mermaid", {"mermaid": DIAGRAM, "name": "First"})
    assert not first.is_error, text_of(first)
    assert site.create(ws, "Second").status_code == 201
    refused = agent.call("draw_create_mermaid", {"mermaid": DIAGRAM, "name": "Third"})
    assert refused.is_error
    assert text_of(refused) == MESSAGE
    assert sorted(site.boards(ws).values()) == ["First", "Second"]
    # Into an existing board the limit does not apply: no board is created
    into = agent.call(
        "draw_create_mermaid",
        {"mermaid": DIAGRAM, "board_id": first.structured_content["board"]["id"]},
    )
    assert not into.is_error, text_of(into)
    logged = [(a["action"], a["result"]) for a in site.log(ws)]
    # Newest first
    assert logged == [
        ("draw_create_mermaid", "ok"),
        ("draw_create_mermaid", "invalid"),
        ("draw_create_mermaid", "ok"),
    ]
    assert [e["board"]["name"] for e in site.created(ws, 2)] == ["First", "Second"]


def test_the_mcp_tools_have_a_text_of_their_own_without_a_message() -> None:
    denied = BoardTools._too_many_boards(Limit(2))
    assert denied.result == "invalid"
    assert str(denied) == (
        "The workspace has 2 boards, the most it may have; no board was created. Nothing changed."
    )
    assert str(BoardTools._too_many_boards(Limit(1))).startswith("The workspace has 1 board,")
    assert str(BoardTools._too_many_boards(Limit(2, "Policy says no."))) == "Policy says no."


# --- At the same time --------------------------------------------------------------------------


def test_a_second_creation_waits_for_the_first_and_then_counts_its_board(site: Site) -> None:
    ws = uuid.UUID(site.workspace())
    one = Limit(1)
    engine = make_engine(site.instance.database_url)
    try:
        first = DbSession(engine)
        boards.make_room(first, ws, one)  # holds the lock of the workspace until the commit
        outcome: list[str] = []

        def second() -> None:
            with DbSession(engine) as db:
                try:
                    boards.make_room(db, ws, one)
                    outcome.append("room")
                except boards.TooManyBoards:
                    outcome.append("too many")
                db.rollback()

        thread = threading.Thread(target=second)
        thread.start()
        thread.join(1.5)
        assert thread.is_alive(), outcome  # it waits for the first one
        first.add(Board(workspace_id=ws, name="First", created_by=None))
        first.commit()
        first.close()
        thread.join(10)
        assert not thread.is_alive()
        assert outcome == ["too many"]
    finally:
        engine.dispose()


PLACES = [
    "web interface",
    "import",
    "mermaid",
    "copy",
    "draw_create_board",
    "draw_copy_board",
    "draw_create_mermaid",
]


def create_at(site: Site, place: str, ws: str, original: str, agent: Agent) -> tuple[bool, Any]:
    """Creates a board at `place`; whether it was created, and the answer."""
    if place == "web interface":
        r = site.create(ws, "Waiting")
        return r.status_code == 201, r.json()
    if place == "import":
        r = site.admin.post(f"/api/workspaces/{ws}/boards/import", json=SMALL)
        return r.status_code == 201, r.json()
    if place == "mermaid":
        r = site.admin.post(f"/api/workspaces/{ws}/boards/mermaid", content=DIAGRAM)
        return r.status_code == 201, r.json()
    if place == "copy":
        r = site.admin.post(f"/api/boards/{original}/copy", json={"name": "Waiting"})
        return r.status_code == 201, r.json()
    if place == "draw_create_mermaid":
        result = agent.call(place, {"mermaid": DIAGRAM, "name": "Waiting"})
        return not result.is_error, text_of(result)
    args = {"name": "Waiting"} if place == "draw_create_board" else {"board_id": original}
    result = agent.call(place, {"name": "Waiting", **args})
    return not result.is_error, text_of(result)


@pytest.mark.parametrize("place", PLACES)
def test_every_place_counts_under_the_lock_of_the_workspace(site: Site, place: str) -> None:
    """A creation that holds the lock of the workspace (here the test) adds the last board the
    limit allows while the request waits for that lock; the request then counts it and creates
    nothing. A check before the lock alone would let a board above the limit pass."""
    ws = site.workspace()
    original = site.create(ws, "Original").json()["id"]
    agent = site.agent(ws)  # before the lock: creating the key writes too
    engine = make_engine(site.instance.database_url)
    try:
        holder = DbSession(engine)
        boards.make_room(holder, uuid.UUID(ws), Limit(LIMIT))
        answers: list[tuple[bool, Any]] = []
        thread = threading.Thread(
            target=lambda: answers.append(create_at(site, place, ws, original, agent))
        )
        thread.start()
        thread.join(1.5)
        assert thread.is_alive(), answers  # it waits for the lock
        holder.add(Board(workspace_id=uuid.UUID(ws), name="Last", created_by=None))
        holder.commit()
        holder.close()
        thread.join(30)
        assert not thread.is_alive()
    finally:
        engine.dispose()
    created, answer = answers[0]
    assert not created, answer
    assert answer in ({"detail": REFUSED}, MESSAGE)
    assert sorted(site.boards(ws).values()) == ["Last", "Original"]


def test_boards_created_at_the_same_time_do_not_pass_the_limit(site: Site) -> None:
    ws = site.workspace()
    csrf = site.admin.get("/api/session").json()["csrfToken"]

    def create(n: int) -> int:
        with httpx.Client(
            base_url=site.url,
            cookies=site.admin.cookies,
            headers={"X-CSRF-Token": csrf},
            timeout=30,
        ) as c:
            return c.post(f"/api/workspaces/{ws}/boards", json={"name": f"Board {n}"}).status_code

    with ThreadPoolExecutor(8) as pool:
        answers = sorted(pool.map(create, range(12)))
    assert answers == [201] * LIMIT + [409] * (12 - LIMIT)
    assert len(site.boards(ws)) == LIMIT
    assert len(site.created(ws, LIMIT)) == LIMIT


# --- In this process: the standard answer, the built-in policy, an account without a password -


# The applications made by the tests, whose pools are disposed after each test: a client that is
# not entered never starts the lifespan, which would dispose the pool at its end.
_made: list[FastAPI] = []


@pytest.fixture(autouse=True)
def _close_the_pools() -> Iterator[None]:
    yield
    while _made:
        _made.pop().state.engine.dispose()


def in_process(db_url: str, **settings: Any) -> FastAPI:
    base = {
        "database_url": db_url,
        "secret_key": os.environ.get("MP_SECRET_KEY", "x" * 32),
        "base_url": "http://testserver",
        "smtp_host": "",
    }
    app = create_app(Settings(**{**base, **settings}), announce_setup_key=False)
    _made.append(app)
    return app


def client(app: FastAPI) -> TestClient:
    c = TestClient(app)

    def add_csrf(request: Any) -> None:
        if request.method != "GET":
            request.headers["X-CSRF-Token"] = c.get("/api/session").json()["csrfToken"]

    c.get("/api/session")
    c.event_hooks["request"] = [add_csrf]
    return c


def set_up(app: FastAPI, db_url: str, **extra: str) -> TestClient:
    engine = make_engine(db_url)
    try:
        key = auth.ensure_setup_key(engine)
    finally:
        engine.dispose()
    c = client(app)
    body = {"setupKey": key, "email": ADMIN, "name": "Ada Admin", **extra}
    r = c.post("/api/setup", json=body)
    assert r.status_code == 200, r.text
    return c


def tight_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **extra: str) -> None:
    standin_in_process(monkeypatch)
    monkeypatch.setenv("STANDIN_QUOTAS", str(tmp_path / "quotas.jsonl"))
    monkeypatch.setenv("STANDIN_BOARDS", str(LIMIT))
    for name, value in extra.items():
        monkeypatch.setenv(name, value)


def test_without_a_message_the_answer_has_none(
    clean_db: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tight_env(monkeypatch, tmp_path, STANDIN_BOARDS_MESSAGE="")
    app = in_process(clean_db, quota="tight")
    admin = set_up(app, clean_db, password=ADMIN_PASSWORD)
    ws = admin.post("/api/workspaces", json={"name": "Team"}).json()["id"]
    for n in range(LIMIT):
        assert admin.post(f"/api/workspaces/{ws}/boards", json={"name": f"B{n}"}).is_success
    expected = {"detail": {"code": "too_many_boards", "limit": LIMIT}}
    r = admin.post(f"/api/workspaces/{ws}/boards", json={"name": "B"})
    assert (r.status_code, r.json()) == (409, expected)
    r = admin.post(f"/api/workspaces/{ws}/boards/import", json=SMALL)
    assert (r.status_code, r.json()) == (409, expected)


def test_the_built_in_policy_has_no_limit(clean_db: str) -> None:
    app = in_process(clean_db)
    limit = boards.boards_limit(app, uuid.uuid4(), uuid.uuid4())
    assert limit == Limit(boards.UNLIMITED_BOARDS)
    assert limit.value == 2**53 - 1


def test_an_account_without_a_password_creates_boards_up_to_the_limit(
    clean_db: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Both parts together: the authentication of the stand-in, whose accounts have no password,
    and the board limit of the stand-in policy."""
    tight_env(monkeypatch, tmp_path)
    app = in_process(clean_db, quota="tight", auth="token")
    set_up(app, clean_db)  # without a password
    admin = client(app)
    r = admin.get("/api/auth/token/start", params={"email": ADMIN}, follow_redirects=False)
    r = admin.get(r.headers["location"], follow_redirects=False)
    assert r.status_code == 303, r.text
    ws = admin.post("/api/workspaces", json={"name": "Team"}).json()["id"]
    for n in range(LIMIT):
        r = admin.post(f"/api/workspaces/{ws}/boards", json={"name": f"B{n}"})
        assert r.status_code == 201, r.text
    r = admin.post(f"/api/workspaces/{ws}/boards", json={"name": "B"})
    assert (r.status_code, r.json()) == (409, {"detail": REFUSED})
