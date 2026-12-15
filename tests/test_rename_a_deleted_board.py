"""Renaming a board that is deleted while the request runs.

The request checks the rights of the account, then reads the board again under its lock to store the
name. A board deleted in between is not found: the answer is 404 not_found, as it would be a moment
later, not a server error; nothing is stored and no rename is reported. Over MCP, draw_rename_board
says that the board was not found.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session as DbSession

from manypens.core import security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.models import Account
from manypens.draw import boards, mcp_tools
from manypens.draw.models import Board
from manypens.main import create_app

PASSWORD = "a-long-password"
OWNER = "ada@example.test"


@dataclass
class Site:
    client: TestClient
    database_url: str
    workspace: str
    key: str

    def new_board(self) -> str:
        r = self.client.post(f"/api/workspaces/{self.workspace}/boards", json={"name": "Plan"})
        assert r.status_code == 201, r.text
        return r.json()["id"]

    def delete(self, board: str) -> None:
        """Deletes the board directly in the database, as another request does."""
        engine = make_engine(self.database_url)
        try:
            with DbSession(engine) as db, db.begin():
                db.delete(db.get(Board, uuid.UUID(board)))
        finally:
            engine.dispose()

    def exists(self, board: str) -> bool:
        engine = make_engine(self.database_url)
        try:
            with DbSession(engine) as db:
                return db.get(Board, uuid.UUID(board)) is not None
        finally:
            engine.dispose()


@pytest.fixture
def site(clean_db: str, tmp_path: Path) -> Iterator[Site]:
    engine = make_engine(clean_db)
    try:
        with DbSession(engine) as db, db.begin():
            db.add(
                Account(
                    email=OWNER,
                    name="Ada",
                    password_hash=security.hash_password(PASSWORD),
                    is_admin=True,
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
    with TestClient(create_app(settings, announce_setup_key=False)) as client:
        token = client.get("/api/session").json()["csrfToken"]
        r = client.post(
            "/api/auth/login",
            json={"email": OWNER, "password": PASSWORD},
            headers={"X-CSRF-Token": token},
        )
        assert r.status_code == 200, r.text
        client.headers["X-CSRF-Token"] = r.json()["csrfToken"]
        ws = client.post("/api/workspaces", json={"name": "Team"}).json()["id"]
        key = client.post(
            f"/api/workspaces/{ws}/keys",
            json={"name": "Agent", "role": "editor", "expiresInDays": 1},
        ).json()["key"]
        yield Site(client, clean_db, ws, key)


@pytest.mark.parametrize("name", ["Plan", "Roadmap"], ids=["the same name", "a new name"])
def test_over_rest_a_board_deleted_after_the_check_is_not_found(
    site: Site, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    board = site.new_board()
    check = boards.board_for

    def checked_then_deleted(*args: Any, **kwargs: Any) -> Any:
        found = check(*args, **kwargs)
        site.delete(board)
        return found

    renamed: list[Any] = []
    monkeypatch.setattr(boards, "board_for", checked_then_deleted)
    monkeypatch.setattr(boards, "renamed", lambda *args: renamed.append(args))
    r = site.client.patch(f"/api/boards/{board}", json={"name": name})
    assert (r.status_code, r.json()) == (404, {"detail": {"code": "not_found"}})
    assert renamed == []
    assert not site.exists(board)


def test_over_mcp_a_board_deleted_before_the_name_is_stored_is_not_found(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    board = site.new_board()
    in_threads = mcp_tools.run_in_threadpool

    async def deleted_first(func: Callable[..., Any], *args: Any) -> Any:
        if func.__name__ == "rename":  # the step that locks the board and stores the name
            site.delete(board)
        return await in_threads(func, *args)

    monkeypatch.setattr(mcp_tools, "run_in_threadpool", deleted_first)
    call = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "draw_rename_board",
            "arguments": {"board_id": board, "name": "Roadmap"},
        },
    }
    r = site.client.post(
        "/mcp",
        json=call,
        headers={
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {site.key}",
            "MCP-Protocol-Version": "2025-06-18",
        },
    )
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert result.get("isError"), result
    assert "not found" in result["content"][0]["text"]
