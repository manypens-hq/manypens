"""Names that were stored before the rule of names refused line and paragraph separators and the
controls of the text direction.

- Renaming a board to its current name passes, in the web interface and over MCP, even if that
  name breaks the rule today: the rename form sends the name unchanged when it is only saved.
  Whether the name is the current one is decided under the lock of the board, against the name
  stored then: if someone renamed the board in the meantime, the old name is a new name again and
  has to follow the rule.
- Importing a file whose name is made only of controls of the text direction gives the board the
  name "Imported board" instead of failing; an empty name is still refused.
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
from manypens.draw.boardio import FORMAT, IMPORTED_NAME
from manypens.draw.models import Board
from manypens.main import create_app

PASSWORD = "a-long-password"
OWNER = "ada@example.test"
STORED = "Plan\N{RIGHT-TO-LEFT OVERRIDE}B\N{POP DIRECTIONAL FORMATTING}"
NAME_REFUSED = {"detail": {"code": "name_control_characters"}}


@dataclass
class Site:
    client: TestClient
    database_url: str
    workspace: str
    board: str
    key: str

    def set_name(self, name: str) -> None:
        """Stores the name directly, as a version before the rule did, or as someone else does."""
        engine = make_engine(self.database_url)
        try:
            with DbSession(engine) as db, db.begin():
                db.get(Board, uuid.UUID(self.board)).name = name
        finally:
            engine.dispose()

    def name(self) -> str:
        return self.client.get(f"/api/boards/{self.board}").json()["name"]

    def rename_over_mcp(self, name: str) -> dict[str, Any]:
        """The result of draw_rename_board, called with a JSON-RPC request of its own."""
        call = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "draw_rename_board",
                "arguments": {"board_id": self.board, "name": name},
            },
        }
        headers = {
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {self.key}",
            "MCP-Protocol-Version": "2025-06-18",
        }
        r = self.client.post("/mcp", json=call, headers=headers)
        assert r.status_code == 200, r.text
        return r.json()["result"]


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
        board = client.post(f"/api/workspaces/{ws}/boards", json={"name": "Plan"}).json()["id"]
        body = {"name": "Agent", "role": "editor", "expiresInDays": 1}
        key = client.post(f"/api/workspaces/{ws}/keys", json=body).json()["key"]
        yield Site(client, clean_db, ws, board, key)


def test_the_current_name_passes_when_it_is_saved_unchanged(site: Site) -> None:
    site.set_name(STORED)
    r = site.client.patch(f"/api/boards/{site.board}", json={"name": f" {STORED} "})
    assert (r.status_code, r.json()["name"]) == (200, STORED)
    result = site.rename_over_mcp(STORED)
    assert not result.get("isError"), result
    assert (result["structuredContent"]["name"], result["structuredContent"]["changed"]) == (
        STORED,
        False,
    )
    assert site.name() == STORED


def test_over_rest_the_name_stored_when_the_board_is_locked_counts(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The board is renamed by someone else after the request read it: the name it had is no
    longer the current one, and it has to follow the rule."""
    site.set_name(STORED)
    read_board = boards.board_for

    def read_then_renamed_elsewhere(*args: Any, **kwargs: Any):
        found = read_board(*args, **kwargs)
        site.set_name("Renamed meanwhile")
        return found

    monkeypatch.setattr(boards, "board_for", read_then_renamed_elsewhere)
    r = site.client.patch(f"/api/boards/{site.board}", json={"name": STORED})
    assert (r.status_code, r.json()) == (422, NAME_REFUSED)
    monkeypatch.undo()
    assert site.name() == "Renamed meanwhile"


def test_over_mcp_the_name_stored_when_the_board_is_locked_counts(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.set_name(STORED)
    in_threads = mcp_tools.run_in_threadpool

    async def renamed_elsewhere_first(func: Callable[..., Any], *args: Any) -> Any:
        if func.__name__ == "rename":  # the step that locks the board and stores the name
            site.set_name("Renamed meanwhile")
        return await in_threads(func, *args)

    monkeypatch.setattr(mcp_tools, "run_in_threadpool", renamed_elsewhere_first)
    result = site.rename_over_mcp(STORED)
    monkeypatch.undo()
    assert result.get("isError"), result
    assert "direction of the text" in result["content"][0]["text"]
    assert site.name() == "Renamed meanwhile"


def import_file(site: Site, name: str):
    doc = {"format": FORMAT, "name": name, "elements": []}
    return site.client.post(f"/api/workspaces/{site.workspace}/boards/import", json=doc)


@pytest.mark.parametrize(
    "name",
    [
        "\N{RIGHT-TO-LEFT OVERRIDE}",
        " \N{LEFT-TO-RIGHT ISOLATE}\N{POP DIRECTIONAL ISOLATE} ",
        "\N{RIGHT-TO-LEFT EMBEDDING}\N{LINE SEPARATOR}\N{POP DIRECTIONAL FORMATTING}",
    ],
    ids=["one override", "an isolate with spaces", "an embedding with a line separator"],
)
def test_a_file_named_only_with_controls_of_the_direction_is_imported_as_imported_board(
    site: Site, name: str
) -> None:
    r = import_file(site, name)
    assert r.status_code == 201, r.text
    assert r.json()["name"] == IMPORTED_NAME == "Imported board"


@pytest.mark.parametrize(
    ("name", "code"),
    [
        (" ", "name_invalid"),
        ("\N{LINE SEPARATOR}", "name_invalid"),
        ("Plan\tB", "name_control_characters"),
    ],
    ids=["space", "line separator alone", "tab"],
)
def test_other_names_of_a_file_are_checked_as_before(site: Site, name: str, code: str) -> None:
    r = import_file(site, name)
    assert (r.status_code, r.json()) == (422, {"detail": {"code": code}})
