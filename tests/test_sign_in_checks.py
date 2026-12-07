"""Checks of the sign-in that hold at runtime: a session whose account is gone or disabled after
the session was looked up counts as signed out (no assert, no error 500), and the length of an
address is checked after it is in lower case, which can make it longer."""

import os
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session as DbSession

from manypens.core import auth, security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.models import Account, Invitation, Session
from manypens.main import create_app

PASSWORD = "a-long-password"
# 251 characters: within the 254 of the field, but İ becomes two characters in lower case (497).
LONGER_IN_LOWER_CASE = "a@" + "İ" * 246 + ".de"


@pytest.fixture
def site(clean_db) -> Iterator[dict[str, Any]]:
    settings = Settings(
        database_url=clean_db,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        smtp_host="",
    )
    engine = make_engine(clean_db)
    with DbSession(engine) as db, db.begin():
        db.add(
            Account(
                email="ada@example.test",
                name="Ada",
                password_hash=security.hash_password(PASSWORD),
                is_admin=True,
            )
        )
    engine.dispose()
    app = create_app(settings, announce_setup_key=False)
    with TestClient(app) as c:
        h = {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}
        c.post(
            "/api/auth/login", json={"email": "ada@example.test", "password": PASSWORD}, headers=h
        ).raise_for_status()
        yield {"app": app, "client": c, "csrf": c.get("/api/session").json()["csrfToken"]}


def the_session(app: Any) -> Session:
    with app.state.sessionmaker() as db:
        (sess,) = db.scalars(select(Session)).all()
        return sess


@pytest.mark.parametrize("gone", ["deleted", "disabled"])
def test_a_session_whose_account_is_gone_meanwhile_counts_as_signed_out(site, gone):
    """The session was found while the account still existed (or was enabled); then the account
    went. The routes that need an account answer 401, the state of the session is that of a
    visitor, nothing ends with an error."""
    app, c = site["app"], site["client"]
    sess = the_session(app)
    with app.state.sessionmaker() as db, db.begin():
        account = Account.email == "ada@example.test"
        if gone == "deleted":
            db.execute(delete(Account).where(account))
        else:
            db.execute(update(Account).where(account).values(disabled=True))
    app.dependency_overrides[auth.current_session] = lambda: sess
    try:
        r = c.get("/api/session")
        assert r.status_code == 200, r.text
        assert r.json()["account"] is None
        r = c.patch(
            "/api/account", json={"language": "de"}, headers={"X-CSRF-Token": sess.csrf_token}
        )
        assert r.status_code == 401, r.text
        assert r.json() == {"detail": {"code": "not_authenticated"}}
        assert c.get("/api/admin/status").status_code == 401
    finally:
        app.dependency_overrides.clear()


def test_require_account_refuses_a_session_without_its_account(site):
    app = site["app"]
    sess = the_session(app)
    with app.state.sessionmaker() as db, db.begin():
        db.execute(delete(Account))
    with app.state.sessionmaker() as db, pytest.raises(HTTPException) as caught:
        auth.require_account(db, sess)
    assert caught.value.status_code == 401


def test_an_address_that_grows_in_lower_case_beyond_the_limit_is_refused(site):
    """The field takes 254 characters, the lower case of this address has 497: refused as invalid,
    for an invitation and for a reset link, and nothing is stored."""
    c, h = site["client"], {"X-CSRF-Token": site["csrf"]}
    assert len(LONGER_IN_LOWER_CASE) <= 254 < len(LONGER_IN_LOWER_CASE.lower())
    for path in ("/api/admin/invitations", "/api/auth/password-reset/request"):
        r = c.post(path, json={"email": LONGER_IN_LOWER_CASE}, headers=h)
        assert r.status_code == 422, (path, r.text)
        assert r.json() == {"detail": {"code": "email_invalid"}}
    with site["app"].state.sessionmaker() as db:
        assert db.scalars(select(Invitation.id)).all() == []
