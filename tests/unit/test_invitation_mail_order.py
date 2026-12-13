"""The invitation mail and the database: the mail goes out between two short transactions, never inside one (no
writing transaction waits for the mail server), and the results are those of an invitation that is stored and
mailed in one go.

- Only a stored link is mailed, and older open invitations for the address are gone when the mail goes out.
- A registration with an older link while the new mail is on its way is refused; the new link registers.
- An account that registers while the invitation is being created gets no open invitation and no second mail.
- A registration hashes the password before it locks the invitation, and checks the invitation again under the
  lock. If the administrator invites the same address again while the password is being hashed, the new
  invitation replaces the old one and is mailed, and the registration with the old link is refused (403); the new
  link registers. This is accepted: the registration then needs the new link, and no writing transaction waits
  for the hash.
- If the mail fails, the request answers 502 and the invitations are as they were before.

Tests with waiting times: tests/conftest.py, SERIAL_MODULES."""

import threading
import time

from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession
from test_invitations import PASSWORD, csrf, ctx, invite  # noqa: F401  (fixture)

from conftest import invitation_token, unique_email, wait_for_mail
from manypens.core import invitations, security
from manypens.core.auth import get_db
from manypens.core.mail import MailError
from manypens.core.models import Account, Invitation


def open_invitations(engine, email: str) -> list[Invitation]:
    with DbSession(engine) as db:
        return list(db.scalars(select(Invitation).where(Invitation.email == email, Invitation.used_at.is_(None))))


def accounts_with(engine, email: str) -> int:
    with DbSession(engine) as db:
        return len(db.scalars(select(Account).where(Account.email == email)).all())


def register(client, token: str, name: str) -> int:
    return client.post("/api/auth/register", json={"token": token, "name": name, "password": PASSWORD},
                       headers=csrf(client)).status_code


def capture_mails(monkeypatch, before_send=None) -> list[str]:
    """Replaces the mail of the invitations; returns the list of the links mailed (before_send runs first)."""
    links: list[str] = []
    original = invitations.send_mail

    def send(settings, to, subject, text):
        links.append(invitation_token(text))
        if before_send:
            before_send(links[-1])
        original(settings, to, subject, text)

    monkeypatch.setattr(invitations, "send_mail", send)
    return links


def test_only_a_stored_link_is_mailed_and_older_ones_are_gone_by_then(ctx, monkeypatch):  # noqa: F811
    admin, _, engine, _ = ctx
    email = unique_email("stored")
    assert invite(admin, email).status_code == 201
    seen: list[list[str]] = []

    def check(token: str) -> None:  # another connection, while the mail is being sent
        seen.append([i.token_hash for i in open_invitations(engine, email)] + [security.sha256_hex(token)])

    capture_mails(monkeypatch, check)
    assert invite(admin, email).status_code == 201
    assert len(seen) == 1
    stored_then, mailed = seen[0][:-1], seen[0][-1]
    assert stored_then == [mailed], "when the mail goes out, its link is the only open invitation"


def test_a_registration_with_an_older_link_during_the_new_mail_is_refused(ctx, monkeypatch):  # noqa: F811
    admin, guest, engine, _ = ctx
    email = unique_email("older")
    assert invite(admin, email).status_code == 201
    first = invitation_token(wait_for_mail(email))
    sending, release = threading.Event(), threading.Event()

    def hold(_token: str) -> None:
        sending.set()
        release.wait(timeout=30)

    links = capture_mails(monkeypatch, hold)
    second_status: list[int] = []
    inviting = threading.Thread(target=lambda: second_status.append(invite(admin, email).status_code))
    inviting.start()
    registration: list[int] = []
    registering = threading.Thread(target=lambda: registration.append(register(guest, first, "Early")))
    try:
        assert sending.wait(timeout=30), "the second invitation mail was not sent"
        registering.start()
        registering.join(timeout=2)  # it may also wait for the invitation (row lock), that is fine as well
    finally:
        release.set()
        inviting.join()
        if registering.is_alive():
            registering.join()
    assert second_status == [201]
    assert registration == [403]
    assert accounts_with(engine, email) == 0
    assert [i.token_hash for i in open_invitations(engine, email)] == [security.sha256_hex(links[-1])]
    assert register(guest, links[-1], "Late") == 200
    assert accounts_with(engine, email) == 1
    assert open_invitations(engine, email) == []


def test_an_account_that_registers_meanwhile_gets_no_new_invitation(ctx, monkeypatch):  # noqa: F811
    """The registration with the first link is still running (it holds the lock of the invitation and creates the
    account) when the admin invites the address again: the invitation waits, then finds the account, answers 409 and
    sends nothing."""
    admin, guest, engine, _ = ctx
    email = unique_email("meanwhile")
    assert invite(admin, email).status_code == 201
    first = invitation_token(wait_for_mail(email))
    locked = threading.Event()
    original = invitations.start_session

    def slow_session(*args):  # called under the lock of the invitation, before the commit
        locked.set()
        time.sleep(0.5)
        return original(*args)

    monkeypatch.setattr(invitations, "start_session", slow_session)
    links = capture_mails(monkeypatch)
    registration: list[int] = []
    registering = threading.Thread(target=lambda: registration.append(register(guest, first, "Early")))
    registering.start()
    try:
        assert locked.wait(timeout=30), "the registration did not start"
        r = invite(admin, email)
    finally:
        registering.join()
    assert registration == [200]
    assert r.status_code == 409 and r.json()["detail"]["code"] == "account_exists"
    assert links == []
    assert open_invitations(engine, email) == []


def test_a_registration_whose_link_is_replaced_while_it_hashes_is_refused(ctx, monkeypatch):  # noqa: F811
    """The registration with the first link is hashing the password, without a lock, when the admin invites the
    address again: the new invitation does not wait for the hash, replaces the first one and is mailed; the
    registration finds its link gone under the lock and is refused. The new link registers."""
    admin, guest, engine, _ = ctx
    email = unique_email("replaced")
    assert invite(admin, email).status_code == 201
    first = invitation_token(wait_for_mail(email))
    hashing, invited = threading.Event(), threading.Event()
    original = security.hash_password

    def slow_hash(password: str) -> str:
        hashing.set()
        invited.wait(timeout=30)
        return original(password)

    monkeypatch.setattr(security, "hash_password", slow_hash)
    links = capture_mails(monkeypatch)
    registration: list[int] = []
    registering = threading.Thread(target=lambda: registration.append(register(guest, first, "Early")))
    registering.start()
    try:
        assert hashing.wait(timeout=30), "the registration did not start"
        started = time.monotonic()
        r = invite(admin, email)
        waited = time.monotonic() - started
    finally:
        invited.set()
        registering.join()
    assert r.status_code == 201 and len(links) == 1
    assert waited < 2, f"the invitation waited {waited:.2f} s for the registration"
    assert registration == [403]
    assert accounts_with(engine, email) == 0
    assert [i.token_hash for i in open_invitations(engine, email)] == [security.sha256_hex(links[0])]
    monkeypatch.setattr(security, "hash_password", original)
    assert register(guest, links[0], "Late") == 200
    assert accounts_with(engine, email) == 1


def test_a_failed_mail_leaves_the_invitations_as_they_were(ctx, monkeypatch):  # noqa: F811
    admin, guest, engine, _ = ctx
    email = unique_email("failed")
    assert invite(admin, email).status_code == 201
    first = invitation_token(wait_for_mail(email))
    before = [(i.id, i.token_hash, i.created_at, i.expires_at, i.created_by, i.language)
              for i in open_invitations(engine, email)]
    listed = admin.get("/api/admin/invitations").json()["invitations"]

    def fail(*_args, **_kwargs) -> None:
        raise MailError("SMTPServerDisconnected")

    monkeypatch.setattr(invitations, "send_mail", fail)
    r = invite(admin, email)
    assert r.status_code == 502 and r.json()["detail"]["code"] == "mail_failed"
    after = [(i.id, i.token_hash, i.created_at, i.expires_at, i.created_by, i.language)
             for i in open_invitations(engine, email)]
    assert after == before
    assert admin.get("/api/admin/invitations").json()["invitations"] == listed
    assert register(guest, first, "Anna") == 200


def refusing_session(app, closed: threading.Event, sessions: list) -> None:
    """The session of each request (get_db) refuses every use once `closed` is set, as if the end of a cancelled
    request were closing it in another thread; `sessions` gets each session."""
    def refuse(*_args, **_kwargs):
        raise RuntimeError("the session of the request is being closed by the end of the request")

    def request_session():
        with app.state.sessionmaker() as db:
            for name in ("execute", "scalar", "scalars", "get", "add", "flush", "commit", "rollback", "refresh"):
                original = getattr(db, name)
                setattr(db, name, lambda *a, _original=original, **k: refuse() if closed.is_set()
                        else _original(*a, **k))
            sessions.append(db)
            yield db

    app.dependency_overrides[get_db] = request_session


def test_a_failed_mail_puts_the_invitations_back_without_the_session_of_the_request(ctx, monkeypatch):  # noqa: F811
    """When the server stops, it cancels the request of an invitation whose thread still waits for the mail server,
    and the end of the cancelled request closes its database session (get_db) in another thread, at a moment that
    depends on the event loop. A session is not made for two threads at once: if the thread of the request used it
    to put the earlier invitations back, the close could take part of that work along. Here the session of the
    request refuses every use once the mail has failed: the invitations are put back all the same."""
    admin, guest, engine, app = ctx
    email = unique_email("closed")
    assert invite(admin, email).status_code == 201
    first = invitation_token(wait_for_mail(email))
    before = [(i.id, i.token_hash, i.created_at, i.expires_at, i.created_by, i.language)
              for i in open_invitations(engine, email)]
    closed = threading.Event()

    def fail(*_args, **_kwargs) -> None:
        closed.set()
        raise MailError("SSLEOFError")

    refusing_session(app, closed, [])
    monkeypatch.setattr(invitations, "send_mail", fail)
    try:
        r = invite(admin, email)
    finally:
        app.dependency_overrides.pop(get_db)
    assert r.status_code == 502 and r.json()["detail"]["code"] == "mail_failed"
    after = [(i.id, i.token_hash, i.created_at, i.expires_at, i.created_by, i.language)
             for i in open_invitations(engine, email)]
    assert after == before
    assert register(guest, first, "Anna") == 200


def test_a_sent_mail_needs_neither_a_transaction_nor_the_session_of_the_request(ctx, monkeypatch):  # noqa: F811
    """While the mail is being sent, no transaction of the request is open, and once the mail waits, the request no
    longer uses its session: the end of a cancelled request may close it in another thread. Here the session
    refuses every use from the start of the mail: the invitation is answered all the same."""
    admin, guest, _, app = ctx
    email = unique_email("sent")
    closed = threading.Event()
    sessions: list = []
    open_then: list[bool] = []
    links = capture_mails(monkeypatch, lambda _token: (open_then.append(sessions[-1].in_transaction()),
                                                       closed.set()))
    refusing_session(app, closed, sessions)
    try:
        r = invite(admin, email)
    finally:
        app.dependency_overrides.pop(get_db)
    assert r.status_code == 201, r.text
    assert r.json()["email"] == email and r.json()["status"] == "open" and r.json()["mailSent"] is True
    assert open_then == [False]
    assert register(guest, links[0], "Anna") == 200
