"""Language per account. The choice survives signing out and in; mails arrive in the language of the person (the
invitation in the chosen language, and the new account takes it over)."""

import pytest
from fastapi.testclient import TestClient
from test_invitations import ADMIN, PASSWORD, csrf, settings

from conftest import invitation_token, unique_email, wait_for_mail
from manypens.core import auth
from manypens.core.db import make_engine
from manypens.main import create_app


@pytest.fixture
def ctx(clean_db):
    app = create_app(settings(clean_db), announce_setup_key=False)
    engine = make_engine(clean_db)
    key = auth.ensure_setup_key(engine)
    with TestClient(app) as admin, TestClient(app) as guest:
        r = admin.post("/api/setup", json={"setupKey": key, **ADMIN, "language": "en"}, headers=csrf(admin))
        assert r.status_code == 200 and r.json()["account"]["language"] == "en"
        yield admin, guest
    engine.dispose()


def test_setup_without_a_language_creates_an_english_account(clean_db):
    app = create_app(settings(clean_db), announce_setup_key=False)
    engine = make_engine(clean_db)
    key = auth.ensure_setup_key(engine)
    try:
        with TestClient(app) as admin:
            r = admin.post("/api/setup", json={"setupKey": key, **ADMIN}, headers=csrf(admin))
            assert r.status_code == 200 and r.json()["account"]["language"] == "en"
            assert admin.get("/api/session").json()["account"]["language"] == "en"
    finally:
        engine.dispose()


def test_language_is_stored_per_account_and_survives_logout(ctx):
    admin, _ = ctx
    r = admin.patch("/api/account", json={"language": "de"}, headers=csrf(admin))
    assert r.status_code == 200 and r.json()["language"] == "de"
    admin.post("/api/auth/logout", headers=csrf(admin))
    r = admin.post("/api/auth/login", json={"email": ADMIN["email"], "password": ADMIN["password"]},
                   headers=csrf(admin))
    assert r.json()["account"]["language"] == "de"
    assert admin.get("/api/session").json()["account"]["language"] == "de"
    # only de and en; nothing without a CSRF token and nothing without being signed in
    assert admin.patch("/api/account", json={"language": "fr"}, headers=csrf(admin)).status_code == 422
    assert admin.patch("/api/account", json={"language": "en"}).status_code == 403
    admin.post("/api/auth/logout", headers=csrf(admin))
    assert admin.patch("/api/account", json={"language": "en"}, headers=csrf(admin)).status_code == 401


@pytest.mark.parametrize("language,phrase", [
    ("en", "Use this link to create your account"),
    ("de", "Mit diesem Link legst du dein Konto an"),
])
def test_invitation_mail_and_new_account_use_the_chosen_language(ctx, language, phrase):
    admin, guest = ctx
    email = unique_email("lang")
    r = admin.post("/api/admin/invitations", json={"email": email, "language": language}, headers=csrf(admin))
    assert r.status_code == 201 and r.json()["language"] == language
    text = wait_for_mail(email)
    assert phrase in text and "Ada Admin" in text
    other = "Mit diesem Link" if language == "en" else "Use this link"
    assert other not in text
    token = invitation_token(text)
    r = guest.post("/api/auth/register", json={"token": token, "name": "Anna", "password": PASSWORD},
                   headers=csrf(guest))
    assert r.status_code == 200 and r.json()["account"]["language"] == language


def test_invitation_without_language_follows_the_admin(ctx):
    admin, _ = ctx
    email = unique_email("none")
    r = admin.post("/api/admin/invitations", json={"email": email}, headers=csrf(admin))
    assert r.json()["language"] == "en"  # the admin chose English during setup
    assert "Use this link" in wait_for_mail(email)
    assert admin.post("/api/admin/invitations", json={"email": unique_email("x"), "language": "fr"},
                      headers=csrf(admin)).status_code == 422


def test_invitation_subject_follows_language():
    from manypens.core.invitations import invitation_mail
    from manypens.core.models import Account

    inviter = Account(name="Ada")
    assert invitation_mail(inviter, "L", "en")[0] == "Invitation to ManyPens"
    assert invitation_mail(inviter, "L", "de")[0] == "Einladung zu ManyPens"
    assert invitation_mail(inviter, "L", "xx")[0] == "Invitation to ManyPens"
