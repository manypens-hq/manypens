"""An instance with OAuth for the tests of OAuth (manypens.core.oauth), in the process of the test:
the application with an https base URL and its own database, the accounts of a small team, and
the steps of an OAuth client and of the browser of a person as functions.

Anna owns the workspace "Team", Ben is an editor there and Carla a viewer; Dora owns "Other"; Ada
is the administrator and a member of no workspace. Each has a browser (a TestClient with its own
cookies) that is signed in. A client registers with REDIRECT; LOOPBACK is allowed for every port.
The limits of OAuth are high unless a test sets them, and their clock stands still.
"""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import uuid
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from manypens.core import passwords, security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.models import Account, ApiKey, Membership, Workspace
from manypens.main import create_app

BASE = "https://pens.example.org"
RESOURCE = f"{BASE}/mcp"
REDIRECT = "https://client.example.test/callback"
LOOPBACK = "http://127.0.0.1/callback"
PASSWORD = "a-long-password"
NAMES = ("Anna", "Ben", "Carla", "Dora", "Ada")


def settings_for(db_url: str, **given: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": db_url,
        "secret_key": os.environ.get("MP_SECRET_KEY", "x" * 32),
        "base_url": BASE,
        "smtp_host": "",
        "oauth_redirect_uris": [REDIRECT, LOOPBACK],
        "oauth_token_max": 1000,
        "oauth_register_max": 1000,
        "invalid_key_max": 1000,
        **given,
    }
    return Settings(**values)


def verifier_and_challenge() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).decode().rstrip("=")


def query_of(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query, keep_blank_values=True).items()}


@dataclass
class Client:
    """A registered OAuth client: its ID, its secret (confidential), and how it authenticates."""

    client_id: str
    secret: str | None
    method: str
    redirect: str = REDIRECT

    def auth(self, form: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
        """The form and the headers of a request to the token or revocation endpoint."""
        if self.method == "client_secret_basic":
            raw = f"{self.client_id}:{self.secret}".encode()
            return form, {"Authorization": "Basic " + base64.b64encode(raw).decode()}
        if self.method == "client_secret_post":
            return {**form, "client_id": self.client_id, "client_secret": self.secret or ""}, {}
        return {**form, "client_id": self.client_id}, {}


@dataclass
class Flow:
    """An authorization in progress: the client, its PKCE verifier and state, the handle of the
    pending request, and the browser of the person who decides it."""

    client: Client
    browser: TestClient
    verifier: str
    state: str
    handle: str


@dataclass
class Site:
    app: FastAPI
    db_url: str
    browsers: dict[str, TestClient]
    accounts: dict[str, uuid.UUID]
    team: str
    other: str
    board: str
    extra: dict[str, Any] = field(default_factory=dict)

    # --- the OAuth client ---------------------------------------------------------------------

    def anonymous(self, address: str = "198.51.100.20") -> TestClient:
        return TestClient(self.app, base_url=BASE, client=(address, 4000))

    def register(self, method: str = "none", **metadata: Any) -> Client:
        body = {
            "redirect_uris": [REDIRECT],
            "client_name": "Test client",
            "token_endpoint_auth_method": method,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            **metadata,
        }
        r = self.anonymous().post("/oauth/register", json=body)
        assert r.status_code == 201, r.text
        data = r.json()
        return Client(
            data["client_id"],
            data.get("client_secret"),
            data["token_endpoint_auth_method"],
            data["redirect_uris"][0],
        )

    def authorize(self, browser: TestClient, params: dict[str, str]) -> httpx.Response:
        return browser.get("/oauth/authorize", params=params, follow_redirects=False)

    def params(self, client: Client, challenge: str, state: str, **extra: str) -> dict[str, str]:
        return {
            "response_type": "code",
            "client_id": client.client_id,
            "redirect_uri": client.redirect,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "scope": "mcp offline_access",
            "resource": RESOURCE,
            **extra,
        }

    def start(self, client: Client, person: str = "Anna", **extra: str) -> Flow:
        """The authorization request of the client in the browser of `person`, up to the consent
        page."""
        browser = self.browsers[person]
        verifier, challenge = verifier_and_challenge()
        state = secrets.token_urlsafe(12)
        r = self.authorize(browser, self.params(client, challenge, state, **extra))
        assert r.status_code == 303, (r.status_code, r.text)
        location = r.headers["location"]
        assert location.startswith(f"{BASE}/oauth/consent/"), location
        return Flow(client, browser, verifier, state, location.rsplit("/", 1)[1])

    # --- the browser of a person --------------------------------------------------------------

    def csrf(self, browser: TestClient) -> dict[str, str]:
        return {"X-CSRF-Token": browser.get("/api/session").json()["csrfToken"]}

    def decide(
        self, flow: Flow, role: str = "editor", workspace: str | None = None, deny: bool = False
    ) -> httpx.Response:
        path = f"/api/oauth/requests/{flow.handle}/{'deny' if deny else 'approve'}"
        body = None if deny else {"workspaceId": workspace or self.team, "role": role}
        return flow.browser.post(path, json=body, headers=self.csrf(flow.browser))

    def reset_password(self, person: str) -> dict[str, Any]:
        """Set a new password for `person` through the link of a reset mail, from another browser:
        all sessions of the account end."""
        with self.db() as db:
            account = db.get(Account, self.accounts[person])
            assert account is not None
            token = passwords.new_reset(db, account)
            db.commit()
        browser = self.anonymous("198.51.100.77")
        csrf = browser.get("/api/session").json()["csrfToken"]
        r = browser.post(
            "/api/auth/password-reset",
            json={"token": token, "password": "another-long-password"},
            headers={"X-CSRF-Token": csrf},
        )
        assert r.status_code == 200, r.text
        answer: dict[str, Any] = r.json()
        return answer

    def code(self, flow: Flow, role: str = "editor", workspace: str | None = None) -> str:
        r = self.decide(flow, role, workspace)
        assert r.status_code == 200, r.text
        answer = query_of(r.json()["redirect"])
        assert answer["state"] == flow.state, answer
        assert answer["iss"] == BASE, answer
        return answer["code"]

    # --- the token endpoint -------------------------------------------------------------------

    def token(
        self, client: Client, form: dict[str, str], address: str = "198.51.100.20"
    ) -> httpx.Response:
        data, headers = client.auth(form)
        return self.anonymous(address).post("/oauth/token", data=data, headers=headers)

    def exchange(self, flow: Flow, code: str, **extra: str) -> httpx.Response:
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": flow.verifier,
            "redirect_uri": flow.client.redirect,
            "resource": RESOURCE,
            **extra,
        }
        return self.token(flow.client, form)

    def refresh(self, client: Client, refresh_token: str, **extra: str) -> httpx.Response:
        form = {"grant_type": "refresh_token", "refresh_token": refresh_token, **extra}
        return self.token(client, form)

    def connect(
        self, client: Client | None = None, person: str = "Anna", role: str = "editor"
    ) -> dict[str, Any]:
        """The whole flow: register (unless a client is given), authorize, approve, exchange. The
        answer of the token endpoint, with the client in "client"."""
        client = client or self.register()
        flow = self.start(client, person)
        r = self.exchange(flow, self.code(flow, role))
        assert r.status_code == 200, r.text
        return {**r.json(), "client": client}

    # --- /mcp ---------------------------------------------------------------------------------

    def mcp(
        self,
        token: str | None,
        tool: str = "draw_list_boards",
        arguments: dict[str, Any] | None = None,
        address: str = "198.51.100.30",
        method: str = "tools/call",
    ) -> httpx.Response:
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        body: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}
        if method == "tools/call":
            body["params"] = {"name": tool, "arguments": arguments or {}}
        return self.anonymous(address).post("/mcp", json=body, headers=headers)

    # --- the database -------------------------------------------------------------------------

    def db(self) -> DbSession:
        return DbSession(self.app.state.engine)

    def connections(self) -> list[ApiKey]:
        with self.db() as db:
            return list(
                db.scalars(
                    select(ApiKey).where(ApiKey.resource.is_not(None)).order_by(ApiKey.created_at)
                ).all()
            )

    def connection(self) -> ApiKey:
        (only,) = self.connections()
        return only


def still() -> float:
    return 1000.0


def login(app: FastAPI, name: str, address: str) -> TestClient:
    browser = TestClient(app, base_url=BASE, client=(address, 4711))
    token = browser.get("/api/session").json()["csrfToken"]
    r = browser.post(
        "/api/auth/login",
        json={"email": f"{name.lower()}@example.test", "password": PASSWORD},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 200, r.text
    return browser


@contextmanager
def open_site(db_url: str, **given: Any) -> Iterator[Site]:
    """The site with the settings `given` on top of those of the tests (settings_for), running until
    the end of the block."""
    engine = make_engine(db_url)
    accounts: dict[str, uuid.UUID] = {}
    try:
        with DbSession(engine) as db, db.begin():
            for name in NAMES:
                account = Account(
                    email=f"{name.lower()}@example.test",
                    name=name,
                    is_admin=name == "Ada",
                    password_hash=security.hash_password(PASSWORD),
                )
                db.add(account)
                db.flush()
                accounts[name] = account.id
            team, other = Workspace(name="Team"), Workspace(name="Other")
            db.add_all([team, other])
            db.flush()
            for name, workspace, role in (
                ("Anna", team, "owner"),
                ("Ben", team, "editor"),
                ("Carla", team, "viewer"),
                ("Dora", other, "owner"),
            ):
                db.add(Membership(workspace_id=workspace.id, account_id=accounts[name], role=role))
            team_id, other_id = str(team.id), str(other.id)
    finally:
        engine.dispose()
    app = create_app(settings_for(db_url, **given), announce_setup_key=False)
    with TestClient(app, base_url=BASE):
        # The limits of OAuth count on a clock that stands still: their windows never end during a
        # test, however long it takes
        for limiter in (app.state.limits.oauth_register, app.state.limits.oauth_token):
            limiter.clock = still
        browsers = {name: login(app, name, f"198.51.100.{i + 1}") for i, name in enumerate(NAMES)}
        anna = browsers["Anna"]
        r = anna.post(
            f"/api/workspaces/{team_id}/boards",
            json={"name": "Plan"},
            headers={"X-CSRF-Token": anna.get("/api/session").json()["csrfToken"]},
        )
        r.raise_for_status()
        yield Site(app, db_url, browsers, accounts, team_id, other_id, r.json()["id"])


def site_factory(db_url: str) -> Iterator[Callable[..., Site]]:
    """For a fixture: a function that opens a site with other settings, each closed at the end of
    the test."""
    with ExitStack() as stack:
        yield lambda **given: stack.enter_context(open_site(db_url, **given))
