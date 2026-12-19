"""Folders of boards: one level in a workspace, a board in at most one folder.

- Editors and owners create, rename, and delete folders and move boards; viewers see the folders
  and are refused every change. A folder of another workspace is not found.
- Folder names follow the rule of board names and are unique in the workspace regardless of case;
  a workspace has at most MAX_FOLDERS folders.
- Deleting a folder keeps its boards, in no folder. Moving a board does not change its content or
  its time of the last change.
- The list of boards keeps its fields and adds folderId; the workspace lists its folders with the
  number of their boards. A new board, an import, and a copy go into a folder: the one given, or
  that of the original.
- Every change reports its event (draw.folder.created, renamed, deleted, draw.board.moved).
- Over MCP, draw_list_boards names the folder of every board and lists the boards of one folder;
  draw_move_board moves a board, creates a missing folder, and needs the editor role.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session as DbSession

from manypens.core import security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.events import Event, EventSink
from manypens.core.models import Account, Membership
from manypens.core.permissions import Role
from manypens.draw import boardio, folders
from manypens.draw.models import Folder
from manypens.main import create_app

PASSWORD = "a-long-password"
OWNER = "ada@example.test"
VIEWER = "vera@example.test"
MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2025-06-18",
}


class Recorder(EventSink):
    def __init__(self) -> None:
        self.events: list[Event] = []

    def receive(self, event: Event) -> None:
        self.events.append(event)


@dataclass
class Site:
    app: FastAPI
    client: TestClient
    viewer: TestClient
    workspace: str
    other: str
    keys: dict[str, str]
    recorder: Recorder = field(default_factory=Recorder)

    def board(self, name: str = "Plan", **extra: Any) -> dict:
        r = self.client.post(
            f"/api/workspaces/{self.workspace}/boards", json={"name": name, **extra}
        )
        assert r.status_code == 201, r.text
        return r.json()

    def folder(self, name: str, workspace: str | None = None) -> dict:
        r = self.client.post(
            f"/api/workspaces/{workspace or self.workspace}/folders", json={"name": name}
        )
        assert r.status_code == 201, r.text
        return r.json()

    def move(self, board: str, folder: str | None) -> Any:
        return self.client.put(f"/api/boards/{board}/folder", json={"folderId": folder})

    def detail(self) -> dict:
        return self.client.get(f"/api/workspaces/{self.workspace}").json()

    def events(self, prefix: str = "draw.") -> list[tuple[str, dict]]:
        assert self.app.state.events.wait_delivered(30) == 0
        return [(e.name, dict(e.data)) for e in self.recorder.events if e.name.startswith(prefix)]

    def call(self, tool: str, arguments: dict, role: str = "editor") -> dict:
        request = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        }
        headers = {**MCP_HEADERS, "Authorization": f"Bearer {self.keys[role]}"}
        r = self.client.post("/mcp", json=request, headers=headers)
        assert r.status_code == 200, r.text
        return r.json()["result"]


def login(app: FastAPI, email: str) -> TestClient:
    client = TestClient(app)
    token = client.get("/api/session").json()["csrfToken"]
    r = client.post(
        "/api/auth/login",
        json={"email": email, "password": PASSWORD},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 200, r.text
    client.headers["X-CSRF-Token"] = r.json()["csrfToken"]
    return client


@pytest.fixture
def site(clean_db: str, tmp_path: Path) -> Iterator[Site]:
    engine = make_engine(clean_db)
    try:
        with DbSession(engine) as db, db.begin():
            for email, name, admin in ((OWNER, "Ada", True), (VIEWER, "Vera", False)):
                db.add(
                    Account(
                        email=email,
                        name=name,
                        password_hash=security.hash_password(PASSWORD),
                        is_admin=admin,
                    )
                )
    finally:
        engine.dispose()
    settings = Settings(
        database_url=clean_db,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        data_dir=tmp_path / "data",
        smtp_host="",
    )
    app = create_app(settings, announce_setup_key=False)
    with TestClient(app) as client:
        recorder = Recorder()
        app.state.events.sinks = (*app.state.events.sinks, recorder)
        owner = login(app, OWNER)
        ws = owner.post("/api/workspaces", json={"name": "Team"}).json()["id"]
        other = owner.post("/api/workspaces", json={"name": "Other"}).json()["id"]
        engine = make_engine(clean_db)
        try:
            with DbSession(engine) as db, db.begin():
                vera = db.query(Account).filter_by(email=VIEWER).one()
                db.add(Membership(workspace_id=uuid.UUID(ws), account_id=vera.id, role=Role.VIEWER))
        finally:
            engine.dispose()
        keys = {
            role: owner.post(
                f"/api/workspaces/{ws}/keys",
                json={"name": f"Agent {role}", "role": role, "expiresInDays": 1},
            ).json()["key"]
            for role in ("editor", "viewer")
        }
        yield Site(app, owner, login(app, VIEWER), ws, other, keys, recorder)
        del client


# --- Folders over REST ---------------------------------------------------------------------------


def test_folders_are_listed_by_name_regardless_of_case_with_their_boards(site: Site) -> None:
    zeta = site.folder("zeta")
    alpha = site.folder("Alpha")
    beta = site.folder("beta")
    board = site.board()
    assert site.move(board["id"], beta["id"]).status_code == 200
    listed = site.client.get(f"/api/workspaces/{site.workspace}/folders").json()["folders"]
    assert [(f["name"], f["boardCount"]) for f in listed] == [
        ("Alpha", 0),
        ("beta", 1),
        ("zeta", 0),
    ]
    assert {f["id"] for f in listed} == {zeta["id"], alpha["id"], beta["id"]}
    detail = site.detail()
    assert detail["folders"] == listed
    (row,) = detail["boards"]
    assert row["folderId"] == beta["id"]
    # The fields the list of boards had before stay as they were
    assert set(row) == {"id", "workspaceId", "name", "folderId", "createdAt", "updatedAt"}


def test_a_folder_name_is_unique_in_the_workspace_regardless_of_case(site: Site) -> None:
    archive = site.folder("Archive")
    r = site.client.post(f"/api/workspaces/{site.workspace}/folders", json={"name": " archive "})
    assert (r.status_code, r.json()) == (
        409,
        {"detail": {"code": "folder_exists", "folderId": archive["id"]}},
    )
    # Another workspace may have the same name
    site.folder("Archive", workspace=site.other)
    for name in ("", " ", "x" * 101):
        r = site.client.post(f"/api/workspaces/{site.workspace}/folders", json={"name": name})
        assert r.status_code == 422, name


def test_a_workspace_has_at_most_the_limit_of_folders(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(folders, "MAX_FOLDERS", 2)
    site.folder("One")
    site.folder("Two")
    r = site.client.post(f"/api/workspaces/{site.workspace}/folders", json={"name": "Three"})
    assert (r.status_code, r.json()) == (
        409,
        {"detail": {"code": "too_many_folders", "limit": 2}},
    )
    assert len(site.detail()["folders"]) == 2


def test_renaming_a_folder(site: Site) -> None:
    archive = site.folder("archive")
    other = site.folder("Ideas")
    r = site.client.patch(f"/api/folders/{archive['id']}", json={"name": "Archive"})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Archive"
    taken = site.client.patch(f"/api/folders/{archive['id']}", json={"name": "IDEAS"})
    assert (taken.status_code, taken.json()["detail"]) == (
        409,
        {"code": "folder_exists", "folderId": other["id"]},
    )
    same = site.client.patch(f"/api/folders/{archive['id']}", json={"name": "Archive"})
    assert same.status_code == 200
    assert [e for e in site.events() if e[0] == "draw.folder.renamed"] == [
        (
            "draw.folder.renamed",
            {
                "actor": {"kind": "account", "id": _account_id(site), "name": "Ada"},
                "workspace_id": site.workspace,
                "folder": {"id": archive["id"], "name": "Archive"},
                "name_before": "archive",
            },
        )
    ]


def test_moving_a_board_keeps_its_content_and_time_of_change(site: Site) -> None:
    board = site.board()
    plans = site.folder("Plans")
    r = site.move(board["id"], plans["id"])
    assert r.status_code == 200, r.text
    assert r.json()["folderId"] == plans["id"]
    assert r.json()["updatedAt"] == board["updatedAt"]
    again = site.move(board["id"], plans["id"])
    assert again.status_code == 200
    out = site.move(board["id"], None)
    assert out.json()["folderId"] is None
    moved = [data for name, data in site.events() if name == "draw.board.moved"]
    ref = {"id": board["id"], "name": "Plan"}
    folder = {"id": plans["id"], "name": "Plans"}
    assert [(m["board"], m["folder"], m["folder_before"]) for m in moved] == [
        (ref, folder, None),
        (ref, None, folder),
    ]


def test_a_folder_of_another_workspace_is_not_found(site: Site) -> None:
    board = site.board()
    elsewhere = site.folder("Elsewhere", workspace=site.other)
    r = site.move(board["id"], elsewhere["id"])
    assert (r.status_code, r.json()) == (404, {"detail": {"code": "folder_not_found"}})
    r = site.move(board["id"], str(uuid.uuid4()))
    assert r.status_code == 404
    r = site.client.post(
        f"/api/workspaces/{site.workspace}/boards",
        json={"name": "New", "folderId": elsewhere["id"]},
    )
    assert (r.status_code, r.json()) == (404, {"detail": {"code": "folder_not_found"}})
    assert [b["name"] for b in site.detail()["boards"]] == ["Plan"]


def test_deleting_a_folder_keeps_its_boards_in_no_folder(site: Site) -> None:
    old = site.folder("Old")
    one, two, outside = site.board("One"), site.board("Two"), site.board("Three")
    for board in (one, two):
        site.move(board["id"], old["id"])
    r = site.client.delete(f"/api/folders/{old['id']}")
    assert (r.status_code, r.json()) == (200, {"ok": True, "boards": 2})
    detail = site.detail()
    assert detail["folders"] == []
    assert {b["id"]: b["folderId"] for b in detail["boards"]} == {
        one["id"]: None,
        two["id"]: None,
        outside["id"]: None,
    }
    assert site.client.delete(f"/api/folders/{old['id']}").status_code == 404
    deleted = [data for name, data in site.events() if name == "draw.folder.deleted"]
    assert deleted == [
        {
            "actor": {"kind": "account", "id": _account_id(site), "name": "Ada"},
            "workspace_id": site.workspace,
            "folder": {"id": old["id"], "name": "Old"},
            "boards": 2,
        }
    ]


def test_a_viewer_sees_the_folders_and_changes_none(site: Site) -> None:
    plans = site.folder("Plans")
    board = site.board(folderId=plans["id"])
    listed = site.viewer.get(f"/api/workspaces/{site.workspace}/folders")
    assert listed.status_code == 200
    assert [f["name"] for f in listed.json()["folders"]] == ["Plans"]
    assert (
        site.viewer.get(f"/api/workspaces/{site.workspace}").json()["boards"][0]["folderId"]
        == (plans["id"])
    )
    refused = [
        site.viewer.post(f"/api/workspaces/{site.workspace}/folders", json={"name": "Mine"}),
        site.viewer.patch(f"/api/folders/{plans['id']}", json={"name": "Mine"}),
        site.viewer.delete(f"/api/folders/{plans['id']}"),
        site.viewer.put(f"/api/boards/{board['id']}/folder", json={"folderId": None}),
    ]
    assert [r.status_code for r in refused] == [403, 403, 403, 403]
    # A workspace the account is no member of: not found
    assert site.viewer.get(f"/api/workspaces/{site.other}/folders").status_code == 404
    elsewhere = site.folder("Elsewhere", workspace=site.other)
    assert site.viewer.delete(f"/api/folders/{elsewhere['id']}").status_code == 404
    assert [f["name"] for f in site.detail()["folders"]] == ["Plans"]


def test_an_editor_creates_renames_fills_and_deletes_folders(site: Site) -> None:
    vera = next(m for m in site.detail()["members"] if m["email"] == VIEWER)
    promoted = site.client.patch(
        f"/api/workspaces/{site.workspace}/members/{vera['accountId']}", json={"role": "editor"}
    )
    assert promoted.status_code == 200, promoted.text
    board = site.board()
    editor = site.viewer  # now with the editor role
    made = editor.post(f"/api/workspaces/{site.workspace}/folders", json={"name": "Plans"})
    assert made.status_code == 201, made.text
    folder = made.json()["id"]
    renamed = editor.patch(f"/api/folders/{folder}", json={"name": "Archive"})
    assert renamed.status_code == 200, renamed.text
    moved = editor.put(f"/api/boards/{board['id']}/folder", json={"folderId": folder})
    assert moved.status_code == 200, moved.text
    assert moved.json()["folderId"] == folder
    gone = editor.delete(f"/api/folders/{folder}")
    assert gone.json() == {"ok": True, "boards": 1}
    assert site.detail()["folders"] == []
    assert site.detail()["boards"][0]["folderId"] is None


def test_a_new_board_a_copy_and_an_import_go_into_a_folder(site: Site) -> None:
    plans = site.folder("Plans")
    board = site.board(folderId=plans["id"])
    assert board["folderId"] == plans["id"]
    copy = site.client.post(f"/api/boards/{board['id']}/copy", json={"name": "Plan 2"})
    assert copy.status_code == 201, copy.text
    assert copy.json()["folderId"] == plans["id"]
    exported = site.client.get(f"/api/boards/{board['id']}/export")
    assert exported.status_code == 200
    document = exported.json()
    assert "folder" not in json.dumps(document)  # the file format holds no folder
    path = f"/api/workspaces/{site.workspace}/boards/import"
    imported = site.client.post(
        f"{path}?folder={plans['id']}",
        content=json.dumps(document),
        headers={"Content-Type": "application/json"},
    )
    assert imported.status_code == 201, imported.text
    assert imported.json()["folderId"] == plans["id"]
    plain = site.client.post(
        path, content=json.dumps(document), headers={"Content-Type": "application/json"}
    )
    assert plain.status_code == 201, plain.text
    assert plain.json()["folderId"] is None
    elsewhere = site.folder("Elsewhere", workspace=site.other)
    refused = site.client.post(
        f"{path}?folder={elsewhere['id']}",
        content=json.dumps(document),
        headers={"Content-Type": "application/json"},
    )
    assert (refused.status_code, refused.json()) == (
        404,
        {"detail": {"code": "folder_not_found"}},
    )
    counts = {f["name"]: f["boardCount"] for f in site.detail()["folders"]}
    assert counts == {"Plans": 3}


def test_a_folder_deleted_while_a_file_is_imported_leaves_the_board_in_no_folder(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    plans = site.folder("Plans")
    document = site.client.get(f"/api/boards/{site.board()['id']}/export").json()
    parse = boardio.parse_and_check

    async def parsed_then_deleted(*args: Any, **kwargs: Any) -> Any:
        found = await parse(*args, **kwargs)
        engine = make_engine(site.app.state.settings.database_url)
        try:
            with DbSession(engine) as db, db.begin():
                db.delete(db.get(Folder, uuid.UUID(plans["id"])))
        finally:
            engine.dispose()
        return found

    monkeypatch.setattr(boardio, "parse_and_check", parsed_then_deleted)
    imported = site.client.post(
        f"/api/workspaces/{site.workspace}/boards/import?folder={plans['id']}",
        content=json.dumps(document),
        headers={"Content-Type": "application/json"},
    )
    assert imported.status_code == 201, imported.text
    board = imported.json()["id"]
    assert {b["id"]: b["folderId"] for b in site.detail()["boards"]}[board] is None


# --- Folders over MCP ----------------------------------------------------------------------------


def test_draw_list_boards_names_the_folders_and_filters_by_one(site: Site) -> None:
    plans = site.folder("Plans")
    site.folder("Empty")
    inside = site.board("Inside", folderId=plans["id"])
    outside = site.board("Outside")
    every = site.call("draw_list_boards", {}, role="viewer")
    assert not every.get("isError"), every
    data = every["structuredContent"]
    assert [(b["name"], b["folder"]) for b in data["boards"]] == [
        ("Inside", {"id": plans["id"], "name": "Plans"}),
        ("Outside", None),
    ]
    assert data["folders"] == [
        {"id": data["folders"][0]["id"], "name": "Empty", "boards": 0},
        {"id": plans["id"], "name": "Plans", "boards": 1},
    ]
    assert "folder" not in data
    text = every["content"][0]["text"]
    assert "folder Plans" in text
    assert "Folders: Empty (0 boards), Plans (1 board)" in text
    for wanted in ("plans", plans["id"]):
        one = site.call("draw_list_boards", {"folder": wanted}, role="viewer")["structuredContent"]
        assert [b["id"] for b in one["boards"]] == [inside["id"]]
        assert one["folder"] == {"id": plans["id"], "name": "Plans"}
    none = site.call("draw_list_boards", {"folder": ""}, role="viewer")
    assert [b["id"] for b in none["structuredContent"]["boards"]] == [outside["id"]]
    assert none["structuredContent"]["folder"] is None
    assert "in no folder" in none["content"][0]["text"]
    unknown = site.call("draw_list_boards", {"folder": "Nope"}, role="viewer")
    assert unknown.get("isError")
    assert 'no folder "Nope"' in unknown["content"][0]["text"]
    assert '"Empty", "Plans"' in unknown["content"][0]["text"]


def test_draw_move_board_moves_and_creates_a_missing_folder(site: Site) -> None:
    board = site.board()
    made = site.call("draw_move_board", {"board_id": board["id"], "folder": " Plans "})
    assert not made.get("isError"), made
    data = made["structuredContent"]
    plans = site.detail()["folders"]
    assert [f["name"] for f in plans] == ["Plans"]
    assert data == {
        "id": board["id"],
        "name": "Plan",
        "folder": {"id": plans[0]["id"], "name": "Plans", "created": True},
        "changed": True,
        "url": f"http://testserver/draw/b/{board['id']}",
    }
    again = site.call("draw_move_board", {"board_id": board["id"], "folder": "PLANS"})
    assert again["structuredContent"]["changed"] is False
    assert again["structuredContent"]["folder"]["created"] is False
    assert "already" in again["content"][0]["text"]
    by_id = site.call("draw_move_board", {"board_id": board["id"], "folder": plans[0]["id"]})
    assert by_id["structuredContent"]["changed"] is False
    out = site.call("draw_move_board", {"board_id": board["id"], "folder": ""})
    assert out["structuredContent"]["folder"] is None
    assert out["structuredContent"]["changed"] is True
    assert site.detail()["boards"][0]["folderId"] is None
    names = [(name, data.get("actor", {}).get("kind")) for name, data in site.events()]
    assert names[-3:] == [
        ("draw.folder.created", "key"),
        ("draw.board.moved", "key"),
        ("draw.board.moved", "key"),
    ]


def test_draw_move_board_needs_the_editor_role_and_a_valid_name(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    board = site.board()
    viewer = site.call("draw_move_board", {"board_id": board["id"], "folder": "Plans"}, "viewer")
    assert viewer.get("isError")
    assert "viewer role" in viewer["content"][0]["text"]
    bad = site.call("draw_move_board", {"board_id": board["id"], "folder": "x" * 101})
    assert bad.get("isError")
    assert "The name of a folder has 1 to 100 characters" in bad["content"][0]["text"]
    elsewhere = site.client.post(
        f"/api/workspaces/{site.other}/boards", json={"name": "Elsewhere"}
    ).json()
    missing = site.call("draw_move_board", {"board_id": elsewhere["id"], "folder": "Plans"})
    assert missing.get("isError")
    assert "not found" in missing["content"][0]["text"]
    elsewhere_folder = site.folder("Hidden", workspace=site.other)
    for unknown in (elsewhere_folder["id"], str(uuid.uuid4())):
        refused = site.call("draw_move_board", {"board_id": board["id"], "folder": unknown})
        assert refused.get("isError")
        assert f"no folder with the id {unknown}" in refused["content"][0]["text"]
    site.folder("Gone")

    def deleted_meanwhile(*args: object) -> None:
        raise folders.FolderMissing

    with monkeypatch.context() as patched:  # the folder is deleted between finding and holding it
        patched.setattr(folders, "held", deleted_meanwhile)
        late = site.call("draw_move_board", {"board_id": board["id"], "folder": "Gone"})
    assert late.get("isError")
    assert 'The folder "Gone" was deleted just now' in late["content"][0]["text"]
    assert [f["name"] for f in site.detail()["folders"]] == ["Gone"]
    site.client.delete(f"/api/folders/{site.detail()['folders'][0]['id']}").raise_for_status()
    monkeypatch.setattr(folders, "MAX_FOLDERS", 0)
    full = site.call("draw_move_board", {"board_id": board["id"], "folder": "Plans"})
    assert full.get("isError")
    assert "the most it may have" in full["content"][0]["text"]
    assert site.detail()["folders"] == []
    assert site.detail()["boards"][0]["folderId"] is None


def test_draw_copy_board_puts_the_copy_into_the_folder_of_the_original(site: Site) -> None:
    plans = site.folder("Plans")
    board = site.board(folderId=plans["id"])
    copied = site.call("draw_copy_board", {"board_id": board["id"], "name": "Plan 2"})
    assert not copied.get("isError"), copied
    new = copied["structuredContent"]["id"]
    assert {b["id"]: b["folderId"] for b in site.detail()["boards"]}[new] == plans["id"]


def _account_id(site: Site) -> str:
    return site.client.get("/api/session").json()["account"]["id"]
