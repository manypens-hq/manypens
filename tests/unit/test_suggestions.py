"""The suggestion mode: changes of agents over MCP become suggestions that people accept or reject.

- With the mode off (the default) every change of an agent applies directly, as before, and the answer says so
  (applied: true).
- Owners switch the mode for the workspace, editors for a board; the switch of a board overrides the workspace in
  either direction, and without one the board follows the workspace. Viewers switch nothing.
- With the mode on, draw_create_elements, draw_update_elements, draw_delete_elements, and draw_create_mermaid leave
  the board as it is and store a suggestion (the agent, its note, the changes per element); the answer names it
  (applied: false), the action log records the call with the suggestion, and the event draw.suggestion.created
  reports it. A change that would change nothing stores none.
- Agents list their own suggestions and withdraw their own open ones, never those of others.
- People who may edit the board accept a suggestion (it is applied in one change, the action log names the
  account and the agent) or reject it (the board stays). A suggestion whose elements changed since is stale: it
  cannot be accepted, only rejected. A decided suggestion cannot be decided again.
- Members in the board hear of every change of its suggestions over the realtime channel and see an accepted one
  at once.

The application runs in the test process, as in test_agents.py; every person shares the event loop of the
application (one_event_loop in test_workspaces.py says why).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from pycrdt import (
    Doc,
    Map,
    YMessageType,
    YSyncMessageType,
    create_sync_message,
    handle_sync_message,
)
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from manypens.core import security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.models import Account, Membership, Workspace, utcnow
from manypens.draw import suggestions
from manypens.draw.models import Suggestion
from manypens.draw.realtime import SUGGESTIONS_CHANGED
from manypens.main import create_app
from test_agents import PASSWORD, PEOPLE, Collected, Site, text_of

ORIGIN = {"origin": "http://testserver"}
BOX = {"type": "rectangle", "x": 100, "y": 100, "width": 200, "height": 100, "label": "Start"}


@pytest.fixture
def site(clean_db: str, tmp_path) -> Iterator[Site]:
    engine = make_engine(clean_db)
    with DbSession(engine) as db, db.begin():
        workspace = Workspace(name="Team")
        db.add(workspace)
        db.flush()
        workspace_id = workspace.id
        for name, (email, role) in PEOPLE.items():
            account = Account(
                email=email, name=name, password_hash=security.hash_password(PASSWORD)
            )
            db.add(account)
            db.flush()
            db.add(Membership(workspace_id=workspace_id, account_id=account.id, role=role))
        db.add(
            Account(
                email="nina@example.test",
                name="Nina",
                password_hash=security.hash_password(PASSWORD),
            )
        )
    engine.dispose()
    settings = Settings(
        database_url=clean_db,
        secret_key="s" * 40,
        base_url="http://testserver",
        smtp_host="",
        data_dir=tmp_path,
    )
    app = create_app(settings, announce_setup_key=False)
    collected = Collected()
    app.state.events.immediate = (*app.state.events.immediate, collected)
    with TestClient(app) as client:
        yield Site(app, client, clean_db, workspace_id, collected)


def person(site: Site, name: str) -> TestClient:
    """A signed-in person whose requests and connections run in the event loop of the application."""
    c = site.person(name)
    c.portal = site.client.portal
    return c


def outsider(site: Site) -> TestClient:
    c = TestClient(site.app)
    c.portal = site.client.portal
    csrf = c.get("/api/session").json()["csrfToken"]
    r = c.post(
        "/api/auth/login",
        json={"email": "nina@example.test", "password": PASSWORD},
        headers={"X-CSRF-Token": csrf},
    )
    assert r.status_code == 200, r.text
    c.headers["X-CSRF-Token"] = c.get("/api/session").json()["csrfToken"]
    return c


def board_of(site: Site, name: str = "Plan") -> str:
    r = person(site, "Olga").post(f"/api/workspaces/{site.workspace}/boards", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def workspace_mode(site: Site, on: bool, by: str = "Olga"):
    return person(site, by).put(
        f"/api/workspaces/{site.workspace}/suggestion-settings", json={"enabled": on}
    )


def board_mode(site: Site, board: str, on: bool | None, by: str = "Erik"):
    return person(site, by).put(f"/api/boards/{board}/suggestion-mode", json={"enabled": on})


def elements(site: Site, board: str) -> dict[str, dict]:
    """The elements of the board as an agent reads them, by ID."""
    key, _ = site.key("viewer", name="Reader")
    found = site.ok(key, "draw_read_board", {"board_id": board})
    return {e["id"]: e for e in found["board"]["elements"]}


def open_suggestions(site: Site, board: str, by: str = "Erik") -> dict:
    r = person(site, by).get(f"/api/boards/{board}/suggestions")
    assert r.status_code == 200, r.text
    return r.json()


def decide(site: Site, board: str, suggestion: str, verb: str, by: str = "Erik"):
    return person(site, by).post(f"/api/boards/{board}/suggestions/{suggestion}/{verb}")


def agent_key(site: Site, handle: str = "tom") -> tuple[str, str]:
    """An editor key that acts as the agent `handle`: the key and the agent_token."""
    key, key_id = site.key("editor", name=f"Desk of {handle}")
    agent = site.agent(handle, role="editor", color="#2f9e44")
    assert site.grant(key_id, [agent["id"]]).status_code == 200
    return key, site.start(key, handle)


def events_named(site: Site, name: str) -> list[dict]:
    return [dict(e.data) for e in site.collected.events if e.name == name]


# --- Switching ----------------------------------------------------------------------------------------------------


def test_with_the_mode_off_agents_change_the_board_directly(site: Site) -> None:
    board = board_of(site)
    key, _ = site.key("editor")
    made = site.ok(key, "draw_create_elements", {"board_id": board, "elements": [BOX]})
    assert made["applied"] is True and "suggestion" not in made
    assert set(elements(site, board)) == set(made["ids"])
    changed = site.ok(
        key,
        "draw_update_elements",
        {"board_id": board, "elements": [{"id": made["ids"][0], "x": 300}]},
    )
    assert changed["applied"] is True and elements(site, board)[made["ids"][0]]["x"] == 300
    assert open_suggestions(site, board) == {
        "mode": {"board": None, "workspace": False, "enabled": False},
        "suggestions": [],
    }
    with site.db() as db:
        assert db.query(Suggestion).count() == 0


def test_owners_switch_the_workspace_and_editors_the_board(site: Site) -> None:
    board = board_of(site)
    assert person(site, "Vera").get(
        f"/api/workspaces/{site.workspace}/suggestion-settings"
    ).json() == {"enabled": False}
    assert workspace_mode(site, True, by="Erik").status_code == 403
    assert workspace_mode(site, True, by="Vera").status_code == 403
    assert workspace_mode(site, True).json() == {"enabled": True}
    assert open_suggestions(site, board)["mode"] == {
        "board": None,
        "workspace": True,
        "enabled": True,
    }
    assert board_mode(site, board, False, by="Vera").status_code == 403
    assert board_mode(site, board, False).json() == {
        "board": False,
        "workspace": True,
        "enabled": False,
    }
    assert board_mode(site, board, None, by="Olga").json() == {
        "board": None,
        "workspace": True,
        "enabled": True,
    }
    # Strangers see neither the setting nor the board
    nina = outsider(site)
    assert nina.get(f"/api/workspaces/{site.workspace}/suggestion-settings").status_code == 404
    assert (
        nina.put(f"/api/boards/{board}/suggestion-mode", json={"enabled": True}).status_code == 404
    )
    assert nina.get(f"/api/boards/{board}/suggestions").status_code == 404


@pytest.mark.parametrize(
    ("workspace", "board_switch", "suggested"),
    [
        (False, None, False),
        (True, None, True),
        (True, False, False),  # the board overrides the workspace: off
        (False, True, True),  # and on
    ],
)
def test_the_switch_of_the_board_overrides_the_workspace(
    site: Site, workspace: bool, board_switch: bool | None, suggested: bool
) -> None:
    board = board_of(site)
    other = board_of(site, "Other")
    workspace_mode(site, workspace)
    if board_switch is not None:
        assert board_mode(site, board, board_switch).status_code == 200
    key, _ = site.key("editor")
    made = site.ok(key, "draw_create_elements", {"board_id": board, "elements": [BOX]})
    assert made["applied"] is (not suggested)
    assert (elements(site, board) == {}) is suggested
    # A board without a switch of its own follows the workspace
    there = site.ok(key, "draw_create_elements", {"board_id": other, "elements": [BOX]})
    assert there["applied"] is (not workspace)


# --- Suggesting ---------------------------------------------------------------------------------------------------


def test_a_change_becomes_a_suggestion_and_the_answer_says_so(site: Site) -> None:
    board = board_of(site)
    workspace_mode(site, True)
    key, token = agent_key(site)
    result = site.call(
        key,
        "draw_create_elements",
        {
            "board_id": board,
            "agent_token": token,
            "note": "  Add the   start box ",
            "elements": [{**BOX, "id": "start"}],
        },
    )
    assert not result.get("isError"), text_of(result)
    made = result["structuredContent"]
    suggestion = made["suggestion"]
    assert made["applied"] is False
    assert suggestion["status"] == "open" and suggestion["counts"] == {
        "create": 1,
        "update": 0,
        "delete": 0,
    }
    text = text_of(result)
    assert text.startswith(f"Suggestion {suggestion['id']} stored, not applied")
    # The counts read right whatever the numbers: no "1 elements"
    assert "elements on the board: 1 created, 0 changed, 0 deleted)" in text
    assert "later calls cannot refer to them" in text and "draw_withdraw_suggestion" in text
    (new_id,) = made["ids"]
    assert made["refs"] == {"start": new_id}
    # The board is unchanged; the suggestion holds the element as it would be stored
    assert elements(site, board) == {}
    listed = open_suggestions(site, board)
    (item,) = listed["suggestions"]
    assert (
        item["id"] == suggestion["id"]
        and item["author"] == "Tom"
        and item["note"] == "Add the start box"
    )
    assert item["agent"]["name"] == "Tom" and item["agent"]["color"] == "#2f9e44"
    assert item["tool"] == "draw_create_elements"
    (change,) = item["changes"]
    assert change["op"] == "create" and change["id"] == new_id and change["before"] is None
    assert change["after"]["type"] == "rectangle" and change["after"]["label"]["text"] == "Start"
    # In the action log with the suggestion; reported as an event
    (entry,) = [a for a in site.log() if a.action == "draw_create_elements"]
    assert (entry.result, entry.message, entry.agent_name) == (
        "ok",
        f"suggestion {suggestion['id']}",
        "Tom",
    )
    (created,) = events_named(site, "draw.suggestion.created")
    assert created["suggestion"] == {
        "id": suggestion["id"],
        "author": {"id": created["suggestion"]["author"]["id"], "name": "Tom"},
        "counts": {"create": 1, "update": 0, "delete": 0},
    }
    assert created["board"] == {"id": board, "name": "Plan"}


def test_update_delete_and_mermaid_become_suggestions_too(site: Site) -> None:
    board = board_of(site)
    key, _ = site.key("editor")
    made = site.ok(
        key,
        "draw_create_elements",
        {
            "board_id": board,
            "elements": [
                {**BOX, "id": "a"},
                {**BOX, "id": "b", "x": 500},
                {
                    "type": "arrow",
                    "startBinding": {"elementId": "a"},
                    "endBinding": {"elementId": "b"},
                },
            ],
        },
    )
    a, b, arrow = made["ids"]
    before = elements(site, board)
    workspace_mode(site, True)
    moved = site.ok(
        key, "draw_update_elements", {"board_id": board, "elements": [{"id": a, "y": 300}]}
    )
    assert moved["applied"] is False
    # Moving a shape moves its bound arrow along: both are in the suggestion
    assert moved["suggestion"]["counts"] == {"create": 0, "update": 2, "delete": 0}
    gone = site.ok(key, "draw_delete_elements", {"board_id": board, "ids": [b]})
    assert gone["applied"] is False and gone["suggestion"]["counts"] == {
        "create": 0,
        "update": 1,
        "delete": 1,
    }
    drawn = site.ok(
        key, "draw_create_mermaid", {"board_id": board, "mermaid": "flowchart LR\n  X --> Y"}
    )
    assert drawn["applied"] is False and drawn["suggestion"]["counts"]["create"] == 3
    assert drawn["suggestion"]["id"] in text_of(site.call(key, "draw_list_suggestions", {}))
    assert elements(site, board) == before
    listed = open_suggestions(site, board)["suggestions"]
    assert [s["tool"] for s in listed] == [
        "draw_update_elements",
        "draw_delete_elements",
        "draw_create_mermaid",
    ]
    by_id = {c["id"]: c for c in listed[0]["changes"]}
    assert (
        set(by_id) == {a, arrow}
        and by_id[a]["after"]["y"] == 300
        and by_id[a]["before"]["y"] == 100
    )
    # A diagram on a new board is drawn at once: the board had no content to protect
    fresh = site.ok(
        key, "draw_create_mermaid", {"name": "Fresh", "mermaid": "flowchart LR\n  X --> Y"}
    )
    assert fresh["applied"] is True and "suggestion" not in fresh
    assert fresh["board"]["created"] is True
    assert set(elements(site, fresh["board"]["id"])) == set(fresh["ids"])
    assert len(open_suggestions(site, board)["suggestions"]) == 3


def test_a_change_that_changes_nothing_stores_no_suggestion(site: Site) -> None:
    board = board_of(site)
    key, _ = site.key("editor")
    (box,) = site.ok(key, "draw_create_elements", {"board_id": board, "elements": [BOX]})["ids"]
    workspace_mode(site, True)
    same = site.call(
        key, "draw_update_elements", {"board_id": board, "elements": [{"id": box, "x": 100}]}
    )
    assert (
        same["structuredContent"]["applied"] is False
        and same["structuredContent"]["suggestion"] is None
    )
    assert "would change nothing" in text_of(same)
    assert open_suggestions(site, board)["suggestions"] == []


def test_invalid_changes_are_refused_as_without_the_mode(site: Site) -> None:
    board = board_of(site)
    workspace_mode(site, True)
    key, _ = site.key("editor")
    refusal = site.refused(
        key, "draw_create_elements", {"board_id": board, "elements": [{"type": "rectangle"}]}
    )
    assert "nothing changed" in refusal.lower()
    assert "unknown element" in site.refused(
        key, "draw_delete_elements", {"board_id": board, "ids": ["nope"]}
    )
    long_note = site.call(
        key, "draw_create_elements", {"board_id": board, "elements": [BOX], "note": "x" * 201}
    )
    assert long_note.get("isError")
    viewer, _ = site.key("viewer")
    assert "viewer role" in site.refused(
        viewer, "draw_create_elements", {"board_id": board, "elements": [BOX]}
    )
    assert open_suggestions(site, board)["suggestions"] == []


# --- Listing and withdrawing ----------------------------------------------------------------------------------------


def test_agents_list_and_withdraw_only_their_own_suggestions(site: Site) -> None:
    board = board_of(site)
    other_board = board_of(site, "Other")
    workspace_mode(site, True)
    key, tom = agent_key(site, "tom")
    other_key, _ = site.key("editor", name="Plain key")
    first = site.ok(
        key, "draw_create_elements", {"board_id": board, "elements": [BOX], "agent_token": tom}
    )
    second = site.ok(
        key,
        "draw_create_elements",
        {"board_id": other_board, "elements": [BOX], "agent_token": tom},
    )
    theirs = site.ok(other_key, "draw_create_elements", {"board_id": board, "elements": [BOX]})
    mine = site.ok(key, "draw_list_suggestions", {"agent_token": tom})["suggestions"]
    assert [s["id"] for s in mine] == [second["suggestion"]["id"], first["suggestion"]["id"]]
    assert mine[1]["board"] == {"id": board, "name": "Plan"} and mine[1]["stale"] is False
    assert mine[1]["ids"] == first["ids"]
    on_board = site.ok(key, "draw_list_suggestions", {"agent_token": tom, "board_id": board})[
        "suggestions"
    ]
    assert [s["id"] for s in on_board] == [first["suggestion"]["id"]]
    assert [s["id"] for s in site.ok(other_key, "draw_list_suggestions")["suggestions"]] == [
        theirs["suggestion"]["id"]
    ]
    # Not someone else's
    refusal = site.refused(
        other_key, "draw_withdraw_suggestion", {"suggestion_id": first["suggestion"]["id"]}
    )
    assert "not found" in refusal
    withdrawn = site.ok(
        key,
        "draw_withdraw_suggestion",
        {"suggestion_id": first["suggestion"]["id"], "agent_token": tom},
    )
    assert withdrawn["suggestion"]["status"] == "withdrawn"
    assert "only an open suggestion" in site.refused(
        key,
        "draw_withdraw_suggestion",
        {"suggestion_id": first["suggestion"]["id"], "agent_token": tom},
    )
    assert [s["id"] for s in open_suggestions(site, board)["suggestions"]] == [
        theirs["suggestion"]["id"]
    ]
    assert (
        decide(site, board, first["suggestion"]["id"], "accept").json()["detail"]["code"]
        == "not_open"
    )
    everything = site.ok(key, "draw_list_suggestions", {"agent_token": tom, "status": "all"})[
        "suggestions"
    ]
    assert {s["status"] for s in everything} == {"open", "withdrawn"}
    assert [e["suggestion"]["id"] for e in events_named(site, "draw.suggestion.withdrawn")] == [
        first["suggestion"]["id"]
    ]
    assert elements(site, board) == {}


def test_open_suggestions_are_limited_per_board_and_per_key(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(suggestions, "OPEN_PER_BOARD", 2)
    monkeypatch.setattr(suggestions, "OPEN_PER_KEY", 3)
    board, second, third = board_of(site), board_of(site, "Second"), board_of(site, "Third")
    workspace_mode(site, True)
    key, tom = agent_key(site)
    other_key, _ = site.key("editor", name="Plain key")

    def suggest(on: str, by: str = key, token: str | None = tom) -> dict:
        args = {"board_id": on, "elements": [BOX], **({"agent_token": token} if token else {})}
        return site.call(by, "draw_create_elements", args)

    made = [suggest(board), suggest(board)]
    assert not any(r.get("isError") for r in made)
    refused = suggest(board)
    assert refused.get("isError") and "The board has 2 open suggestions" in text_of(refused)
    # Another key is held back on the full board too, not elsewhere
    assert "The board has 2 open suggestions" in text_of(suggest(board, other_key, None))
    assert not suggest(second, other_key, None).get("isError")
    # The key has 3 open suggestions now in all: no further one on any board
    assert not suggest(second).get("isError")
    refused = suggest(third)
    assert "This access key has 3 open suggestions" in text_of(refused)
    assert len(open_suggestions(site, board)["suggestions"]) == 2
    # Deciding one makes room again
    first = made[0]["structuredContent"]["suggestion"]["id"]
    assert decide(site, board, first, "reject").status_code == 200
    assert not suggest(third).get("isError")


def test_decided_suggestions_go_after_a_while_open_ones_stay(site: Site) -> None:
    board = board_of(site)
    workspace_mode(site, True)
    key, tom = agent_key(site)
    ids = [
        site.ok(
            key, "draw_create_elements", {"board_id": board, "elements": [BOX], "agent_token": tom}
        )["suggestion"]["id"]
        for _ in range(3)
    ]
    assert decide(site, board, ids[0], "reject").status_code == 200
    site.ok(key, "draw_withdraw_suggestion", {"suggestion_id": ids[1], "agent_token": tom})
    sessionmaker = site.app.state.sessionmaker
    assert suggestions.remove_decided(sessionmaker) == 0
    later = utcnow() + suggestions.DECIDED_KEPT + timedelta(minutes=1)
    assert suggestions.remove_decided(sessionmaker, later) == 2
    with sessionmaker() as db:
        left = db.scalars(select(Suggestion.id)).all()
    assert [str(i) for i in left] == [ids[2]]


# --- Deciding -----------------------------------------------------------------------------------------------------


def test_an_editor_accepts_a_suggestion_and_it_is_applied(site: Site) -> None:
    board = board_of(site)
    workspace_mode(site, True)
    key, tom = agent_key(site)
    made = site.ok(
        key, "draw_create_elements", {"board_id": board, "elements": [BOX], "agent_token": tom}
    )
    suggestion = made["suggestion"]["id"]
    assert decide(site, board, suggestion, "accept", by="Vera").status_code == 403
    assert decide(site, board, str(uuid.uuid4()), "accept").status_code == 404
    r = decide(site, board, suggestion, "accept")
    assert r.status_code == 200, r.text
    assert r.json()["suggestion"]["status"] == "accepted"
    assert r.json()["suggestion"]["changes"][0]["id"] == made["ids"][0]
    stored = elements(site, board)
    assert set(stored) == set(made["ids"]) and stored[made["ids"][0]]["label"]["text"] == "Start"
    assert open_suggestions(site, board)["suggestions"] == []
    # Once only
    for verb in ("accept", "reject"):
        assert decide(site, board, suggestion, verb).json()["detail"]["code"] == "not_open"
    (entry,) = [a for a in site.log() if a.action == "suggestion_accepted"]
    assert (entry.actor_kind, entry.account_name, entry.agent_name, entry.tool) == (
        "account",
        "Erik",
        "Tom",
        "draw",
    )
    assert (entry.target_name, entry.item_ids, entry.message) == ("Plan", made["ids"], suggestion)
    (accepted,) = events_named(site, "draw.suggestion.accepted")
    assert accepted["actor"]["name"] == "Erik" and accepted["suggestion"]["id"] == suggestion
    assert (
        site.ok(key, "draw_list_suggestions", {"agent_token": tom, "status": "accepted"})[
            "suggestions"
        ][0]["id"]
        == suggestion
    )


def test_rejecting_leaves_the_board_as_it_is(site: Site) -> None:
    board = board_of(site)
    key, _ = site.key("editor")
    (box,) = site.ok(key, "draw_create_elements", {"board_id": board, "elements": [BOX]})["ids"]
    before = elements(site, board)
    workspace_mode(site, True)
    made = site.ok(key, "draw_delete_elements", {"board_id": board, "ids": [box]})
    assert decide(site, board, made["suggestion"]["id"], "reject", by="Vera").status_code == 403
    r = decide(site, board, made["suggestion"]["id"], "reject", by="Olga")
    assert r.status_code == 200 and r.json()["suggestion"]["status"] == "rejected"
    assert elements(site, board) == before
    (entry,) = [a for a in site.log() if a.action == "suggestion_rejected"]
    assert (
        entry.account_name == "Olga" and entry.agent_name is None and entry.key_name == "Connection"
    )
    assert (
        events_named(site, "draw.suggestion.rejected")[0]["suggestion"]["id"]
        == made["suggestion"]["id"]
    )


def test_a_suggestion_whose_elements_changed_is_stale_and_can_only_be_rejected(site: Site) -> None:
    board = board_of(site)
    key, _ = site.key("editor")
    (box,) = site.ok(key, "draw_create_elements", {"board_id": board, "elements": [BOX]})["ids"]
    board_mode(site, board, True)
    made = site.ok(
        key, "draw_update_elements", {"board_id": board, "elements": [{"id": box, "x": 400}]}
    )
    stale_too = site.ok(
        key, "draw_create_elements", {"board_id": board, "elements": [{**BOX, "id": "new"}]}
    )
    # Someone changes the box meanwhile (here an agent while the board is switched off)
    board_mode(site, board, False)
    site.ok(key, "draw_update_elements", {"board_id": board, "elements": [{"id": box, "y": 250}]})
    board_mode(site, board, True)
    listed = site.ok(key, "draw_list_suggestions", {"board_id": board})["suggestions"]
    assert {s["id"]: s["stale"] for s in listed} == {
        made["suggestion"]["id"]: True,
        stale_too["suggestion"]["id"]: False,
    }
    r = decide(site, board, made["suggestion"]["id"], "accept")
    assert r.status_code == 409 and r.json()["detail"] == {"code": "stale", "ids": [box]}
    assert elements(site, board)[box]["x"] == 100 and elements(site, board)[box]["y"] == 250
    assert open_suggestions(site, board)["suggestions"][0]["status"] == "open"
    assert decide(site, board, made["suggestion"]["id"], "reject").status_code == 200
    # An element created meanwhile under the ID of a new one makes it stale as well
    (new_id,) = stale_too["ids"]
    board_mode(site, board, False)
    site.ok(
        key,
        "draw_create_elements",
        {"board_id": board, "elements": [{**BOX, "id": new_id, "x": 900}]},
    )
    r = decide(site, board, stale_too["suggestion"]["id"], "accept")
    assert r.status_code == 409 and r.json()["detail"]["ids"] == [new_id]
    assert not [a for a in site.log() if a.action == "suggestion_accepted"]


def test_a_suggestion_keeps_its_tab_and_is_stale_once_the_tab_is_gone(site: Site) -> None:
    board = board_of(site)
    key, _ = site.key("editor")
    reader, _ = site.key("viewer", name="Reader")
    tab = site.ok(key, "draw_create_tab", {"board_id": board, "name": "Details"})["tab"]["id"]
    board_mode(site, board, True)
    args = {"board_id": board, "tab_id": tab}
    made = site.ok(key, "draw_create_elements", {**args, "elements": [BOX]})
    later = site.ok(key, "draw_create_elements", {**args, "elements": [{**BOX, "x": 500}]})
    assert made["applied"] is False
    (created,) = made["ids"]
    # Accepted, the element lands on the tab of the call, not on the first one
    assert decide(site, board, made["suggestion"]["id"], "accept").status_code == 200
    on_tab = site.ok(reader, "draw_read_board", args)["board"]["elements"]
    assert [e["id"] for e in on_tab] == [created]
    assert elements(site, board) == {}
    # While the mode is on, a tab with elements is not deleted over MCP; an empty one is
    refused = site.call(key, "draw_delete_tab", args)
    assert refused["isError"] and text_of(refused).startswith(
        "The tab is not deleted, nothing changed: the suggestion mode is on for this board")
    assert [e["id"] for e in site.ok(reader, "draw_read_board", args)["board"]["elements"]] == [created]
    empty = site.ok(key, "draw_create_tab", {"board_id": board, "name": "Empty"})["tab"]["id"]
    assert site.ok(key, "draw_delete_tab", {"board_id": board, "tab_id": empty})["elements"] == 0
    # Once its tab is gone, the other suggestion is stale: it would put its element on the first tab
    board_mode(site, board, False)
    site.ok(key, "draw_delete_tab", args)
    board_mode(site, board, True)
    listed = site.ok(key, "draw_list_suggestions", {"board_id": board})["suggestions"]
    assert {s["id"]: s["stale"] for s in listed} == {later["suggestion"]["id"]: True}
    r = decide(site, board, later["suggestion"]["id"], "accept")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "stale"
    assert elements(site, board) == {}


def test_members_in_the_board_hear_of_suggestions_and_see_an_accepted_one_at_once(
    site: Site,
) -> None:
    board = board_of(site)
    board_mode(site, board, True)
    key, _ = site.key("editor")
    vera = person(site, "Vera")
    with vera.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as conn:
        doc = Doc()
        sync(conn, doc)
        made = site.ok(key, "draw_create_elements", {"board_id": board, "elements": [BOX]})
        assert next_message(conn) == SUGGESTIONS_CHANGED
        assert decide(site, board, made["suggestion"]["id"], "accept").status_code == 200
        update = next_message(conn)
        assert update[:2] == bytes([YMessageType.SYNC, YSyncMessageType.SYNC_UPDATE])
        handle_sync_message(update[1:], doc)
        assert set(doc.get("elements", type=Map).keys()) == set(made["ids"])
        assert next_message(conn) == SUGGESTIONS_CHANGED
        # Switching the mode of the board is heard as well
        assert board_mode(site, board, None).status_code == 200
        assert next_message(conn) == SUGGESTIONS_CHANGED
        # and so is switching the mode of the workspace
        assert workspace_mode(site, True).status_code == 200
        assert next_message(conn) == SUGGESTIONS_CHANGED


def next_message(conn) -> bytes:
    """The next message of the board channel other than presence (awareness): agents that worked in the board
    are in it."""
    while True:
        message = conn.receive_bytes()
        if message[0] != YMessageType.AWARENESS:
            return message


def sync(conn, doc: Doc) -> None:
    """Sync like y-websocket (as in test_board_content.py), past the presence of the agents: answer step 1 of the
    server, send our own step 1, apply step 2; a second request marks the end of the updates that may follow it."""
    first = next_message(conn)
    assert first[:2] == bytes([YMessageType.SYNC, YSyncMessageType.SYNC_STEP1])
    conn.send_bytes(handle_sync_message(first[1:], doc))
    for _ in range(2):
        conn.send_bytes(create_sync_message(doc))
        while True:
            message = next_message(conn)
            handle_sync_message(message[1:], doc)
            if message[1] == YSyncMessageType.SYNC_STEP2:
                break


def test_accepting_writes_the_elements_as_the_editor_stores_them(site: Site) -> None:
    """An accepted update changes only the fields that differ, in the Y.Map of the element, so that the undo of the
    editor that accepted restores exactly them; a new element is a Y.Map with its style as a Y.Map."""
    board = board_of(site)
    key, _ = site.key("editor")
    (box,) = site.ok(key, "draw_create_elements", {"board_id": board, "elements": [BOX]})["ids"]
    board_mode(site, board, True)
    moved = site.ok(
        key,
        "draw_update_elements",
        {
            "board_id": board,
            "elements": [
                {"id": box, "x": 140, "style": {"strokeColor": "#e03131"}},
            ],
        },
    )
    added = site.ok(key, "draw_create_elements", {"board_id": board, "elements": [BOX]})
    erik = person(site, "Erik")
    with erik.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as conn:
        doc = Doc()
        sync(conn, doc)
        element = doc.get("elements", type=Map)[box]
        changed: list[set[str]] = []
        element.observe_deep(lambda events: changed.append({k for e in events for k in e.keys}))
        assert decide(site, board, moved["suggestion"]["id"], "accept").status_code == 200
        handle_sync_message(next_message(conn)[1:], doc)
        assert {k for c in changed for k in c} == {"x", "strokeColor"}
        assert decide(site, board, added["suggestion"]["id"], "accept").status_code == 200
        while added["ids"][0] not in doc.get("elements", type=Map):
            message = next_message(conn)
            if message[0] == YMessageType.SYNC:
                handle_sync_message(message[1:], doc)
        new = doc.get("elements", type=Map)[added["ids"][0]]
        assert isinstance(new, Map) and isinstance(new["style"], Map)
    assert elements(site, board)[box]["style"]["strokeColor"] == "#e03131"


def test_of_two_accepts_at_the_same_time_one_applies_and_the_other_is_told_it_is_decided(
    site: Site,
) -> None:
    board = board_of(site)
    workspace_mode(site, True)
    key, _ = site.key("editor")
    made = site.ok(key, "draw_create_elements", {"board_id": board, "elements": [BOX]})
    suggestion = made["suggestion"]["id"]
    clients = [person(site, "Erik"), person(site, "Olga")]
    with ThreadPoolExecutor(2) as pool:
        answers = list(
            pool.map(
                lambda c: c.post(f"/api/boards/{board}/suggestions/{suggestion}/accept"), clients
            )
        )
    codes = sorted(a.status_code for a in answers)
    assert codes == [200, 409], [a.text for a in answers]
    (refused,) = [a for a in answers if a.status_code == 409]
    assert refused.json()["detail"]["code"] == "not_open"
    assert set(elements(site, board)) == set(made["ids"])
    assert len([a for a in site.log() if a.action == "suggestion_accepted"]) == 1
