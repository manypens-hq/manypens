"""Forgotten password. The reset mail is sent through the configured SMTP server (Mailpit in the tests), the link
sets a new password exactly once, and an expired link is refused. Unknown addresses get the same answer and no
mail. The mail is written in the language of the account."""

import re
import time
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session as DbSession
from test_invitations import ADMIN, PASSWORD, csrf, settings

from conftest import MAILPIT_URL, at_the_same_time, invitation_token, unique_email, wait_for_mail
from manypens.core import auth, passwords
from manypens.core.db import make_engine
from manypens.core.models import Account, PasswordReset, utcnow
from manypens.main import create_app

NEW_PASSWORD = "a-brand-new-password-123"


@pytest.fixture
def ctx(clean_db):
    app = create_app(settings(clean_db), announce_setup_key=False)
    engine = make_engine(clean_db)
    key = auth.ensure_setup_key(engine)
    with TestClient(app) as admin, TestClient(app) as guest:
        r = admin.post("/api/setup", json={"setupKey": key, **ADMIN}, headers=csrf(admin))
        assert r.status_code == 200
        yield admin, guest, engine
    engine.dispose()


def make_account(admin: TestClient, guest: TestClient, language: str = "de") -> str:
    email = unique_email("reset")
    r = admin.post("/api/admin/invitations", json={"email": email, "language": language}, headers=csrf(admin))
    assert r.status_code == 201
    token = invitation_token(wait_for_mail(email))
    r = guest.post("/api/auth/register", json={"token": token, "name": "Rita", "password": PASSWORD},
                   headers=csrf(guest))
    assert r.status_code == 200
    guest.post("/api/auth/logout", headers=csrf(guest))
    return email


def request_reset(client: TestClient, email: str):
    r = client.post("/api/auth/password-reset/request", json={"email": email}, headers=csrf(client))
    # The link is created and mailed a few seconds after the request (passwords.WORK_DELAY_S): do that now
    passwords._later.run_pending()
    return r


def reset_token(mail_text: str) -> str:
    match = re.search(r"/reset#token=([A-Za-z0-9_-]+)", mail_text)
    assert match, mail_text
    return match.group(1)


def mail_count(to: str) -> int:
    r = httpx.get(f"{MAILPIT_URL}/api/v1/search", params={"query": f'to:"{to}"'}, timeout=5)
    r.raise_for_status()
    return r.json()["messages_count"]


def login(client: TestClient, email: str, password: str) -> int:
    return client.post("/api/auth/login", json={"email": email, "password": password},
                       headers=csrf(client)).status_code


def test_reset_mail_link_sets_new_password_once(ctx):
    admin, guest, engine = ctx
    email = make_account(admin, guest)
    mails_before = mail_count(email)
    r = request_reset(guest, email.upper())
    assert r.status_code == 200 and r.json() == {"ok": True}
    text = wait_for_mail(email)
    assert mail_count(email) == mails_before + 1
    assert "http://testserver/reset#token=" in text
    token = reset_token(text)
    with DbSession(engine) as db:
        stored = db.scalars(select(PasswordReset.token_hash)).all()
        assert stored and token not in stored  # the database holds only the hash

    assert guest.post("/api/auth/password-reset/check", json={"token": token},
                      headers=csrf(guest)).json() == {"email": email}
    r = guest.post("/api/auth/password-reset", json={"token": token, "password": NEW_PASSWORD}, headers=csrf(guest))
    assert r.status_code == 200 and r.json() == {"ok": True, "accessKeysRemainValid": False, "revokedConnections": 0}
    assert guest.get("/api/session").json()["account"] is None  # the link does not sign in

    assert login(guest, email, PASSWORD) == 401
    assert login(guest, email, NEW_PASSWORD) == 200

    # The same link again: refused, the password stays
    with TestClient(guest.app) as other:
        r = other.post("/api/auth/password-reset", json={"token": token, "password": "yet-another-password-1"},
                       headers=csrf(other))
        assert r.status_code == 403 and r.json()["detail"]["code"] == "reset_invalid"
        assert other.post("/api/auth/password-reset/check", json={"token": token},
                          headers=csrf(other)).status_code == 403
        assert login(other, email, NEW_PASSWORD) == 200


def test_concurrent_resets_with_one_link_set_one_password(ctx):
    """Six attempts with the same link at the same time, each with another password: exactly one succeeds, and its
    password is the one that works. The row of the link stays locked from the check until the commit."""
    admin, guest, _ = ctx
    email = make_account(admin, guest)
    request_reset(guest, email)
    token = reset_token(wait_for_mail(email))
    passwords = [f"{NEW_PASSWORD}-{i}" for i in range(6)]
    # One client per attempt (cookies of its own), made before; the requests start together (conftest.at_the_same_time)
    clients = [TestClient(guest.app) for _ in passwords]
    headers = [csrf(c) for c in clients]
    statuses = at_the_same_time([
        lambda c=c, h=h, p=p: c.post("/api/auth/password-reset", json={"token": token, "password": p},
                                     headers=h).status_code
        for c, h, p in zip(clients, headers, passwords, strict=True)])
    for c in clients:
        c.close()
    results = dict(zip(passwords, statuses, strict=True))
    assert sorted(results.values()) == [200] + [403] * 5
    winner = next(p for p, status in results.items() if status == 200)
    assert [p for p in passwords if login(guest, email, p) == 200] == [winner]


def test_unknown_email_gets_same_answer_and_no_mail(ctx):
    _, guest, engine = ctx
    email = unique_email("nobody")
    r = request_reset(guest, email)
    assert r.status_code == 200 and r.json() == {"ok": True}
    with pytest.raises(AssertionError):
        wait_for_mail(email, timeout=2)
    with DbSession(engine) as db:
        assert db.scalars(select(PasswordReset)).all() == []
    # an invalid address reveals nothing about accounts either, but is reported as invalid
    assert request_reset(guest, "no-at-sign").status_code == 422


def test_disabled_account_gets_no_mail(ctx):
    admin, guest, engine = ctx
    email = make_account(admin, guest)
    before = mail_count(email)
    with DbSession(engine) as db:
        db.execute(update(Account).where(Account.email == email).values(disabled=True))
        db.commit()
    assert request_reset(guest, email).json() == {"ok": True}
    with DbSession(engine) as db:
        assert db.scalars(select(PasswordReset)).all() == []
    assert mail_count(email) == before


def test_expired_link_is_refused(ctx):
    admin, guest, engine = ctx
    email = make_account(admin, guest)
    request_reset(guest, email)
    token = reset_token(wait_for_mail(email))
    with DbSession(engine) as db:
        db.execute(update(PasswordReset).values(expires_at=utcnow() - timedelta(seconds=1)))
        db.commit()
    r = guest.post("/api/auth/password-reset", json={"token": token, "password": NEW_PASSWORD}, headers=csrf(guest))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "reset_invalid"
    assert login(guest, email, PASSWORD) == 200


def test_link_is_valid_for_one_hour(ctx):
    admin, guest, engine = ctx
    email = make_account(admin, guest)
    request_reset(guest, email)
    wait_for_mail(email)
    with DbSession(engine) as db:
        row = db.scalars(select(PasswordReset)).one()
        assert timedelta(minutes=59) < row.expires_at - utcnow() <= timedelta(hours=1)


def test_new_request_replaces_older_link(ctx):
    admin, guest, _ = ctx
    email = make_account(admin, guest)
    request_reset(guest, email)
    first = reset_token(wait_for_mail(email))
    request_reset(guest, email)
    for _ in range(50):
        second = reset_token(wait_for_mail(email))
        if second != first:
            break
        time.sleep(0.1)
    assert second != first
    r = guest.post("/api/auth/password-reset", json={"token": first, "password": NEW_PASSWORD}, headers=csrf(guest))
    assert r.status_code == 403
    r = guest.post("/api/auth/password-reset", json={"token": second, "password": NEW_PASSWORD}, headers=csrf(guest))
    assert r.status_code == 200


def test_reset_ends_existing_sessions(ctx):
    admin, guest, _ = ctx
    email = make_account(admin, guest)
    assert login(guest, email, PASSWORD) == 200
    assert guest.get("/api/session").json()["account"]["email"] == email
    with TestClient(guest.app) as other:
        request_reset(other, email)
        token = reset_token(wait_for_mail(email))
        r = other.post("/api/auth/password-reset", json={"token": token, "password": NEW_PASSWORD},
                       headers=csrf(other))
        assert r.status_code == 200
    assert guest.get("/api/session").json()["account"] is None


def test_new_password_is_checked_and_needs_csrf(ctx):
    admin, guest, _ = ctx
    email = make_account(admin, guest)
    request_reset(guest, email)
    token = reset_token(wait_for_mail(email))
    r = guest.post("/api/auth/password-reset", json={"token": token, "password": "short"}, headers=csrf(guest))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "password_too_short"
    assert guest.post("/api/auth/password-reset", json={"token": token, "password": NEW_PASSWORD}).status_code == 403
    assert guest.post("/api/auth/password-reset/request", json={"email": email}).status_code == 403
    # the link is still valid after the refused attempts
    r = guest.post("/api/auth/password-reset", json={"token": token, "password": NEW_PASSWORD}, headers=csrf(guest))
    assert r.status_code == 200
    for bad in ["", "invented", token.upper() if token != token.upper() else token + "x"]:
        r = guest.post("/api/auth/password-reset", json={"token": bad, "password": NEW_PASSWORD}, headers=csrf(guest))
        assert r.status_code == 403


@pytest.mark.parametrize("language,phrase,other", [
    ("de", "Mit diesem Link setzt du ein neues Passwort", "Use this link"),
    ("en", "Use this link to set a new password", "Mit diesem Link"),
])
def test_reset_mail_uses_the_language_of_the_account(ctx, language, phrase, other):
    admin, guest, _ = ctx
    email = make_account(admin, guest, language)
    request_reset(guest, email)
    for _ in range(50):
        text = wait_for_mail(email)
        if "/reset#token=" in text:
            break
        time.sleep(0.1)
    assert phrase in text and other not in text


def test_reset_mail_subject_follows_language():
    from manypens.core.passwords import reset_mail

    assert reset_mail("L", "en")[0] == "Reset your ManyPens password"
    assert reset_mail("L", "de")[0] == "Neues Passwort für ManyPens"


def test_smtp_failure_does_not_reveal_the_account(ctx, monkeypatch):
    admin, guest, _ = ctx
    email = make_account(admin, guest)
    from manypens.core import passwords
    from manypens.core.mail import MailError

    def fail(*args, **kwargs):
        raise MailError("SMTPServerDisconnected")

    monkeypatch.setattr(passwords, "send_mail", fail)
    r = request_reset(guest, email)
    assert r.status_code == 200 and r.json() == {"ok": True}

