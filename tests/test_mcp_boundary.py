"""The frame of every MCP call at its edges: what the endpoint and the frame of the tools do with
the key, with unknown tools, with arguments that do not fit, with a role that is too low, and with
a database that cannot be reached.

- A tool call looks up its key twice: once at the endpoint, which hands it on to the frame of the
  call (counting and recording), and once more when the tool runs. A call that fails before its
  tool runs (invalid arguments, an unknown tool, above the limit of its key) looks it up once.
- An unknown tool is recognized by the list of tools of the server, not by the wording of the SDK.
- Arguments that do not fit the schema of a tool get a message of the server: each field, what its
  value must be, and what kind of value was given, never the value. The model of a tool comes from
  the tool manager of the SDK; if that way fails in any manner, the text of the SDK stays, without
  the values of the call.
- A key whose role is too low hears its role and what it cannot do.
- The lock of an address stays while a request waits for it.
- Throttled addresses look up their keys only a few at a time; other addresses never wait for that.
- A database that cannot be reached for the lookup gives 503 with Retry-After, counts nothing,
  and writes one line per minute to the log, without a traceback; other database errors stay
  errors of the server.

In the process of the test, with OAuth (tests/oauth_site.py); no test waits for a time to pass.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import re
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Annotated, Any, Literal

import httpx
import pytest
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.tools.tool_manager import ToolManager
from mcp.shared.exceptions import MCPError
from mcp_types import CallToolResult, TextContent
from oauth_site import Site, site_factory
from pydantic import Field, TypeAdapter, ValidationError
from sqlalchemy import event
from sqlalchemy.exc import (
    DataError,
    IntegrityError,
    InterfaceError,
    OperationalError,
    ProgrammingError,
)
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from manypens.core import mcp_server, security
from manypens.core.permissions import Action
from manypens.core.ratelimit import Rule

AGENT_ADDRESS = "198.51.100.30"


@pytest.fixture
def open_site(clean_db: str) -> Iterator[Callable[..., Site]]:
    yield from site_factory(clean_db)


@pytest.fixture
def site(open_site: Callable[..., Site]) -> Site:
    return open_site()


def new_key(site: Site, role: str = "editor", name: str = "Agent") -> str:
    anna = site.browsers["Anna"]
    r = anna.post(
        f"/api/workspaces/{site.team}/keys",
        json={"name": name, "role": role, "expiresInDays": 30},
        headers=site.csrf(anna),
    )
    r.raise_for_status()
    key: str = r.json()["key"]
    return key


def result_of(r: httpx.Response) -> dict[str, Any]:
    assert r.status_code == 200, (r.status_code, r.text)
    result: dict[str, Any] = r.json()["result"]
    return result


def text_of(result: dict[str, Any]) -> str:
    return "".join(c.get("text", "") for c in result.get("content", []))


def failure(r: httpx.Response) -> str:
    """The text of a call that came back as an error of the tool."""
    result = result_of(r)
    assert result.get("isError") is True, result
    return text_of(result)


def log_of(site: Site) -> list[dict[str, Any]]:
    """The action log of the team, newest first."""
    r = site.browsers["Anna"].get(f"/api/workspaces/{site.team}/agent-log")
    r.raise_for_status()
    actions: list[dict[str, Any]] = r.json()["actions"]
    return actions


def last_entry(site: Site) -> dict[str, Any]:
    return log_of(site)[0]


# --- The key of a call is looked up twice ---------------------------------------------------------

KEY_TABLES = re.compile(r"\bFROM (api_keys|api_oauth_tokens)\b")


@contextmanager
def key_queries(site: Site) -> Iterator[list[str]]:
    """The queries of the tables of keys and tokens while the block runs (the table of each)."""
    seen: list[str] = []

    def before(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if found := KEY_TABLES.search(statement):
            seen.append(found.group(1))

    engine = site.app.state.engine
    event.listen(engine, "before_cursor_execute", before)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", before)


def token_of(site: Site, kind: str) -> str:
    if kind == "access key":
        return new_key(site)
    token: str = site.connect()["access_token"]
    return token


# Queries of one lookup of a key: an access key is one row of api_keys; an OAuth access token is its
# row of api_oauth_tokens and then the row of its connection in api_keys.
PER_LOOKUP = {"access key": ["api_keys"], "OAuth token": ["api_oauth_tokens", "api_keys"]}


@pytest.mark.parametrize("kind", ["access key", "OAuth token"])
def test_a_tool_call_looks_up_its_key_twice(site: Site, kind: str) -> None:
    """Once at the endpoint and once more when the tool runs, so that a key revoked in between is
    still refused; the frame of the call counts and records it with the key of the endpoint."""
    token = token_of(site, kind)
    with key_queries(site) as seen:
        assert not result_of(site.mcp(token)).get("isError")
    assert seen == PER_LOOKUP[kind] * 2
    assert last_entry(site)["result"] == "ok"


@pytest.mark.parametrize("kind", ["access key", "OAuth token"])
@pytest.mark.parametrize(
    ("tool", "arguments", "result"),
    [
        ("draw_render_png", {"board_id": "b", "scale": 9}, "invalid"),
        ("draw_does_not_exist", {}, "not_found"),
    ],
)
def test_a_call_that_fails_before_its_tool_runs_looks_up_its_key_once(
    site: Site, kind: str, tool: str, arguments: dict[str, Any], result: str
) -> None:
    token = token_of(site, kind)
    with key_queries(site) as seen:
        failure(site.mcp(token, tool, arguments))
    assert seen == PER_LOOKUP[kind]
    assert (last_entry(site)["action"], last_entry(site)["result"]) == (tool, result)


@pytest.mark.parametrize("kind", ["access key", "OAuth token"])
def test_a_call_above_the_limit_of_its_key_looks_it_up_once(site: Site, kind: str) -> None:
    token = token_of(site, kind)
    limiter = site.app.state.limits.mcp
    limiter.rule = Rule(1, 60.0)
    limiter.clock = lambda: 1000.0
    assert not result_of(site.mcp(token)).get("isError")
    with key_queries(site) as seen:
        assert "Too many requests" in failure(site.mcp(token))
    assert seen == PER_LOOKUP[kind]
    assert last_entry(site)["result"] == "rate_limited"


def test_a_key_revoked_after_the_endpoint_checked_it_is_refused_when_the_tool_runs(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tool checks the key again: one revoked between the check of the endpoint and the run of
    the tool does not work."""
    token = new_key(site)
    key_for = mcp_server.key_for
    lookups: list[str | None] = []

    def revoked_after_the_endpoint(
        sessionmaker: Any, given: str | None, resource: str | None = None
    ) -> dict[str, Any] | None:
        lookups.append(given)
        return key_for(sessionmaker, given, resource) if len(lookups) == 1 else None

    monkeypatch.setattr(mcp_server, "key_for", revoked_after_the_endpoint)
    assert failure(site.mcp(token)) == "Access key invalid, expired, or revoked"
    assert lookups == [token, token]


def test_the_frame_looks_the_key_up_itself_for_a_call_without_the_endpoint(site: Site) -> None:
    """A call that did not come through the endpoint (no key in the scope of its request) has its
    key looked up from its Authorization header, as before."""
    token = new_key(site)
    audit = next(m for m in site.app.state.mcp.middleware if isinstance(m, mcp_server.Audit))
    headers = {"authorization": f"Bearer {token}"}
    without_scope = SimpleNamespace(request=None, transport=SimpleNamespace(headers=headers))
    found = asyncio.run(audit._key(without_scope))
    assert found is not None
    assert found["name"] == "Agent"
    in_scope = {"id": uuid.uuid4(), "name": "From the endpoint"}
    request = SimpleNamespace(scope={mcp_server.SCOPE_KEY: in_scope}, headers=headers)
    assert asyncio.run(audit._key(SimpleNamespace(request=request))) is in_scope


# --- Unknown tools --------------------------------------------------------------------------------


def test_an_unknown_tool_is_not_found(site: Site) -> None:
    token = new_key(site)
    failure(site.mcp(token, "draw_paint_everything"))
    entry = last_entry(site)
    assert (entry["tool"], entry["action"], entry["result"]) == (
        "core",
        "draw_paint_everything",
        "not_found",
    )


def test_an_unknown_tool_is_not_found_whatever_the_sdk_says(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The error of the SDK for an unknown tool in other words: still not_found."""
    original = ToolManager.call_tool

    async def reworded(
        self: ToolManager, name: str, arguments: dict[str, Any], *args: Any, **kwargs: Any
    ) -> Any:
        if self.get_tool(name) is None:
            raise ToolError(f"There is no {name} here")
        return await original(self, name, arguments, *args, **kwargs)

    monkeypatch.setattr(ToolManager, "call_tool", reworded)
    token = new_key(site)
    assert (
        failure(site.mcp(token, "draw_paint_everything"))
        == "There is no draw_paint_everything here"
    )
    assert last_entry(site)["result"] == "not_found"
    failure(site.mcp(token, "draw_render_png", {"board_id": site.board, "scale": 9}))
    assert last_entry(site)["result"] == "invalid"


def test_invalid_arguments_that_quote_not_found_are_invalid(site: Site) -> None:
    """The value of an argument with the words "not found" in it: invalid arguments, not an unknown
    tool."""
    token = new_key(site)
    text = failure(
        site.mcp(token, "draw_render_png", {"board_id": site.board, "scale": "not found"})
    )
    assert text == (
        "Invalid arguments for draw_render_png, nothing changed: "
        "scale must be a number (got a string of 9 characters)."
    )
    entry = last_entry(site)
    assert (entry["tool"], entry["action"], entry["result"]) == (
        "draw",
        "draw_render_png",
        "invalid",
    )


# --- Invalid arguments ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "arguments", "errors"),
    [
        (  # a value out of its range
            "draw_render_png",
            {"board_id": "B", "scale": 9},
            "scale must be at most 4 (got a number)",
        ),
        (
            "draw_render_png",
            {"board_id": "B", "scale": 0},
            "scale must be at least 0.1 (got a number)",
        ),
        (  # a value of another type
            "draw_delete_elements",
            {"board_id": "B", "ids": "abc"},
            "ids must be a list (got a string of 3 characters)",
        ),
        (  # an item of a list, by its place
            "draw_delete_elements",
            {"board_id": "B", "ids": ["a", 7]},
            "ids[1] must be a string (got a number)",
        ),
        ("draw_read_board", {}, "board_id is required"),  # a required argument left out
        (  # a value that is not one of the allowed ones
            "draw_upload_image",
            {"board_id": "B", "data": "AAAA", "mime_type": "image/gif"},
            "mime_type must be one of 'image/png', 'image/jpeg' or 'image/webp' "
            "(got a string of 9 characters)",
        ),
        (  # several errors in one message
            "draw_render_png",
            {"scale": "x" * 100},
            "board_id is required; scale must be a number (got a string of 100 characters)",
        ),
    ],
)
def test_invalid_arguments_get_a_message_of_the_server(
    site: Site, tool: str, arguments: dict[str, Any], errors: str
) -> None:
    message = f"Invalid arguments for {tool}, nothing changed: {errors}."
    token = new_key(site)
    if arguments.get("board_id") == "B":
        arguments = {**arguments, "board_id": site.board}
    r = site.mcp(token, tool, arguments)
    assert failure(r) == message
    assert "pydantic" not in r.text
    entry = last_entry(site)
    assert (entry["action"], entry["result"], entry["message"]) == (tool, "invalid", message)


def test_more_than_five_errors_are_counted(site: Site) -> None:
    token = new_key(site)
    ids = list(range(8))
    text = failure(site.mcp(token, "draw_delete_elements", {"board_id": site.board, "ids": ids}))
    assert text.startswith("Invalid arguments for draw_delete_elements, nothing changed: ids[0] ")
    assert text.count("must be a string") == 5
    assert text.endswith("; 3 more errors.")


def test_the_model_of_a_tool_is_reached_through_the_tool_manager_of_the_sdk(site: Site) -> None:
    """The way to the model of a tool that the message of invalid arguments needs, which is no
    public interface of the SDK: this test fails when it changes, and the message stays the one of
    the SDK then (the test below)."""
    tool = site.app.state.mcp._tool_manager.get_tool("draw_render_png")
    with pytest.raises(ValidationError) as caught:
        tool.fn_metadata.validate_arguments({"board_id": site.board, "scale": 9})
    assert [(e["loc"], e["type"]) for e in caught.value.errors()] == [
        (("scale",), "less_than_equal")
    ]
    assert tool.fn_metadata.validate_arguments({"board_id": site.board, "scale": 2})["scale"] == 2
    message = failure(
        site.mcp(new_key(site), "draw_render_png", {"board_id": site.board, "scale": 9})
    )
    assert message.startswith("Invalid arguments for draw_render_png, nothing changed:")


def broken_ways(server: Any) -> list[Any]:
    """Stand-ins for the MCP server in the frame of the calls whose way to the model of a tool
    fails: no tool manager, a tool manager that fails, and a model that lets everything pass."""

    def fails(_name: str) -> Any:
        raise RuntimeError("the tool manager failed")

    passes = SimpleNamespace(fn_metadata=SimpleNamespace(validate_arguments=lambda arguments: {}))
    return [
        SimpleNamespace(list_tools=server.list_tools),
        SimpleNamespace(
            list_tools=server.list_tools, _tool_manager=SimpleNamespace(get_tool=fails)
        ),
        SimpleNamespace(
            list_tools=server.list_tools, _tool_manager=SimpleNamespace(get_tool=lambda _: passes)
        ),
        SimpleNamespace(
            list_tools=server.list_tools, _tool_manager=SimpleNamespace(get_tool=lambda _: None)
        ),
    ]


def test_the_text_of_the_sdk_stays_when_the_model_of_a_tool_cannot_be_reached(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = new_key(site)
    audit = next(m for m in site.app.state.mcp.middleware if isinstance(m, mcp_server.Audit))
    for number, stand_in in enumerate(broken_ways(site.app.state.mcp)):
        monkeypatch.setattr(audit, "server", stand_in)
        audit.names = frozenset()
        r = site.mcp(token, "draw_render_png", {"board_id": site.board, "scale": 9})
        text = failure(r)
        assert text.startswith("Error executing tool draw_render_png: 1 validation error"), (
            number,
            text,
        )
        entry = last_entry(site)
        assert (entry["result"], entry["message"]) == (
            "invalid",
            text.split("\n    For further")[0],
        )


def test_the_message_of_invalid_arguments_is_written_safely() -> None:
    """Errors of every kind become a message, also those without a rule of their own, a context, or
    a place."""
    errors: list[Any] = [
        {
            "type": "value_error",
            "loc": ("area", "width"),
            "msg": "Value error, too wide",
            "input": 5,
        },
        {"type": "less_than_equal", "loc": (), "msg": "", "input": {"a": 1}},
        {"type": "less_than_equal", "loc": ("x",), "ctx": {"le": 4.0}, "input": 4.5},
        {"type": "missing", "loc": ("name",)},
        {"type": "value_error", "loc": ("y",), "msg": "Value error, no input"},
    ]
    names = frozenset({"area", "width", "x", "y", "name"})
    assert mcp_server.invalid_arguments("draw_x", errors, names=names) == (
        "Invalid arguments for draw_x, nothing changed: area.width is invalid: Value error, too "
        "wide (got a number); an argument is invalid (got an object with 1 key); x must be at most "
        "4 (got a number); name is required; y is invalid: Value error, no input."
    )


# --- The values of invalid arguments are not repeated ---------------------------------------------

# A value an agent may give in the wrong field by mistake: a token, a key.
SECRET = "sk-live-Quokka7Marmalade42"
SECRET_NUMBER = 987654321


def invalid_calls(site: Site) -> list[tuple[str, dict[str, Any]]]:
    """Calls whose arguments do not fit the schema, each with the secret (or a striking number) in
    a field."""
    return [
        ("draw_render_png", {"board_id": site.board, "scale": SECRET}),
        ("draw_render_png", {"board_id": site.board, "scale": SECRET_NUMBER}),
        ("draw_delete_elements", {"board_id": site.board, "ids": ["a", {"token": SECRET}]}),
        ("draw_delete_elements", {"board_id": site.board, "ids": SECRET}),
        ("draw_upload_image", {"board_id": site.board, "data": "AAAA", "mime_type": SECRET}),
        ("draw_render_png", {"board_id": site.board, "area": {SECRET: "x"}}),
        ("draw_render_png", {"board_id": site.board, "area": {"x": 0, SECRET: 1, "y": "z"}}),
        ("draw_render_png", {"board_id": site.board, "area": json.dumps({SECRET: "x"})}),
        ("draw_delete_elements", {"board_id": site.board, "ids": json.dumps(["a", [SECRET]])}),
    ]


def assert_without_values(site: Site, r: httpx.Response, entries: int) -> None:
    """Neither the answer to the call nor the newest entries of the action log name the values."""
    for value in (SECRET, "Quokka", str(SECRET_NUMBER)):
        assert value not in r.text, r.text
        log = json.dumps(log_of(site)[:entries], ensure_ascii=False)
        assert value not in log, log


def test_an_invalid_call_does_not_repeat_its_values(site: Site) -> None:
    """The message names the field and the rule, never the value: it goes back to the agent and into
    the action log, which the owners of the workspace read."""
    token = new_key(site)
    for tool, arguments in invalid_calls(site):
        r = site.mcp(token, tool, arguments)
        text = failure(r)
        assert text.startswith(f"Invalid arguments for {tool}, nothing changed: "), text
        assert last_entry(site)["result"] == "invalid"
        assert_without_values(site, r, 1)


def test_the_kind_of_an_invalid_value_is_named(site: Site) -> None:
    token = new_key(site)
    r = site.mcp(token, "draw_render_png", {"board_id": site.board, "scale": SECRET})
    assert failure(r) == (
        "Invalid arguments for draw_render_png, nothing changed: scale must be a number "
        f"(got a string of {len(SECRET)} characters)."
    )
    arguments = {"board_id": site.board, "ids": [{"token": SECRET}]}
    r = site.mcp(token, "draw_delete_elements", arguments)
    assert failure(r) == (
        "Invalid arguments for draw_delete_elements, nothing changed: ids[0] must be a string "
        "(got an object with 1 key)."
    )


def test_the_text_of_the_sdk_does_not_repeat_the_values_either(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the model of a tool cannot be reached, the text of the SDK names the refused values
    (`input_value=`): the agent and the log get it without them."""
    token = new_key(site)
    audit = next(m for m in site.app.state.mcp.middleware if isinstance(m, mcp_server.Audit))
    for stand_in in broken_ways(site.app.state.mcp):
        monkeypatch.setattr(audit, "server", stand_in)
        audit.names = frozenset()
        for tool, arguments in invalid_calls(site):
            r = site.mcp(token, tool, arguments)
            text = failure(r)
            assert text.startswith(f"Error executing tool {tool}: "), text
            assert "input_value" not in text, text
            assert last_entry(site)["result"] == "invalid"
            assert_without_values(site, r, 1)


def test_a_call_that_fails_in_the_sdk_does_not_repeat_its_values(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A call of a known tool that the SDK refuses with an error of the protocol: the agent and the
    log get the error without the values of the call."""
    token = new_key(site)

    async def refuses(name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        raise MCPError(-32602, f"Invalid params: {arguments!r}")

    monkeypatch.setattr(site.app.state.mcp, "call_tool", refuses)
    r = site.mcp(token, "draw_render_png", {"board_id": site.board, "scale": SECRET})
    assert SECRET not in r.text, r.text
    assert "Invalid params" in r.text
    entry = last_entry(site)
    assert entry["result"] == "invalid"
    assert SECRET not in json.dumps(entry)
    assert "Invalid params" in entry["message"]


def test_the_text_of_a_check_of_its_own_does_not_repeat_the_value() -> None:
    """A validator of a tool may quote the value it refused in its text: the message leaves it
    out."""
    errors: list[Any] = [
        {
            "type": "value_error",
            "loc": ("label",),
            "msg": f"Value error, {SECRET!r} is not a label",
            "input": SECRET,
        },
        {
            "type": "value_error",
            "loc": ("style",),
            "msg": f'Value error, "{SECRET}" in {{"fill": "{SECRET}"}} is unknown',
            "input": {"fill": [SECRET]},
        },
    ]
    message = mcp_server.invalid_arguments("draw_x", errors)
    assert SECRET not in message, message
    assert "Quokka" not in message, message
    assert message == (
        "Invalid arguments for draw_x, nothing changed: label is invalid: Value error, '…' is not "
        f"a label (got a string of {len(SECRET)} characters); style is invalid: Value error, "
        '"…" in {"…": "…"} is unknown (got an object with 1 key).'
    )


def test_a_key_of_an_object_of_the_call_is_not_named_in_the_path(site: Site) -> None:
    """`area` takes any keys: a key the agent gave is shown as `[…]`, the fields of the schema by
    their names."""
    token = new_key(site)
    r = site.mcp(token, "draw_render_png", {"board_id": site.board, "area": {SECRET: "x"}})
    assert failure(r) == (
        "Invalid arguments for draw_render_png, nothing changed: area[…] must be a number "
        "(got a string of 1 character)."
    )
    r = site.mcp(token, "draw_render_png", {"board_id": site.board, "area": {"width": "x"}})
    assert failure(r) == (
        "Invalid arguments for draw_render_png, nothing changed: area[…] must be a number "
        "(got a string of 1 character)."
    )
    assert mcp_server.invalid_arguments(
        "t",
        [{"type": "int_type", "loc": ("area", "width", 2, SECRET), "input": "x"}],
        names=frozenset({"area", "width"}),
    ) == (
        "Invalid arguments for t, nothing changed: area.width[2][…] must be an integer "
        "(got a string of 1 character)."
    )
    without_names = mcp_server.invalid_arguments(
        "t", [{"type": "int_type", "loc": ("area", "width"), "input": "x"}]
    )
    assert without_names.endswith(": area[…] must be an integer (got a string of 1 character).")


def test_the_names_of_the_fields_come_from_the_schema_of_the_tool() -> None:
    schema = {
        "type": "object",
        "properties": {
            "board_id": {"type": "string"},
            "area": {"anyOf": [{"type": "object", "properties": {"left": {}}}, {"type": "null"}]},
        },
        "$defs": {"Style": {"properties": {"fill": {}}}},
    }
    assert mcp_server.schema_names(schema) == {"board_id", "area", "left", "fill"}


def test_the_text_of_the_sdk_keeps_the_names_of_the_arguments(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The text of the SDK loses the values, not the names of the arguments that say what is
    wrong."""
    token = new_key(site)
    audit = next(m for m in site.app.state.mcp.middleware if isinstance(m, mcp_server.Audit))
    monkeypatch.setattr(audit, "server", broken_ways(site.app.state.mcp)[0])
    audit.names = frozenset()
    text = failure(site.mcp(token, "draw_render_png", {"board_id": site.board, "scale": 98765}))
    assert "\nscale\n" in text, text
    assert "98765" not in text, text


def test_a_check_of_its_own_does_not_repeat_numbers_or_other_values() -> None:
    """The text of a validator may quote a number, another argument of the call, or a value in an
    escaped form (JSON, Python): none of them stays."""
    odd = 'Quokka "quoted" \\ back\nline é☃'
    arguments = {"n": SECRET_NUMBER, "other": SECRET, "odd": odd, "ratio": 98765.4321}
    errors: list[Any] = [
        {
            "type": "value_error",
            "loc": ("n",),
            "msg": f"Value error, {SECRET_NUMBER} is more than {SECRET_NUMBER - 1}",
            "input": SECRET_NUMBER,
        },
        {
            "type": "value_error",
            "loc": ("n",),
            "msg": f"Value error, other was {SECRET}, ratio {98765.4321}",
            "input": SECRET_NUMBER,
        },
        {
            "type": "value_error",
            "loc": ("odd",),
            "msg": f"Value error, {json.dumps(odd)} / {json.dumps(odd, ensure_ascii=False)} / "
            f"{odd!r} / {odd}",
            "input": odd,
        },
    ]
    message = mcp_server.invalid_arguments("t", errors, arguments)
    for value in (str(SECRET_NUMBER), SECRET, "98765.4321", "Quokka", "quoted", "☃", "\\u2603"):
        assert value not in message, (value, message)
    assert message.startswith(
        "Invalid arguments for t, nothing changed: n is invalid: Value error,"
    )
    # A number that is not of the call stays.
    assert str(SECRET_NUMBER - 1) in message


def test_a_value_inside_a_longer_one_does_not_leave_a_part_of_the_longer_one() -> None:
    arguments = {"a": "Quokka7", "b": SECRET}
    text = mcp_server._without_values(f"Value error, {SECRET} and Quokka7", arguments)
    assert text == "Value error, … and …"


def test_a_value_too_deep_or_too_long_for_python_is_answered_and_recorded(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A JSON text nested very deeply, or an integer too long to be written as text: the call is
    still answered and recorded."""
    # Too deep for the JSON parser on older Pythons or small stacks; where it can be read, its parts
    # stay below the number looked at, so the result is the same either way.
    deep = "[" * 50_000 + "]" * 50_000
    assert mcp_server._without_values("x", {"a": deep}) == "x"
    # The same for an integer too long for Python to write as text.
    assert mcp_server._without_values("x", {"a": 10**5000, "b": "[" + "9" * 5000 + "]"}) == "x"
    token = new_key(site)
    audit = next(m for m in site.app.state.mcp.middleware if isinstance(m, mcp_server.Audit))
    monkeypatch.setattr(audit, "server", broken_ways(site.app.state.mcp)[0])
    audit.names = frozenset()
    before = len(log_of(site))
    text = failure(site.mcp(token, "draw_render_png", {"board_id": site.board, "area": deep}))
    assert text.startswith("Error executing tool draw_render_png: "), text[:200]
    assert len(log_of(site)) == before + 1
    assert last_entry(site)["result"] == "invalid"


def test_too_much_work_to_take_the_values_out_gives_a_short_message(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A text and values too large to take the values out with little work: the agent and the log
    get a short message instead, and an error of the protocol a general one."""
    monkeypatch.setattr(mcp_server, "_REPLACING_WORK", 10)
    assert mcp_server._without_values(f"x {SECRET} y", {"a": SECRET}) is None
    token = new_key(site)
    audit = next(m for m in site.app.state.mcp.middleware if isinstance(m, mcp_server.Audit))
    monkeypatch.setattr(audit, "server", broken_ways(site.app.state.mcp)[0])
    audit.names = frozenset()
    r = site.mcp(token, "draw_render_png", {"board_id": site.board, "scale": SECRET})
    message = "Invalid arguments for draw_render_png, nothing changed."
    assert failure(r) == message
    assert (last_entry(site)["result"], last_entry(site)["message"]) == ("invalid", message)

    async def refuses(name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        raise MCPError(-32602, f"Invalid params: {arguments!r}")

    monkeypatch.setattr(site.app.state.mcp, "call_tool", refuses)
    r = site.mcp(token, "draw_render_png", {"board_id": site.board, "scale": SECRET})
    assert SECRET not in r.text, r.text
    assert "The call of draw_render_png was refused" in r.text
    assert last_entry(site)["message"] == "invalid arguments"


def test_arguments_too_large_to_look_at_are_not_quoted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Arguments with more parts than are looked at: the text of a check of its own is left out
    instead of risking a value."""
    monkeypatch.setattr(mcp_server, "_PARTS_LOOKED_AT", 10)
    arguments = {"ids": [*range(20), SECRET]}
    assert mcp_server._without_values(f"x {SECRET}", arguments) is None
    message = mcp_server.invalid_arguments(
        "t",
        [{"type": "value_error", "loc": ("ids",), "msg": f"Value error, {SECRET}", "input": 1}],
        arguments,
    )
    assert message == "Invalid arguments for t, nothing changed: ids is invalid (got a number)."


# --- The role of a key that may not ---------------------------------------------------------------


class RoleTools(mcp_server.Tools):
    """MCP tools that need more than the editor role, as a tool of the platform could have them."""

    async def act(self, ctx: Context, name: str, action: Action) -> CallToolResult:
        async def work(_key: dict[str, Any], _target: Any) -> tuple[CallToolResult, list[str]]:
            return CallToolResult(content=[TextContent(type="text", text="done")]), []

        return await self.run(ctx, name, action, None, work)


def add_role_tools(site: Site) -> None:
    """The MCP tools roles_purge (deletes content: owner) and roles_manage (manages the workspace:
    owner) of the tool "roles"."""
    server = site.app.state.mcp
    frame = RoleTools(site.app)
    frame.tool = "roles"

    @server.tool(name="roles_purge", structured_output=False)
    async def purge(ctx: Context) -> CallToolResult:
        return await frame.act(ctx, "roles_purge", Action.DELETE_CONTENT)

    @server.tool(name="roles_manage", structured_output=False)
    async def manage(ctx: Context) -> CallToolResult:
        return await frame.act(ctx, "roles_manage", Action.MANAGE)

    site.app.state.mcp_frames.append((frame, frozenset({"roles_purge", "roles_manage"})))


@pytest.mark.parametrize(
    ("role", "tool", "message"),
    [
        (
            "editor",
            "roles_purge",
            '"Agent" has the editor role and cannot delete content. Nothing changed.',
        ),
        (
            "editor",
            "roles_manage",
            '"Agent" has the editor role and cannot manage the workspace. Nothing changed.',
        ),
        (
            "viewer",
            "roles_manage",
            '"Agent" has the viewer role and cannot manage the workspace. Nothing changed.',
        ),
        (
            "viewer",
            "draw_create_board",
            '"Agent" has the viewer role and cannot make changes. Nothing changed.',
        ),
    ],
)
def test_a_refusal_names_the_role_of_the_key(
    site: Site, role: str, tool: str, message: str
) -> None:
    add_role_tools(site)
    token = new_key(site, role)
    arguments = {"name": "Nope"} if tool == "draw_create_board" else {}
    assert failure(site.mcp(token, tool, arguments)) == message
    entry = last_entry(site)
    assert (entry["action"], entry["result"], entry["message"]) == (tool, "denied", message)


# --- Requests checked directly at the endpoint ----------------------------------------------------

ADDRESS: contextvars.ContextVar[str] = contextvars.ContextVar("address")


class HeldLookups:
    """Stands in for the thread pool of the endpoint: the lookup of the key of a request waits until
    the test lets it go on, and finds no key. Counts the lookups that run, per address."""

    def __init__(self) -> None:
        self.waiting: dict[str, list[asyncio.Event]] = {}
        self.running: dict[str, int] = {}
        self.most: dict[str, int] = {}
        self.calls = 0
        self.release_all = False

    async def __call__(self, fn: Callable[..., Any], *args: Any) -> Any:
        address = ADDRESS.get()
        self.calls += 1
        self.running[address] = self.running.get(address, 0) + 1
        self.most[address] = max(self.most.get(address, 0), self.running[address])
        go_on = asyncio.Event()
        if self.release_all:
            go_on.set()
        self.waiting.setdefault(address, []).append(go_on)
        try:
            await go_on.wait()
        finally:
            self.running[address] -= 1
        return None

    def release(self, address: str) -> None:
        for go_on in self.waiting.get(address, []):
            go_on.set()

    def running_total(self, addresses: list[str]) -> int:
        return sum(self.running.get(a, 0) for a in addresses)


def scope_of(site: Site, token: str | None, address: str) -> dict[str, Any]:
    headers = [
        (b"host", b"pens.example.org"),
        (b"accept", b"application/json, text/event-stream"),
        (b"content-type", b"application/json"),
    ]
    if token is not None:
        headers.append((b"authorization", f"Bearer {token}".encode()))
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": "/mcp",
        "raw_path": b"/mcp",
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": (address, 4711),
        "server": ("pens.example.org", 443),
        "app": site.app,
    }


async def receive() -> dict[str, Any]:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    return {"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}


def request(site: Site, token: str | None, address: str) -> asyncio.Task[int]:
    """A request to the endpoint from the address as a task; its result is the status."""

    async def one() -> int:
        statuses: list[int] = []

        async def send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                statuses.append(message["status"])

        await site.app.state.mcp_endpoint(scope_of(site, token, address), receive, send)
        (status,) = statuses
        return status

    reset = ADDRESS.set(address)
    try:
        return asyncio.ensure_future(one())
    finally:
        ADDRESS.reset(reset)


async def turns(count: int = 50) -> None:
    """Let the other tasks run until they wait for something."""
    for _ in range(count):
        await asyncio.sleep(0)


def test_the_lock_of_an_address_stays_while_a_request_waits_for_it(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """More than 10,000 addresses with a request in progress; at one more address one request holds
    the lock and a second one waits for it. When the first is done, a third request of that address
    waits for the second: only one lookup of the address at a time. Before, the lock of the address
    was dropped from the table between the release and the turn of the waiting request (the cleanup
    kept only locks that were held), and the third request got a lock of its own."""
    held = HeldLookups()
    monkeypatch.setattr(mcp_server, "run_in_threadpool", held)
    endpoint = site.app.state.mcp_endpoint
    address = "192.0.2.1"
    others = [f"10.{n >> 16 & 255}.{n >> 8 & 255}.{n & 255}" for n in range(10_001)]

    async def scenario() -> list[int]:
        crowd = [request(site, "mp_wrong", other) for other in others]
        first = request(site, "mp_first", address)
        await turns()
        second = request(site, "mp_second", address)
        await turns()
        assert held.running[address] == 1
        assert len(endpoint.locks) == len(others) + 1
        held.release(address)
        statuses = [await first]
        third = request(site, "mp_third", address)
        await turns()
        assert held.running[address] == 1, "two requests of one address are checked at once"
        held.release_all = True
        held.release(address)
        statuses += [await second, await third]
        for other in others:
            held.release(other)
        await asyncio.gather(*crowd)
        return statuses

    assert asyncio.run(scenario()) == [401, 401, 401]
    assert held.most[address] == 1
    assert endpoint.locks == {}
    assert endpoint.users == {}


def test_throttled_addresses_look_up_a_few_keys_at_a_time(
    open_site: Callable[..., Site], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Five throttled addresses send keys at the same time: two are looked up, the others wait for
    their turn without a lookup of their own (no thread). Meanwhile a request from an address that
    is not throttled is looked up and answered at once. All of them are answered in the end."""
    site = open_site(invalid_key_max=1, invalid_key_lookups=2)
    held = HeldLookups()
    monkeypatch.setattr(mcp_server, "run_in_threadpool", held)
    throttled = [f"203.0.113.{n}" for n in range(1, 6)]
    free = "198.51.100.99"

    async def scenario() -> tuple[list[int], list[int], int]:
        held.release_all = True
        first = [await request(site, "mp_wrong", address) for address in throttled]
        held.release_all = False
        flood = [request(site, "mp_wrong", address) for address in throttled]
        await turns()
        assert held.running_total(throttled) == 2
        assert held.calls == len(throttled) + 2
        other = request(site, "mp_other", free)
        await turns()
        assert held.running[free] == 1, "a request of another address waits for throttled ones"
        held.release(free)
        status = await other
        assert held.running_total(throttled) == 2
        held.release_all = True
        for address in throttled:
            held.release(address)
        return first, list(await asyncio.gather(*flood)), status

    first, flood, status = asyncio.run(scenario())
    assert first == [401] * 5
    assert flood == [429] * 5
    assert status == 401
    assert all(held.most[address] == 1 for address in throttled)


def test_a_valid_key_from_a_throttled_address_works_with_one_lookup_at_a_time(
    open_site: Callable[..., Site],
) -> None:
    site = open_site(invalid_key_max=1, invalid_key_lookups=1)
    token = new_key(site)
    assert site.mcp("mp_wrong", address="203.0.113.9").status_code == 401
    assert site.mcp("mp_wrong", address="203.0.113.9").status_code == 429
    assert not result_of(site.mcp(token, address="203.0.113.9")).get("isError")


def test_a_key_valid_lately_is_looked_up_without_waiting_for_a_turn(
    open_site: Callable[..., Site], monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the lookups of throttled addresses take every place, a key that was valid lately is
    looked up at once from a throttled address; another key from that address waits for a turn."""
    site = open_site(invalid_key_max=1, invalid_key_lookups=1)
    endpoint = site.app.state.mcp_endpoint
    held = HeldLookups()
    monkeypatch.setattr(mcp_server, "run_in_threadpool", held)
    flooding = [f"203.0.113.{n}" for n in range(1, 4)]
    shared = "192.0.2.50"
    known, unknown = "mp_known", "mp_unknown"
    endpoint.recently_valid.found(security.sha256_hex(known), True)

    async def scenario() -> list[int]:
        held.release_all = True
        for address in [*flooding, shared]:
            await request(site, "mp_wrong", address)
        held.release_all = False
        flood = [request(site, "mp_wrong", address) for address in flooding]
        await turns()
        assert held.running_total(flooding) == 1
        first = request(site, known, shared)
        await turns()
        assert held.running[shared] == 1, "a key valid lately waits for a turn"
        held.release(shared)
        statuses = [await first]
        second = request(site, unknown, shared)
        await turns()
        assert held.running[shared] == 0, "an unknown key skips the turns"
        held.release_all = True
        for address in [*flooding, shared]:
            held.release(address)
        statuses.append(await second)
        await asyncio.gather(*flood)
        return statuses

    # The stand-in of the lookup finds no key: both are refused, and the known one is forgotten
    assert asyncio.run(scenario()) == [429, 429]
    assert security.sha256_hex(known) not in endpoint.recently_valid


def test_a_key_valid_lately_does_not_wait_for_the_wrong_keys_of_its_own_address(
    open_site: Callable[..., Site], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A throttled address that sends wrong keys itself: while one of them waits for a turn, holding
    the lock of the address, a key valid lately from the same address is looked up at once. Nothing
    is counted for the address, also when that key turns out to be invalid."""
    site = open_site(invalid_key_max=1, invalid_key_lookups=1)
    endpoint = site.app.state.mcp_endpoint
    limiter = site.app.state.limits.invalid_key
    held = HeldLookups()
    monkeypatch.setattr(mcp_server, "run_in_threadpool", held)
    other, shared = "203.0.113.1", "192.0.2.50"
    known = "mp_known"
    endpoint.recently_valid.found(security.sha256_hex(known), True)

    async def scenario() -> list[int]:
        held.release_all = True
        for address in (other, shared):
            await request(site, "mp_wrong", address)
        counted = list(limiter.events[shared])
        held.release_all = False
        flood = request(site, "mp_wrong", other)
        await turns()
        wrong = request(site, "mp_wrong", shared)  # holds the lock of the address, waits for a turn
        await turns()
        assert (held.running.get(other), held.running.get(shared, 0)) == (1, 0)
        valid_lately = request(site, known, shared)
        await turns()
        assert held.running[shared] == 1, "a key valid lately waits for the lock of its address"
        held.release(shared)
        statuses = [await valid_lately]
        assert list(limiter.events[shared]) == counted
        held.release_all = True
        held.release(other)
        held.release(shared)
        statuses += [await wrong, await flood]
        assert list(limiter.events[shared]) == counted
        return statuses

    # The stand-in of the lookup finds no key: refused as at the limit, and forgotten
    assert asyncio.run(scenario()) == [429, 429, 429]
    assert security.sha256_hex(known) not in endpoint.recently_valid
    assert endpoint.locks == {}
    assert endpoint.users == {}


def test_a_key_revoked_is_refused_although_it_was_valid_lately(
    open_site: Callable[..., Site],
) -> None:
    """The memory of keys valid lately only skips the turn: every key is looked up, so one revoked
    meanwhile is refused, and forgotten."""
    site = open_site(invalid_key_max=1, invalid_key_lookups=1)
    endpoint = site.app.state.mcp_endpoint
    address = "203.0.113.9"
    anna = site.browsers["Anna"]
    r = anna.post(
        f"/api/workspaces/{site.team}/keys",
        json={"name": "Agent", "role": "editor", "expiresInDays": 30},
        headers=site.csrf(anna),
    )
    r.raise_for_status()
    token, key_id = r.json()["key"], r.json()["id"]
    assert not result_of(site.mcp(token, address=address)).get("isError")
    assert security.sha256_hex(token) in endpoint.recently_valid
    assert site.mcp("mp_wrong", address=address).status_code == 401
    assert site.mcp("mp_wrong", address=address).status_code == 429
    assert not result_of(site.mcp(token, address=address)).get("isError")
    revoked = anna.delete(f"/api/workspaces/{site.team}/keys/{key_id}", headers=site.csrf(anna))
    revoked.raise_for_status()
    assert site.mcp(token, address=address).status_code == 429
    assert security.sha256_hex(token) not in endpoint.recently_valid
    assert site.mcp(token).status_code == 401  # from an address that is not throttled


def test_the_memory_of_keys_valid_lately_is_bounded() -> None:
    """At most `size` hashes, the least recently valid one goes first; each for `lifetime` seconds
    after its last valid lookup; an invalid lookup forgets it."""
    now = [0.0]
    memory = mcp_server.RecentlyValid(size=3, lifetime=600.0, clock=lambda: now[0])
    assert (mcp_server.RecentlyValid.SIZE, mcp_server.RecentlyValid.LIFETIME_S) == (10_000, 600.0)
    for name in ("a", "b", "c"):
        memory.found(name, True)
    memory.found("a", True)  # valid again: now the most recent one
    memory.found("d", True)
    assert len(memory) == 3
    assert ("a" in memory, "b" in memory, "c" in memory, "d" in memory) == (True, False, True, True)
    memory.found("c", False)
    assert "c" not in memory
    memory.found("x", False)  # an invalid key never gets in
    assert "x" not in memory
    now[0] = 599.0
    memory.found("d", True)
    now[0] = 600.0
    assert "a" not in memory  # its lifetime is over
    assert "d" in memory
    assert len(memory) == 1
    for n in range(20_000):
        memory.found(str(n), True)
    assert len(memory) == 3


# --- A database that cannot be reached ----------------------------------------------------------


class Lines(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@pytest.fixture
def mcp_log() -> Iterator[list[logging.LogRecord]]:
    lines = Lines()
    logger = logging.getLogger("manypens.mcp")
    logger.addHandler(lines)
    try:
        yield lines.records
    finally:
        logger.removeHandler(lines)


def test_an_unreachable_database_gives_503_and_one_line_a_minute(
    site: Site, monkeypatch: pytest.MonkeyPatch, mcp_log: list[logging.LogRecord]
) -> None:
    token = new_key(site)
    now = [1000.0]
    endpoint = site.app.state.mcp_endpoint
    monkeypatch.setattr(endpoint, "clock", lambda: now[0])
    key_for = mcp_server.key_for
    down: list[Exception] = [OperationalError("SELECT", {}, Exception("connection refused"))]

    def lookup(sessionmaker: Any, given: str | None, resource: str | None = None) -> Any:
        if down:
            raise down[0]
        return key_for(sessionmaker, given, resource)

    monkeypatch.setattr(mcp_server, "key_for", lookup)
    limiter = site.app.state.limits.invalid_key
    for given in (token, "mp_wrong", token):
        r = site.mcp(given)
        assert r.status_code == 503, r.text
        assert r.headers["Retry-After"] == "5"
        assert r.json()["error"] == "temporarily_unavailable"
        assert r.json()["error_description"]
    lines = [r for r in mcp_log if "could not be reached" in r.getMessage()]
    assert len(lines) == 1
    assert "1 request was answered 503" in lines[0].getMessage()
    assert "OperationalError" in lines[0].getMessage()
    assert lines[0].exc_info is None
    assert limiter.retry_after(AGENT_ADDRESS) == 0
    assert not limiter.events.get(AGENT_ADDRESS)
    now[0] += 59
    down[0] = PoolTimeoutError("QueuePool limit reached")
    assert site.mcp(token).status_code == 503
    assert len([r for r in mcp_log if "could not be reached" in r.getMessage()]) == 1
    now[0] += 1
    assert site.mcp("mp_wrong").status_code == 503
    lines = [r for r in mcp_log if "could not be reached" in r.getMessage()]
    assert len(lines) == 2
    assert "4 requests were answered 503" in lines[1].getMessage()
    assert "TimeoutError" in lines[1].getMessage()
    assert all(r.exc_info is None for r in mcp_log)
    assert endpoint.locks == {}
    down.clear()
    assert site.mcp("mp_wrong").status_code == 401
    assert not result_of(site.mcp(token)).get("isError")
    assert len(limiter.events[AGENT_ADDRESS]) == 1


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("a fault"),
        ProgrammingError("SELECT", {}, Exception("a fault")),
        DataError("SELECT", {}, Exception("a fault")),
        IntegrityError("SELECT", {}, Exception("a fault")),
    ],
    ids=["RuntimeError", "ProgrammingError", "DataError", "IntegrityError"],
)
def test_another_error_of_the_lookup_is_no_503(
    site: Site, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """A fault of the program, also a database error that is not about reaching the database,
    stays an error of the server, with its traceback."""

    def broken(*_: Any) -> Any:
        raise error

    monkeypatch.setattr(mcp_server, "key_for", broken)
    with pytest.raises(type(error), match="a fault"):
        site.mcp("mp_" + "x" * 40)
    assert site.app.state.mcp_endpoint.locks == {}


@pytest.mark.parametrize(
    "error",
    [
        OperationalError("SELECT", {}, Exception("connection refused")),
        InterfaceError("SELECT", {}, Exception("connection already closed")),
        PoolTimeoutError("QueuePool limit reached"),
    ],
    ids=["OperationalError", "InterfaceError", "pool timeout"],
)
def test_a_database_that_cannot_be_reached_gives_503(
    site: Site, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def unreachable(*_: Any) -> Any:
        raise error

    monkeypatch.setattr(mcp_server, "key_for", unreachable)
    r = site.mcp("mp_" + "x" * 40)
    assert r.status_code == 503, r.text
    assert r.headers["Retry-After"] == "5"
    assert r.json()["error"] == "temporarily_unavailable"


def test_a_call_with_literal_arguments_in_the_schema_is_recognized() -> None:
    """The types of the schema that the messages name are those of the argument check of pydantic
    (the context of a literal is a text of the allowed values)."""
    adapter: TypeAdapter[Any] = TypeAdapter(
        Annotated[Literal["a", "b"] | None, Field()]  # like mime_type of draw_upload_image
    )
    with pytest.raises(ValidationError) as caught:
        adapter.validate_python("c")
    (error,) = caught.value.errors(include_url=False)
    assert error["type"] == "literal_error"
    assert mcp_server.invalid_arguments("t", [{**error, "loc": ("kind",)}]) == (
        "Invalid arguments for t, nothing changed: kind must be one of 'a' or 'b' (got a string of "
        "1 character)."
    )
