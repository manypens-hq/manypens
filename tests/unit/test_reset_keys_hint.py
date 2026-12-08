"""A new password set through a reset link leaves the access keys of the account valid. The answer to the holder of
the link says whether the account still has valid keys (created by it, neither revoked nor expired, as on every MCP
request), so that the page can say where to revoke them. Nothing before the reset tells anything about keys, and
the keys work as before."""

import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session as DbSession
from test_mail_console import account_id, csrf, instance, invite, register, reset_link, token_of

from conftest import unique_email
from manypens.core import apikeys
from manypens.core.models import ApiKey, utcnow

NEW_PASSWORD = "a-brand-new-password-123"


def create_key(client: TestClient, workspace: str, name: str = "Agent") -> dict:
    r = client.post(f"/api/workspaces/{workspace}/keys", json={"name": name, "role": "editor", "expiresInDays": 30},
                    headers=csrf(client))
    assert r.status_code == 201, r.text
    return r.json()


def workspace(client: TestClient, name: str) -> str:
    r = client.post("/api/workspaces", json={"name": name}, headers=csrf(client))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def expire(engine, key_id: str) -> None:
    with DbSession(engine) as db, db.begin():
        db.execute(update(ApiKey).where(ApiKey.id == uuid.UUID(key_id))
                   .values(expires_at=utcnow() - timedelta(seconds=1)))


def key_works(engine, plain: str) -> bool:
    with DbSession(engine) as db:
        return apikeys.key_for_token(db, plain) is not None


@pytest.fixture
def rita(clean_db):
    """An application without a mail server; Rita is signed in in `guest` and owns the workspace "Team R"."""
    with instance(clean_db, mail=False) as (admin, guest, engine):
        email = unique_email("rita")
        register(guest, invite(admin, email).json()["link"], "Rita")
        yield admin, guest, engine, account_id(admin, email), email, workspace(guest, "Team R")


def reset(admin: TestClient, account: str) -> dict:
    """Sets a new password through a reset link of the administrator, as a stranger without a session; returns the
    answer. Before that, the check of the link and the request for a link answer as always."""
    token = token_of(reset_link(admin, account).json()["link"])
    with TestClient(admin.app) as stranger:
        r = stranger.post("/api/auth/password-reset/check", json={"token": token}, headers=csrf(stranger))
        assert r.status_code == 200 and set(r.json()) == {"email"}
        r = stranger.post("/api/auth/password-reset", json={"token": token, "password": NEW_PASSWORD},
                          headers=csrf(stranger))
        assert r.status_code == 200, r.text
        return r.json()


def test_a_valid_key_is_mentioned_and_keeps_working(rita):
    admin, guest, engine, account, _, ws = rita
    key = create_key(guest, ws)
    assert reset(admin, account) == {"ok": True, "accessKeysRemainValid": True, "revokedConnections": 0}
    assert key_works(engine, key["key"])  # the reset does not touch the keys
    accounts = admin.get("/api/admin/accounts").json()["accounts"]
    assert [a["activeKeys"] for a in accounts if a["id"] == account] == [1]


def test_without_keys_nothing_is_mentioned(rita):
    admin, _, _, account, _, _ = rita
    assert reset(admin, account) == {"ok": True, "accessKeysRemainValid": False, "revokedConnections": 0}


@pytest.mark.parametrize("keys", ["revoked", "expired", "revoked and expired"])
def test_only_revoked_or_expired_keys_are_not_mentioned(rita, keys):
    admin, guest, engine, account, _, ws = rita
    created = []
    if "revoked" in keys:
        created.append(create_key(guest, ws, "Revoked"))
        r = guest.delete(f"/api/workspaces/{ws}/keys/{created[-1]['id']}", headers=csrf(guest))
        assert r.status_code == 200 and r.json()["status"] == "revoked"
    if "expired" in keys:
        created.append(create_key(guest, ws, "Expired"))
        expire(engine, created[-1]["id"])
    assert not any(key_works(engine, k["key"]) for k in created)
    assert reset(admin, account) == {"ok": True, "accessKeysRemainValid": False, "revokedConnections": 0}


def test_a_valid_key_counts_next_to_revoked_and_expired_ones(rita):
    admin, guest, engine, account, _, ws = rita
    revoked, expired = create_key(guest, ws, "Revoked"), create_key(guest, ws, "Expired")
    guest.delete(f"/api/workspaces/{ws}/keys/{revoked['id']}", headers=csrf(guest)).raise_for_status()
    expire(engine, expired["id"])
    create_key(guest, workspace(guest, "Team S"), "Valid")
    assert reset(admin, account) == {"ok": True, "accessKeysRemainValid": True, "revokedConnections": 0}


def test_keys_lost_with_the_membership_and_keys_of_others_are_not_mentioned(rita):
    """Removed from a workspace: the keys created there are revoked, as everywhere. A key another owner of the same
    workspace created is not one of the account."""
    admin, guest, engine, account, email, _ = rita
    shared = workspace(admin, "Shared")
    r = admin.post(f"/api/workspaces/{shared}/members", json={"email": email, "role": "owner"}, headers=csrf(admin))
    assert r.status_code == 201, r.text
    ritas = create_key(guest, shared, "Ritas")
    admins = create_key(admin, shared, "Admins")
    r = admin.delete(f"/api/workspaces/{shared}/members/{account}", headers=csrf(admin))
    assert r.status_code == 200, r.text
    assert not key_works(engine, ritas["key"]) and key_works(engine, admins["key"])
    assert reset(admin, account) == {"ok": True, "accessKeysRemainValid": False, "revokedConnections": 0}
    # The administrator's own reset mentions the key the administrator created
    me = account_id(admin, "admin@example.test")
    assert reset(admin, me) == {"ok": True, "accessKeysRemainValid": True, "revokedConnections": 0}


def test_valid_keys_of_others_in_a_shared_workspace_are_not_mentioned(rita):
    """Rita stays an owner of a workspace in which another owner has a valid key, and has none herself."""
    admin, guest, engine, account, email, _ = rita
    shared = workspace(admin, "Shared")
    r = admin.post(f"/api/workspaces/{shared}/members", json={"email": email, "role": "owner"}, headers=csrf(admin))
    assert r.status_code == 201, r.text
    admins = create_key(admin, shared, "Admins")

    def role() -> str:
        members = admin.get(f"/api/workspaces/{shared}").json()["members"]
        return {m["accountId"]: m["role"] for m in members}[account]

    assert role() == "owner" and key_works(engine, admins["key"])
    assert reset(admin, account) == {"ok": True, "accessKeysRemainValid": False, "revokedConnections": 0}
    assert role() == "owner" and key_works(engine, admins["key"])


def test_nothing_before_the_reset_tells_about_keys(rita):
    """Asking for a link and checking it answer the same with and without valid keys."""
    admin, guest, _, account, email, ws = rita
    answers = []
    for with_key in (False, True):
        if with_key:
            create_key(guest, ws)
        with TestClient(admin.app) as stranger:
            requested = stranger.post("/api/auth/password-reset/request", json={"email": email},
                                      headers=csrf(stranger))
            token = token_of(reset_link(admin, account).json()["link"])
            checked = stranger.post("/api/auth/password-reset/check", json={"token": token}, headers=csrf(stranger))
            answers.append((requested.status_code, requested.json(), checked.status_code, checked.json()))
    assert answers[0] == answers[1] == (200, {"ok": True}, 200, {"email": email})
