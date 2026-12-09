"""Server side of the security basics: session cookie with HttpOnly, Secure, and SameSite; Argon2id; CSRF token for
changing requests; security headers on the start page, the editor, and the API."""

import os

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from board_tools import login
from conftest import ADMIN_PASSWORD, api_create_accounts
from manypens.core import auth
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.headers import CSP
from manypens.main import create_app


def test_session_cookie_flags_under_https(clean_db):
    """As behind a reverse proxy with TLS (MP_BASE_URL https): the cookie __Host-mp_session has HttpOnly, Secure,
    and SameSite=Lax."""
    settings = Settings(database_url=clean_db, secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
                        base_url="https://board.example.test")
    app = create_app(settings, announce_setup_key=False)
    engine = make_engine(clean_db)
    key = auth.ensure_setup_key(engine)
    with TestClient(app, base_url="https://board.example.test") as client:
        token = client.get("/api/session").json()["csrfToken"]
        r = client.post("/api/setup", json={"setupKey": key, "email": "admin@example.test", "name": "Ada",
                                            "password": ADMIN_PASSWORD}, headers={"X-CSRF-Token": token})
        assert r.status_code == 200, r.text
    engine.dispose()
    cookies = [v for k, v in r.headers.multi_items() if k.lower() == "set-cookie"]
    session = next(v for v in cookies if v.startswith("__Host-mp_session="))
    flags = session.lower()
    assert "httponly" in flags and "secure" in flags and "samesite=lax" in flags and "path=/" in flags
    assert "strict-transport-security" in {k.lower() for k in r.headers}


def test_csrf_required_and_argon2id(fresh_instance):
    emails = api_create_accounts(fresh_instance, ["Anna"])
    anna = login(fresh_instance.url, emails["Anna"], ADMIN_PASSWORD)
    token = anna.get("/api/session").json()["csrfToken"]
    for headers in ({}, {"X-CSRF-Token": "wrong"}):
        r = anna.post("/api/workspaces", json={"name": "Without token"}, headers=headers)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "csrf_invalid"
    assert anna.get("/api/workspaces").json()["workspaces"] == []
    assert anna.post("/api/workspaces", json={"name": "With token"}, headers={"X-CSRF-Token": token}).status_code == 201
    engine = make_engine(fresh_instance.database_url)
    with engine.connect() as conn:
        hashes = conn.scalars(text("SELECT password_hash FROM accounts")).all()
    engine.dispose()
    assert hashes and all(h.startswith("$argon2id$") for h in hashes)


@pytest.mark.parametrize("path", ["/", "/login", "/draw/b/00000000-0000-4000-8000-000000000000", "/api/session",
                                  "/api/health", "/assets/../favicon.svg", "/mcp"])
def test_security_headers_everywhere(fresh_instance, path):
    r = httpx.get(fresh_instance.url + path)
    h = {k.lower(): v for k, v in r.headers.items()}
    csp = h["content-security-policy"]
    assert csp == CSP and "unsafe-inline" not in csp and "unsafe-eval" not in csp
    assert "frame-ancestors 'none'" in csp and "script-src 'self'" in csp
    assert h["x-content-type-options"] == "nosniff"
    assert h["referrer-policy"] == "no-referrer"
    assert h["x-frame-options"] == "DENY"
    assert h["cross-origin-opener-policy"] == "same-origin"
    # Pages of other origins cannot embed what the instance answers (images, scripts, styles)
    assert h["cross-origin-resource-policy"] == "same-origin"
    assert "strict-transport-security" not in h  # only under https (see above)
