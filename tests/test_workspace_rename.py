"""Renaming a workspace (PATCH /api/workspaces/{id}): only its owners may, the name follows the rule
of a new workspace, the request needs the CSRF token, and a new name is reported as the event
core.workspace.renamed; the name it already has changes nothing and reports nothing."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session as DbSession

from manypens.core import security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.events import Event, EventSink
from manypens.core.models import Account
from manypens.main import create_app

PASSWORD = "a-long-password"
NAMES = ("Olga", "Edda", "Vera", "Nina")


class Recorder(EventSink):
    def __init__(self) -> None:
        self.events: list[Event] = []

    def receive(self, event: Event) -> None:
        self.events.append(event)


@pytest.fixture
def app(clean_db: str) -> Iterator[FastAPI]:
    engine = make_engine(clean_db)
    with DbSession(engine) as db, db.begin():
        for name in NAMES:
            db.add(
                Account(
                    email=f"{name.lower()}@example.test",
                    name=name,
                    # An administrator adds any account to a workspace; an owner only those she
                    # shares one with
                    is_admin=name == "Olga",
                    password_hash=security.hash_password(PASSWORD),
                )
            )
    engine.dispose()
    settings = Settings(
        database_url=clean_db,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        smtp_host="",
    )
    app = create_app(settings, announce_setup_key=False)
    yield app
    # The clients of the tests never start the lifespan, which would dispose the pool at its end
    app.state.engine.dispose()


def login(app: FastAPI, name: str) -> TestClient:
    c = TestClient(app)
    token = c.get("/api/session").json()["csrfToken"]
    r = c.post(
        "/api/auth/login",
        json={"email": f"{name.lower()}@example.test", "password": PASSWORD},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 200, r.text
    c.headers["X-CSRF-Token"] = c.get("/api/session").json()["csrfToken"]
    return c


@pytest.fixture
def team(app: FastAPI) -> tuple[dict[str, TestClient], str, Recorder]:
    """Olga (an administrator) owns "Team", Edda edits in it, Vera views it, Nina is no member; a
    recorder hears the events from then on."""
    clients = {name: login(app, name) for name in NAMES}
    ws = clients["Olga"].post("/api/workspaces", json={"name": "Team"}).json()["id"]
    for name, role in (("Edda", "editor"), ("Vera", "viewer")):
        member = {"email": f"{name.lower()}@example.test", "role": role}
        assert clients["Olga"].post(f"/api/workspaces/{ws}/members", json=member).status_code == 201
    recorder = Recorder()
    app.state.events.sinks = (*app.state.events.sinks, recorder)
    return clients, ws, recorder


def name_of(client: TestClient, ws: str) -> str:
    return client.get(f"/api/workspaces/{ws}").json()["name"]


def test_an_owner_renames_the_workspace_and_every_member_sees_the_new_name(app, team) -> None:
    clients, ws, recorder = team
    r = clients["Olga"].patch(f"/api/workspaces/{ws}", json={"name": "  Studio  "})
    assert r.status_code == 200, r.text
    assert r.json() == {"id": ws, "name": "Studio", "role": "owner"}
    for name in ("Olga", "Edda", "Vera"):
        assert name_of(clients[name], ws) == "Studio"
        listed = clients[name].get("/api/workspaces").json()["workspaces"]
        assert [w["name"] for w in listed if w["id"] == ws] == ["Studio"]
    assert app.state.events.wait_delivered(30) == 0
    [event] = recorder.events
    olga = clients["Olga"].get("/api/session").json()["account"]["id"]
    assert event.name == "core.workspace.renamed"
    assert event.data == {
        "actor": {"kind": "account", "id": olga, "name": "Olga"},
        "workspace": {"id": ws, "name": "Studio"},
        "name_before": "Team",
    }


@pytest.mark.parametrize(("name", "status"), [("Edda", 403), ("Vera", 403), ("Nina", 404)])
def test_only_owners_rename_a_workspace(app, team, name: str, status: int) -> None:
    clients, ws, recorder = team
    r = clients[name].patch(f"/api/workspaces/{ws}", json={"name": "Taken over"})
    assert r.status_code == status, r.text
    assert r.json()["detail"]["code"] == ("forbidden" if status == 403 else "not_found")
    assert name_of(clients["Olga"], ws) == "Team"
    assert app.state.events.wait_delivered(30) == 0
    assert recorder.events == []


@pytest.mark.parametrize(
    ("name", "code"),
    [
        (" ", "name_invalid"),
        ("x" * 101, "name_invalid"),
        ("Two\nlines", "name_control_characters"),
        ("Right\u202eto left", "name_control_characters"),
    ],
    ids=["blank", "too long", "line break", "direction override"],
)
def test_a_new_name_follows_the_rule_of_a_new_workspace(app, team, name: str, code: str) -> None:
    clients, ws, recorder = team
    r = clients["Olga"].patch(f"/api/workspaces/{ws}", json={"name": name})
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["code"] == code
    assert name_of(clients["Olga"], ws) == "Team"
    assert app.state.events.wait_delivered(30) == 0
    assert recorder.events == []


def test_the_name_it_has_changes_nothing_and_reports_nothing(app, team) -> None:
    clients, ws, recorder = team
    r = clients["Olga"].patch(f"/api/workspaces/{ws}", json={"name": " Team "})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Team"
    assert app.state.events.wait_delivered(30) == 0
    assert recorder.events == []


def test_a_rename_needs_the_csrf_token(app, team) -> None:
    clients, ws, recorder = team
    olga = clients["Olga"]
    r = olga.patch(f"/api/workspaces/{ws}", json={"name": "Studio"}, headers={"X-CSRF-Token": ""})
    assert r.status_code == 403, r.text
    assert name_of(olga, ws) == "Team"
    assert app.state.events.wait_delivered(30) == 0
    assert recorder.events == []
