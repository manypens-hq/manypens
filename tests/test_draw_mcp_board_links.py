"""The address of a board in the answers of the MCP tools of Draw:

- draw_create_board, draw_copy_board, draw_rename_board, draw_move_board, draw_list_boards,
  draw_read_board, draw_create_elements, and draw_update_elements answer with the address of the
  page of the board in the browser (`url`, and a sentence in the text): the configured base URL
  without a trailing slash, the path of the whiteboard, and the page of the board, /draw/b/<id>
  (tests/e2e/test_mcp_board_link.py opens it in the browser); draw_delete_elements and
  draw_render_png do not;
- the address is that of the page for signed-in members: no answer holds a read link or its
  token, also for a board that has one;
- only a base URL that is configured counts: without one (or with an empty one) there is no
  `url` at all, also not the address of host and port that stands in for it, and the text says
  that the server has no base_url set, how it gets one, and that the board is found by its name;
- the headers of a request (Host, Origin, X-Forwarded-*, Forwarded) never change the address,
  also not from a trusted proxy;
- the descriptions of the tools, the instructions of the server, and the drawing guide tell an
  agent when to give the person the link, and that it is no read link.

The application runs in the test process with the settings of each test; workspace and access
key are written to the database directly, everything else goes through the MCP endpoint.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session as DbSession

from manypens.core import security
from manypens.core.config import Settings, load_settings
from manypens.core.db import make_engine
from manypens.core.models import ApiKey, Workspace, utcnow
from manypens.draw import guide, mcp_tools, pages
from manypens.draw.models import ReadLink
from manypens.draw.tool import INTERFACE, board_url
from manypens.main import create_app

HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
BASE = "https://board.example.org"
PROXY = "10.0.0.5"
# Addresses a client may send in the headers of its request: none of them may show up in a link
FOREIGN = {
    "Host": "localhost:9999",
    "Origin": "http://localhost:9999",
    "X-Forwarded-Host": "evil.example",
    "X-Forwarded-Proto": "http",
    "X-Forwarded-Port": "8443",
    "X-Forwarded-Prefix": "/elsewhere",
    "X-Forwarded-For": "203.0.113.7",
    "Forwarded": "for=203.0.113.7;host=evil.example;proto=http",
}
LINKED_TOOLS = (
    "draw_create_board",
    "draw_copy_board",
    "draw_rename_board",
    "draw_move_board",
    "draw_list_boards",
    "draw_read_board",
    "draw_create_elements",
    "draw_update_elements",
    "draw_create_mermaid",
    "draw_create_tab",
)
UNLINKED_TOOLS = ("draw_delete_elements", "draw_render_png")
NO_LINK = "the server has no base_url set (MP_BASE_URL or base_url in manypens.toml gives links)"


class Site:
    """An application with a workspace and an editor key for it, called over MCP."""

    def __init__(self, client: TestClient, key: str, database_url: str) -> None:
        self.client = client
        self.key = key
        self.database_url = database_url

    def call(
        self, tool: str, arguments: dict | None = None, headers: dict | None = None
    ) -> tuple[str, dict]:
        """The text and the structured content of a successful call."""
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments or {}},
        }
        r = self.client.post(
            "/mcp",
            content=json.dumps(body),
            headers={**HEADERS, "Authorization": f"Bearer {self.key}", **(headers or {})},
        )
        assert r.status_code == 200, r.text[:300]
        result = r.json()["result"]
        text = "".join(c.get("text", "") for c in result["content"])
        assert not result.get("isError"), text
        return text, result.get("structuredContent") or {}

    def read_link(self, board: str) -> str:
        """A read link of the board, as the web interface makes it: the database holds the hash
        of its token and the first characters; the token is returned."""
        token = security.new_token()
        engine = make_engine(self.database_url)
        with DbSession(engine) as db, db.begin():
            db.add(
                ReadLink(
                    board_id=uuid.UUID(board),
                    token_hash=security.sha256_hex(token),
                    prefix=token[:6],
                )
            )
        engine.dispose()
        return token

    def answers(
        self, headers: dict | None = None, read_link: list[str] | None = None
    ) -> dict[str, tuple[str, dict]]:
        """The answer of each tool that may name the address of a board, and of those that do not,
        for a new board with elements and its copy. With `read_link` (a list), the board gets a
        read link right after it was created, and its token is added to the list."""
        answers = {}

        def call(tool: str, arguments: dict | None = None) -> tuple[str, dict]:
            answers[tool] = self.call(tool, arguments, headers)
            return answers[tool]

        board = call("draw_create_board", {"name": "Plan"})[1]["id"]
        if read_link is not None:
            read_link.append(self.read_link(board))
        shapes = [
            {"type": "rectangle", "x": 0, "y": 0, "width": 160, "height": 80, "label": "Start"},
            {"type": "ellipse", "x": 240, "y": 0, "width": 160, "height": 80},
        ]
        ids = call("draw_create_elements", {"board_id": board, "elements": shapes})[1]["ids"]
        change = [{"id": ids[0], "label": "Begin"}]
        call("draw_update_elements", {"board_id": board, "elements": change})
        call("draw_create_mermaid", {"board_id": board, "mermaid": "flowchart LR\nA --> B"})
        call("draw_rename_board", {"board_id": board, "name": "Roadmap"})
        call("draw_copy_board", {"board_id": board, "name": "Roadmap copy"})
        call("draw_move_board", {"board_id": board, "folder": "Plans"})
        call("draw_list_boards")
        call("draw_read_board", {"board_id": board})
        call("draw_render_png", {"board_id": board})
        call("draw_delete_elements", {"board_id": board, "ids": [ids[1]]})
        call("draw_create_tab", {"board_id": board, "name": "Details"})
        return answers


@pytest.fixture
def no_settings_from_outside(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """No MP_* variable of the development environment (MP_BASE_URL above all), and an empty data
    directory without manypens.toml."""
    for name in list(os.environ):
        if name.startswith("MP_") and name not in ("MP_TEST_DATABASE",):
            monkeypatch.delenv(name)
    data = tmp_path / "data"
    data.mkdir()
    return data


@pytest.fixture
def make_site(clean_db: str, no_settings_from_outside: Path) -> Iterator[Callable[..., Site]]:
    """Starts an application with the given settings and the address of the test client (its Host
    header), and gives a Site with an editor key."""
    clients: list[TestClient] = []

    def make(client_url: str = "http://127.0.0.1:8100", peer: str = "127.0.0.1", **given) -> Site:
        settings = Settings(
            database_url=clean_db,
            secret_key="s" * 40,
            data_dir=no_settings_from_outside,
            smtp_host="",
            **given,
        )
        app = create_app(settings, announce_setup_key=False)
        token = "mp_" + uuid.uuid4().hex + uuid.uuid4().hex
        engine = make_engine(clean_db)
        with DbSession(engine) as db, db.begin():
            workspace = Workspace(name=f"Team {uuid.uuid4().hex[:6]}")
            db.add(workspace)
            db.flush()
            db.add(
                ApiKey(
                    workspace_id=workspace.id,
                    name="Planner",
                    role="editor",
                    key_hash=security.sha256_hex(token),
                    prefix=token[:12],
                    expires_at=utcnow() + timedelta(days=1),
                )
            )
        engine.dispose()
        client = TestClient(app, base_url=client_url, client=(peer, 4711))
        client.__enter__()
        clients.append(client)
        return Site(client, token, clean_db)

    yield make
    for client in clients:
        client.__exit__(None, None, None)


def urls_of(answer: tuple[str, dict]) -> list[str]:
    """Every url field of a structured answer, however deeply nested."""
    found: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, inner in value.items():
                if key == "url":
                    found.append(inner)
                walk(inner)
        elif isinstance(value, list):
            for inner in value:
                walk(inner)

    walk(answer[1])
    return found


def check_links(answers: dict[str, tuple[str, dict]], base: str) -> None:
    """Every answer gives the address of its board under `base`, in its text and as url."""
    board = answers["draw_create_board"][1]["id"]
    copy = answers["draw_copy_board"][1]["id"]
    link, copy_link = f"{base}/draw/b/{board}", f"{base}/draw/b/{copy}"
    text, data = answers["draw_create_board"]
    assert data == {"id": board, "name": "Plan", "url": link}
    assert text.endswith(f"The board in the browser: {link}"), text
    for tool in ("draw_create_elements", "draw_update_elements"):
        text, data = answers[tool]
        assert data["url"] == link, tool
        assert text.endswith(f"\nThe board in the browser: {link}"), text
    check_unlinked(answers)
    text, data = answers["draw_rename_board"]
    assert data == {"id": board, "name": "Roadmap", "changed": True, "url": link}
    assert text.endswith(f"The board in the browser: {link}"), text
    text, data = answers["draw_copy_board"]
    assert (data["id"], data["name"], data["url"]) == (copy, "Roadmap copy", copy_link)
    assert data["source"] == {"id": board, "name": "Roadmap"}  # the original has no url here
    assert text.endswith(f"The copy in the browser: {copy_link}"), text
    text, data = answers["draw_move_board"]
    assert (data["id"], data["name"], data["url"]) == (board, "Roadmap", link)
    assert text.endswith(f"The board in the browser: {link}"), text
    text, data = answers["draw_list_boards"]
    listed = {b["id"]: b for b in data["boards"]}
    assert (listed[board]["url"], listed[copy]["url"]) == (link, copy_link)
    fields = frozenset({"id", "name", "updatedAt", "folder", "url"})
    assert {frozenset(b) for b in data["boards"]} == {fields}
    assert (
        f"- Roadmap (id {board}, changed {listed[board]['updatedAt']}, folder Plans): {link}"
        in text
    )
    assert f"- Roadmap copy (id {copy}, changed {listed[copy]['updatedAt']}): {copy_link}" in text
    assert "base_url" not in text
    text, data = answers["draw_read_board"]
    assert data["url"] == link
    assert set(data) == {"board", "images", "summary", "tab", "tabs", "url"}
    assert set(data["board"]) == {"format", "name", "elements"}  # the board format has no url
    one_tab = 'The board has one tab: "Page 1" (id main).'
    where = f"The board in the browser: {link}"
    assert f"\n\n{one_tab}\n{where}\n\nBoard as manypens-board/v1:\n" in text
    text, data = answers["draw_create_tab"]
    tab = data["tab"]["id"]
    assert data == {"tab": {"id": tab, "name": "Details"}, "url": f"{link}?tab={tab}"}
    assert text.endswith(f"The tab in the browser: {link}?tab={tab}"), text
    for tool, answer in answers.items():
        assert "base_url" not in answer[0], tool


def check_unlinked(answers: dict[str, tuple[str, dict]]) -> None:
    """Deleting elements and rendering name no address and say nothing about one."""
    text, data = answers["draw_delete_elements"]
    assert set(data) == {"ids", "applied"}
    assert data["applied"] is True
    assert text.startswith("1 element deleted: "), text
    assert "\n" not in text
    text, data = answers["draw_render_png"]
    assert data == {}
    for tool in UNLINKED_TOOLS:
        text = answers[tool][0]
        for part in ("link", "/draw/b/", "base_url"):
            assert part not in text, (tool, part)


def check_no_links(answers: dict[str, tuple[str, dict]]) -> None:
    """No answer has a url, and the text says why and where the board is found."""
    for tool, answer in answers.items():
        assert urls_of(answer) == [], tool
        assert "/draw/b/" not in answer[0], tool
        assert "http" not in answer[0], tool
    check_unlinked(answers)
    board = answers["draw_create_board"][1]["id"]
    text, data = answers["draw_create_board"]
    assert data == {"id": board, "name": "Plan"}
    for tool in ("draw_create_elements", "draw_update_elements"):
        text, data = answers[tool]
        assert "url" not in data, tool
        assert text.endswith(
            f'\nThere is no link to the board: {NO_LINK}. People find it by its name "Plan" in '
            "the list of boards of the workspace."
        ), text
    text, data = answers["draw_create_board"]
    assert text.endswith(
        f"There is no link to the board: {NO_LINK}. People find it by its name "
        '"Plan" in the list of boards of the workspace.'
    ), text
    text, data = answers["draw_rename_board"]
    assert data == {"id": board, "name": "Roadmap", "changed": True}
    assert f'There is no link to the board: {NO_LINK}. People find it by its name "Roadmap"' in text
    text, _ = answers["draw_copy_board"]
    assert (
        f'There is no link to the copy: {NO_LINK}. People find it by its name "Roadmap copy"'
        in text
    )
    text, data = answers["draw_move_board"]
    assert "url" not in data
    assert f'There is no link to the board: {NO_LINK}. People find it by its name "Roadmap"' in text
    text, data = answers["draw_list_boards"]
    fields = frozenset({"id", "name", "updatedAt", "folder"})
    assert {frozenset(b) for b in data["boards"]} == {fields}
    assert text.count(NO_LINK) == 1  # once for the list, not per board
    assert text.endswith(
        f"There are no links to the boards: {NO_LINK}. People find a board by its name in the "
        "list of boards of the workspace."
    ), text
    text, data = answers["draw_read_board"]
    assert set(data) == {"board", "images", "summary", "tab", "tabs"}
    assert f'one tab: "Page 1" (id main).\nThere is no link to the board: {NO_LINK}.' in text
    text, data = answers["draw_create_tab"]
    assert set(data) == {"tab"}
    assert text.endswith(
        f'There is no link to the board: {NO_LINK}. People find it by its name "Roadmap" in the '
        "list of boards of the workspace."
    ), text


# --- With a base URL ---------------------------------------------------------------------------


@pytest.mark.parametrize("given", [BASE, BASE + "/"], ids=["without slash", "with slash"])
def test_each_board_tool_answers_with_the_address_of_the_board(
    make_site: Callable[..., Site], given: str
) -> None:
    site = make_site(client_url=BASE, base_url=given)
    check_links(site.answers(), BASE)


def test_a_base_url_with_a_path_keeps_it() -> None:
    board = uuid.uuid4()
    assert board_url("https://example.org/boards/", board) == (
        f"https://example.org/boards/draw/b/{board}"
    )


# --- Without a base URL ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "given",
    [{}, {"host": "0.0.0.0"}, {"host": "127.0.0.1", "port": 8100}, {"base_url": ""}],
    ids=["nothing", "every address", "this machine", "empty"],
)
def test_without_a_base_url_no_board_tool_answers_with_an_address(
    make_site: Callable[..., Site], given: dict
) -> None:
    """The address of host and port stands in for a missing base URL in the settings (for mails
    and the origin checks); for a link it is no address: on 0.0.0.0 it would be the loopback
    address, which no other machine opens."""
    site = make_site(**given)
    settings = site.client.app.state.settings  # type: ignore[attr-defined]
    assert settings.base_url == "http://127.0.0.1:8100"
    assert not settings.base_url_given
    check_no_links(site.answers())


def test_an_empty_list_of_boards_needs_no_note(make_site: Callable[..., Site]) -> None:
    text, data = make_site().call("draw_list_boards")
    assert data == {"boards": [], "folders": []}
    assert text == "0 boards in the workspace:\n(no boards)"


# --- The headers of a request ------------------------------------------------------------------


@pytest.mark.parametrize("trusted", [[], [PROXY]], ids=["no proxy", "trusted proxy"])
@pytest.mark.parametrize("configured", [True, False], ids=["base_url", "no base_url"])
def test_the_headers_of_a_request_do_not_change_the_address(
    make_site: Callable[..., Site], trusted: list[str], configured: bool
) -> None:
    """A client chooses its Host, Origin, and forwarded headers; a link built from them could lead
    the person elsewhere. Even from a trusted proxy they change nothing."""
    given: dict[str, Any] = {"trusted_proxies": trusted}
    if configured:
        given["base_url"] = BASE
    site = make_site(
        client_url=BASE if configured else "http://127.0.0.1:8100", peer=PROXY, **given
    )
    answers = site.answers(FOREIGN)
    if configured:
        check_links(answers, BASE)
    else:
        check_no_links(answers)
    for tool, (text, data) in answers.items():
        shown = text + json.dumps(data)
        # With the colon of a port: ids and times may hold the digits, never after a colon
        for part in ("localhost", ":9999", "evil.example", ":8443", "elsewhere", "203.0.113.7"):
            assert part not in shown, (tool, part)


# --- The settings ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("environment", "toml", "given", "url"),
    [
        ({"MP_BASE_URL": BASE}, None, {}, BASE),
        ({}, f'base_url = "{BASE}"', {}, BASE),
        ({}, None, {"base_url": BASE}, BASE),
        ({"MP_BASE_URL": ""}, None, {}, None),
        ({}, 'base_url = ""', {}, None),
        ({"MP_BASE_URL": ""}, f'base_url = "{BASE}"', {}, None),
        ({}, None, {"host": "0.0.0.0"}, None),
        ({}, None, {}, None),
    ],
    ids=[
        "variable",
        "manypens.toml",
        "given",
        "empty variable",
        "empty in manypens.toml",
        "empty variable before manypens.toml",
        "every address",
        "nothing",
    ],
)
def test_only_a_base_url_that_is_set_counts_as_given(
    no_settings_from_outside: Path,
    monkeypatch: pytest.MonkeyPatch,
    environment: dict[str, str],
    toml: str | None,
    given: dict[str, str],
    url: str | None,
) -> None:
    """The settings tell a base URL that was set from one filled in from host and port. An empty
    MP_BASE_URL counts as not set, as it does for the base URL itself (which is then the address
    of host and port, whatever manypens.toml says)."""
    data = no_settings_from_outside
    (data / "manypens.toml").write_text(f'secret_key = "{"t" * 40}"\n{toml or ""}\n')
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    settings = load_settings(data_dir=data, **given)
    assert settings.base_url_given is (url is not None)
    assert settings.base_url == (url or "http://127.0.0.1:8100")
    assert "base_url_given" not in Settings.model_fields  # no setting of its own


# --- The address of a board --------------------------------------------------------------------


def test_the_address_of_a_board_is_its_page_under_the_path_of_the_whiteboard(
    make_site: Callable[..., Site],
) -> None:
    """The page of a board is the one the web interface opens (in the browser:
    tests/e2e/test_mcp_board_link.py); its former address, from before the whiteboard had a path
    of its own, leads to the same page."""
    board = uuid.uuid4()
    assert INTERFACE.path == "/draw"
    assert board_url(BASE, board) == f"{BASE}/draw/b/{board}"
    assert board_url(BASE + "/", board) == board_url(BASE, board)
    assert pages.FORMER[0] == "/b"
    site = make_site(base_url="http://127.0.0.1:8100")
    r = site.client.get(f"/b/{board}", follow_redirects=False)
    assert r.status_code == 301
    assert "http://127.0.0.1:8100" + r.headers["location"] == board_url(
        "http://127.0.0.1:8100", board
    )


# --- What the agent reads ----------------------------------------------------------------------


def listed_tools() -> dict[str, Any]:
    server = mcp_tools.build(SimpleNamespace(version="0.0.0", state=SimpleNamespace()))
    return {tool.name: tool for tool in asyncio.run(server.list_tools())}


def test_the_descriptions_name_the_address_and_when_it_is_there() -> None:
    tools = listed_tools()
    shapes = {
        "draw_create_board": "{id, name, url}",
        "draw_rename_board": "{id, name, changed, url}",
        "draw_copy_board": "elements, images, skipped, url}",
        "draw_move_board": "changed, url}",
        "draw_list_boards": "{boards: [{id, name, updatedAt, folder, url}]",
        "draw_read_board": "summary, url}",
        "draw_create_elements": "hints, url}",
        "draw_update_elements": "(only if there are any), url}",
        "draw_create_mermaid": "box, hints, url}",
        "draw_create_tab": "{tab: {id, name}, url}",
    }
    assert set(shapes) == set(LINKED_TOOLS)
    for name, shape in shapes.items():
        description = tools[name].description
        assert shape in description, name
        assert mcp_tools.URL_FIELD in description, name
    assert "there only if the server has a base_url set (MP_BASE_URL)" in mcp_tools.URL_FIELD
    assert "signed-in members of the workspace" in mcp_tools.URL_FIELD
    assert "not a read link for people without an account" in mcp_tools.URL_FIELD
    assert (
        "Read links come from draw_create_read_link, where the workspace allows agents to manage "
        "them." in mcp_tools.URL_FIELD
    )
    changing = set(LINKED_TOOLS) - {"draw_list_boards", "draw_read_board"}
    for name in changing:
        assert mcp_tools.TELL_LINK in tools[name].description, name
    assert "once at the end of a change, not after every call" in mcp_tools.TELL_LINK
    # The other tools give no address
    for name in set(tools) - set(LINKED_TOOLS):
        assert not re.search(r"\burl\b", tools[name].description), name


def flat(text: str) -> str:
    return " ".join(text.split())


def test_the_instructions_and_the_guide_say_when_to_give_the_link() -> None:
    instructions, guide_text = flat(mcp_tools.INSTRUCTIONS), flat(guide.GUIDE)
    for text in (instructions, guide_text):
        assert (
            "When you have created, copied, or renamed a board, or drawn or changed elements, "
            "give the person the link to the board" in text
        )
        # The url comes from the last answer that has one, not from the last call: an agent that
        # renders or deletes at the end of a change must not take the missing url for a server
        # without a base URL. The lists in the text are those of the tools as they answer.
        found = re.search(
            r"url from the last answer that has one \(([^;]*); ([^)]*) return none\)", text
        )
        assert found, text
        assert set(re.findall(r"draw_[a-z_]+", found.group(1))) == set(LINKED_TOOLS)
        assert set(re.findall(r"draw_[a-z_]+", found.group(2))) == set(UNLINKED_TOOLS)
        assert "the tool you called last" not in text
        assert "When the person asks where a board is, take its url from draw_list_boards." in text
        assert (
            "Only if none of these answers had a url, the server has no base_url set: then give "
            "the name of the board." in text
        )
    assert "once at the end of the change, not after every call" in instructions
    assert "Give it once, at the end of a change, not after every call." in guide_text
    assert "no further call is needed" in guide_text
    # The descriptions of the guide name this step as well
    assert "telling the person the link to the board" in guide.DESCRIPTION
    assert "telling the person the link to the board" in flat(guide.TOOL_DESCRIPTION)


# --- No read links -----------------------------------------------------------------------------


def test_no_answer_holds_a_read_link_of_the_board(make_site: Callable[..., Site]) -> None:
    """A read link shows a board to people without an account; it is made and shown in the web
    interface alone. The address in the answers is the page for signed-in members, also for a
    board that has a read link, and no answer holds its token."""
    site = make_site(client_url=BASE, base_url=BASE)
    tokens: list[str] = []
    answers = site.answers(read_link=tokens)
    check_links(answers, BASE)
    (token,) = tokens
    for tool, (text, data) in answers.items():
        shown = text + json.dumps(data)
        assert token not in shown, tool
        assert token[:6] not in shown, tool
        assert "/draw/r" not in shown, tool
        assert "/r#" not in shown, tool
