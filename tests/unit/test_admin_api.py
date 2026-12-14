"""The admin area lists all workspaces with members and roles as well as all accounts; accounts without admin rights
get 403, requests without a session get 401."""

import os
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session as DbSession
from test_workspaces import put_in

from manypens.core import security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.models import Account
from manypens.core.permissions import Role
from manypens.main import create_app

PASSWORD = "a-long-password"
# The clients of login(), which started the lifespan of the application
_signed_in: list[TestClient] = []
ADMIN_GETS = ["/api/admin/workspaces", "/api/admin/accounts", "/api/admin/invitations", "/api/admin/status"]


@pytest.fixture
def app(clean_db) -> Iterator[FastAPI]:
    settings = Settings(database_url=clean_db, secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
                        base_url="http://testserver")
    engine = make_engine(clean_db)
    with DbSession(engine) as db, db.begin():
        db.add(Account(email="ada@example.test", name="Ada", is_admin=True,
                       password_hash=security.hash_password(PASSWORD)))
        for name in ("Anna", "Ben", "Carla"):
            db.add(Account(email=f"{name.lower()}@example.test", name=name,
                           password_hash=security.hash_password(PASSWORD)))
    engine.dispose()
    app = create_app(settings, announce_setup_key=False)
    yield app
    # The lifespans the signed-in clients started end, and with them the pool; the other clients never start it
    while _signed_in:
        _signed_in.pop().__exit__(None, None, None)
    app.state.engine.dispose()


def login(app, name: str) -> TestClient:
    c = TestClient(app)
    c.__enter__()
    _signed_in.append(c)
    r = c.post("/api/auth/login", json={"email": f"{name.lower()}@example.test", "password": PASSWORD},
               headers={"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]})
    assert r.status_code == 200, r.text
    c.headers["X-CSRF-Token"] = c.get("/api/session").json()["csrfToken"]
    return c


def test_admin_sees_every_workspace_with_members_and_roles_without_being_member(app):
    anna, ben = login(app, "Anna"), login(app, "Ben")
    a = anna.post("/api/workspaces", json={"name": "Team A"}).json()["id"]
    anna.post(f"/api/workspaces/{a}/boards", json={"name": "Sketch"})
    b = ben.post("/api/workspaces", json={"name": "Team B"}).json()["id"]
    # An owner may add only accounts she shares a workspace with (test_member_lookup); the members are put in
    # directly, so that Ada stays outside every workspace
    put_in(app, a, {"carla@example.test": Role.VIEWER})
    put_in(app, b, {"anna@example.test": Role.EDITOR})

    ada = login(app, "Ada")
    r = ada.get("/api/admin/workspaces")
    assert r.status_code == 200
    got = {w["name"]: w for w in r.json()["workspaces"]}
    assert set(got) == {"Team A", "Team B"}
    roles = {n: {m["email"]: m["role"] for m in w["members"]} for n, w in got.items()}
    assert roles == {"Team A": {"anna@example.test": "owner", "carla@example.test": "viewer"},
                     "Team B": {"ben@example.test": "owner", "anna@example.test": "editor"}}
    assert got["Team A"]["boardCount"] == 1 and got["Team B"]["boardCount"] == 0
    # Ada is not a member anywhere, her own list stays empty
    assert ada.get("/api/workspaces").json()["workspaces"] == []

    accounts = {a["email"]: a for a in ada.get("/api/admin/accounts").json()["accounts"]}
    assert set(accounts) == {"ada@example.test", "anna@example.test", "ben@example.test", "carla@example.test"}
    assert accounts["ada@example.test"]["isAdmin"] and not accounts["anna@example.test"]["isAdmin"]
    assert accounts["anna@example.test"]["workspaceCount"] == 2 and accounts["ada@example.test"]["workspaceCount"] == 0
    assert all(not a["disabled"] for a in accounts.values())
    assert "passwordHash" not in str(accounts) and "password" not in str(accounts)


def test_accounts_without_admin_rights_get_403_and_anonymous_401(app):
    anna = login(app, "Anna")
    anna.post("/api/workspaces", json={"name": "Team A"})
    for path in ADMIN_GETS:
        r = anna.get(path)
        assert r.status_code == 403, path
        assert "Team A" not in r.text and "@example.test" not in r.text
    assert anna.post("/api/admin/invitations", json={"email": "x@example.test"}).status_code == 403
    anon = TestClient(app)
    for path in ADMIN_GETS:
        assert anon.get(path).status_code == 401, path


@pytest.mark.parametrize("path", [p + "/" for p in ADMIN_GETS])
def test_trailing_slash_is_checked_like_the_documented_address(app, path):
    """With a trailing slash the same permission check applies as without it, not the catch-all route."""
    assert TestClient(app).get(path).status_code == 401
    assert login(app, "Anna").get(path).status_code == 403
    assert login(app, "Ada").get(path).status_code == 200


def test_unknown_api_address_with_trailing_slash_stays_not_found(app):
    assert login(app, "Ada").get("/api/admin/does-not-exist/").status_code == 404
