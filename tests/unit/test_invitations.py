"""An invitation from the admin area allows exactly one registration."""

import os
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session as DbSession

from conftest import at_the_same_time, invitation_token, unique_email, wait_for_mail
from manypens.core import auth
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.models import Account, Invitation, utcnow
from manypens.main import create_app

ADMIN = {"email": "admin@example.test", "name": "Ada Admin", "password": "a-really-long-password"}
PASSWORD = "annas-long-password"


def settings(db_url: str) -> Settings:
    return Settings(database_url=db_url, secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
                    base_url="http://testserver")


@pytest.fixture
def ctx(clean_db):
    app = create_app(settings(clean_db), announce_setup_key=False)
    engine = make_engine(clean_db)
    key = auth.ensure_setup_key(engine)
    with TestClient(app) as admin, TestClient(app) as guest:
        r = admin.post("/api/setup", json={"setupKey": key, **ADMIN}, headers=csrf(admin))
        assert r.status_code == 200
        yield admin, guest, engine, app
    engine.dispose()


def csrf(client: TestClient) -> dict:
    return {"X-CSRF-Token": client.get("/api/session").json()["csrfToken"]}


def invite(admin: TestClient, email: str):
    return admin.post("/api/admin/invitations", json={"email": email}, headers=csrf(admin))


def accounts(engine) -> int:
    with DbSession(engine) as db:
        return db.scalar(select(func.count()).select_from(Account))


def test_invitation_sends_mail_and_allows_exactly_one_registration(ctx):
    admin, guest, engine, _ = ctx
    email = unique_email("anna")
    r = invite(admin, email.upper())
    assert r.status_code == 201 and r.json()["email"] == email and r.json()["status"] == "open"
    listed = admin.get("/api/admin/invitations").json()["invitations"]
    assert [i["email"] for i in listed] == [email]

    text = wait_for_mail(email)
    assert "http://testserver/register#token=" in text
    token = invitation_token(text)
    with DbSession(engine) as db:
        assert token not in db.scalar(select(Invitation.token_hash))  # the database holds only the hash

    assert guest.post("/api/invitations/check", json={"token": token}, headers=csrf(guest)).json() == {"email": email}
    r = guest.post("/api/auth/register", json={"token": token, "name": "Anna", "password": PASSWORD},
                   headers=csrf(guest))
    assert r.status_code == 200
    assert r.json()["account"]["email"] == email and r.json()["account"]["isAdmin"] is False
    assert guest.get("/api/session").json()["account"]["name"] == "Anna"
    assert guest.get("/api/admin/status").status_code == 403

    # Second attempt with the same link: refused, no further account
    with TestClient(guest.app) as other:
        r = other.post("/api/auth/register", json={"token": token, "name": "Mallory", "password": PASSWORD},
                       headers=csrf(other))
        assert r.status_code == 403 and r.json()["detail"]["code"] == "invitation_invalid"
        assert other.post("/api/invitations/check", json={"token": token}, headers=csrf(other)).status_code == 403
    assert accounts(engine) == 2
    assert admin.get("/api/admin/invitations").json()["invitations"][0]["status"] == "used"

    # Signing in with the right and the wrong password; the message does not reveal whether the address exists
    guest.post("/api/auth/logout", headers=csrf(guest))
    assert guest.post("/api/auth/login", json={"email": email, "password": PASSWORD},
                      headers=csrf(guest)).status_code == 200
    guest.post("/api/auth/logout", headers=csrf(guest))
    wrong = guest.post("/api/auth/login", json={"email": email, "password": "wrong-password"}, headers=csrf(guest))
    unknown = guest.post("/api/auth/login", json={"email": unique_email("nobody"), "password": "wrong-password"},
                         headers=csrf(guest))
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json() == {"detail": {"code": "invalid_credentials"}}


def test_short_password_is_rejected_and_invitation_stays_valid(ctx):
    admin, guest, engine, _ = ctx
    email = unique_email("short")
    assert invite(admin, email).status_code == 201
    token = invitation_token(wait_for_mail(email))
    r = guest.post("/api/auth/register", json={"token": token, "name": "Shorty", "password": "short"},
                   headers=csrf(guest))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "password_too_short"
    assert accounts(engine) == 1
    r = guest.post("/api/auth/register", json={"token": token, "name": "Shorty", "password": PASSWORD},
                   headers=csrf(guest))
    assert r.status_code == 200


def test_concurrent_registrations_with_one_link_create_one_account(ctx):
    admin, _, engine, app = ctx
    email = unique_email("parallel")
    assert invite(admin, email).status_code == 201
    token = invitation_token(wait_for_mail(email))
    # One client per attempt (cookies of its own), made before; the requests start together (conftest.at_the_same_time)
    clients = [TestClient(app) for _ in range(6)]
    headers = [csrf(c) for c in clients]
    results = at_the_same_time([
        lambda i=i, c=c, h=h: c.post("/api/auth/register", json={"token": token, "name": f"P{i}", "password": PASSWORD},
                                     headers=h).status_code
        for i, (c, h) in enumerate(zip(clients, headers, strict=True))])
    for c in clients:
        c.close()
    assert sorted(results) == [200] + [403] * 5
    assert accounts(engine) == 2


def test_expired_and_replaced_invitations_are_rejected(ctx):
    admin, guest, engine, _ = ctx
    email = unique_email("old")
    assert invite(admin, email).status_code == 201
    old = invitation_token(wait_for_mail(email))
    with DbSession(engine) as db, db.begin():
        db.execute(update(Invitation).values(expires_at=utcnow() - timedelta(minutes=1)))
    r = guest.post("/api/auth/register", json={"token": old, "name": "Old", "password": PASSWORD}, headers=csrf(guest))
    assert r.status_code == 403
    assert admin.get("/api/admin/invitations").json()["invitations"][0]["status"] == "expired"

    # A new invitation for the same address replaces the old one
    assert invite(admin, email).status_code == 201
    with DbSession(engine) as db:
        assert db.scalar(select(func.count()).select_from(Invitation)) == 1


def test_invitations_need_admin_csrf_and_valid_email(ctx):
    admin, guest, engine, _ = ctx
    assert guest.get("/api/admin/invitations").status_code == 401
    assert guest.post("/api/admin/invitations", json={"email": "x@example.test"},
                      headers=csrf(guest)).status_code == 401
    assert admin.post("/api/admin/invitations", json={"email": "x@example.test"}).status_code == 403  # without CSRF
    r = invite(admin, "not-an-address")
    assert r.status_code == 422 and r.json()["detail"]["code"] == "email_invalid"
    r = invite(admin, ADMIN["email"])
    assert r.status_code == 409 and r.json()["detail"]["code"] == "account_exists"

    # An account without admin rights may not invite
    email = unique_email("normal")
    invite(admin, email)
    token = invitation_token(wait_for_mail(email))
    guest.post("/api/auth/register", json={"token": token, "name": "Normal", "password": PASSWORD},
               headers=csrf(guest))
    assert guest.post("/api/admin/invitations", json={"email": unique_email("x")},
                      headers=csrf(guest)).status_code == 403
    assert guest.get("/api/admin/invitations").status_code == 403


def test_mail_failure_creates_no_invitation(clean_db):
    s = settings(clean_db)
    s.smtp_port = 1  # nothing listens there
    app = create_app(s, announce_setup_key=False)
    engine = make_engine(clean_db)
    key = auth.ensure_setup_key(engine)
    with TestClient(app) as admin:
        admin.post("/api/setup", json={"setupKey": key, **ADMIN}, headers=csrf(admin))
        r = invite(admin, unique_email("failure"))
        assert r.status_code == 502 and r.json()["detail"]["code"] == "mail_failed"
        assert admin.get("/api/admin/invitations").json()["invitations"] == []
    engine.dispose()
