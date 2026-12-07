"""The first admin account is created only with the one-time setup key; there is no open registration."""

import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from conftest import at_the_same_time
from manypens.core import auth
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.models import Account, SetupState
from manypens.main import create_app

ADMIN = {"email": "Admin@Example.test", "name": "Ada Admin", "password": "a-really-long-password"}


@pytest.fixture
def ctx(clean_db):
    settings = Settings(database_url=clean_db, secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
                        base_url="http://testserver")
    app = create_app(settings, announce_setup_key=False)
    engine = make_engine(clean_db)
    key = auth.ensure_setup_key(engine)
    with TestClient(app) as client:
        yield client, engine, key
    engine.dispose()


def csrf(client: TestClient) -> dict:
    return {"X-CSRF-Token": client.get("/api/session").json()["csrfToken"]}


def accounts(engine) -> int:
    with DbSession(engine) as db:
        return db.scalar(select(func.count()).select_from(Account))


def test_fresh_instance_requires_setup_and_has_no_account(ctx):
    client, engine, key = ctx
    body = client.get("/api/session").json()
    assert body["setupRequired"] is True and body["account"] is None
    assert accounts(engine) == 0
    assert key and len(key.replace("-", "")) == 26
    with DbSession(engine) as db:
        state = db.get(SetupState, 1)
        assert state.key_hash and key not in state.key_hash  # the database holds only the hash


def test_setup_without_csrf_token_is_rejected(ctx):
    client, engine, key = ctx
    r = client.post("/api/setup", json={"setupKey": key, **ADMIN})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "csrf_invalid"
    assert accounts(engine) == 0


def test_wrong_setup_key_creates_no_account(ctx):
    client, engine, key = ctx
    r = client.post("/api/setup", json={"setupKey": "AAAA-BBBB-CCCC-DDDD-EEEE-FFFF-GG", **ADMIN}, headers=csrf(client))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "setup_key_invalid"
    assert accounts(engine) == 0


def test_short_password_is_rejected_and_key_stays_valid(ctx):
    client, engine, key = ctx
    r = client.post("/api/setup", json={"setupKey": key, **ADMIN, "password": "short"}, headers=csrf(client))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "password_too_short"
    assert accounts(engine) == 0
    r = client.post("/api/setup", json={"setupKey": key.lower(), **ADMIN}, headers=csrf(client))
    assert r.status_code == 200


def test_correct_key_creates_admin_and_logs_in_once(ctx):
    client, engine, key = ctx
    r = client.post("/api/setup", json={"setupKey": key, **ADMIN}, headers=csrf(client))
    assert r.status_code == 200
    body = r.json()
    assert body["account"]["isAdmin"] is True and body["account"]["email"] == "admin@example.test"
    cookie = r.headers["set-cookie"].lower()
    assert "mp_session=" in cookie and "httponly" in cookie and "samesite=lax" in cookie
    assert client.get("/api/admin/status").status_code == 200
    assert client.get("/api/session").json()["account"]["isAdmin"] is True

    # Signing out and using the same key again: refused, no second account
    assert client.post("/api/auth/logout", headers=csrf(client)).status_code == 200
    assert client.get("/api/admin/status").status_code == 401
    assert client.get("/api/session").json()["setupRequired"] is False
    r = client.post("/api/setup", json={"setupKey": key, **ADMIN, "email": "second@example.test"}, headers=csrf(client))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "setup_closed"
    assert accounts(engine) == 1
    # A restart does not create a new key anymore
    assert auth.ensure_setup_key(engine) is None

    # Signing in with email and password
    r = client.post("/api/auth/login", json={"email": "ADMIN@example.test", "password": ADMIN["password"]},
                    headers=csrf(client))
    assert r.status_code == 200 and r.json()["account"]["isAdmin"] is True
    client.post("/api/auth/logout", headers=csrf(client))
    r = client.post("/api/auth/login", json={"email": "admin@example.test", "password": "wrong-wrong"},
                    headers=csrf(client))
    assert r.status_code == 401 and r.json()["detail"]["code"] == "invalid_credentials"


def test_concurrent_setups_with_the_key_create_one_admin(ctx):
    """Six setups with the correct key at the same time (different addresses): exactly one creates an account, the
    others find the setup closed. The setup row stays locked from the check until the commit."""
    client, engine, key = ctx
    # One client per attempt (cookies of its own), made before; the requests start together (conftest.at_the_same_time)
    clients = [TestClient(client.app) for _ in range(6)]
    headers = [csrf(c) for c in clients]
    results = at_the_same_time([
        lambda i=i, c=c, h=h: c.post("/api/setup", json={"setupKey": key, **ADMIN, "email": f"admin{i}@example.test"},
                                     headers=h).status_code
        for i, (c, h) in enumerate(zip(clients, headers, strict=True))])
    for c in clients:
        c.close()
    assert sorted(results) == [200] + [409] * 5
    assert accounts(engine) == 1


def test_restart_replaces_unused_setup_key(ctx):
    client, engine, key = ctx
    new_key = auth.ensure_setup_key(engine)
    assert new_key and new_key != key
    r = client.post("/api/setup", json={"setupKey": key, **ADMIN}, headers=csrf(client))
    assert r.status_code == 403
    assert client.post("/api/setup", json={"setupKey": new_key, **ADMIN}, headers=csrf(client)).status_code == 200


def test_registration_without_invitation_is_rejected(ctx):
    client, engine, _ = ctx
    r = client.post("/api/auth/register", json={"name": "Eve", "password": "a-really-long-password"},
                    headers=csrf(client))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "invitation_required"
    r = client.post("/api/auth/register", json={"token": "invented", "name": "Eve", "password": "x" * 12},
                    headers=csrf(client))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "invitation_invalid"
    assert accounts(engine) == 0


def test_admin_area_requires_admin(ctx):
    client, _, _ = ctx
    assert client.get("/api/admin/status").status_code == 401
    assert client.get("/api/does-not-exist").status_code == 404


def test_validation_errors_do_not_echo_input(ctx):
    """A 422 answer does not return any input (such as the password)."""
    client, _, _ = ctx
    r = client.post("/api/setup", json={"password": "secret-password-123"}, headers=csrf(client))
    assert r.status_code == 422
    assert "secret-password-123" not in r.text
    assert r.json()["detail"]["code"] == "validation_error"
    assert {"setupKey", "email", "name"} <= set(r.json()["detail"]["fields"])
