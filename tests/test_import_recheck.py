"""An import checks the permissions of whoever imports again right before it writes
(manypens.draw.boardio.may_still_import).

The role was checked when the import began, before its file was read (up to 300 s), parsed and
checked. Whoever was lowered to viewer, removed from the workspace, or disabled meanwhile still
wrote elements and images into the board, or created a board. Now such an import ends with 403
forbidden, and nothing is written: the board, its images and the boards of the workspace are as
before. The change is made while the file arrives, through the API of the admin, as it would be in
the browser.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from conftest import SQLITE
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from manypens.core import auth
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.draw import boardio
from manypens.draw.models import Board, BoardImage, BoardUpdate, Image
from manypens.main import create_app

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "schema" / "examples" / "example-board.json"  # elements and an embedded image
ADMIN = "admin@example.test"
EDITOR = "eddy@example.test"
PASSWORD = "a-long-password"


def client(app: FastAPI) -> TestClient:
    c = TestClient(app)

    def add_csrf(request: Any) -> None:
        if request.method != "GET":
            request.headers["X-CSRF-Token"] = c.get("/api/session").json()["csrfToken"]

    c.get("/api/session")
    c.event_hooks["request"] = [add_csrf]
    return c


def signed_in(app: FastAPI, email: str) -> TestClient:
    c = client(app)
    r = c.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return c


@dataclass
class Site:
    app: FastAPI
    db_url: str
    data: Path
    admin: TestClient
    editor: TestClient
    ws: str
    board: str
    editor_id: str


@pytest.fixture
def site(clean_db: str, tmp_path: Path) -> Iterator[Site]:
    """The application runs without its lifespan (TestClient outside `with`): the connections of
    its database pool are closed at the end, else they stay open for the rest of the test process
    (with 4 workers on PostgreSQL they used up the connections of the cluster)."""
    settings = Settings(
        database_url=clean_db,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        smtp_host="",
        data_dir=tmp_path / "data",
    )
    app = create_app(settings, announce_setup_key=False)
    engine = make_engine(clean_db)
    try:
        key = auth.ensure_setup_key(engine)
    finally:
        engine.dispose()
    setup = {"setupKey": key, "email": ADMIN, "name": "Ada", "password": PASSWORD}
    assert client(app).post("/api/setup", json=setup).status_code == 200
    admin = signed_in(app, ADMIN)
    link = admin.post("/api/admin/invitations", json={"email": EDITOR}).json()["link"]
    body = {"token": link.split("#token=")[1], "name": "Eddy", "password": PASSWORD}
    assert client(app).post("/api/auth/register", json=body).status_code == 200
    ws = admin.post("/api/workspaces", json={"name": "Team"}).json()["id"]
    board = admin.post(f"/api/workspaces/{ws}/boards", json={"name": "Plan"}).json()["id"]
    r = admin.post(f"/api/workspaces/{ws}/members", json={"email": EDITOR, "role": "editor"})
    assert r.status_code == 201, r.text
    editor = signed_in(app, EDITOR)
    editor_id = editor.get("/api/session").json()["account"]["id"]
    try:
        yield Site(app, clean_db, tmp_path / "data", admin, editor, ws, board, editor_id)
    finally:
        app.state.engine.dispose()


def stored(site: Site) -> dict[str, Any]:
    """What an import writes: the updates of the boards, the boards of the workspace, the images and
    their files."""
    engine = make_engine(site.db_url)
    try:
        with DbSession(engine) as db:
            found = {
                "updates": db.execute(
                    select(BoardUpdate.board_id, BoardUpdate.data).order_by(BoardUpdate.id)
                ).all(),
                "boards": db.scalar(select(func.count()).select_from(Board)),
                "images": db.scalar(select(func.count()).select_from(Image)),
                "board images": db.scalar(select(func.count()).select_from(BoardImage)),
            }
    finally:
        engine.dispose()
    images = site.data / "images"
    found["files"] = sorted(str(p) for p in images.rglob("*")) if images.exists() else []
    return found


def import_slowly(site: Site, path: str, meanwhile: Callable[[], None]) -> tuple[int, Any]:
    """The import of the example board through the application, its file in two halves: after the
    first one `meanwhile` runs (in a thread, as another request of the admin), then the rest
    comes."""
    body = EXAMPLE.read_bytes()
    halves = [body[: len(body) // 2], body[len(body) // 2 :]]
    c = site.editor
    raw = [
        (b"host", b"testserver"),
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
        (b"cookie", "; ".join(f"{k}={v}" for k, v in c.cookies.items()).encode()),
        (b"x-csrf-token", c.get("/api/session").json()["csrfToken"].encode()),
        (b"origin", b"http://testserver"),
    ]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": raw,
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }
    sent = 0
    answer: dict[str, Any] = {"status": 0, "body": b""}

    async def receive() -> dict:
        nonlocal sent
        if sent == 1:
            await asyncio.to_thread(meanwhile)
        if sent >= len(halves):
            await asyncio.sleep(3600)
        sent += 1
        return {"type": "http.request", "body": halves[sent - 1], "more_body": sent < len(halves)}

    async def send(message: dict) -> None:
        if message["type"] == "http.response.start":
            answer["status"] = message["status"]
        elif message["type"] == "http.response.body":
            answer["body"] += message.get("body", b"")

    asyncio.run(asyncio.wait_for(site.app(scope, receive, send), 60))
    return answer["status"], json.loads(answer["body"])


def changes(site: Site) -> dict[str, Callable[[], None]]:
    member = f"/api/workspaces/{site.ws}/members/{site.editor_id}"

    def lowered() -> None:
        r = site.admin.patch(member, json={"role": "viewer"})
        assert r.status_code == 200, r.text

    def removed() -> None:
        r = site.admin.delete(member)
        assert r.status_code in (200, 204), r.text

    def disabled() -> None:
        r = site.admin.patch(f"/api/admin/accounts/{site.editor_id}", json={"disabled": True})
        assert r.status_code == 200, r.text

    def nothing() -> None:
        pass

    return {"lowered to viewer": lowered, "removed": removed, "disabled": disabled, "none": nothing}


@pytest.mark.parametrize("change", ["lowered to viewer", "removed", "disabled"])
@pytest.mark.parametrize("into", ["the board", "a new board"])
def test_an_import_whose_permission_ends_while_its_file_arrives_writes_nothing(
    site: Site, change: str, into: str
) -> None:
    path = (
        f"/api/boards/{site.board}/import"
        if into == "the board"
        else f"/api/workspaces/{site.ws}/boards/import"
    )
    before = stored(site)
    status, body = import_slowly(site, path, changes(site)[change])
    assert (status, body) == (403, {"detail": {"code": "forbidden"}})
    assert stored(site) == before


@pytest.mark.parametrize("into", ["the board", "a new board"])
def test_an_import_without_a_change_meanwhile_is_written(site: Site, into: str) -> None:
    """The same import, without a change while the file arrives: it is written, with its image."""
    path = (
        f"/api/boards/{site.board}/import"
        if into == "the board"
        else f"/api/workspaces/{site.ws}/boards/import"
    )
    before = stored(site)
    status, body = import_slowly(site, path, changes(site)["none"])
    assert status == (200 if into == "the board" else 201), body
    after = stored(site)
    assert len(after["updates"]) > len(before["updates"])
    assert after["images"] == before["images"] + 1
    assert after["boards"] == before["boards"] + (into == "a new board")


# --- Between the two checks --------------------------------------------------------------------
#
# The first check comes before the work (the images are re-encoded, the elements get new ids), the
# second one right before anything is written, with the board held (Hub.add). A change between them
# is made through a hook in the work (remap), not by timing: the import then knows nothing about it
# but the second check. Its images were stored before that check: they stayed, with their files,
# after the 403. Now they are written only with the elements, in their transaction.


@pytest.mark.parametrize("change", ["lowered to viewer", "removed", "disabled"])
@pytest.mark.parametrize("into", ["the board", "a new board"])
def test_an_import_whose_permission_ends_between_the_two_checks_writes_nothing(
    site: Site, change: str, into: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = (
        f"/api/boards/{site.board}/import"
        if into == "the board"
        else f"/api/workspaces/{site.ws}/boards/import"
    )
    made = []
    remap = boardio.remap

    def hook(*args: Any, **kwargs: Any) -> Any:
        if not made:  # once: the admin changes the permission, then the work goes on
            made.append(change)
            changes(site)[change]()
        return remap(*args, **kwargs)

    monkeypatch.setattr(boardio, "remap", hook)
    before = stored(site)
    r = site.editor.post(
        path, content=EXAMPLE.read_bytes(), headers={"content-type": "application/json"}
    )
    assert made == [change], "the hook between the two checks did not run"
    assert (r.status_code, r.json()) == (403, {"detail": {"code": "forbidden"}})
    assert stored(site) == before


@pytest.mark.parametrize("into", ["the board", "a new board"])
def test_the_hook_between_the_checks_leaves_an_unchanged_import_alone(
    site: Site, into: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same hook without a change: the import is written, with its image and its file."""
    path = (
        f"/api/boards/{site.board}/import"
        if into == "the board"
        else f"/api/workspaces/{site.ws}/boards/import"
    )
    remap = boardio.remap
    ran = []
    monkeypatch.setattr(boardio, "remap", lambda *a, **k: ran.append(1) or remap(*a, **k))
    before = stored(site)
    r = site.editor.post(
        path, content=EXAMPLE.read_bytes(), headers={"content-type": "application/json"}
    )
    assert r.status_code == (200 if into == "the board" else 201), r.text
    assert ran
    after = stored(site)
    assert after["images"] == before["images"] + 1
    assert after["board images"] == before["board images"] + 1
    assert len(after["files"]) > len(before["files"])


@pytest.mark.parametrize("change", ["lowered to viewer", "removed", "disabled"])
def test_an_import_whose_permission_ended_before_the_work_does_not_do_it(
    site: Site, change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first check comes before the work: an import whose permission ended while its file
    arrived ends there, before its images are re-encoded and its elements get new ids (seconds for
    a large file); the second check alone would end it only after that work."""
    work: list[str] = []
    encode, remap = boardio.encode_images, boardio.remap
    monkeypatch.setattr(boardio, "encode_images", lambda *a: work.append("encode") or encode(*a))
    monkeypatch.setattr(boardio, "remap", lambda *a: work.append("remap") or remap(*a))
    before = stored(site)
    status, body = import_slowly(site, f"/api/boards/{site.board}/import", changes(site)[change])
    assert (status, body) == (403, {"detail": {"code": "forbidden"}})
    assert work == []
    assert stored(site) == before


# --- Between the last check and the commit --------------------------------------------------------
#
# The last check runs in the transaction that writes the import (Hub._append_parts), after its
# rows and right before its commit; before, it ran before that transaction, and a change committed
# while the parts were written (the whole duration of _append_parts) was not seen. The hook makes
# the change inside the transaction, through the API of the admin, before the rows of the images.
# SQLite takes its write lock for the whole transaction, so no change can commit inside it:
# PostgreSQL only.


@pytest.mark.skipif(SQLITE, reason="SQLite: no other write commits while the import writes")
@pytest.mark.parametrize("change", ["lowered to viewer", "removed", "disabled"])
@pytest.mark.parametrize("into", ["the board", "a new board"])
def test_a_change_committed_while_the_import_writes_is_seen_by_the_last_check(
    site: Site, change: str, into: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = (
        f"/api/boards/{site.board}/import"
        if into == "the board"
        else f"/api/workspaces/{site.ws}/boards/import"
    )
    made = []
    store = boardio.store_images

    def hook(*args: Any, **kwargs: Any) -> Any:
        made.append(change)
        changes(site)[change]()
        return store(*args, **kwargs)

    monkeypatch.setattr(boardio, "store_images", hook)
    before = stored(site)
    r = site.editor.post(
        path, content=EXAMPLE.read_bytes(), headers={"content-type": "application/json"}
    )
    assert made == [change], "the hook in the transaction did not run"
    assert (r.status_code, r.json()) == (403, {"detail": {"code": "forbidden"}})
    assert stored(site) == before


# --- Between the last check and the commit itself -------------------------------------------------
#
# After the last check the import still writes the files of its images and commits. On PostgreSQL
# (READ COMMITTED) a change committed in that time was not seen by the check, and the import was
# stored all the same. The check now holds the rows it read until the commit (FOR SHARE): the
# change waits for the commit of the import. The hook runs where the files are written and makes
# the change in a connection of its own, which gives up waiting for a lock after LOCK_TIMEOUT.

LOCK_TIMEOUT = "1s"


def change_in_sql(site: Site, change: str) -> Callable[[], str]:
    """The change of `change` as one statement in a connection of its own; what became of it:
    "made", or "waited" when it waited for a lock longer than LOCK_TIMEOUT (and was rolled back)."""
    statement = {
        "lowered to viewer": "UPDATE memberships SET role = 'viewer' "
        "WHERE workspace_id = :ws AND account_id = :account",
        "removed": "DELETE FROM memberships WHERE workspace_id = :ws AND account_id = :account",
        "disabled": "UPDATE accounts SET disabled = true WHERE id = :account",
    }[change]

    def run() -> str:
        from sqlalchemy import text
        from sqlalchemy.exc import OperationalError

        engine = make_engine(site.db_url)
        try:
            with engine.connect() as connection:
                connection.execute(text(f"SET lock_timeout = '{LOCK_TIMEOUT}'"))
                try:
                    connection.execute(text(statement), {"ws": site.ws, "account": site.editor_id})
                except OperationalError as exc:
                    return "waited" if "lock timeout" in str(exc) else f"failed: {exc}"
                connection.commit()
                return "made"
        finally:
            engine.dispose()

    return run


@pytest.mark.skipif(SQLITE, reason="SQLite: no other write commits while the import writes")
@pytest.mark.parametrize("change", ["lowered to viewer", "removed", "disabled"])
@pytest.mark.parametrize("into", ["the board", "a new board"])
def test_a_change_after_the_last_check_waits_for_the_commit_of_the_import(
    site: Site, change: str, into: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = (
        f"/api/boards/{site.board}/import"
        if into == "the board"
        else f"/api/workspaces/{site.ws}/boards/import"
    )
    images = site.app.state.images
    save = images.save
    outcome: list[str] = []

    def hook(name: str, content: bytes) -> None:
        outcome.append(change_in_sql(site, change)())
        save(name, content)

    monkeypatch.setattr(images, "save", hook)
    before = stored(site)
    r = site.editor.post(
        path, content=EXAMPLE.read_bytes(), headers={"content-type": "application/json"}
    )
    assert outcome == ["waited"], "the change did not wait for the commit of the import"
    # Checked before the change: the import is stored, with its image
    assert r.status_code == (200 if into == "the board" else 201), r.text
    after = stored(site)
    assert after["images"] == before["images"] + 1
    assert after["boards"] == before["boards"] + (into == "a new board")
    # After the commit the change goes through, and the next import is refused
    assert change_in_sql(site, change)() == "made"
    r = site.editor.post(
        path, content=EXAMPLE.read_bytes(), headers={"content-type": "application/json"}
    )
    assert r.status_code in (401, 403, 404), r.text
