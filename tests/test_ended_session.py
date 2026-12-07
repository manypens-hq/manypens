"""A session that ended on the server while the browser still holds its cookie.

A sign-in deletes the CSRF cookie (the session has a token of its own), so a browser with an ended
session (expired, signed out elsewhere, deleted with its account) has a session cookie and no CSRF
cookie. A state-changing request from it gets 401 not_authenticated, as one that only reads, so
that the web interface leads to the sign-in (web/src/api.ts). The CSRF check of a valid session
stays as it is, and signing in again works with the old session cookie still in the browser.
"""

from __future__ import annotations

from collections.abc import Iterator

import httpx
import pytest
from conftest import ADMIN_PASSWORD, Instance

ADMIN = {"email": "admin@example.test", "name": "Ada Admin", "password": ADMIN_PASSWORD}
SESSION_COOKIE = "mp_session"
CSRF_COOKIE = "mp_csrf"


@pytest.fixture
def signed_in(fresh_instance: Instance) -> Iterator[httpx.Client]:
    """A client signed in as the first account, as a browser after the setup: with the session
    cookie, without a CSRF cookie."""
    with httpx.Client(base_url=fresh_instance.url, timeout=10) as client:
        token = client.get("/api/session").json()["csrfToken"]
        body = {"setupKey": fresh_instance.setup_key, **ADMIN}
        client.post("/api/setup", json=body, headers={"X-CSRF-Token": token}).raise_for_status()
        assert client.cookies.get(SESSION_COOKIE)
        assert client.cookies.get(CSRF_COOKIE) is None
        yield client


def csrf_token(client: httpx.Client) -> dict[str, str]:
    return {"X-CSRF-Token": client.get("/api/session").json()["csrfToken"]}


def end_on_the_server(client: httpx.Client) -> None:
    """Signs the session out from another client with the same cookie; this client keeps it."""
    cookie = client.cookies[SESSION_COOKIE]
    with httpx.Client(base_url=str(client.base_url), cookies={SESSION_COOKIE: cookie}) as other:
        other.post("/api/auth/logout", headers=csrf_token(other)).raise_for_status()
    assert client.cookies.get(SESSION_COOKIE) == cookie


def refusal(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["detail"]["code"]


def test_a_changing_request_with_an_ended_session_is_not_authenticated(signed_in: httpx.Client):
    headers = csrf_token(signed_in)
    end_on_the_server(signed_in)
    ended = (401, "not_authenticated")
    assert (
        refusal(signed_in.post("/api/workspaces", json={"name": "Team"}, headers=headers)) == ended
    )
    assert (
        refusal(signed_in.patch("/api/account", json={"language": "de"}, headers=headers)) == ended
    )
    assert refusal(signed_in.post("/api/workspaces", json={"name": "Team"})) == ended
    assert refusal(signed_in.get("/api/workspaces")) == ended
    # Like the other answers 401, it leaves the cookies as they are
    response = signed_in.post("/api/workspaces", json={"name": "Team"}, headers=headers)
    assert "set-cookie" not in response.headers


def test_signing_in_again_works_with_the_old_session_cookie(signed_in: httpx.Client):
    end_on_the_server(signed_in)
    # The sign-in page fetches the session first, which sets the CSRF cookie: double submit
    headers = csrf_token(signed_in)
    assert signed_in.cookies.get(CSRF_COOKIE)
    login = {"email": ADMIN["email"], "password": ADMIN_PASSWORD}
    signed_in.post("/api/auth/login", json=login, headers=headers).raise_for_status()
    created = signed_in.post(
        "/api/workspaces", json={"name": "Team"}, headers=csrf_token(signed_in)
    )
    assert created.status_code == 201


def test_a_valid_session_still_needs_its_csrf_token(signed_in: httpx.Client):
    refused = (403, "csrf_invalid")
    assert refusal(signed_in.post("/api/workspaces", json={"name": "Team"})) == refused
    wrong = {"X-CSRF-Token": "not-the-token-of-the-session"}
    assert (
        refusal(signed_in.post("/api/workspaces", json={"name": "Team"}, headers=wrong)) == refused
    )
    # Not even the token of a CSRF cookie set beside the session counts
    signed_in.cookies.set(CSRF_COOKIE, "a-cookie-of-its-own")
    cookie = {"X-CSRF-Token": "a-cookie-of-its-own"}
    assert (
        refusal(signed_in.post("/api/workspaces", json={"name": "Team"}, headers=cookie)) == refused
    )


def test_without_a_session_cookie_the_csrf_check_is_unchanged(fresh_instance: Instance):
    with httpx.Client(base_url=fresh_instance.url, timeout=10) as client:
        login = {"email": ADMIN["email"], "password": ADMIN_PASSWORD}
        assert refusal(client.post("/api/auth/login", json=login)) == (403, "csrf_invalid")
        client.get("/api/session")
        wrong = {"X-CSRF-Token": "not-the-cookie"}
        assert refusal(client.post("/api/auth/login", json=login, headers=wrong)) == (
            403,
            "csrf_invalid",
        )
