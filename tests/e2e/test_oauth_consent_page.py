"""An app connects to the MCP server with OAuth through the consent page of the web interface, and
the person disconnects it again.

The app is a small client of the test: it registers itself (dynamic client registration), sends
the browser to the authorization endpoint, receives the answer at a redirect URI on a loopback
address (a server of the test on a port of its own; the instance allows loopback redirect URIs for
every port), exchanges the code for tokens, and calls MCP with the access token. The consent page
shows what the app asked for, offers at most the own role, and leads back to the app only after a
decision; without a session it leads to the sign-in page and back, also after a detour to another
site and with another authentication than the password. The page cannot be framed, shows the
name of the app as text however it looks, and follows an answer of the server only to the address
it showed.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import secrets
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import httpx
import pytest
from editor_helpers import BOARD_NAME, BoardSetup, create_board, eventually, wait_drawn
from playwright.sync_api import Browser, Page, Request, Route, expect
from select_helpers import choose, expect_value, option_texts
from sqlalchemy import update
from sqlalchemy.orm import Session as DbSession

from board_tools import login
from conftest import (
    ADMIN_PASSWORD,
    Instance,
    _instance,
    api_create_workspace,
    api_set_language,
    browser_login,
    interface_texts,
    wait_for_mail_matching,
)
from manypens.core.db import make_engine
from manypens.core.models import OAuthRequest, utcnow
from mcp_client import Agent, text_of
from tool_site import STANDIN, STANDIN_ENTRY_POINTS, distribution

pytestmark = pytest.mark.e2e

# Every port of the loopback address, as a native app would use it (RFC 8252).
LOOPBACK = "http://127.0.0.1/callback"
APP_NAME = "Sketch helper"
# A name with markup: the pages show it as text, never as markup.
MARKED_UP_NAME = "<b>Sketch</b> helper"
EN = interface_texts("en")


class Callback:
    """The redirect target of the app on a loopback address: it keeps the path of every request
    and the query of every request to /callback, and answers with a short page. /elsewhere is a
    page of another site; /frame embeds that page and the address in `src` in two iframes."""

    def __init__(self) -> None:
        self.queries: list[dict[str, str]] = []
        self.paths: list[str] = []
        received = self.queries
        paths = self.paths

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                paths.append(self.path)
                parts = urlsplit(self.path)
                query = {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
                if parts.path == "/callback":
                    received.append(query)
                    body = '<p id="back">Back in the app</p>'
                elif parts.path == "/elsewhere":
                    body = '<p id="elsewhere">Another site</p>'
                elif parts.path == "/frame":
                    src = html.escape(query.get("src", ""), quote=True)
                    body = f'<iframe id="own" src="/elsewhere"></iframe><iframe id="consent" src="{src}"></iframe>'
                else:
                    self.send_error(404)
                    return
                data = f"<!doctype html><title>App</title>{body}".encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def callback() -> Iterator[Callback]:
    server = Callback()
    yield server
    server.close()


@pytest.fixture
def instance(tmp_path: Path) -> Iterator[Instance]:
    """An instance whose apps may return to a loopback address (on any port)."""
    yield from _instance(tmp_path, {"MP_OAUTH_REDIRECT_URIS": LOOPBACK})


@pytest.fixture
def team(instance: Instance) -> BoardSetup:
    """Anna owns the workspace "Team A" with a board, Ben is an editor there, Carla a viewer."""
    return create_board(instance, ("Anna", "Ben", "Carla"), roles={"Carla": "viewer"})


@dataclass
class App:
    """An MCP client that connects with OAuth: a public client with PKCE (S256)."""

    base: str
    redirect: str
    name: str = APP_NAME
    client_id: str = ""
    verifier: str = field(default_factory=lambda: secrets.token_urlsafe(48))
    state: str = field(default_factory=lambda: secrets.token_urlsafe(12))

    def __post_init__(self) -> None:
        r = httpx.post(
            f"{self.base}/oauth/register",
            json={
                "client_name": self.name,
                "redirect_uris": [self.redirect],
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"],
            },
        )
        assert r.status_code == 201, r.text
        self.client_id = r.json()["client_id"]

    def authorization_url(self) -> str:
        digest = hashlib.sha256(self.verifier.encode()).digest()
        challenge = base64.urlsafe_b64encode(digest).decode().rstrip("=")
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self.client_id,
                "redirect_uri": self.redirect,
                "state": self.state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "scope": "mcp",
                "resource": f"{self.base}/mcp",
            }
        )
        return f"{self.base}/oauth/authorize?{query}"

    def answer(self, query: dict[str, str]) -> None:
        """What every answer at the redirect URI has: the state of the app and the issuer."""
        assert query["state"] == self.state
        assert query["iss"] == self.base

    def exchange(self, code: str) -> dict:
        r = httpx.post(
            f"{self.base}/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.redirect,
                "client_id": self.client_id,
                "code_verifier": self.verifier,
                "resource": f"{self.base}/mcp",
            },
        )
        assert r.status_code == 200, r.text
        tokens: dict = r.json()
        return tokens


def loopback_app(base: str, callback: Callback, name: str = APP_NAME) -> App:
    return App(base, f"{callback.url}/callback", name)


def boards_of(base: str, token: str) -> list[str]:
    result = Agent(base, token).call("draw_list_boards")
    assert not result.is_error, text_of(result)
    return [b["name"] for b in result.structured_content["boards"]]


def refused_at_mcp(base: str, token: str) -> bool:
    r = httpx.post(
        f"{base}/mcp",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
        },
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    return r.status_code == 401 and 'error="invalid_token"' in r.headers.get("www-authenticate", "")


def signed_in(browser: Browser, setup: BoardSetup, name: str) -> Page:
    page = browser.new_context(viewport={"width": 1280, "height": 900}).new_page()
    browser_login(page, setup.url, setup.emails[name])
    return page


def consent_path(page: Page, base: str) -> str:
    expect(page).to_have_url(re.compile("^" + re.escape(base) + r"/oauth/consent/[A-Za-z0-9_-]{43}$"))
    return urlsplit(page.url).path


def connect_without_browser(setup: BoardSetup, app: App, name: str, role: str = "editor") -> dict:
    """What the browser of `name` does on the consent page, through the API: the authorization
    request with the cookie of this client, the approval with the CSRF token of the session."""
    client = login(setup.url, setup.emails[name], ADMIN_PASSWORD)
    try:
        r = client.get(app.authorization_url().removeprefix(setup.url), follow_redirects=False)
        assert r.status_code == 303, r.text
        handle = r.headers["location"].rsplit("/", 1)[1]
        csrf = {"X-CSRF-Token": client.get("/api/session").json()["csrfToken"]}
        r = client.post(
            f"/api/oauth/requests/{handle}/approve",
            json={"workspaceId": setup.workspace_id, "role": role},
            headers=csrf,
        )
        assert r.status_code == 200, r.text
        query = {k: v[0] for k, v in parse_qs(urlsplit(r.json()["redirect"]).query).items()}
    finally:
        client.close()
    app.answer(query)
    return app.exchange(query["code"])


def test_an_app_connects_works_and_is_disconnected_in_the_settings(
    browser: Browser, team: BoardSetup, callback: Callback
) -> None:
    url = team.url
    name = MARKED_UP_NAME
    app = loopback_app(url, callback, name)
    anna = signed_in(browser, team, "Anna")
    anna.goto(app.authorization_url())
    consent_path(anna, url)
    page = anna.get_by_test_id("consent-page")
    expect(page.locator("h1")).to_have_text("Connect an app")
    # The name the app gave itself, as text, with the note that nobody checked it
    expect(page.get_by_test_id("consent-client")).to_have_text(name)
    expect(page.get_by_test_id("consent-client").locator("*")).to_have_count(0)
    expect(page).to_contain_text(EN["consent.clientHint"])
    # The address the browser returns to, whole, with its host highlighted; on this computer
    host = urlsplit(callback.url).netloc
    expect(page.get_by_test_id("consent-redirect")).to_have_text(f"{callback.url}/callback")
    expect(page.get_by_test_id("consent-redirect-host")).to_have_text(host)
    expect(page.get_by_test_id("consent-loopback")).to_have_text(EN["consent.loopback"])
    expect(page.get_by_test_id("consent-warning")).to_have_text(
        "Only allow if you just started this connection yourself."
    )
    # No logo and no address of the app
    expect(page.locator("img")).to_have_count(0)
    expect(page.locator("a")).to_have_count(0)
    # Anna owns the workspace: viewer or editor, never owner; the viewer role comes first
    expect(page.get_by_test_id("consent-workspace")).to_have_accessible_name("Workspace")
    assert option_texts(page.get_by_test_id("consent-workspace")) == ["Team A"]
    role = page.get_by_test_id("consent-role")
    expect(role).to_have_accessible_name("Role")
    assert option_texts(role) == ["Viewer", "Editor"]
    expect_value(role, "viewer")
    choose(role, "editor")
    expect(page.get_by_test_id("consent-allow")).to_have_text("Allow")
    page.get_by_test_id("consent-allow").click()

    # Back at the app, with a code, its state, and the issuer
    expect(anna.locator("#back")).to_be_visible()
    assert anna.url.startswith(f"{callback.url}/callback?code=mpk_")
    (query,) = callback.queries
    app.answer(query)
    tokens = app.exchange(query["code"])
    assert tokens["token_type"] == "Bearer"
    assert tokens["scope"] == "mcp"
    assert boards_of(url, tokens["access_token"]) == [BOARD_NAME]

    # The call is in the action log of the workspace, with the app as the actor
    anna.goto(f"{url}/w/{team.workspace_id}/log")
    call = anna.locator('[data-testid="log-row"][data-action="draw_list_boards"]').first
    expect(call.get_by_test_id("log-actor")).to_contain_text(name)
    expect(call.get_by_test_id("log-actor").locator("b", has_text="Sketch")).to_have_count(0)
    expect(call.get_by_test_id("log-actor")).to_have_attribute("data-actor", "key")
    # Among the keys as a connected app of Anna, with the host it returns to
    anna.goto(f"{url}/w/{team.workspace_id}/keys")
    row = anna.locator('[data-testid="key-row"][data-kind="oauth"]')
    expect(row).to_contain_text("Connected app")
    expect(row).to_contain_text(name)
    expect(row.locator("b", has_text="Sketch")).to_have_count(0)
    expect(row.get_by_test_id("key-connection-detail")).to_have_text(f"Connected app · by Anna · {host}")

    # The settings list it, last used just now
    anna.goto(f"{url}/settings")
    apps = anna.get_by_test_id("connected-apps")
    expect(apps.locator("h2")).to_have_text("Connected apps")
    entry = apps.get_by_test_id("app-row")
    expect(entry).to_have_count(1)
    expect(entry.get_by_test_id("app-client")).to_have_text(name)
    expect(entry.get_by_test_id("app-client").locator("*")).to_have_count(0)
    expect(entry).to_contain_text(host)
    expect(entry.get_by_test_id("app-workspace")).to_have_text("Team A")
    expect(entry.get_by_test_id("app-role")).to_have_text("Editor")
    expect(entry.get_by_test_id("app-last-used")).not_to_have_text("never")
    # Disconnecting asks first; canceling keeps the app
    disconnect = entry.get_by_test_id("app-disconnect")
    expect(disconnect).to_have_accessible_name(f"Disconnect {name}")
    disconnect.click()
    confirm = anna.get_by_test_id("app-confirm")
    expect(confirm).to_have_accessible_name(f"Disconnect {name}")
    expect(confirm).to_contain_text(f"Disconnect {name} from Team A?")
    confirm.get_by_role("button", name="Cancel").click()
    expect(confirm).to_have_count(0)
    expect(apps.get_by_test_id("app-row")).to_have_count(1)
    assert boards_of(url, tokens["access_token"]) == [BOARD_NAME]
    disconnect.click()
    confirm.get_by_role("button", name="Disconnect", exact=True).click()
    expect(confirm).to_have_count(0)
    expect(apps.get_by_test_id("app-row")).to_have_count(0)
    expect(apps.get_by_test_id("apps-empty")).to_contain_text("No connected apps.")
    expect(apps.get_by_test_id("apps-empty")).to_contain_text(EN["apps.noneHint"])
    # The next MCP call of the app is refused, and so is a new token
    assert refused_at_mcp(url, tokens["access_token"])
    r = httpx.post(
        f"{url}/oauth/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "client_id": app.client_id,
        },
    )
    assert r.status_code == 400
    assert r.json()["error"] == "invalid_grant"
    # The action log names the disconnection by hand
    anna.goto(f"{url}/w/{team.workspace_id}/log")
    entry = anna.locator('[data-testid="log-row"][data-action="key_revoked"]')
    expect(entry).to_contain_text("App disconnected")
    expect(entry).to_contain_text("revoked: By hand")
    expect(entry.get_by_test_id("log-actor")).to_contain_text("Account Anna")
    anna.context.close()


def test_the_role_is_never_more_than_the_own(browser: Browser, team: BoardSetup, callback: Callback) -> None:
    for name, roles in (("Carla", ["Viewer"]), ("Ben", ["Viewer", "Editor"])):
        app = loopback_app(team.url, callback)
        page = signed_in(browser, team, name)
        page.goto(app.authorization_url())
        consent_path(page, team.url)
        role = page.get_by_test_id("consent-role")
        assert option_texts(role) == roles
        expect_value(role, "viewer")
        page.context.close()


def test_denying_sends_the_app_access_denied(browser: Browser, team: BoardSetup, callback: Callback) -> None:
    app = loopback_app(team.url, callback)
    # Not signed in: the sign-in page first, then back to the consent page
    page = browser.new_context().new_page()
    page.goto(app.authorization_url())
    expect(page).to_have_url(f"{team.url}/login")
    page.locator("#email").fill(team.emails["Ben"])
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()
    path = consent_path(page, team.url)
    expect(page.get_by_test_id("consent-deny")).to_have_text("Deny")
    page.get_by_test_id("consent-deny").click()
    expect(page.locator("#back")).to_be_visible()
    (query,) = callback.queries
    app.answer(query)
    assert query["error"] == "access_denied"
    assert "code" not in query
    # Decided: the same page cannot decide again
    page.goto(f"{team.url}{path}")
    expect(page.get_by_test_id("consent-error")).to_have_text(EN["consent.error.request_decided"])
    expect(page.get_by_test_id("consent-allow")).to_have_count(0)
    ben = login(team.url, team.emails["Ben"], ADMIN_PASSWORD)
    assert ben.get("/api/oauth/connections").json()["connections"] == []
    ben.close()
    page.context.close()


def test_the_way_back_outlasts_a_detour_to_another_site(browser: Browser, team: BoardSetup, callback: Callback) -> None:
    app = loopback_app(team.url, callback)
    page = browser.new_context().new_page()
    page.goto(app.authorization_url())
    expect(page).to_have_url(f"{team.url}/login")
    # Another site in the same tab, then the sign-in page loads anew
    page.goto(f"{callback.url}/elsewhere")
    expect(page.locator("#elsewhere")).to_be_visible()
    page.goto(f"{team.url}/login")
    page.locator("#email").fill(team.emails["Anna"])
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()
    consent_path(page, team.url)
    expect(page.get_by_test_id("consent-client")).to_have_text(APP_NAME)
    # Used once: signing out and in again leads to the start page
    page.get_by_test_id("logout").click()
    expect(page).to_have_url(f"{team.url}/login")
    page.locator("#email").fill(team.emails["Anna"])
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()
    expect(page).to_have_url(f"{team.url}/draw")
    page.context.close()


def test_a_request_belongs_to_the_browser_that_started_it(
    browser: Browser, team: BoardSetup, callback: Callback
) -> None:
    app = loopback_app(team.url, callback)
    anna = signed_in(browser, team, "Anna")
    anna.goto(app.authorization_url())
    path = consent_path(anna, team.url)
    other = signed_in(browser, team, "Anna")
    other.goto(f"{team.url}{path}")
    expect(other.get_by_test_id("consent-error")).to_have_text(EN["consent.error.wrong_browser"])
    expect(other.get_by_test_id("consent-allow")).to_have_count(0)
    # An address that names no request
    other.goto(f"{team.url}/oauth/consent/{'x' * 43}")
    expect(other.get_by_test_id("consent-error")).to_have_text(EN["consent.error.not_found"])
    other.context.close()
    anna.context.close()


def test_an_owner_revokes_the_app_of_a_member_among_the_keys(
    browser: Browser, team: BoardSetup, callback: Callback
) -> None:
    url = team.url
    app = loopback_app(url, callback, "Ben's helper")
    tokens = connect_without_browser(team, app, "Ben")
    assert boards_of(url, tokens["access_token"]) == [BOARD_NAME]
    anna = signed_in(browser, team, "Anna")
    anna.goto(f"{url}/w/{team.workspace_id}/members")
    # Removing Ben would disconnect his app: the question says so (canceled here)
    members = anna.get_by_test_id("members")
    members.get_by_test_id("member-row").filter(has_text=team.emails["Ben"]).get_by_test_id("member-remove").click()
    confirm = anna.get_by_test_id("member-confirm")
    expect(confirm).to_contain_text("Ben connected 1 app to this workspace. Removing them disconnects it.")
    expect(confirm.get_by_role("button", name="Remove and disconnect apps")).to_be_visible()
    confirm.get_by_role("button", name="Cancel").click()
    # The app among the keys, with the person and the host it returns to
    anna.goto(f"{url}/w/{team.workspace_id}/keys")
    row = anna.locator('[data-testid="key-row"][data-kind="oauth"]')
    expect(row).to_have_count(1)
    expect(row).to_contain_text("Connected app")
    expect(row).to_contain_text("Ben's helper")
    expect(row.get_by_test_id("key-connection-detail")).to_have_text(
        f"Connected app · by Ben · {urlsplit(callback.url).netloc}"
    )
    revoke = row.get_by_test_id("key-revoke")
    expect(revoke).to_have_accessible_name("Revoke the connection of Ben")
    # Revoking asks first and names the app and the person
    revoke.click()
    question = anna.get_by_test_id("key-revoke-confirm")
    expect(question).to_have_accessible_name("Disconnect Ben's helper?")
    expect(question).to_contain_text("Ben's helper, connected by Ben, loses access to this workspace at once.")
    question.get_by_role("button", name="Cancel").click()
    expect(row.get_by_test_id("key-status")).to_have_text("active")
    assert not refused_at_mcp(url, tokens["access_token"])
    revoke.click()
    question.get_by_role("button", name="Revoke").click()
    expect(row.get_by_test_id("key-status")).to_have_text("revoked")
    assert refused_at_mcp(url, tokens["access_token"])
    anna.goto(f"{url}/w/{team.workspace_id}/log")
    entry = anna.locator('[data-testid="log-row"][data-action="key_revoked"]')
    expect(entry).to_contain_text("App disconnected")
    expect(entry.get_by_test_id("log-actor")).to_contain_text("Account Anna")
    anna.context.close()


def test_after_a_password_reset_the_sign_in_page_names_the_disconnected_apps(
    browser: Browser, team: BoardSetup, callback: Callback
) -> None:
    url = team.url
    tokens = connect_without_browser(team, loopback_app(url, callback), "Ben", "viewer")
    page = browser.new_context().new_page()
    page.goto(f"{url}/forgot")
    page.locator("#email").fill(team.emails["Ben"])
    page.locator("button[type=submit]").click()
    expect(page.get_by_test_id("forgot-sent")).to_be_visible()
    link = wait_for_mail_matching(team.emails["Ben"], r"/reset#token=[A-Za-z0-9_-]+").group(0)
    page.goto(f"{url}{link}")
    page.locator("#password").fill("a-brand-new-password-123")
    page.locator("button[type=submit]").click()
    expect(page).to_have_url(f"{url}/login")
    expect(page.get_by_test_id("login-apps-hint")).to_have_text(
        "1 app connected to your account has been disconnected. Connect it again if you still need it."
    )
    # Ben created no access key: no hint on keys
    expect(page.get_by_test_id("login-keys-hint")).to_have_count(0)
    assert refused_at_mcp(url, tokens["access_token"])
    page.context.close()


@pytest.mark.csp_violation_expected
def test_the_consent_page_cannot_be_framed(browser: Browser, team: BoardSetup, callback: Callback) -> None:
    app = loopback_app(team.url, callback)
    anna = signed_in(browser, team, "Anna")
    anna.goto(app.authorization_url())
    path = consent_path(anna, team.url)
    expect(anna.get_by_test_id("consent-allow")).to_be_visible()
    headers = httpx.get(f"{team.url}{path}").headers
    assert "frame-ancestors 'none'" in headers["content-security-policy"]
    assert headers["x-frame-options"] == "DENY"
    # Another site embeds the consent page: its own page shows, the consent page does not. The
    # browser blocks the framed document, so no frame asks for the request; the blocked frame
    # itself is not inspected, since a browser may show an error page of its own there.
    framed: list[str] = []

    def note(request: Request) -> None:
        if request.frame.parent_frame is not None:
            framed.append(request.url)

    anna.on("request", note)
    with anna.expect_request(team.url + path):
        anna.goto(f"{callback.url}/frame?src={quote(team.url + path, safe='')}")
    expect(anna.frame_locator("#own").locator("#elsewhere")).to_be_visible()
    # Nothing may happen here: a framed consent page that the browser let through would ask for the request once its
    # scripts have loaded, and a blocked one sends nothing, so there is no event to wait for
    anna.wait_for_timeout(1500)
    assert not [u for u in framed if "/api/oauth/requests/" in u]
    # The request is still open in its own tab and can be decided there
    anna.goto(f"{team.url}{path}")
    expect(anna.get_by_test_id("consent-allow")).to_be_visible()
    assert callback.queries == []
    anna.context.close()


# How a changed answer of the server could lead elsewhere than to the redirect URI the page showed
# (http://127.0.0.1:<port>/callback). Each change takes the real redirect with its query.
CHANGED_REDIRECTS: dict[str, Callable[[str, str], object]] = {
    # another host that reaches the same server: a navigation would be seen there
    "another host": lambda real, shown: real.replace("127.0.0.1", "localhost", 1),
    "the host with a suffix": lambda real, shown: real.replace("127.0.0.1", "127.0.0.1.example.test", 1),
    "a longer path": lambda real, shown: real.replace("/callback?", "/callbacks?", 1),
    "a fragment": lambda real, shown: f"{real}#code=mpk_x",
    "a script": lambda real, shown: f"javascript:location.assign({json.dumps(shown + '?code=x')})",
    "another address of the same length": lambda real, shown: real.replace("127.0.0.1", "127.0.0.2", 1),
    "the address without the answer": lambda real, shown: shown,
    "no text": lambda real, shown: {"href": real},
}


def test_the_page_follows_the_answer_only_to_the_address_it_showed(
    browser: Browser, team: BoardSetup, callback: Callback
) -> None:
    app = loopback_app(team.url, callback)
    shown = app.redirect
    anna = signed_in(browser, team, "Anna")

    def decide_with(decision: str, change: Callable[[str, str], object]) -> str:
        """Start a request, decide it with the answer of the server changed by `change`, and
        return the path of its consent page."""
        anna.goto(app.authorization_url())
        path = consent_path(anna, team.url)
        expect(anna.get_by_test_id("consent-redirect")).to_have_text(shown)

        def answer(route: Route) -> None:
            response = route.fetch()
            body = response.json()
            body["redirect"] = change(body["redirect"], shown)
            route.fulfill(response=response, json=body)

        anna.route(f"**/api/oauth/requests/*/{decision}", answer)
        button = "consent-allow" if decision == "approve" else "consent-deny"
        anna.get_by_test_id(button).click()
        return path

    for decision in ("approve", "deny"):
        for case, change in CHANGED_REDIRECTS.items():
            path = decide_with(decision, change)
            # The page stays and says why; the browser goes nowhere
            expect(anna.get_by_test_id("consent-error"), f"{decision}, {case}").to_have_text(
                EN["consent.error.redirect"]
            )
            expect(anna.get_by_test_id("consent-leaving")).to_have_count(0)
            expect(anna, f"{decision}, {case}").to_have_url(f"{team.url}{path}")
            anna.unroute_all()
    # The page shows the message instead of leaving, in the same step: nothing follows it
    assert callback.paths == []
    assert callback.queries == []
    # The same interception with the answer unchanged leads back to the app
    decide_with("deny", lambda real, shown: real)
    expect(anna.locator("#back")).to_be_visible()
    (query,) = callback.queries
    app.answer(query)
    assert query["error"] == "access_denied"
    anna.context.close()


def test_a_long_name_stays_within_a_narrow_page(browser: Browser, team: BoardSetup, callback: Callback) -> None:
    # As long as the registration allows, without a space to break at
    name = ("Sketchhelper" * 9)[:100]
    app = loopback_app(team.url, callback, name)
    page = browser.new_context(viewport={"width": 375, "height": 812}).new_page()
    browser_login(page, team.url, team.emails["Anna"])
    page.goto(app.authorization_url())
    consent_path(page, team.url)
    client = page.get_by_test_id("consent-client")
    expect(client).to_have_text(name)
    widths = page.evaluate("() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]")
    assert widths[0] <= widths[1], widths
    # The name and the host the browser returns to are both within the page
    for element in (client, page.get_by_test_id("consent-redirect-host")):
        expect(element).to_be_visible()
        box = element.bounding_box()
        assert box is not None
        assert box["x"] >= 0 and box["x"] + box["width"] <= widths[1], box
    expect(page.get_by_test_id("consent-redirect-host")).to_have_text(urlsplit(callback.url).netloc)
    page.context.close()


def test_the_consent_page_in_german(browser: Browser, team: BoardSetup, callback: Callback) -> None:
    api_set_language(team.url, team.emails["Anna"], "de")
    de = interface_texts("de")
    app = loopback_app(team.url, callback)
    anna = signed_in(browser, team, "Anna")
    anna.goto(app.authorization_url())
    consent_path(anna, team.url)
    page = anna.get_by_test_id("consent-page")
    expect(page.locator("h1")).to_have_text(de["consent.title"])
    expect(page.get_by_test_id("consent-warning")).to_have_text(de["consent.warning"])
    expect(page.get_by_test_id("consent-loopback")).to_have_text(de["consent.loopback"])
    expect(page).to_contain_text(de["consent.clientHint"])
    assert option_texts(page.get_by_test_id("consent-role")) == [de["role.viewer"], de["role.editor"]]
    expect(page.get_by_test_id("consent-allow")).to_have_text(de["consent.allow"])
    expect(page.get_by_test_id("consent-deny")).to_have_text(de["consent.deny"])
    assert de["consent.title"] != EN["consent.title"]
    anna.context.close()


def test_both_buttons_are_locked_while_the_decision_is_on_its_way(
    browser: Browser, team: BoardSetup, callback: Callback
) -> None:
    app = loopback_app(team.url, callback)
    anna = signed_in(browser, team, "Anna")
    anna.goto(app.authorization_url())
    consent_path(anna, team.url)
    decisions: list[str] = []

    def note(request: Request) -> None:
        if request.method == "POST" and "/api/oauth/requests/" in request.url:
            decisions.append(request.url)

    anna.on("request", note)
    # The answer of the server waits until the test lets it through
    held: list[Route] = []

    def hold(route: Route) -> None:
        held.append(route)

    anna.route("**/api/oauth/requests/*/deny", hold)
    anna.get_by_test_id("consent-deny").click()
    expect(anna.get_by_test_id("consent-deny")).to_be_disabled()
    expect(anna.get_by_test_id("consent-allow")).to_be_disabled()
    anna.get_by_test_id("consent-allow").click(force=True)
    anna.get_by_test_id("consent-deny").click(force=True)
    eventually(lambda: held, bool, page=anna)  # its route runs a moment after the request
    assert len(held) == 1, "the decision did not reach the server"
    held[0].continue_()
    expect(anna.locator("#back")).to_be_visible()
    (query,) = callback.queries
    assert query["error"] == "access_denied"
    assert len(decisions) == 1, decisions
    anna.context.close()


def expire_requests(database_url: str) -> None:
    engine = make_engine(database_url)
    try:
        with DbSession(engine) as db, db.begin():
            db.execute(update(OAuthRequest).values(expires_at=utcnow() - timedelta(seconds=1)))
    finally:
        engine.dispose()


def test_a_request_that_expired_before_the_decision_ends_the_page(
    browser: Browser, instance: Instance, team: BoardSetup, callback: Callback
) -> None:
    app = loopback_app(team.url, callback)
    anna = signed_in(browser, team, "Anna")
    anna.goto(app.authorization_url())
    consent_path(anna, team.url)
    expect(anna.get_by_test_id("consent-allow")).to_be_visible()
    expire_requests(instance.database_url)
    anna.get_by_test_id("consent-allow").click()
    expect(anna.get_by_test_id("consent-error")).to_have_text(EN["consent.error.request_expired"])
    # Nothing left to decide here
    expect(anna.get_by_test_id("consent-allow")).to_have_count(0)
    expect(anna.get_by_test_id("consent-deny")).to_have_count(0)
    assert callback.queries == []
    anna.context.close()


def second_workspace(team: BoardSetup) -> str:
    """Ben, an editor of "Team A", is a viewer of "Team B" as well (Carla owns it)."""
    return api_create_workspace(team.url, "Team B", team.emails["Carla"], {team.emails["Ben"]: "viewer"})


def connections_of(team: BoardSetup, name: str) -> list[dict]:
    client = login(team.url, team.emails[name], ADMIN_PASSWORD)
    try:
        found: list[dict] = client.get("/api/oauth/connections").json()["connections"]
        return found
    finally:
        client.close()


def test_the_role_follows_the_chosen_workspace(browser: Browser, team: BoardSetup, callback: Callback) -> None:
    other = second_workspace(team)
    app = loopback_app(team.url, callback)
    ben = signed_in(browser, team, "Ben")
    ben.goto(app.authorization_url())
    consent_path(ben, team.url)
    workspace, role = ben.get_by_test_id("consent-workspace"), ben.get_by_test_id("consent-role")
    assert option_texts(workspace) == ["Team A", "Team B"]
    choose(role, "editor")
    expect_value(role, "editor")
    # In "Team B" Ben is a viewer: the editor role chosen before falls back to viewer
    choose(workspace, label="Team B")
    expect_value(role, "viewer")
    assert option_texts(role) == ["Viewer"]
    ben.get_by_test_id("consent-allow").click()
    expect(ben.locator("#back")).to_be_visible()
    (query,) = callback.queries
    assert query["code"].startswith("mpk_")
    (connection,) = connections_of(team, "Ben")
    assert (connection["workspace"]["id"], connection["role"]) == (other, "viewer")
    ben.context.close()


def test_the_choices_of_the_consent_page_are_comboboxes_of_the_shell(
    browser: Browser, team: BoardSetup, callback: Callback
) -> None:
    """No select element of the browser: the workspace and the role are chosen in the combobox of the shell, by
    keyboard as well, and the role chosen there is the role of the connection."""
    second_workspace(team)
    app = loopback_app(team.url, callback)
    ben = signed_in(browser, team, "Ben")
    ben.goto(app.authorization_url())
    consent_path(ben, team.url)
    workspace, role = ben.get_by_test_id("consent-workspace"), ben.get_by_test_id("consent-role")
    expect(ben.get_by_role("combobox")).to_have_count(2)
    assert ben.evaluate("document.querySelectorAll('select').length") == 0
    expect(workspace).to_have_accessible_name("Workspace")
    expect_value(workspace, team.workspace_id)
    expect(role).to_have_attribute("aria-describedby", "consent-role-hint")
    role.focus()
    role.press("End")
    role.press("Enter")
    expect_value(role, "editor")
    expect(role).to_be_focused()
    ben.get_by_test_id("consent-allow").click()
    expect(ben.locator("#back")).to_be_visible()
    (connection,) = connections_of(team, "Ben")
    assert (connection["workspace"]["id"], connection["role"]) == (team.workspace_id, "editor")
    ben.context.close()


def test_a_workspace_the_person_left_is_offered_no_more(browser: Browser, team: BoardSetup, callback: Callback) -> None:
    """Ben is removed from the workspace he chose while the consent page is open: the page says so,
    offers the workspaces he is still a member of, and the request can still be decided."""
    other = second_workspace(team)
    app = loopback_app(team.url, callback)
    ben = signed_in(browser, team, "Ben")
    ben.goto(app.authorization_url())
    consent_path(ben, team.url)
    workspace = ben.get_by_test_id("consent-workspace")
    expect_value(workspace, team.workspace_id)
    anna = login(team.url, team.emails["Anna"], ADMIN_PASSWORD)
    try:
        members = anna.get(f"/api/workspaces/{team.workspace_id}").json()["members"]
        (ben_id,) = [m["accountId"] for m in members if m["email"] == team.emails["Ben"]]
        csrf = {"X-CSRF-Token": anna.get("/api/session").json()["csrfToken"]}
        anna.delete(f"/api/workspaces/{team.workspace_id}/members/{ben_id}", headers=csrf).raise_for_status()
    finally:
        anna.close()
    ben.get_by_test_id("consent-allow").click()
    expect(ben.get_by_test_id("consent-error")).to_have_text(EN["consent.error.workspace_unavailable"])
    expect_value(workspace, other)
    assert option_texts(workspace) == ["Team B"]
    expect_value(ben.get_by_test_id("consent-role"), "viewer")
    assert callback.queries == []
    ben.get_by_test_id("consent-allow").click()
    expect(ben.locator("#back")).to_be_visible()
    (query,) = callback.queries
    app.answer(query)
    assert query["code"].startswith("mpk_")
    (connection,) = connections_of(team, "Ben")
    assert (connection["workspace"]["id"], connection["role"]) == (other, "viewer")
    ben.context.close()


RETURN_KEY = "manypens.consentReturn"


def keep_way_back(page: Page, path: str) -> None:
    """A way back to a consent page kept in this tab, as the sign-in keeps it."""
    page.evaluate(
        "([key, path]) => sessionStorage.setItem(key, JSON.stringify({ path, at: Date.now() }))",
        [RETURN_KEY, path],
    )


def kept_way_back(page: Page) -> str | None:
    kept: str | None = page.evaluate("key => sessionStorage.getItem(key)", RETURN_KEY)
    return kept


def test_signing_out_forgets_the_way_back(browser: Browser, team: BoardSetup) -> None:
    page = signed_in(browser, team, "Anna")
    page.goto(f"{team.url}/settings")
    # The page has its session: a way back kept from now on is not taken by the start of the page
    expect(page.get_by_test_id("connected-apps")).to_be_visible()
    keep_way_back(page, f"/oauth/consent/{'A' * 43}")
    page.get_by_test_id("logout").click()
    expect(page).to_have_url(f"{team.url}/login")
    assert kept_way_back(page) is None
    # Whoever signs in next in this tab lands on the start page
    page.locator("#email").fill(team.emails["Ben"])
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()
    expect(page).to_have_url(f"{team.url}/draw")
    page.context.close()


def test_a_consent_page_forgets_an_older_way_back(browser: Browser, team: BoardSetup, callback: Callback) -> None:
    """A consent page that opens while the tab still keeps the way back to another one: the page
    that opened stays, and the older way back is gone."""
    app = loopback_app(team.url, callback)
    anna = signed_in(browser, team, "Anna")
    expect(anna.get_by_test_id("logout")).to_be_visible()  # the page has its session
    older = f"/oauth/consent/{'B' * 43}"
    keep_way_back(anna, older)
    anna.goto(app.authorization_url())
    expect(anna.get_by_test_id("consent-client")).to_have_text(APP_NAME)
    assert consent_path(anna, team.url) != older
    wait_drawn(anna)  # a redirect, if any, happens in an effect right after the render that shows the page
    assert consent_path(anna, team.url) != older
    assert kept_way_back(anna) is None
    anna.context.close()


# --- Another authentication than the password ----------------------------------------------------


@pytest.fixture
def token_auth(tmp_path: Path) -> Iterator[Instance]:
    """An instance with the authentication of the stand-in package (in the shape of single
    sign-on): it signs people in through routes of its own and then leads to the start page."""
    site = distribution(tmp_path / "site", "manypens-standin", STANDIN_ENTRY_POINTS, [STANDIN])
    env = {
        "PYTHONPATH": os.pathsep.join(p for p in (str(site), os.environ.get("PYTHONPATH")) if p),
        "MP_DATA_DIR": str(tmp_path / "data"),
        "MP_SMTP_HOST": "",
        "MP_AUTH": "token",
        "MP_OAUTH_REDIRECT_URIS": LOOPBACK,
    }
    yield from _instance(tmp_path, env)


def test_another_authentication_leads_back_to_the_consent_page(
    browser: Browser, token_auth: Instance, callback: Callback
) -> None:
    url = token_auth.url
    email = "admin@example.test"
    with httpx.Client(base_url=url) as http:
        csrf = {"X-CSRF-Token": http.get("/api/session").json()["csrfToken"]}
        r = http.post(
            "/api/setup",
            json={"setupKey": token_auth.setup_key, "email": email, "name": "Ada Admin"},
            headers=csrf,
        )
        assert r.status_code == 200, r.text
    app = loopback_app(url, callback)
    page = browser.new_context().new_page()
    page.goto(app.authorization_url())
    expect(page).to_have_url(f"{url}/login")
    expect(page.get_by_test_id("login-provider")).to_be_visible()
    # The authentication signs in through its own routes and leads to the start page
    page.goto(f"{url}/api/auth/token/start?email={quote(email)}")
    consent_path(page, url)
    # The administrator is a member of no workspace: nothing to connect, only to deny
    expect(page.get_by_test_id("consent-no-workspaces")).to_have_text(EN["consent.noWorkspaces"])
    expect(page.get_by_test_id("consent-allow")).to_have_count(0)
    page.get_by_test_id("consent-deny").click()
    expect(page.locator("#back")).to_be_visible()
    (query,) = callback.queries
    app.answer(query)
    assert query["error"] == "access_denied"
    page.context.close()
