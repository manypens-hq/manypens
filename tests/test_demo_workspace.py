"""The demo workspace (manypens.core.demo): one workspace an instance administrator marks as demo,
which visitors enter without an account, as guests, and which is reset to a saved state.

- Without a demo there is no entry (404) and the session says so (`demo: false`).
- Only instance administrators set, save, reset, and end the demo; each of these is in the admin
  log, a reset in the server log.
- A guest sees only the demo workspace: it may view and edit the content (boards: create, rename,
  draw; Projects: read), and nothing else: no deleting or sharing, no members, keys, agents,
  workspace settings, account pages, other workspaces, or MCP. Uploads and imports of a guest are
  limited to 1 MB.
- Entries are limited per client address, the API requests of a guest per guest.
- A reset brings the boards, folders, and Projects content of the demo back to the saved state and
  leaves every other workspace as it is.
- A guest who signs out is removed; the cleanup removes guests whose session has ended.
"""

from __future__ import annotations

import functools
import json
import os
import random
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session as DbSession
from starlette.testclient import WebSocketTestSession
from starlette.websockets import WebSocketDisconnect

from manypens.core import cleanup, demo, security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.models import Account, Membership, Session
from manypens.core.realtime import CLOSE_RESET, CLOSE_SESSION_ENDED
from manypens.draw import boardio
from manypens.main import create_app
from manypens.projects.models import Run

PASSWORD = "a-long-password"
EMAILS = {"Ada": "ada@example.test", "Owen": "owen@example.test", "Olga": "olga@example.test"}


def rectangle(n: int) -> dict:
    return {
        "id": str(uuid.UUID(int=random.getrandbits(128), version=4)),
        "type": "rectangle",
        "x": n * 150,
        "y": 0,
        "width": 120,
        "height": 80,
        "angle": 0,
        "z": n + 1,
        "groupIds": [],
        "seed": n + 1,
        "label": {"text": f"R{n}", "fontSize": 20},
        "style": {
            "strokeColor": "#1e1e1e",
            "fill": {"color": None, "pattern": "hachure"},
            "strokeWidth": 2,
            "strokeStyle": "solid",
            "opacity": 1,
        },
    }


def document(n: int, name: str = "Board") -> dict:
    return {"format": boardio.FORMAT, "name": name, "elements": [rectangle(i) for i in range(n)]}


def build_app(clean_db: str, **settings: object) -> FastAPI:
    engine = make_engine(clean_db)
    with DbSession(engine) as db, db.begin():
        for name, email in EMAILS.items():
            db.add(
                Account(
                    email=email,
                    name=name,
                    is_admin=name == "Ada",
                    password_hash=security.hash_password(PASSWORD),
                )
            )
    engine.dispose()
    return create_app(
        Settings(
            database_url=clean_db,
            secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
            base_url="http://testserver",
            smtp_host="",
            **settings,  # type: ignore[arg-type]
        ),
        announce_setup_key=False,
    )


class World:
    """The app with its lifespan running, three people signed in, and two workspaces with a board
    each: Owen's (the one that becomes the demo) and Olga's."""

    def __init__(self, app: FastAPI, main: TestClient) -> None:
        self.app = app
        self.main = main
        self.ada = self.login("Ada", main)
        self.owen = self.login("Owen")
        self.olga = self.login("Olga")
        self.demo_ws = self.owen.post("/api/workspaces", json={"name": "Demo"}).json()["id"]
        self.other_ws = self.olga.post("/api/workspaces", json={"name": "Other"}).json()["id"]
        self.demo_board = self.board(self.owen, self.demo_ws, "Welcome", 3)
        self.other_board = self.board(self.olga, self.other_ws, "Plans", 2)

    def login(self, name: str, client: TestClient | None = None) -> TestClient:
        c = client or TestClient(self.app)
        token = c.get("/api/session").json()["csrfToken"]
        r = c.post(
            "/api/auth/login",
            json={"email": EMAILS[name], "password": PASSWORD},
            headers={"X-CSRF-Token": token},
        )
        assert r.status_code == 200, r.text
        c.headers["X-CSRF-Token"] = c.get("/api/session").json()["csrfToken"]
        return c

    def board(self, c: TestClient, ws: str, name: str, elements: int) -> str:
        board = c.post(f"/api/workspaces/{ws}/boards", json={"name": name}).json()["id"]
        self.fill(c, board, elements)
        return board

    @staticmethod
    def fill(c: TestClient, board: str, elements: int) -> None:
        r = c.post(
            f"/api/boards/{board}/import",
            content=json.dumps(document(elements)),
            headers={"Content-Type": "application/json"},
        )
        assert r.status_code == 200, r.text

    def guest(self) -> TestClient:
        c = TestClient(self.app)
        token = c.get("/api/session").json()["csrfToken"]
        r = c.post("/api/demo/enter", json={"language": "en"}, headers={"X-CSRF-Token": token})
        assert r.status_code == 200, r.text
        c.headers["X-CSRF-Token"] = r.json()["csrfToken"]
        return c

    def set_demo(self, minutes: int = 60) -> None:
        r = self.ada.put(
            "/api/admin/demo", json={"workspaceId": self.demo_ws, "resetMinutes": minutes}
        )
        assert r.status_code == 200, r.text

    def save(self) -> None:
        r = self.ada.post("/api/admin/demo/seed")
        assert r.status_code == 200, r.text

    def db(self) -> DbSession:
        return self.app.state.sessionmaker()


def make_world(clean_db: str, **settings: object) -> Iterator[World]:
    app = build_app(clean_db, **settings)
    with TestClient(app) as main:
        yield World(app, main)


@pytest.fixture
def world(clean_db: str) -> Iterator[World]:
    yield from make_world(clean_db)


@pytest.fixture
def demo_world(world: World) -> World:
    world.set_demo()
    world.save()
    return world


def elements(c: TestClient, board: str) -> list[str]:
    r = c.get(f"/api/boards/{board}/export")
    assert r.status_code == 200, r.text
    return sorted(el["label"]["text"] for el in r.json()["elements"])


def board_names(c: TestClient, ws: str) -> list[str]:
    r = c.get(f"/api/workspaces/{ws}")
    assert r.status_code == 200, r.text
    return sorted(b["name"] for b in r.json()["boards"])


# --- Entry -------------------------------------------------------------------------------------


def test_without_a_demo_there_is_no_entry(world: World) -> None:
    c = TestClient(world.app)
    s = c.get("/api/session").json()
    assert s["demo"] is False
    r = c.post("/api/demo/enter", json={}, headers={"X-CSRF-Token": s["csrfToken"]})
    assert r.status_code == 404
    assert r.json()["detail"]["code"] == "demo_unavailable"


def test_a_guest_enters_the_demo_and_sees_only_it(demo_world: World) -> None:
    w = demo_world
    anonymous = TestClient(w.app)
    assert anonymous.get("/api/session").json()["demo"] is True
    g = w.guest()
    s = g.get("/api/session").json()
    assert s["account"]["isGuest"] is True
    assert [ws["id"] for ws in g.get("/api/workspaces").json()["workspaces"]] == [w.demo_ws]
    ws = g.get(f"/api/workspaces/{w.demo_ws}").json()
    assert ws["role"] == "guest"
    assert ws["members"] == []
    # Entering again keeps the guest and its session
    again = g.post("/api/demo/enter", json={})
    assert again.status_code == 200
    assert again.json()["account"]["id"] == s["account"]["id"]
    # Another workspace does not exist for a guest
    assert g.get(f"/api/workspaces/{w.other_ws}").status_code == 404
    assert g.get(f"/api/boards/{w.other_board}").status_code == 404


def test_a_signed_in_person_does_not_become_a_guest(demo_world: World) -> None:
    r = demo_world.olga.post("/api/demo/enter", json={})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "signed_in"


def test_a_guest_draws_creates_and_renames_boards(demo_world: World) -> None:
    w = demo_world
    g = w.guest()
    board = g.post(f"/api/workspaces/{w.demo_ws}/boards", json={"name": "Mine"})
    assert board.status_code == 201, board.text
    board_id = board.json()["id"]
    assert g.patch(f"/api/boards/{board_id}", json={"name": "Ours"}).status_code == 200
    w.fill(g, w.demo_board, 2)
    assert elements(g, w.demo_board) == ["R0", "R0", "R1", "R1", "R2"]
    folder = g.post(f"/api/workspaces/{w.demo_ws}/folders", json={"name": "Folder"})
    assert folder.status_code == 201, folder.text


def test_a_guest_reads_projects_and_changes_nothing_there(demo_world: World) -> None:
    w = demo_world
    project = w.owen.post(f"/api/projects/workspaces/{w.demo_ws}", json={"name": "Example"})
    assert project.status_code == 201, project.text
    g = w.guest()
    listing = g.get(f"/api/projects/workspaces/{w.demo_ws}")
    assert listing.status_code == 200
    assert [p["name"] for p in listing.json()["projects"]] == ["Example"]
    project_id = project.json()["id"]
    assert g.get(f"/api/projects/{project_id}").status_code == 200
    refused = [
        g.post(f"/api/projects/workspaces/{w.demo_ws}", json={"name": "New"}),
        g.patch(f"/api/projects/{project_id}", json={"name": "Renamed"}),
        g.post(f"/api/projects/{project_id}/tasks", json={"title": "Task"}),
        g.post(f"/api/projects/{project_id}/missions", json={"title": "Mission"}),
        g.delete(f"/api/projects/{project_id}"),
    ]
    assert [r.status_code for r in refused] == [403] * len(refused)


def test_every_blocked_action_is_refused_to_a_guest(demo_world: World) -> None:
    w = demo_world
    g = w.guest()
    me = g.get("/api/session").json()["account"]["id"]
    ws, board = w.demo_ws, w.demo_board
    # Folders: a guest creates and renames one, but deletes none
    folder = g.post(f"/api/workspaces/{ws}/folders", json={"name": "Ideas"})
    assert folder.status_code == 201, folder.text
    folder_id = folder.json()["id"]
    renamed = g.patch(f"/api/folders/{folder_id}", json={"name": "Sketches"})
    assert renamed.status_code == 200, renamed.text
    attempts = {
        "delete a board": g.delete(f"/api/boards/{board}"),
        "delete a folder": g.delete(f"/api/folders/{folder_id}"),
        "create a read link": g.post(f"/api/boards/{board}/read-links", json={}),
        "read-link settings": g.put(
            f"/api/workspaces/{ws}/read-link-settings", json={"agents": True}
        ),
        "rename the workspace": g.patch(f"/api/workspaces/{ws}", json={"name": "Mine"}),
        "add a member": g.post(
            f"/api/workspaces/{ws}/members", json={"email": EMAILS["Olga"], "role": "editor"}
        ),
        "change a role": g.patch(f"/api/workspaces/{ws}/members/{me}", json={"role": "owner"}),
        "create a key": g.post(
            f"/api/workspaces/{ws}/keys",
            json={"name": "K", "role": "editor", "expiresInDays": 30},
        ),
        "list the keys": g.get(f"/api/workspaces/{ws}/keys"),
        "list the agents": g.get(f"/api/workspaces/{ws}/agents"),
        "create an agent": g.post(
            f"/api/workspaces/{ws}/agents",
            json={"handle": "helper", "name": "Helper", "role": "viewer"},
        ),
        "invite": g.post("/api/admin/invitations", json={"email": "new@example.test"}),
        "create a workspace": g.post("/api/workspaces", json={"name": "Elsewhere"}),
        "change the account": g.patch("/api/account", json={"name": "Me"}),
        "OAuth connections": g.get("/api/oauth/connections"),
        "admin area": g.get("/api/admin/accounts"),
        "demo settings": g.get("/api/admin/demo"),
        "reset the demo": g.post("/api/admin/demo/reset"),
        "quiet hours": g.put(
            f"/api/projects/workspaces/{ws}/quiet-hours",
            json={"timezone": "Europe/Berlin", "start": "22:00", "end": "07:00"},
        ),
    }
    statuses = {what: r.status_code for what, r in attempts.items()}
    assert statuses["delete a folder"] == 403
    assert statuses["list the agents"] == 403
    allowed = {what: s for what, s in statuses.items() if s not in (403, 404, 422)}
    assert allowed == {}, allowed
    # 422 only where the body was checked before the role: the role guest is never given
    assert {w for w, s in statuses.items() if s == 422} <= {"add a member", "change a role"}
    # The workspace is unchanged
    assert w.owen.get(f"/api/workspaces/{ws}").json()["name"] == "Demo"
    assert w.owen.get(f"/api/boards/{board}").status_code == 200
    folders = w.owen.get(f"/api/workspaces/{ws}/folders").json()["folders"]
    assert [f["name"] for f in folders] == ["Sketches"]


def test_mcp_is_out_of_reach_for_a_guest(demo_world: World) -> None:
    g = demo_world.guest()
    r = g.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401


def test_a_guest_cannot_sign_in_or_reset_a_password(demo_world: World) -> None:
    w = demo_world
    g = w.guest()
    guest_id = uuid.UUID(g.get("/api/session").json()["account"]["id"])
    with w.db() as db:
        email = db.get(Account, guest_id).email  # type: ignore[union-attr]
    c = TestClient(w.app)
    token = c.get("/api/session").json()["csrfToken"]
    r = c.post(
        "/api/auth/login",
        json={"email": email, "password": PASSWORD},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code in (401, 403)
    # Hidden from the admin area: neither listed nor changed there
    listed = [a["id"] for a in w.ada.get("/api/admin/accounts").json()["accounts"]]
    assert str(guest_id) not in listed
    changed = w.ada.patch(f"/api/admin/accounts/{guest_id}", json={"disabled": True})
    assert changed.status_code == 404
    assert w.ada.post(f"/api/admin/accounts/{guest_id}/reset-link").status_code == 404


def test_uploads_and_imports_of_a_guest_are_limited_to_1_mb(demo_world: World) -> None:
    w = demo_world
    g = w.guest()
    big = os.urandom(demo.GUEST_UPLOAD_MAX + 1000)
    r = g.post(f"/api/boards/{w.demo_board}/images", files={"file": ("big.png", big, "image/png")})
    assert r.status_code == 413, r.text
    doc = document(1)
    doc["elements"][0]["label"]["text"] = "x" * (demo.GUEST_UPLOAD_MAX + 1000)
    r = g.post(
        f"/api/boards/{w.demo_board}/import",
        content=json.dumps(doc),
        headers={"Content-Type": "application/json"},
    )
    # The import answers as for any file above the limit, with the limit of a guest
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["kind"] == "too_large"
    assert r.json()["detail"]["limit"] == demo.GUEST_UPLOAD_MAX
    # The owner of the workspace keeps the usual limit
    r = w.owen.post(
        f"/api/boards/{w.demo_board}/images", files={"file": ("big.png", big, "image/png")}
    )
    assert r.status_code != 413


# --- Limits ------------------------------------------------------------------------------------


@pytest.fixture
def tight_world(clean_db: str) -> Iterator[World]:
    yield from make_world(clean_db, guest_entry_limit=2, guest_api_rate_limit=5)


def test_entries_are_limited_per_client_address(tight_world: World) -> None:
    w = tight_world
    w.set_demo()
    w.guest()
    w.guest()
    c = TestClient(w.app)
    token = c.get("/api/session").json()["csrfToken"]
    r = c.post("/api/demo/enter", json={}, headers={"X-CSRF-Token": token})
    assert r.status_code == 429


def test_requests_of_a_guest_are_limited(tight_world: World) -> None:
    w = tight_world
    w.set_demo()
    g = w.guest()
    codes = [g.get(f"/api/workspaces/{w.demo_ws}").status_code for _ in range(8)]
    assert 429 in codes
    # People are not counted with the guest
    assert w.owen.get(f"/api/workspaces/{w.demo_ws}").status_code == 200


def test_a_guest_who_looks_around_is_not_held_back(demo_world: World) -> None:
    w = demo_world
    g = w.guest()
    # Twenty page changes within a minute at up to seven requests each, with the default limit
    pages = [f"/api/workspaces/{w.demo_ws}", f"/api/boards/{w.demo_board}", "/api/workspaces"]
    codes = {g.get(pages[i % len(pages)]).status_code for i in range(20 * 7)}
    assert codes == {200}


# --- Admin -------------------------------------------------------------------------------------


def test_only_administrators_manage_the_demo(world: World) -> None:
    w = world
    body = {"workspaceId": w.demo_ws, "resetMinutes": 60}
    assert w.owen.put("/api/admin/demo", json=body).status_code == 403
    assert w.owen.get("/api/admin/demo").status_code == 403
    assert w.ada.get("/api/admin/demo").json()["demo"] is None
    # No reset without a demo or without a saved state
    assert w.ada.post("/api/admin/demo/reset").status_code == 404
    w.set_demo(30)
    assert w.ada.post("/api/admin/demo/reset").status_code == 409
    state = w.ada.get("/api/admin/demo").json()
    assert state["demo"]["workspaceId"] == w.demo_ws
    assert state["demo"]["resetMinutes"] == 30
    assert state["demo"]["seedSavedAt"] is None
    assert "draw" in state["tools"]
    assert "projects" in state["tools"]
    # The interval stays within its bounds
    for minutes in (demo.RESET_MINUTES_MIN - 1, demo.RESET_MINUTES_MAX + 1):
        r = w.ada.put("/api/admin/demo", json={**body, "resetMinutes": minutes})
        assert r.status_code == 422


def test_the_admin_log_has_the_demo_changes(world: World) -> None:
    w = world
    w.set_demo()
    w.save()
    w.guest()
    assert w.ada.delete("/api/admin/demo").status_code == 200
    kinds = [e["action"] for e in w.ada.get("/api/admin/actions").json()["actions"]]
    assert kinds[:3] == ["core.demo.ended", "core.demo.seed_saved", "core.demo.set"]


def test_ending_the_demo_removes_its_guests(demo_world: World) -> None:
    w = demo_world
    g = w.guest()
    guest_id = uuid.UUID(g.get("/api/session").json()["account"]["id"])
    assert w.ada.delete("/api/admin/demo").status_code == 200
    with w.db() as db:
        assert db.get(Account, guest_id) is None
    assert g.get("/api/session").json()["account"] is None
    assert TestClient(w.app).get("/api/session").json()["demo"] is False


def test_another_workspace_as_demo_removes_the_guests_of_the_former(demo_world: World) -> None:
    w = demo_world
    g = w.guest()
    guest_id = uuid.UUID(g.get("/api/session").json()["account"]["id"])
    r = w.ada.put("/api/admin/demo", json={"workspaceId": w.other_ws, "resetMinutes": 60})
    assert r.status_code == 200
    with w.db() as db:
        assert db.get(Account, guest_id) is None
    assert w.ada.get("/api/admin/demo").json()["demo"]["seedSavedAt"] is None


# --- Reset -------------------------------------------------------------------------------------


def test_a_reset_restores_the_demo_and_leaves_other_workspaces(demo_world: World) -> None:
    w = demo_world
    project = w.owen.post(f"/api/projects/workspaces/{w.demo_ws}", json={"name": "Example"})
    assert project.status_code == 201
    w.save()  # again, now with the project
    before = elements(w.owen, w.demo_board)
    other_before = elements(w.olga, w.other_board)
    g = w.guest()
    # The guest changes the demo: draws, renames, adds a board and a folder
    w.fill(g, w.demo_board, 2)
    assert g.patch(f"/api/boards/{w.demo_board}", json={"name": "Changed"}).status_code == 200
    added = g.post(f"/api/workspaces/{w.demo_ws}/boards", json={"name": "Added"}).json()["id"]
    g.post(f"/api/workspaces/{w.demo_ws}/folders", json={"name": "Folder"})
    # An owner changes Projects after the save
    w.owen.post(f"/api/projects/workspaces/{w.demo_ws}", json={"name": "Later"})
    # The other workspace changes too, and keeps its changes
    w.fill(w.olga, w.other_board, 1)
    other_new = w.olga.post(f"/api/workspaces/{w.other_ws}/boards", json={"name": "New"})
    other_after = elements(w.olga, w.other_board)

    r = w.ada.post("/api/admin/demo/reset")
    assert r.status_code == 200, r.text

    assert elements(w.owen, w.demo_board) == before
    assert w.owen.get(f"/api/boards/{w.demo_board}").json()["name"] == "Welcome"
    assert w.owen.get(f"/api/boards/{added}").status_code == 404
    assert w.owen.get(f"/api/workspaces/{w.demo_ws}/folders").json()["folders"] == []
    projects = w.owen.get(f"/api/projects/workspaces/{w.demo_ws}").json()["projects"]
    assert [p["name"] for p in projects] == ["Example"]
    assert projects[0]["id"] == project.json()["id"]
    # The guest stays in and sees the fresh state
    assert elements(g, w.demo_board) == before
    # Untouched
    assert elements(w.olga, w.other_board) == other_after != other_before
    assert w.olga.get(f"/api/boards/{other_new.json()['id']}").status_code == 200
    assert w.ada.get("/api/admin/demo").json()["demo"]["lastResetAt"] is not None


def tabbed(name: str) -> dict:
    """A board file with two tabs, a rectangle on each (manypens-board/v3)."""
    second = str(uuid.uuid4())
    first_el, second_el = rectangle(0), rectangle(1)
    return {
        "format": boardio.FORMAT,
        "name": name,
        "tabs": [{"id": "main", "name": "Start"}, {"id": second, "name": "More"}],
        "elements": [{**first_el, "tab": "main"}, {**second_el, "tab": second}],
    }


def test_a_reset_restores_the_tabs_of_a_board(demo_world: World) -> None:
    w = demo_world
    board = w.owen.post(f"/api/workspaces/{w.demo_ws}/boards", json={"name": "Pages"}).json()["id"]
    r = w.owen.post(
        f"/api/boards/{board}/import",
        content=json.dumps(tabbed("Pages")),
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 200, r.text
    w.save()
    before = w.owen.get(f"/api/boards/{board}/export").json()
    assert [t["name"] for t in before["tabs"]] == ["Start", "More"]
    g = w.guest()
    # The guest adds two more tabs with an import of a file with several
    r = g.post(
        f"/api/boards/{board}/import",
        content=json.dumps(tabbed("Pages")),
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 200, r.text
    assert len(w.owen.get(f"/api/boards/{board}/export").json()["tabs"]) == 4

    assert w.ada.post("/api/admin/demo/reset").status_code == 200
    assert w.owen.get(f"/api/boards/{board}/export").json() == before


def test_a_reset_ends_the_open_board_connections(demo_world: World) -> None:
    w = demo_world
    g = w.guest()
    origin = {"Origin": "http://testserver"}
    with g.websocket_connect(f"/ws/boards/{w.demo_board}", headers=origin) as ws:
        ws.receive_bytes()
        assert w.ada.post("/api/admin/demo/reset").status_code == 200
        assert closing_code(ws) == CLOSE_RESET


def closing_code(ws: WebSocketTestSession) -> int | None:
    """The code the server closes the connection with, reading what it still sends before."""
    for _ in range(50):
        try:
            ws.receive_bytes()
        except WebSocketDisconnect as exc:
            return exc.code
    return None


def due_reset(w: World) -> str:
    """A reset as the server starts it: only when it is due, in the event loop of the app."""
    return w.main.portal.call(functools.partial(demo.reset, w.app, None, due_only=True))


def test_a_due_reset_runs_and_a_reset_not_due_does_not(demo_world: World) -> None:
    w = demo_world
    w.fill(w.owen, w.demo_board, 1)
    assert due_reset(w) == "not_due"
    with w.db() as db, db.begin():
        db.execute(
            update(demo.DemoWorkspace).values(
                seed_saved_at=datetime.now(UTC) - timedelta(minutes=62),
                last_reset_at=datetime.now(UTC) - timedelta(minutes=61),
            )
        )
    assert due_reset(w) == "done"
    assert len(elements(w.owen, w.demo_board)) == 3


# --- Leaving -----------------------------------------------------------------------------------


def test_a_guest_who_signs_out_is_removed(demo_world: World) -> None:
    w = demo_world
    g = w.guest()
    guest_id = uuid.UUID(g.get("/api/session").json()["account"]["id"])
    assert g.post("/api/auth/logout").status_code == 200
    with w.db() as db:
        assert db.get(Account, guest_id) is None
        assert db.scalar(select(Membership).where(Membership.account_id == guest_id)) is None


def test_the_cleanup_removes_guests_whose_session_ended(demo_world: World) -> None:
    w = demo_world
    g = w.guest()
    stays = w.guest()
    guest_id = uuid.UUID(g.get("/api/session").json()["account"]["id"])
    stays_id = uuid.UUID(stays.get("/api/session").json()["account"]["id"])
    with w.db() as db, db.begin():
        db.execute(
            update(Session)
            .where(Session.account_id == guest_id)
            .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
        )
    cleanup.remove_ended(w.app.state.sessionmaker)
    with w.db() as db:
        assert db.get(Account, guest_id) is None
        assert db.get(Account, stays_id) is not None


def test_signing_out_ends_the_board_connections_of_that_session(demo_world: World) -> None:
    w = demo_world
    origin = {"Origin": "http://testserver"}
    elsewhere = w.login("Owen", TestClient(w.app))
    with (
        w.owen.websocket_connect(f"/ws/boards/{w.demo_board}", headers=origin) as ws,
        elsewhere.websocket_connect(f"/ws/boards/{w.demo_board}", headers=origin) as other,
    ):
        ws.receive_bytes()
        other.receive_bytes()
        assert w.owen.post("/api/auth/logout").status_code == 200
        assert closing_code(ws) == CLOSE_SESSION_ENDED
        # The session in the other browser keeps its connection, and may still write
        clients = w.app.state.hub.rooms[uuid.UUID(w.demo_board)].clients
        assert sorted(c.state.can_edit for c in clients) in ([True], [False, True])
        assert [c.state.session_hash for c in clients if c.state.can_edit] == [
            security.sha256_hex(elsewhere.cookies["mp_session"])
        ]


def test_a_guest_who_signs_out_writes_nothing_more(demo_world: World) -> None:
    w = demo_world
    g = w.guest()
    origin = {"Origin": "http://testserver"}
    with g.websocket_connect(f"/ws/boards/{w.demo_board}", headers=origin) as ws:
        ws.receive_bytes()
        assert g.post("/api/auth/logout").status_code == 200
        assert closing_code(ws) == CLOSE_SESSION_ENDED


def test_signing_out_ends_the_session_also_when_closing_its_connections_fails(
    demo_world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = demo_world
    g = w.guest()

    async def failing(account_id: uuid.UUID, session_hash: str) -> None:
        raise RuntimeError("closing failed")

    monkeypatch.setattr(w.app.state.registry, "end_session", failing)
    answer = g.post("/api/auth/logout")
    assert answer.status_code == 200
    assert g.get("/api/session").json()["account"] is None


def test_the_connections_of_guests_removed_by_the_cleanup_end(demo_world: World) -> None:
    w = demo_world
    g = w.guest()
    guest_id = uuid.UUID(g.get("/api/session").json()["account"]["id"])
    origin = {"Origin": "http://testserver"}
    with g.websocket_connect(f"/ws/boards/{w.demo_board}", headers=origin) as ws:
        ws.receive_bytes()
        with w.db() as db, db.begin():
            db.execute(
                update(Session)
                .where(Session.account_id == guest_id)
                .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
            )
        removed: list[uuid.UUID] = []
        cleanup.remove_ended(w.app.state.sessionmaker, removed_guests=removed)
        assert removed == [guest_id]
        w.main.portal.call(demo.disconnect_guests, w.app.state.registry, removed)
        assert closing_code(ws) == CLOSE_SESSION_ENDED


def test_a_guest_neither_sees_nor_switches_nor_decides_suggestions(demo_world: World) -> None:
    w = demo_world
    g = w.guest()
    board = w.demo_board
    assert (
        w.owen.put(f"/api/boards/{board}/suggestion-mode", json={"enabled": True}).status_code
        == 200
    )
    someone = uuid.uuid4()
    attempts = {
        "list": g.get(f"/api/boards/{board}/suggestions"),
        "switch off": g.put(f"/api/boards/{board}/suggestion-mode", json={"enabled": False}),
        "follow the workspace": g.put(
            f"/api/boards/{board}/suggestion-mode", json={"enabled": None}
        ),
        "accept": g.post(f"/api/boards/{board}/suggestions/{someone}/accept"),
        "reject": g.post(f"/api/boards/{board}/suggestions/{someone}/reject"),
    }
    assert {what: r.status_code for what, r in attempts.items()} == dict.fromkeys(attempts, 403)
    mode = w.owen.get(f"/api/boards/{board}/suggestions").json()["mode"]
    assert mode["board"] is True


def test_imports_of_guests_have_slots_of_their_own(demo_world: World) -> None:
    w = demo_world
    g = w.guest()

    def import_into(c: TestClient) -> int:
        return c.post(
            f"/api/boards/{w.demo_board}/import",
            content=json.dumps(document(1)),
            headers={"Content-Type": "application/json"},
        ).status_code

    # Every slot of a guest is busy: guests wait, members do not
    for _ in range(boardio.IMPORT_SLOTS):
        assert boardio.GUEST_SLOTS.take()
    try:
        assert import_into(g) == 503
        assert import_into(w.owen) == 200
    finally:
        for _ in range(boardio.IMPORT_SLOTS):
            boardio.GUEST_SLOTS.give_back()
    # And the other way round
    for _ in range(boardio.IMPORT_SLOTS):
        assert boardio.SLOTS.take()
    try:
        assert import_into(w.owen) == 503
        assert import_into(g) == 200
    finally:
        for _ in range(boardio.IMPORT_SLOTS):
            boardio.SLOTS.give_back()


def test_a_guest_sees_runs_without_their_agent_key_and_session(demo_world: World) -> None:
    w = demo_world
    project = w.owen.post(f"/api/projects/workspaces/{w.demo_ws}", json={"name": "Example"}).json()
    task = w.owen.post(f"/api/projects/{project['id']}/tasks", json={"title": "Task"}).json()
    with w.db() as db, db.begin():
        db.add(
            Run(
                workspace_id=uuid.UUID(w.demo_ws),
                access_label="Max (the agent)",
                key_id=uuid.uuid4(),
                task_id=uuid.UUID(task["id"]),
                token_hash=security.sha256_hex("a run"),
                session_url="https://sessions.example.test/42",
            )
        )
    (owners,) = w.owen.get(f"/api/projects/tasks/{task['id']}").json()["runs"]
    assert owners["accessLabel"] == "Max (the agent)"
    assert owners["keyId"]
    g = w.guest()
    answer = g.get(f"/api/projects/tasks/{task['id']}")
    assert answer.status_code == 200, answer.text
    (seen,) = answer.json()["runs"]
    assert (seen["accessId"], seen["accessLabel"], seen["keyId"], seen["sessionUrl"]) == (
        None,
        "",
        None,
        None,
    )
    assert "Max" not in answer.text
    assert "sessions.example.test" not in answer.text
