"""The admin log (manypens.core.adminlog): what administrators did to accounts and every change of a
role in a workspace, for administrators only (GET /api/admin/actions).

- A reset link created, an account disabled and enabled, and a change of a role each leave an
  entry: the time, who acted (kind, ID, name at that time), the event as the code of the action,
  and the account it was about with its name; the other fields of the event in `details`. The
  link itself is in no entry.
- Only a change counts: disabling a disabled account or giving a member the role it has leaves no
  entry.
- Newest first; other accounts get 403, requests without a session 401.
- An entry outlives the accounts it names, with their names at that time.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlalchemy.orm import Session as DbSession

from manypens.core import security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.models import Account
from manypens.main import create_app

PASSWORD = "a-long-password"
EMAILS = {"Ada": "ada@example.test", "Anna": "anna@example.test", "Ben": "ben@example.test"}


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
        json={"email": EMAILS[name], "password": PASSWORD},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 200, r.text
    c.headers["X-CSRF-Token"] = c.get("/api/session").json()["csrfToken"]
    return c


def account_id(client: TestClient) -> str:
    return str(client.get("/api/session").json()["account"]["id"])


def test_the_admin_actions_and_changes_of_roles_are_in_the_admin_log(app: FastAPI) -> None:
    ada, anna, ben = login(app, "Ada"), login(app, "Anna"), login(app, "Ben")
    ada_id, anna_id, ben_id = account_id(ada), account_id(anna), account_id(ben)
    assert ada.get("/api/admin/actions").json() == {"actions": []}
    before = datetime.now(UTC)

    link = ada.post(f"/api/admin/accounts/{ben_id}/reset-link").json()["link"]
    assert ada.patch(f"/api/admin/accounts/{ben_id}", json={"disabled": True}).status_code == 200
    assert ada.patch(f"/api/admin/accounts/{ben_id}", json={"disabled": True}).status_code == 200
    assert ada.patch(f"/api/admin/accounts/{ben_id}", json={"disabled": False}).status_code == 200
    assert ada.patch(f"/api/admin/accounts/{ben_id}", json={"disabled": False}).status_code == 200
    # A change of a role by the owner of a workspace, who is no administrator. An owner may add
    # only accounts she shares a workspace with, so Ada builds the workspace and leaves it
    ws = ada.post("/api/workspaces", json={"name": "Team"}).json()["id"]
    for email, role in ((EMAILS["Anna"], "owner"), (EMAILS["Ben"], "editor")):
        member = {"email": email, "role": role}
        assert ada.post(f"/api/workspaces/{ws}/members", json=member).status_code == 201
    assert ada.delete(f"/api/workspaces/{ws}/members/{ada_id}").status_code == 200
    for role in ("viewer", "viewer"):
        r = anna.patch(f"/api/workspaces/{ws}/members/{ben_id}", json={"role": role})
        assert r.status_code == 200

    actions = ada.get("/api/admin/actions").json()["actions"]
    for entry in actions:
        at = datetime.fromisoformat(entry.pop("createdAt"))
        assert before <= at <= datetime.now(UTC)
        assert isinstance(entry.pop("id"), int)
    admin = {"kind": "account", "id": ada_id, "name": "Ada"}
    target = {"id": ben_id, "name": "Ben"}
    assert actions == [
        {
            "actor": {"kind": "account", "id": anna_id, "name": "Anna"},
            "action": "core.member.role_changed",
            "target": target,
            "details": {
                "workspace": {"id": ws, "name": "Team"},
                "role_before": "editor",
                "role": "viewer",
            },
        },
        {
            "actor": admin,
            "action": "core.member.removed",
            "target": {"id": ada_id, "name": "Ada"},
            "details": {"workspace": {"id": ws, "name": "Team"}, "role_before": "owner"},
        },
        {"actor": admin, "action": "core.account.enabled", "target": target, "details": {}},
        {
            "actor": admin,
            "action": "core.account.disabled",
            "target": target,
            "details": {"revoked_keys": 0},
        },
        {
            "actor": admin,
            "action": "core.account.reset_link_created",
            "target": target,
            "details": {},
        },
    ]
    assert link.split("#")[-1] not in ada.get("/api/admin/actions").text


def test_a_member_removed_by_an_owner_is_in_the_admin_log(app: FastAPI) -> None:
    """With the workspace and the role the member had; an owner who is no administrator removes."""
    ada, anna, ben = login(app, "Ada"), login(app, "Anna"), login(app, "Ben")
    anna_id, ben_id = account_id(anna), account_id(ben)
    ws = ada.post("/api/workspaces", json={"name": "Team"}).json()["id"]
    for email, role in ((EMAILS["Anna"], "owner"), (EMAILS["Ben"], "editor")):
        member = {"email": email, "role": role}
        assert ada.post(f"/api/workspaces/{ws}/members", json=member).status_code == 201
    assert anna.delete(f"/api/workspaces/{ws}/members/{ben_id}").status_code == 200
    assert anna.delete(f"/api/workspaces/{ws}/members/{ben_id}").status_code == 404
    [entry] = ada.get("/api/admin/actions").json()["actions"]
    assert {k: entry[k] for k in ("actor", "action", "target", "details")} == {
        "actor": {"kind": "account", "id": anna_id, "name": "Anna"},
        "action": "core.member.removed",
        "target": {"id": ben_id, "name": "Ben"},
        "details": {"workspace": {"id": ws, "name": "Team"}, "role_before": "editor"},
    }


def test_only_administrators_read_the_admin_log(app: FastAPI) -> None:
    anna = login(app, "Anna")
    assert anna.get("/api/admin/actions").status_code == 403
    assert TestClient(app).get("/api/admin/actions").status_code == 401


def test_an_entry_outlives_the_accounts_it_names(app: FastAPI, clean_db: str) -> None:
    ada, ben = login(app, "Ada"), login(app, "Ben")
    ben_id = account_id(ben)
    assert ada.patch(f"/api/admin/accounts/{ben_id}", json={"disabled": True}).status_code == 200
    engine = make_engine(clean_db)
    with DbSession(engine) as db, db.begin():
        db.execute(delete(Account).where(Account.email == EMAILS["Ben"]))
    engine.dispose()
    [entry] = ada.get("/api/admin/actions").json()["actions"]
    assert entry["target"] == {"id": ben_id, "name": "Ben"}
    assert entry["action"] == "core.account.disabled"
