"""Workspaces with roles, boards only for members, and at least one owner."""

import contextlib
import os
import threading
import time
import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from manypens.core import security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.models import Account, Membership
from manypens.core.permissions import Role
from manypens.main import create_app

PASSWORD = "a-long-password"


@pytest.fixture
def app(clean_db):
    settings = Settings(database_url=clean_db, secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
                        base_url="http://testserver")
    engine = make_engine(clean_db)
    with DbSession(engine) as db, db.begin():
        for name in ("Anna", "Ben", "Carla", "Dora"):
            db.add(Account(email=f"{name.lower()}@example.test", name=name,
                           password_hash=security.hash_password(PASSWORD)))
    engine.dispose()
    return create_app(settings, announce_setup_key=False)


class User:
    def __init__(self, app, name: str):
        self.c = TestClient(app)
        self.c.__enter__()
        r = self.post("/api/auth/login", {"email": f"{name.lower()}@example.test", "password": PASSWORD})
        assert r.status_code == 200, r.text

    def csrf(self) -> dict:
        return {"X-CSRF-Token": self.c.get("/api/session").json()["csrfToken"]}

    def get(self, path):
        return self.c.get(path)

    def post(self, path, body):
        return self.c.post(path, json=body, headers=self.csrf())

    def patch(self, path, body):
        return self.c.patch(path, json=body, headers=self.csrf())

    def delete(self, path):
        return self.c.delete(path, headers=self.csrf())


@contextlib.contextmanager
def one_event_loop(owner: User, *others: User) -> Iterator[None]:
    """While inside, the requests and connections of `others` run in the event loop of `owner`, as everything runs in
    the one event loop of the server. Each TestClient has a loop of its own: a lock of a room that connections from
    two loops wait for is bound to one of them and refused in the other (RuntimeError: ... is bound to a different
    event loop), and a message for a connection would be sent from a loop that is not its own."""
    own = [u.c.portal for u in others]
    for u in others:
        u.c.portal = owner.c.portal
    try:
        yield
    finally:
        for u, portal in zip(others, own, strict=True):
            u.c.portal = portal


@pytest.fixture
def team(app):
    anna, ben, carla, dora = (User(app, n) for n in ("Anna", "Ben", "Carla", "Dora"))
    r = anna.post("/api/workspaces", {"name": "Team A"})
    assert r.status_code == 201 and r.json()["role"] == "owner"
    ws = r.json()["id"]
    # An owner may add only accounts she already shares a workspace with (test_member_lookup); here the members
    # are put in directly, as an administrator would add them. Adding by the owner: test_members_and_roles.
    put_in(app, ws, {"ben@example.test": Role.EDITOR, "carla@example.test": Role.VIEWER})
    yield ws, anna, ben, carla, dora
    for u in (anna, ben, carla, dora):
        u.c.__exit__(None, None, None)


def put_in(app, ws: str, members: dict[str, Role]) -> None:
    """Make accounts members of the workspace in the database."""
    with app.state.sessionmaker() as db, db.begin():
        for email, role in members.items():
            account = db.scalar(select(Account).where(Account.email == email))
            db.add(Membership(workspace_id=uuid.UUID(ws), account_id=account.id, role=role))


def add(user: User, ws: str, email: str, role: str):
    return user.post(f"/api/workspaces/{ws}/members", {"email": email, "role": role})


def members_of(r) -> dict[str, str]:
    return {m["name"]: m["role"] for m in r.json()["members"]}


def account_id(user: User) -> str:
    return user.get("/api/session").json()["account"]["id"]


def test_members_and_roles(team):
    ws, anna, ben, carla, _ = team
    members = {m["name"]: m["role"] for m in anna.get(f"/api/workspaces/{ws}").json()["members"]}
    assert members == {"Anna": "owner", "Ben": "editor", "Carla": "viewer"}
    assert [w["role"] for w in carla.get("/api/workspaces").json()["workspaces"]] == ["viewer"]
    assert add(anna, ws, "ben@example.test", "viewer").status_code == 409
    # Anna shares "Team A" with Ben and Carla, so she can add them elsewhere (the address in any case)
    other = anna.post("/api/workspaces", {"name": "Team B"}).json()["id"]
    r = add(anna, other, "Ben@example.test", "editor")
    assert r.status_code == 201 and members_of(r) == {"Anna": "owner", "Ben": "editor"}
    assert add(anna, other, "carla@example.test", "viewer").status_code == 201
    # Dora shares no workspace with Anna: the same answer as for an address without an account
    r = add(anna, ws, "nobody@example.test", "viewer")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "no_addable_account"
    assert add(anna, ws, "dora@example.test", "viewer").json() == r.json()
    assert add(anna, ws, "x@example.test", "admin").status_code == 422


def test_boards_visible_exactly_to_members(team):
    ws, anna, ben, carla, dora = team
    r = anna.post(f"/api/workspaces/{ws}/boards", {"name": "Architecture"})
    assert r.status_code == 201
    arch = r.json()["id"]
    assert anna.patch(f"/api/boards/{arch}", {"name": "Architecture v2"}).json()["name"] == "Architecture v2"
    r = ben.post(f"/api/workspaces/{ws}/boards", {"name": "Flow"})
    assert r.status_code == 201
    flow = r.json()["id"]

    for user in (ben, carla):
        names = sorted(b["name"] for b in user.get(f"/api/workspaces/{ws}").json()["boards"])
        assert names == ["Architecture v2", "Flow"]
        assert user.get(f"/api/boards/{arch}").status_code == 200

    # Without membership: the workspace is invisible, no access to the address of a board
    assert dora.get("/api/workspaces").json()["workspaces"] == []
    assert dora.get(f"/api/workspaces/{ws}").status_code == 404
    for path in (f"/api/boards/{arch}", f"/api/boards/{uuid.uuid4()}"):
        r = dora.get(path)
        assert r.status_code == 404 and r.json()["detail"]["code"] == "not_found"
    assert dora.patch(f"/api/boards/{arch}", {"name": "x"}).status_code == 404
    assert dora.delete(f"/api/boards/{arch}").status_code == 404
    assert dora.post(f"/api/workspaces/{ws}/boards", {"name": "x"}).status_code == 404

    # A viewer cannot change anything over HTTP
    assert carla.post(f"/api/workspaces/{ws}/boards", {"name": "x"}).status_code == 403
    assert carla.patch(f"/api/boards/{arch}", {"name": "x"}).status_code == 403
    assert carla.delete(f"/api/boards/{arch}").status_code == 403

    # An editor: no deleting, no member management
    assert ben.delete(f"/api/boards/{flow}").status_code == 403
    assert add(ben, ws, "dora@example.test", "viewer").status_code == 403
    assert ben.patch(f"/api/workspaces/{ws}/members/{account_id(carla)}", {"role": "editor"}).status_code == 403
    assert ben.delete(f"/api/workspaces/{ws}/members/{account_id(carla)}").status_code == 403

    # The owner deletes 'Flow': it is gone for everyone
    assert anna.delete(f"/api/boards/{flow}").status_code == 200
    for user in (anna, ben, carla):
        assert [b["name"] for b in user.get(f"/api/workspaces/{ws}").json()["boards"]] == ["Architecture v2"]
        assert user.get(f"/api/boards/{flow}").status_code == 404


def test_role_change_and_last_owner(team):
    ws, anna, ben, carla, _ = team
    carla_id, anna_id = account_id(carla), account_id(anna)
    arch = anna.post(f"/api/workspaces/{ws}/boards", {"name": "Architecture"}).json()["id"]
    assert anna.patch(f"/api/workspaces/{ws}/members/{carla_id}", {"role": "editor"}).status_code == 200
    assert carla.patch(f"/api/boards/{arch}", {"name": "By Carla"}).status_code == 200
    assert anna.patch(f"/api/workspaces/{ws}/members/{carla_id}", {"role": "viewer"}).status_code == 200
    assert carla.patch(f"/api/boards/{arch}", {"name": "x"}).status_code == 403

    r = anna.patch(f"/api/workspaces/{ws}/members/{anna_id}", {"role": "editor"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "last_owner"
    r = anna.delete(f"/api/workspaces/{ws}/members/{anna_id}")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "last_owner"

    # With two owners one of them may go
    ben_id = account_id(ben)
    assert anna.patch(f"/api/workspaces/{ws}/members/{ben_id}", {"role": "owner"}).status_code == 200
    assert anna.patch(f"/api/workspaces/{ws}/members/{anna_id}", {"role": "editor"}).status_code == 200
    r = ben.delete(f"/api/workspaces/{ws}/members/{ben_id}")
    assert r.status_code == 409


def test_two_owners_cannot_demote_each_other_at_once(team):
    """Two owners demote each other at the same time: one owner always remains."""
    ws, anna, ben, _, _ = team
    anna_id, ben_id = account_id(anna), account_id(ben)
    for _ in range(5):
        assert anna.patch(f"/api/workspaces/{ws}/members/{ben_id}", {"role": "owner"}).status_code == 200
        results = []
        pairs = [(anna, ben_id), (ben, anna_id)]
        threads = [threading.Thread(target=lambda u=u, t=t, out=results: out.append(
            u.patch(f"/api/workspaces/{ws}/members/{t}", {"role": "viewer"}).status_code)) for u, t in pairs]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        assert sorted(results) in ([200, 409], [200, 403])
        owner = anna if anna.get(f"/api/workspaces/{ws}").json()["role"] == "owner" else ben
        roles = [m["role"] for m in owner.get(f"/api/workspaces/{ws}").json()["members"]]
        assert roles.count("owner") == 1
        if owner is ben:
            assert ben.patch(f"/api/workspaces/{ws}/members/{anna_id}", {"role": "owner"}).status_code == 200


def test_owners_demoting_each_other_while_the_check_takes_long_leave_one_owner(team, monkeypatch):
    """As above, with 0.2 s between counting the owners and the change, so that both requests are in that gap at
    the same time: the second waits for the lock of the first and then finds only one owner left."""
    from manypens.core import workspaces

    ws, anna, ben, _, _ = team
    anna_id, ben_id = account_id(anna), account_id(ben)
    assert anna.patch(f"/api/workspaces/{ws}/members/{ben_id}", {"role": "owner"}).status_code == 200
    original = workspaces._membership

    def slow_membership(*args):
        time.sleep(0.2)
        return original(*args)

    monkeypatch.setattr(workspaces, "_membership", slow_membership)
    results = []
    pairs = [(anna, ben_id), (ben, anna_id)]
    threads = [threading.Thread(target=lambda u=u, t=t: results.append(
        u.patch(f"/api/workspaces/{ws}/members/{t}", {"role": "viewer"}).status_code)) for u, t in pairs]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert sorted(results) in ([200, 409], [200, 403])
    owner = anna if anna.get(f"/api/workspaces/{ws}").json()["role"] == "owner" else ben
    roles = [m["role"] for m in owner.get(f"/api/workspaces/{ws}").json()["members"]]
    assert roles.count("owner") == 1


def test_requires_login_and_csrf(app, team):
    ws, anna, *_ = team
    with TestClient(app) as anon:
        assert anon.get("/api/workspaces").status_code == 401
        assert anon.get(f"/api/workspaces/{ws}").status_code == 401
    assert anna.c.post("/api/workspaces", json={"name": "without CSRF"}).status_code == 403
    assert anna.post("/api/workspaces", {"name": "   "}).status_code == 422
