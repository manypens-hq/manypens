"""Mail is optional. Without an SMTP server (empty smtp_host) nothing is sent: the links of invitations and password
resets are written to the log, an administrator gets the invitation link in the answer and can create a password
reset link for an account. With an SMTP server the mail goes out as before, the administrator gets the invitation
link as well, and reset links are only mailed to the person (an administrator cannot create one)."""

import logging
import os
import smtplib
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from conftest import invitation_token, unique_email, wait_for_message
from manypens.core import auth, passwords
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.models import PasswordReset, utcnow
from manypens.core.passwords import RESET_LIFETIME
from manypens.core.texts import mail_text
from manypens.main import create_app

ADMIN = {"email": "admin@example.test", "name": "Ada Admin", "password": "a-really-long-password"}
PASSWORD = "annas-long-password"
NEW_PASSWORD = "a-brand-new-password-123"
UNSENT = "MAIL (not sent, no SMTP server configured)"


def csrf(client: TestClient) -> dict:
    return {"X-CSRF-Token": client.get("/api/session").json()["csrfToken"]}


@contextmanager
def instance(db_url: str, *, mail: bool) -> Iterator[tuple[TestClient, TestClient, object]]:
    """An application with the admin account set up; with mail: the SMTP server of the development environment
    (the test mailbox), without: no SMTP server."""
    settings = Settings(database_url=db_url, secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
                        base_url="http://testserver", **({} if mail else {"smtp_host": ""}))
    assert bool(settings.smtp_host) == mail
    app = create_app(settings, announce_setup_key=False)
    engine = make_engine(db_url)
    key = auth.ensure_setup_key(engine)
    try:
        with TestClient(app) as admin, TestClient(app) as guest:
            assert admin.post("/api/setup", json={"setupKey": key, **ADMIN}, headers=csrf(admin)).status_code == 200
            yield admin, guest, engine
    finally:
        engine.dispose()


@pytest.fixture
def no_mail(clean_db):
    with instance(clean_db, mail=False) as ctx:
        yield ctx


@pytest.fixture
def with_mail(clean_db):
    with instance(clean_db, mail=True) as ctx:
        yield ctx


@pytest.fixture
def smtp_attempts(monkeypatch) -> list[tuple]:
    """Every attempt to open a connection to an SMTP server, which then fails."""
    attempts: list[tuple] = []

    def refuse(*args, **kwargs):
        attempts.append(args)
        raise AssertionError("no SMTP connection expected")

    monkeypatch.setattr(smtplib, "SMTP", refuse)
    monkeypatch.setattr(smtplib, "SMTP_SSL", refuse)
    return attempts


def logged(caplog, logger: str) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == logger]


def invite(admin: TestClient, email: str, **extra):
    return admin.post("/api/admin/invitations", json={"email": email, **extra}, headers=csrf(admin))


def register(client: TestClient, link: str, name: str = "Anna") -> None:
    r = client.post("/api/auth/register", json={"token": invitation_token(link), "name": name, "password": PASSWORD},
                    headers=csrf(client))
    assert r.status_code == 200, r.text


def account_id(admin: TestClient, email: str) -> str:
    (found,) = [a["id"] for a in admin.get("/api/admin/accounts").json()["accounts"] if a["email"] == email]
    return found


def reset_link(admin: TestClient, account: str):
    return admin.post(f"/api/admin/accounts/{account}/reset-link", headers=csrf(admin))


def token_of(link: str) -> str:
    prefix = "http://testserver/reset#token="
    assert link.startswith(prefix), link
    return link.removeprefix(prefix)


def open_resets(engine) -> int:
    with DbSession(engine) as db:
        return db.scalar(select(func.count()).select_from(PasswordReset).where(PasswordReset.used_at.is_(None)))


# --- Invitations -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("language", ["en", "de"])
def test_without_smtp_the_invitation_link_is_answered_and_logged_not_mailed(no_mail, caplog, smtp_attempts,
                                                                             language):
    admin, guest, _ = no_mail
    caplog.set_level(logging.INFO)
    email = unique_email("console")
    r = invite(admin, email, language=language)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["mailSent"] is False and body["status"] == "open"
    link = body["link"]
    assert link.startswith("http://testserver/register#token=")
    # One line in the log with recipient, subject, and link; no connection to a mail server
    subject = mail_text("invitation.subject", language)
    assert logged(caplog, "manypens.mail") == [f'{UNSENT} to={email} subject="{subject}" link={link}']
    assert smtp_attempts == []
    assert PASSWORD not in caplog.text and ADMIN["password"] not in caplog.text
    # The link registers exactly once
    register(guest, link)
    assert guest.get("/api/session").json()["account"]["email"] == email
    with TestClient(guest.app) as other:
        r = other.post("/api/auth/register", json={"token": invitation_token(link), "name": "M", "password": PASSWORD},
                       headers=csrf(other))
        assert r.status_code == 403


def test_with_smtp_the_admin_gets_the_invitation_link_and_the_mail_goes_out(with_mail, caplog):
    admin, guest, _ = with_mail
    caplog.set_level(logging.INFO)
    email = unique_email("both")
    r = invite(admin, email, language="de")
    assert r.status_code == 201, r.text
    assert r.json()["mailSent"] is True
    link = r.json()["link"]
    message = wait_for_message(email)
    assert message["Subject"] == mail_text("invitation.subject", "de")
    assert link in message["Text"]
    assert logged(caplog, "manypens.mail") == []  # mailed, not logged
    register(guest, link)


@pytest.mark.parametrize("mail", [False, True])
def test_only_administrators_get_an_invitation_link(clean_db, mail):
    """Only administrators can invite; nobody else gets an answer with a link."""
    with instance(clean_db, mail=mail) as (admin, guest, _):
        email = unique_email("member")
        link = invite(admin, email).json()["link"]
        register(guest, link, "Member")
        r = invite(guest, unique_email("other"))
        assert r.status_code == 403, r.text
        assert "link" not in r.json() and "token" not in r.text
        with TestClient(guest.app) as anonymous:
            r = invite(anonymous, unique_email("other"))
            assert r.status_code == 401, r.text
            assert "link" not in r.json() and "token" not in r.text
        assert invite(admin, unique_email("again")).json()["link"].startswith("http://testserver/register#token=")


@pytest.mark.parametrize("mail", [False, True])
def test_admin_status_tells_whether_mail_is_sent(clean_db, mail):
    with instance(clean_db, mail=mail) as (admin, guest, _):
        assert admin.get("/api/admin/status").json()["mailConfigured"] is mail
        assert guest.get("/api/admin/status").status_code == 401
        assert "mailConfigured" not in guest.get("/api/session").json()


# --- Password reset link of an administrator ---------------------------------------------------------------------


def test_without_smtp_an_admin_creates_a_reset_link_that_replaces_older_ones(no_mail, caplog, smtp_attempts):
    admin, guest, engine = no_mail
    caplog.set_level(logging.INFO)
    email = unique_email("rita")
    register(guest, invite(admin, email).json()["link"], "Rita")
    guest.post("/api/auth/logout", headers=csrf(guest))
    rita = account_id(admin, email)
    me = account_id(admin, ADMIN["email"])
    signed_in = TestClient(guest.app)  # a session of Rita on another device, which the new password ends
    signed_in.__enter__()
    assert signed_in.post("/api/auth/login", json={"email": email, "password": PASSWORD},
                          headers=csrf(signed_in)).status_code == 200

    # The person asks for a link herself first: it goes to the log only
    r = guest.post("/api/auth/password-reset/request", json={"email": email}, headers=csrf(guest))
    assert r.status_code == 200 and r.json() == {"ok": True}
    passwords._later.run_pending()  # the link is created a few seconds after the request: now
    (line,) = [m for m in logged(caplog, "manypens.mail") if f"to={email} " in m and "/reset#" in m]
    older = line.rsplit("link=", 1)[1]
    assert guest.post("/api/auth/password-reset/check", json={"token": token_of(older)},
                      headers=csrf(guest)).status_code == 200

    # The administrator creates a link: in the answer and in the log, valid as long as a mailed one
    before = utcnow()
    r = reset_link(admin, rita)
    assert r.status_code == 200, r.text
    link = r.json()["link"]
    # The line names the administrator who created the link
    assert [m for m in logged(caplog, "manypens.admin") if m.startswith("RESET LINK")] == [
        f"RESET LINK (created by an administrator, no SMTP server configured) by={me} account={email} link={link}"]
    assert signed_in.get("/api/session").json()["account"]["email"] == email  # until the link is used
    with DbSession(engine) as db:
        expires = db.scalar(select(PasswordReset.expires_at).where(PasswordReset.used_at.is_(None)))
    assert before + RESET_LIFETIME <= expires <= utcnow() + RESET_LIFETIME + timedelta(seconds=5)
    assert open_resets(engine) == 1
    # The older link no longer works, the new one sets the password once
    assert guest.post("/api/auth/password-reset/check", json={"token": token_of(older)},
                      headers=csrf(guest)).status_code == 403
    assert guest.post("/api/auth/password-reset/check", json={"token": token_of(link)},
                      headers=csrf(guest)).json() == {"email": email}
    r = guest.post("/api/auth/password-reset", json={"token": token_of(link), "password": NEW_PASSWORD},
                   headers=csrf(guest))
    assert r.status_code == 200
    assert signed_in.get("/api/session").json()["account"] is None  # every session of Rita has ended
    signed_in.__exit__(None, None, None)
    assert guest.post("/api/auth/password-reset", json={"token": token_of(link), "password": NEW_PASSWORD},
                      headers=csrf(guest)).status_code == 403
    login = {"email": email, "password": NEW_PASSWORD}
    assert guest.post("/api/auth/login", json=login, headers=csrf(guest)).status_code == 200
    guest.post("/api/auth/logout", headers=csrf(guest))
    assert guest.post("/api/auth/login", json={"email": email, "password": PASSWORD},
                      headers=csrf(guest)).status_code == 401
    assert smtp_attempts == []
    assert NEW_PASSWORD not in caplog.text and PASSWORD not in caplog.text


class LaterThanTheTest:
    """The random source of the delay of the work of a request "forgot password": an hour, so that the work runs only
    when the test lets it (passwords._later.run_pending)."""

    def uniform(self, low: float, high: float) -> float:
        return 3600.0


def logged_reset_link(caplog, email: str) -> str:
    """The token of the newest reset link written to the log for `email`."""
    lines = [m for m in logged(caplog, "manypens.mail") if f"to={email} " in m and "/reset#" in m]
    return token_of(lines[-1].rsplit("link=", 1)[1])


def valid(client: TestClient, token: str) -> bool:
    r = client.post("/api/auth/password-reset/check", json={"token": token}, headers=csrf(client))
    assert r.status_code in (200, 403), r.text
    return r.status_code == 200


@pytest.mark.parametrize("admin_link", ["before the request", "between the request and its work"])
def test_a_request_for_a_link_leaves_the_link_of_an_admin_valid(no_mail, caplog, monkeypatch, admin_link):
    """Without an SMTP server the link of a request "forgot password" reaches only the log of the server; whoever knows
    the address can request one. Such a request, also one made before the link of the administrator but done later
    (its work runs seconds after it), does not take the link of the administrator from the person: both stay valid,
    and the link of the request replaces only the older links of requests."""
    admin, guest, engine = no_mail
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(passwords, "_RANDOM", LaterThanTheTest())
    email = unique_email("rosa")
    register(guest, invite(admin, email).json()["link"], "Rosa")
    guest.post("/api/auth/logout", headers=csrf(guest))
    rosa = account_id(admin, email)

    def request_link() -> None:
        r = guest.post("/api/auth/password-reset/request", json={"email": email}, headers=csrf(guest))
        assert r.status_code == 200

    request_link()
    passwords._later.run_pending()
    older = logged_reset_link(caplog, email)
    if admin_link == "before the request":
        link = token_of(reset_link(admin, rosa).json()["link"])
        assert not valid(guest, older)  # the link of the administrator replaced it
        request_link()
    else:
        request_link()
        link = token_of(reset_link(admin, rosa).json()["link"])
        assert not valid(guest, older)
    passwords._later.run_pending()
    requested = logged_reset_link(caplog, email)
    assert requested != older
    assert valid(guest, link)
    assert valid(guest, requested)
    assert open_resets(engine) == 2
    # A further request replaces the link of the earlier request, not the one of the administrator
    request_link()
    passwords._later.run_pending()
    newest = logged_reset_link(caplog, email)
    assert (valid(guest, link), valid(guest, requested), valid(guest, newest)) == (True, False, True)
    # Setting the password through one of them makes the others invalid
    r = guest.post("/api/auth/password-reset", json={"token": link, "password": NEW_PASSWORD}, headers=csrf(guest))
    assert r.status_code == 200, r.text
    assert open_resets(engine) == 0
    assert not valid(guest, newest)


def test_a_request_replaces_the_links_of_requests_made_before_it(no_mail, caplog, monkeypatch):
    """The work of a request replaces the links created before the request, not one of a later request whose work ran
    first: the link of the request made last stays valid, whatever order the work runs in."""
    admin, guest, engine = no_mail
    caplog.set_level(logging.INFO)
    email = unique_email("ruth")
    register(guest, invite(admin, email).json()["link"], "Ruth")
    guest.post("/api/auth/logout", headers=csrf(guest))
    delays = iter([3600.0, 0.0])

    class Delays:
        def uniform(self, low: float, high: float) -> float:
            return next(delays)

    monkeypatch.setattr(passwords, "_RANDOM", Delays())
    for _ in range(2):
        r = guest.post("/api/auth/password-reset/request", json={"email": email}, headers=csrf(guest))
        assert r.status_code == 200
    # The work of the second request (no delay) runs first, that of the first one afterwards
    deadline = utcnow() + timedelta(seconds=30)
    while not [m for m in logged(caplog, "manypens.mail") if "/reset#" in m] and utcnow() < deadline:
        time.sleep(0.05)
    second = logged_reset_link(caplog, email)
    passwords._later.run_pending()
    first = logged_reset_link(caplog, email)
    assert first != second
    assert valid(guest, second)
    assert open_resets(engine) == 2


def test_the_reset_link_of_an_admin_needs_admin_rights(no_mail):
    admin, guest, engine = no_mail
    email = unique_email("plain")
    register(guest, invite(admin, email).json()["link"], "Plain")
    plain, me = account_id(admin, email), account_id(admin, ADMIN["email"])
    # An account without admin rights: 403, also for its own account; without a session 401; without CSRF 403
    for target in (plain, me):
        r = reset_link(guest, target)
        assert r.status_code == 403 and "link" not in r.json()
    with TestClient(guest.app) as anonymous:
        assert reset_link(anonymous, plain).status_code == 401
    assert admin.post(f"/api/admin/accounts/{plain}/reset-link").status_code == 403
    # An unknown account: 404; a disabled one: no link, as in the reset by mail
    assert reset_link(admin, "00000000-0000-4000-8000-000000000000").status_code == 404
    assert admin.patch(f"/api/admin/accounts/{plain}", json={"disabled": True}, headers=csrf(admin)).status_code == 200
    r = reset_link(admin, plain)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "account_disabled"
    assert open_resets(engine) == 0


def test_with_smtp_an_admin_cannot_create_a_reset_link(with_mail):
    admin, guest, engine = with_mail
    email = unique_email("mailed")
    register(guest, invite(admin, email).json()["link"], "Mailed")
    r = reset_link(admin, account_id(admin, email))
    assert r.status_code == 409 and r.json() == {"detail": {"code": "mail_configured"}}
    assert reset_link(guest, account_id(admin, email)).status_code == 403  # rights are checked first
    assert open_resets(engine) == 0


# --- Forgotten password without SMTP -----------------------------------------------------------------------------


def test_without_smtp_the_forgotten_password_reveals_nothing(no_mail, caplog, smtp_attempts):
    admin, guest, _ = no_mail
    caplog.set_level(logging.INFO)
    email = unique_email("known")
    register(guest, invite(admin, email, language="de").json()["link"], "Known")
    guest.post("/api/auth/logout", headers=csrf(guest))
    caplog.clear()
    answers = []
    for address in (email, unique_email("unknown")):
        r = guest.post("/api/auth/password-reset/request", json={"email": address}, headers=csrf(guest))
        answers.append((r.status_code, r.headers.get("content-type"), r.content))
    passwords._later.run_pending()  # the link is created a few seconds after the request: now
    assert answers[0] == answers[1] == (200, "application/json", b'{"ok":true}')
    # Only the link of the known account is in the log, in its language; nothing is sent
    (line,) = logged(caplog, "manypens.mail")
    assert line.startswith(f'{UNSENT} to={email} subject="{mail_text("reset.subject", "de")}" '
                           "link=http://testserver/reset#token=")
    assert smtp_attempts == []
    token = token_of(line.rsplit("link=", 1)[1])
    assert guest.post("/api/auth/password-reset/check", json={"token": token},
                      headers=csrf(guest)).json() == {"email": email}


@pytest.mark.parametrize("mail", [False, True])
def test_public_answers_do_not_tell_whether_mail_is_sent(clean_db, mail):
    """Signed out, nothing shows whether a mail server is configured: the session and the request for a reset link
    answer the same with and without one (compared with fixed values, which both cases have to match)."""
    with instance(clean_db, mail=mail) as (admin, guest, _):
        email = unique_email("same")
        register(guest, invite(admin, email).json()["link"], "Same")
        guest.post("/api/auth/logout", headers=csrf(guest))
        session = guest.get("/api/session")
        assert session.status_code == 200
        assert set(session.json()) == {"setupRequired", "account", "csrfToken", "signIn", "demo"}
        assert session.json()["signIn"] == "password"  # the authentication, whatever the mail
        assert session.json()["setupRequired"] is False and session.json()["account"] is None
        for address in (email, unique_email("unknown")):
            r = guest.post("/api/auth/password-reset/request", json={"email": address}, headers=csrf(guest))
            assert (r.status_code, r.headers.get("content-type"), r.content) == (200, "application/json",
                                                                                b'{"ok":true}')


def test_the_default_sender_names_the_platform(monkeypatch):
    """Without smtp_from the mail comes from manypens@localhost, a name of the platform, not of one of its tools."""
    monkeypatch.delenv("MP_SMTP_FROM", raising=False)
    sent = []

    class Server:
        def __init__(self, timeout, local_hostname):
            pass

        def connect(self, host, port):
            return 220, b"ready"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def send_message(self, msg):
            sent.append(msg)

    monkeypatch.setattr(smtplib, "SMTP", Server)
    settings = Settings(secret_key="k" * 64, smtp_host="mail.example.test")
    assert settings.smtp_from == "manypens@localhost"
    from manypens.core.mail import send_mail

    send_mail(settings, "anna@example.test", "Hello", "Body")
    assert [m["From"] for m in sent] == ["manypens@localhost"]
