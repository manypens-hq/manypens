"""The events of the platform and of its tools (manypens.core.events):

- every declared event is reported by what it reports, with its fixed name (the name of its tool in
  front), its version, every field and no other, and data that comes back the same from JSON (IDs
  and times as text, times ISO-8601 in UTC);
- a tool reports only the events it declared with its own name (checked when it reports one and
  when it is loaded);
- a receiver that fails is logged and keeps neither the request nor the other receivers from
  their work.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from manypens.core import events, mcp_server, registry, security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.events import Bus, Event, EventSink, EventType
from manypens.core.models import Account, Membership, PasswordReset, Workspace
from manypens.core.registry import ExtensionError, Parts, Tool
from manypens.draw.events import EVENT_TYPES as DRAW_EVENTS
from manypens.draw.models import Board, BoardImage, Folder
from manypens.main import create_app
from manypens.projects.events import EVENT_TYPES as PROJECTS_EVENTS

PASSWORD = "a-long-password"
EMAILS = {"Ada": "ada@example.test", "Ben": "ben@example.test"}


class Recorder(EventSink):
    def __init__(self) -> None:
        self.events: list[Event] = []

    def receive(self, event: Event) -> None:
        self.events.append(event)


class Failing(EventSink):
    def receive(self, event: Event) -> None:
        raise RuntimeError("this receiver fails")


def settings(url: str) -> Settings:
    return Settings(
        database_url=url,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        smtp_host="",
    )


@pytest.fixture
def app(clean_db: str) -> Iterator[FastAPI]:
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
    app = create_app(settings(clean_db), announce_setup_key=False)
    yield app
    # The clients of the tests never start the lifespan, which would dispose the pool at its end
    app.state.engine.dispose()


def with_receivers(app: FastAPI, *sinks: EventSink) -> None:
    app.state.events.sinks = (*app.state.events.sinks, *sinks)


def delivered(found: Bus) -> None:
    """Wait until the receivers outside the request got every event reported so far."""
    assert found.wait_delivered(30) == 0


def login(app: FastAPI, name: str, one_by_one: bool = False) -> TestClient:
    c = TestClient(app)
    if one_by_one:
        # Each answer waits until the receivers got the events of its request, so the next
        # request cannot change what a receiver still has to look at
        c.event_hooks["response"] = [lambda _: delivered(app.state.events)]
    token = c.get("/api/session").json()["csrfToken"]
    r = c.post(
        "/api/auth/login",
        json={"email": EMAILS[name], "password": PASSWORD},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 200, r.text
    c.headers["X-CSRF-Token"] = c.get("/api/session").json()["csrfToken"]
    return c


def png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (8, 8), (0, 128, 255)).save(out, "PNG")
    return out.getvalue()


def mcp_call(client: TestClient, key: str, tool: str, **arguments: Any) -> dict:
    """The structured content of a successful call of an MCP tool."""
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": tool, "arguments": arguments},
    }
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {key}",
    }
    r = client.post("/mcp", content=json.dumps(body), headers=headers)
    assert r.status_code == 200, r.text[:300]
    result = r.json()["result"]
    assert not result.get("isError"), result
    return result["structuredContent"]


def every_event(app: FastAPI, one_by_one: bool = False) -> dict[str, Any]:
    """Does everything that reports an event; returns the IDs involved. With one_by_one, each
    request waits until its events are delivered before the next one starts."""
    ada = login(app, "Ada", one_by_one)
    ben = login(app, "Ben", one_by_one)
    ben_id = ben.get("/api/session").json()["account"]["id"]
    ws = ada.post("/api/workspaces", json={"name": "Draft team"}).json()["id"]
    assert ada.patch(f"/api/workspaces/{ws}", json={"name": "Team"}).status_code == 200
    member = {"email": EMAILS["Ben"], "role": "editor"}
    assert ada.post(f"/api/workspaces/{ws}/members", json=member).status_code == 201
    r = ada.patch(f"/api/workspaces/{ws}/members/{ben_id}", json={"role": "viewer"})
    assert r.status_code == 200
    board = ada.post(f"/api/workspaces/{ws}/boards", json={"name": "Draft"}).json()["id"]
    assert ada.patch(f"/api/boards/{board}", json={"name": "Plan"}).status_code == 200
    folder = ada.post(f"/api/workspaces/{ws}/folders", json={"name": "Drafts"}).json()["id"]
    assert ada.patch(f"/api/folders/{folder}", json={"name": "Plans"}).status_code == 200
    r = ada.put(f"/api/boards/{board}/folder", json={"folderId": folder})
    assert r.status_code == 200, r.text
    assert ada.delete(f"/api/folders/{folder}").status_code == 200
    doc = {"format": "manypens-board/v1", "name": "Imported", "elements": []}
    imported = ada.post(f"/api/workspaces/{ws}/boards/import", json=doc)
    assert imported.status_code == 201, imported.text
    r = ada.post(f"/api/boards/{board}/images", files={"file": ("a.png", png(), "image/png")})
    assert r.status_code == 201, r.text
    style = {
        "strokeColor": "#1e1e1e",
        "strokeWidth": 2,
        "strokeStyle": "solid",
        "opacity": 1,
        "fill": {"color": None, "pattern": "solid"},
    }
    text = {
        **{"id": str(uuid.uuid4()), "type": "text", "x": 0, "y": 0, "width": 200, "height": 40},
        **{"angle": 0, "z": 1, "groupIds": [], "seed": 1, "style": style},
        **{"text": "Hello", "fontSize": 20, "textAlign": "left"},
    }
    r = ada.post(f"/api/boards/{board}/import", json={**doc, "elements": [text]})
    assert r.status_code == 200, r.text
    # The change of the content is reported a few seconds later, outside the request; the clients
    # of the tests run no lifespan, whose end would report it at once, so this does it
    asyncio.run(app.state.draw_changes.flush())
    key = ada.post(
        f"/api/workspaces/{ws}/keys", json={"name": "Agent", "role": "editor", "expiresInDays": 1}
    ).json()
    # An MCP call as the frame of the MCP tools records it (the MCP server itself needs a running
    # instance; tests/test_stand_in_providers.py calls the MCP tools of one)
    frame_key = {
        "id": uuid.UUID(key["id"]),
        "workspace_id": uuid.UUID(ws),
        "name": "Agent",
        "prefix": key["prefix"],
    }
    target = (uuid.UUID(board), "Plan")
    mcp_server.record(app, frame_key, "draw", "draw_read_board", target, board, [], "ok", None)
    agent = ada.post(
        f"/api/workspaces/{ws}/agents",
        json={"handle": "writer", "name": "Writer", "role": "editor", "instructions": "Write."},
    )
    assert agent.status_code == 201, agent.text
    changes = [{"name": "Author"}, {"instructions": "Write less."}, {"disabled": True}]
    for change in changes:
        r = ada.patch(f"/api/workspaces/{ws}/agents/{agent.json()['id']}", json=change)
        assert r.status_code == 200, r.text
    link = ada.post(f"/api/admin/accounts/{ben_id}/reset-link")
    assert link.status_code == 200
    for disabled in (True, False):
        r = ada.patch(f"/api/admin/accounts/{ben_id}", json={"disabled": disabled})
        assert r.status_code == 200
    assert ada.delete(f"/api/workspaces/{ws}/members/{ben_id}").status_code == 200
    gone = ada.post(f"/api/workspaces/{ws}/boards", json={"name": "Old"}).json()["id"]
    assert ada.delete(f"/api/boards/{gone}").status_code == 200
    # The workspace as the demo: set up, its state saved, reset, and ended
    demo = {"workspaceId": ws, "resetMinutes": 60}
    assert ada.put("/api/admin/demo", json=demo).status_code == 200
    assert ada.post("/api/admin/demo/seed").status_code == 200
    assert ada.post("/api/admin/demo/reset").status_code == 200
    assert ada.delete("/api/admin/demo").status_code == 200
    # The suggestion mode: changes of an agent wait as suggestions, which are withdrawn, accepted,
    # or rejected; the MCP endpoint needs the running application, which this client starts
    r = ada.put(f"/api/workspaces/{ws}/suggestion-settings", json={"enabled": True})
    assert r.status_code == 200, r.text
    with TestClient(app) as running:
        box = {"type": "rectangle", "x": 0, "y": 100, "width": 100, "height": 60}
        made = [
            mcp_call(running, key["key"], "draw_create_elements", board_id=board, elements=[box])
            for _ in range(3)
        ]
        suggested = [m["suggestion"]["id"] for m in made]
        mcp_call(running, key["key"], "draw_withdraw_suggestion", suggestion_id=suggested[0])
        for verb, suggestion in (("accept", suggested[1]), ("reject", suggested[2])):
            r = ada.post(f"/api/boards/{board}/suggestions/{suggestion}/{verb}")
            assert r.status_code == 200, r.text
    secrets = [PASSWORD, link.json()["link"], link.json()["link"].split("#")[-1], key["key"]]
    secrets += [*ada.cookies.values(), *ben.cookies.values()]
    delivered(app.state.events)
    return {"ws": ws, "board": board, "ben": ben_id, "key": key["id"], "secrets": secrets}


def test_every_event_has_its_name_version_fields_and_survives_json(app: FastAPI) -> None:
    recorder = Recorder()
    with_receivers(app, recorder)
    before = datetime.now(UTC)
    every_event(app)
    declared = app.state.events.types
    assert set(declared) == {t.name for t in (*events.CORE_EVENTS, *DRAW_EVENTS, *PROJECTS_EVENTS)}
    # every_event reports every event of the platform and of Draw; those of Projects are reported
    # and checked, each with its data, by the tests of Projects (tests/projects)
    of_core_and_draw = {t.name for t in (*events.CORE_EVENTS, *DRAW_EVENTS)}
    seen = {e.name for e in recorder.events}
    assert seen == of_core_and_draw, f"not reported: {of_core_and_draw - seen}"
    for event in recorder.events:
        event_type = declared[event.name]
        owner, _, rest = event.name.partition(".")
        assert owner in {"core", "draw"}
        assert rest
        assert event.version == event_type.version
        assert type(event.version) is int
        assert event.version >= 1
        assert set(event.data) == set(event_type.fields)
        as_json = event.as_json()
        assert json.loads(json.dumps(as_json, allow_nan=False)) == as_json
        assert uuid.UUID(event.id)
        at = datetime.fromisoformat(event.at)
        assert at.utcoffset() is not None
        assert at.utcoffset().total_seconds() == 0
        assert before <= at <= datetime.now(UTC)


def test_the_events_hold_no_secrets(app: FastAPI) -> None:
    recorder = Recorder()
    with_receivers(app, recorder)
    secrets = every_event(app)["secrets"]
    text = json.dumps([e.as_json() for e in recorder.events])
    for secret in secrets:
        assert secret not in text
    assert "mp_" not in text  # no access key, not even its prefix
    assert "mpa_" not in text  # no agent token


def test_a_failing_receiver_keeps_neither_the_request_nor_the_others(
    app: FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    recorder = Recorder()
    with_receivers(app, Failing(), recorder)
    with caplog.at_level(logging.ERROR, logger="manypens.events"):
        every_event(app)
    # every event of the platform and of Draw (those of Projects: tests/projects)
    assert {e.name for e in recorder.events} == {
        t.name for t in (*events.CORE_EVENTS, *DRAW_EVENTS)
    }
    failures = [r for r in caplog.records if r.name == "manypens.events"]
    assert len(failures) == len(recorder.events)
    assert all("The receiver Failing failed on the event" in r.getMessage() for r in failures)
    # The admin log, the first receiver, kept its entries as well.
    ada = login(app, "Ada")
    assert (
        len(ada.get("/api/admin/actions").json()["actions"]) == 12
    )  # 5 about accounts, 4 about the agent, 3 about the demo (its reset is not kept there)


# --- Checks of the events themselves -------------------------------------------------------------

THING = EventType("draw.thing.done", 1, ("actor", "count"))


def bus(*types: EventType) -> tuple[Bus, Recorder]:
    recorder = Recorder()
    return Bus(types, [recorder]), recorder


def test_a_tool_reports_only_its_own_declared_events() -> None:
    found, recorder = bus(*events.CORE_EVENTS, THING)
    with pytest.raises(
        ValueError, match=r"The tool notes cannot report the event draw\.thing\.done"
    ):
        found.emitter("notes").emit(THING, actor=None, count=1)
    with pytest.raises(ValueError, match=r"The tool draw cannot report the event core\.account"):
        found.emitter("draw").emit(events.ACCOUNT_ENABLED, actor=None, account=None)
    undeclared = EventType("draw.other.done", 1, ())
    with pytest.raises(ValueError, match=r"The event draw\.other\.done is not declared"):
        found.emitter("draw").emit(undeclared)
    copy = EventType("draw.thing.done", 1, ("actor", "count"))  # equal, but not the declared one
    with pytest.raises(ValueError, match="is not declared"):
        found.emitter("draw").emit(copy, actor=None, count=1)
    assert recorder.events == []
    found.emitter("draw").emit(THING, actor=None, count=1)
    delivered(found)
    assert [e.name for e in recorder.events] == ["draw.thing.done"]


class Meddler(EventSink):
    """A receiver that changes the data it gets, at the top and inside."""

    def receive(self, event: Event) -> None:
        data: Any = event.data
        data["count"] = 99
        data["actor"]["name"] = "changed"
        data["actor"]["roles"].append("admin")


def test_a_receiver_cannot_change_the_data_of_the_others() -> None:
    first, second = Recorder(), Recorder()
    found = Bus([THING], [first, Meddler(), second])
    actor = {"kind": "account", "id": "1", "name": "Ada", "roles": ["owner"]}
    sent = found.emitter("draw").emit(THING, actor=actor, count=1)
    delivered(found)
    expected = {
        "actor": {"kind": "account", "id": "1", "name": "Ada", "roles": ["owner"]},
        "count": 1,
    }
    assert dict(second.events[0].data) == expected
    assert dict(first.events[0].data) == expected
    assert dict(sent.data) == expected  # the event as its reporter has it
    assert (second.events[0].id, second.events[0].at) == (sent.id, sent.at)


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        ({"actor": None}, "has the fields actor, count, not actor"),
        ({"actor": None, "count": 1, "more": 2}, "not actor, count, more"),
        ({"actor": uuid.uuid4(), "count": 1}, "data.actor is a UUID"),
        ({"actor": datetime.now(UTC), "count": 1}, "data.actor is a datetime"),
        ({"actor": ("a", "b"), "count": 1}, "data.actor is a tuple"),
        ({"actor": {"id": {1: 2}}, "count": 1}, "data.actor.id has a key that is not text"),
        ({"actor": None, "count": float("nan")}, "data.count is not a finite number"),
        ({"actor": [Path()], "count": 1}, r"data.actor\[0\] is a PosixPath"),
    ],
)
def test_an_event_holds_only_what_json_represents_as_it_is(
    data: dict[str, Any], problem: str
) -> None:
    found, recorder = bus(THING)
    with pytest.raises(ValueError, match=problem):
        found.emitter("draw").emit(THING, **data)
    assert recorder.events == []


@pytest.mark.parametrize(
    ("event_type", "problem"),
    [
        (EventType("notes.thing.done", 1, ()), r"cannot report the event notes\.thing\.done"),
        (EventType("core.thing", 1, ()), r"cannot report the event core\.thing"),
        (EventType("alpha", 1, ()), "cannot be the name of an event"),
        (EventType("alpha.Thing", 1, ()), "cannot be the name of an event"),
        (EventType("alpha.thing", 0, ()), "has no version"),
        (EventType("alpha.thing", True, ()), "has no version"),
        (EventType("alpha.thing", 1, ("a", "a")), "not a tuple of distinct names"),
        ("alpha.thing", "is not a manypens.core.events.EventType"),
    ],
)
def test_a_tool_declares_only_events_with_its_own_name(event_type: Any, problem: str) -> None:
    tool = Tool(
        name="alpha",
        tool_interface=2,
        files=Path(),
        start=lambda app: Parts(),
        event_types=(event_type,),
    )
    with pytest.raises(ExtensionError, match=problem):
        registry._checked(FakeEntry(), tool, "alpha")


def test_a_tool_declares_an_event_once() -> None:
    thing = EventType("alpha.thing", 1, ())
    tool = Tool(
        name="alpha",
        tool_interface=2,
        files=Path(),
        start=lambda app: Parts(),
        event_types=(thing, EventType("alpha.thing", 2, ())),
    )
    with pytest.raises(ExtensionError, match=r"declares the event alpha\.thing twice"):
        registry._checked(FakeEntry(), tool, "alpha")


class FakeEntry:
    name = "tool.alpha"
    value = "alpha:tool"


# --- Optional fields ----------------------------------------------------------------------------

COPIED = EventType("draw.thing.copied", 1, ("actor",), optional=("source",))


def test_an_optional_field_is_there_where_it_applies_and_missing_otherwise() -> None:
    found, recorder = bus(COPIED)
    emitter = found.emitter("draw")
    emitter.emit(COPIED, actor=None)
    emitter.emit(COPIED, actor=None, source="1")
    delivered(found)
    as_json = [json.loads(json.dumps(e.as_json(), allow_nan=False)) for e in recorder.events]
    assert [e["data"] for e in as_json] == [{"actor": None}, {"actor": None, "source": "1"}]
    with pytest.raises(
        ValueError, match=r"has the fields actor \(optional: source\), not actor, x"
    ):
        emitter.emit(COPIED, actor=None, x=1)
    with pytest.raises(ValueError, match=r"has the fields actor \(optional: source\), not source"):
        emitter.emit(COPIED, source="1")
    assert len(recorder.events) == 2


def test_the_optional_fields_of_the_platform_and_of_the_tools() -> None:
    declared = {t.name: t.optional for t in (*events.CORE_EVENTS, *DRAW_EVENTS, *PROJECTS_EVENTS)}
    assert {name: o for name, o in declared.items() if o} == {
        "core.account.disabled": ("revoked_connections",),
        "core.mcp.called": ("agent",),
        "draw.board.created": ("copied_from",),
    }


@pytest.mark.parametrize(
    "optional",
    [("count",), ("a", "a"), ("",), ["a"], (1,)],
    ids=["a field", "twice", "empty", "a list", "no text"],
)
def test_the_optional_fields_are_distinct_names_apart_from_the_others(optional: Any) -> None:
    tool = Tool(
        name="alpha",
        tool_interface=2,
        files=Path(),
        start=lambda app: Parts(),
        event_types=(EventType("alpha.thing", 1, ("count",), optional=optional),),
    )
    with pytest.raises(ExtensionError, match=r"optional fields of the event alpha\.thing are not"):
        registry._checked(FakeEntry(), tool, "alpha")


# --- After the commit, and only on success ------------------------------------------------------


class Committed(EventSink):
    """Looks in a session of its own, when an event arrives, whether the change it reports is
    stored already (committed)."""

    def __init__(self, app: FastAPI) -> None:
        self.sessions = app.state.sessionmaker
        self.seen: list[tuple[str, bool]] = []

    def receive(self, event: Event) -> None:
        data = event.data
        account = uuid.UUID(data["account"]["id"]) if "account" in data else None
        with self.sessions() as db:
            if event.name in ("core.member.added", "core.member.role_changed"):
                key = (uuid.UUID(data["workspace"]["id"]), account)
                member = db.get(Membership, key)
                stored = member is not None and member.role == data["role"]
            elif event.name == "core.account.reset_link_created":
                query = select(PasswordReset).where(PasswordReset.account_id == account)
                stored = db.scalar(query) is not None
            elif event.name in ("core.account.disabled", "core.account.enabled"):
                found = db.get(Account, account)
                stored = found is not None and found.disabled == (event.name.endswith("disabled"))
            elif event.name == "draw.board.created":
                stored = db.get(Board, uuid.UUID(data["board"]["id"])) is not None
            elif event.name == "core.member.removed":
                key = (uuid.UUID(data["workspace"]["id"]), account)
                stored = db.get(Membership, key) is None
            elif event.name == "draw.board.deleted":
                stored = db.get(Board, uuid.UUID(data["board"]["id"])) is None
            elif event.name == "core.workspace.renamed":
                ws = db.get(Workspace, uuid.UUID(data["workspace"]["id"]))
                stored = ws is not None and ws.name == data["workspace"]["name"]
            elif event.name == "draw.board.renamed":
                board = db.get(Board, uuid.UUID(data["board"]["id"]))
                stored = board is not None and board.name == data["board"]["name"]
            elif event.name in ("draw.folder.created", "draw.folder.renamed"):
                folder = db.get(Folder, uuid.UUID(data["folder"]["id"]))
                stored = folder is not None and folder.name == data["folder"]["name"]
            elif event.name == "draw.folder.deleted":
                stored = db.get(Folder, uuid.UUID(data["folder"]["id"])) is None
            elif event.name == "draw.board.moved":
                board = db.get(Board, uuid.UUID(data["board"]["id"]))
                stored = board is not None and board.folder_id == uuid.UUID(data["folder"]["id"])
            elif event.name == "draw.image.uploaded":
                key = (uuid.UUID(data["board_id"]), data["image"]["id"])
                stored = db.get(BoardImage, key) is not None
            else:
                return
        self.seen.append((event.name, stored))


def test_an_event_goes_out_after_the_change_is_committed(app: FastAPI) -> None:
    committed = Committed(app)
    with_receivers(app, committed)
    # The receiver looks at the database when an event arrives, from the delivery thread: without
    # waiting, a later request (the role change after the member was added) could be stored first
    every_event(app, one_by_one=True)
    assert {name for name, _ in committed.seen} == {
        "core.member.added",
        "core.member.role_changed",
        "core.member.removed",
        "core.workspace.renamed",
        "core.account.reset_link_created",
        "core.account.disabled",
        "core.account.enabled",
        "draw.board.created",
        "draw.board.renamed",
        "draw.board.deleted",
        "draw.board.moved",
        "draw.folder.created",
        "draw.folder.renamed",
        "draw.folder.deleted",
        "draw.image.uploaded",
    }
    assert [name for name, stored in committed.seen if not stored] == []


def test_a_refused_request_reports_no_event(app: FastAPI) -> None:
    ada, ben = login(app, "Ada"), login(app, "Ben")
    ada_id = ada.get("/api/session").json()["account"]["id"]
    ben_id = ben.get("/api/session").json()["account"]["id"]
    ws = ada.post("/api/workspaces", json={"name": "Team"}).json()["id"]
    member = {"email": EMAILS["Ben"], "role": "viewer"}
    assert ada.post(f"/api/workspaces/{ws}/members", json=member).status_code == 201
    board = ada.post(f"/api/workspaces/{ws}/boards", json={"name": "Plan"}).json()["id"]
    assert ada.patch(f"/api/admin/accounts/{ben_id}", json={"disabled": True}).status_code == 200
    recorder = Recorder()
    with_receivers(app, recorder)
    refused = [
        ada.post(  # 409 already a member
            f"/api/workspaces/{ws}/members", json={"email": EMAILS["Ada"], "role": "viewer"}
        ),
        ada.patch(
            f"/api/workspaces/{ws}/members/{ada_id}", json={"role": "editor"}
        ),  # 409 last owner
        ada.post(f"/api/admin/accounts/{ben_id}/reset-link"),  # 409 account disabled
        ada.patch(f"/api/admin/accounts/{ada_id}", json={"disabled": True}),  # 422 own account
        ada.post(
            f"/api/boards/{board}/images", files={"file": ("a.png", b"no image", "image/png")}
        ),
        ada.post(f"/api/workspaces/{ws}/boards", json={"name": " "}),  # 422 name
        ada.patch(f"/api/boards/{board}", json={"name": " "}),  # 422 name
        ada.patch(f"/api/workspaces/{ws}", json={"name": " "}),  # 422 name
        ada.delete(f"/api/workspaces/{ws}/members/{ada_id}"),  # 409 last owner
        ada.delete(f"/api/boards/{uuid.uuid4()}"),  # 404 no such board
    ]
    assert [r.status_code for r in refused] == [409, 409, 409, 422, 422, 422, 422, 422, 409, 404]
    # A rename to the name the board or the workspace has changes nothing and reports nothing
    assert ada.patch(f"/api/boards/{board}", json={"name": " Plan "}).status_code == 200
    assert ada.patch(f"/api/workspaces/{ws}", json={"name": " Team "}).status_code == 200
    delivered(app.state.events)
    assert [e.name for e in recorder.events] == []
