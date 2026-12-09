"""The authorization request and the consent (manypens.core.oauth): which requests get a page of
their own and which go back to the client, the pending request bound to the browser, and the API of
the consent page with its checks of session, CSRF token, browser, workspace, and role."""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import timedelta
from functools import partial
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
from conftest import SQLITE, at_the_same_time
from oauth_site import (
    BASE,
    LOOPBACK,
    REDIRECT,
    RESOURCE,
    Flow,
    Site,
    login,
    open_site,
    query_of,
    site_factory,
    verifier_and_challenge,
)
from sqlalchemy import func, select, text, update

from manypens.core import oauth, security
from manypens.core.models import Account, ApiKey, Membership, OAuthRequest, utcnow


@pytest.fixture
def site(clean_db: str) -> Iterator[Site]:
    with open_site(clean_db) as site:
        yield site


@pytest.fixture
def site_with(clean_db: str) -> Iterator[Callable[..., Site]]:
    yield from site_factory(clean_db)


def pending_count(site: Site) -> int:
    with site.db() as db:
        return db.scalar(select(func.count()).select_from(OAuthRequest)) or 0


# --- The authorization request --------------------------------------------------------------------


def test_a_valid_request_is_stored_and_the_browser_goes_to_the_consent_page(site: Site) -> None:
    client = site.register()
    browser = site.browsers["Anna"]
    _, challenge = verifier_and_challenge()
    r = site.authorize(browser, site.params(client, challenge, "s-1"))
    assert r.status_code == 303
    assert r.headers["cache-control"] == "no-store"
    handle = r.headers["location"].removeprefix(f"{BASE}/oauth/consent/")
    assert len(handle) == 43
    # The cookie that binds the request to this browser
    cookie = r.headers["set-cookie"]
    assert cookie.startswith("__Host-mp_oauth=")
    for part in ("HttpOnly", "Secure", "SameSite=lax", "Path=/", "Max-Age=600"):
        assert part.lower() in cookie.lower(), part
    assert "domain" not in cookie.lower()
    with site.db() as db:
        (row,) = db.scalars(select(OAuthRequest)).all()
        value = cookie.split(";")[0].split("=", 1)[1]
        # Only hashes of the handle and of the cookie are stored
        assert row.id_hash == security.sha256_hex(handle)
        assert row.browser_hash == security.sha256_hex(value)
        assert row.state == "s-1"
        assert row.code_challenge == challenge
        assert row.resource == RESOURCE
        assert row.scope == "mcp"
        assert row.expires_at - row.created_at == timedelta(minutes=10)


@pytest.mark.parametrize(
    "change",
    [
        {"client_id": None},
        {"client_id": "mpc_unknown"},
        {"client_id": "x" * 500},
        {"redirect_uri": None},
        {"redirect_uri": "https://evil.example/callback"},
        {"redirect_uri": REDIRECT + "/more"},
        {"redirect_uri": REDIRECT + "?next=https://evil.example"},
        {"redirect_uri": REDIRECT.upper()},
        {"redirect_uri": REDIRECT + "#x"},
        {"redirect_uri": "https://client.example.test:443/callback"},
        {"redirect_uri": "http://127.0.0.1:4000/callback"},  # loopback, but not registered
        {"state": "x" * 501},
        {"state": "line\nbreak"},
    ],
)
def test_a_request_without_a_known_client_and_its_redirect_uri_gets_a_page_and_no_redirect(
    site: Site, change: dict[str, str | None]
) -> None:
    client = site.register()
    _, challenge = verifier_and_challenge()
    params = site.params(client, challenge, "s-1")
    for name, value in change.items():
        if value is None:
            del params[name]
        else:
            params[name] = value
    r = site.authorize(site.browsers["Anna"], params)
    assert r.status_code == 400
    assert "location" not in r.headers
    assert r.headers["content-type"].startswith("text/html")
    assert "evil" not in r.text
    assert pending_count(site) == 0


def test_a_parameter_given_twice_before_the_redirect_uri_is_known_gets_a_page(site: Site) -> None:
    client, other = site.register(), site.register()
    _, challenge = verifier_and_challenge()
    browser = site.browsers["Anna"]
    base = site.params(client, challenge, "s-1")
    for name, second in (
        ("client_id", other.client_id),
        ("redirect_uri", "https://evil.example/callback"),
        ("state", "s-2"),
    ):
        query = [*base.items(), (name, second)]
        r = browser.get("/oauth/authorize", params=query, follow_redirects=False)
        assert r.status_code == 400, name
        assert "location" not in r.headers
    assert pending_count(site) == 0


def test_a_redirect_uri_the_setting_allows_but_the_client_did_not_register_gets_a_page(
    site_with: Callable[..., Site],
) -> None:
    other = REDIRECT + "/other"
    site = site_with(oauth_redirect_uris=[REDIRECT, other])
    client = site.register()
    _, challenge = verifier_and_challenge()
    params = site.params(client, challenge, "s-1", redirect_uri=other)
    r = site.authorize(site.browsers["Anna"], params)
    assert r.status_code == 400
    assert "location" not in r.headers
    assert pending_count(site) == 0


def test_a_redirect_uri_the_setting_no_longer_allows_gets_a_page(
    site_with: Callable[..., Site],
) -> None:
    site = site_with()
    client = site.register()
    site.app.state.settings.oauth_redirect_uris = [LOOPBACK]
    _, challenge = verifier_and_challenge()
    r = site.authorize(site.browsers["Anna"], site.params(client, challenge, "s-1"))
    assert r.status_code == 400
    assert "location" not in r.headers


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"response_type": "token"}, "unsupported_response_type"),
        ({"response_type": None}, "unsupported_response_type"),
        ({"code_challenge_method": "plain"}, "invalid_request"),
        ({"code_challenge_method": None}, "invalid_request"),
        ({"code_challenge": None}, "invalid_request"),
        ({"code_challenge": "short"}, "invalid_request"),
        ({"code_challenge": "a" * 42 + "="}, "invalid_request"),
        ({"resource": None}, "invalid_target"),
        ({"resource": "https://other.example/mcp"}, "invalid_target"),
        ({"resource": f"{BASE}/api"}, "invalid_target"),
        ({"resource": "http://pens.example.org/mcp"}, "invalid_target"),
    ],
)
def test_other_errors_go_back_to_the_client_with_state_and_issuer(
    site: Site, change: dict[str, str | None], error: str
) -> None:
    client = site.register()
    _, challenge = verifier_and_challenge()
    params = site.params(client, challenge, "s-1")
    for name, value in change.items():
        if value is None:
            del params[name]
        else:
            params[name] = value
    r = site.authorize(site.browsers["Anna"], params)
    assert r.status_code == 302
    assert r.headers["location"].startswith(REDIRECT + "?")
    answer = query_of(r.headers["location"])
    assert answer["error"] == error
    assert answer["state"] == "s-1"
    assert answer["iss"] == BASE
    assert "code" not in answer
    assert "set-cookie" not in r.headers
    assert pending_count(site) == 0


def test_the_answer_keeps_the_query_of_the_redirect_uri_and_works_without_state(
    site_with: Callable[..., Site],
) -> None:
    with_query = REDIRECT + "?app=notes"
    site = site_with(oauth_redirect_uris=[with_query])
    client = site.register(redirect_uris=[with_query])
    _, challenge = verifier_and_challenge()
    params = site.params(client, challenge, "s-1", response_type="token")
    del params["state"]
    r = site.authorize(site.browsers["Anna"], params)
    assert r.headers["location"].startswith(with_query + "&")
    answer = query_of(r.headers["location"])
    assert answer["app"] == "notes"
    assert "state" not in answer


@pytest.mark.parametrize("resource", [RESOURCE, RESOURCE + "/", BASE])
def test_the_resource_may_be_named_in_the_usual_ways_and_the_canonical_one_is_stored(
    site: Site, resource: str
) -> None:
    flow = site.start(site.register(), resource=resource)
    del flow
    with site.db() as db:
        assert db.scalars(select(OAuthRequest.resource)).one() == RESOURCE


def test_a_loopback_redirect_uri_may_come_with_any_port(site: Site) -> None:
    client = site.register(redirect_uris=[LOOPBACK])
    for port in ("", ":53682", ":1"):
        client.redirect = LOOPBACK.replace("127.0.0.1", "127.0.0.1" + port)
        flow = site.start(client)
        code = site.code(flow)
        assert code.startswith("mpk_")
    client.redirect = LOOPBACK.replace("127.0.0.1", "localhost")
    _, challenge = verifier_and_challenge()
    r = site.authorize(site.browsers["Anna"], site.params(client, challenge, "s"))
    assert r.status_code == 400  # another loopback host is another redirect URI


def test_authorization_requests_are_limited_per_address(site_with: Callable[..., Site]) -> None:
    site = site_with(oauth_token_max=2)
    browser = site.browsers["Anna"]
    for _ in range(2):
        assert site.authorize(browser, {"client_id": "mpc_x"}).status_code == 400
    r = site.authorize(browser, {"client_id": "mpc_x"})
    assert r.status_code == 429
    assert int(r.headers["retry-after"]) > 0
    assert "location" not in r.headers


# --- The consent ----------------------------------------------------------------------------------


def test_the_consent_page_learns_what_it_shows(site: Site) -> None:
    flow = site.start(site.register(client_name="Notes app"), person="Ben")
    r = flow.browser.get(f"/api/oauth/requests/{flow.handle}")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["client"] == {"name": "Notes app"}
    assert data["redirectUri"] == REDIRECT
    assert data["redirectHost"] == "client.example.test"
    assert data["loopback"] is False
    assert data["workspaces"] == [
        {"id": site.team, "name": "Team", "role": "editor", "roles": ["viewer", "editor"]}
    ]
    carla = site.start(site.register(), person="Carla")
    data = carla.browser.get(f"/api/oauth/requests/{carla.handle}").json()
    assert data["workspaces"][0]["roles"] == ["viewer"]
    # An owner is offered the roles of an editor: a connection is never an owner
    anna = site.start(site.register(), person="Anna")
    data = anna.browser.get(f"/api/oauth/requests/{anna.handle}").json()
    assert data["workspaces"] == [
        {"id": site.team, "name": "Team", "role": "owner", "roles": ["viewer", "editor"]}
    ]
    native = site.start(site.register(redirect_uris=[LOOPBACK]))
    assert native.browser.get(f"/api/oauth/requests/{native.handle}").json()["loopback"] is True


def test_approval_connects_the_client_and_hands_it_a_code(site: Site) -> None:
    client = site.register(client_name="Notes app")
    flow = site.start(client, person="Ben")
    r = site.decide(flow, "editor")
    assert r.status_code == 200, r.text
    location = r.json()["redirect"]
    assert location.startswith(REDIRECT + "?")
    answer = query_of(location)
    assert answer["code"].startswith("mpk_")
    assert answer["state"] == flow.state
    assert answer["iss"] == BASE
    key = site.connection()
    assert key.name == "Notes app"
    assert key.role == "editor"
    assert key.prefix == "oauth"
    assert key.created_by == site.accounts["Ben"]
    assert str(key.workspace_id) == site.team
    assert key.resource == RESOURCE
    assert key.expires_at - key.created_at == timedelta(days=90)


def test_denial_sends_access_denied_and_connects_nothing(site: Site) -> None:
    flow = site.start(site.register())
    r = site.decide(flow, deny=True)
    assert r.status_code == 200
    answer = query_of(r.json()["redirect"])
    assert answer["error"] == "access_denied"
    assert answer["state"] == flow.state
    assert answer["iss"] == BASE
    assert site.connections() == []
    # Decided once
    assert site.decide(flow).json()["detail"]["code"] == "request_decided"


def test_the_consent_api_needs_a_session(site: Site) -> None:
    flow = site.start(site.register())
    anonymous = site.anonymous()
    anonymous.cookies.set("__Host-mp_oauth", flow.browser.cookies.get("__Host-mp_oauth") or "")
    assert anonymous.get(f"/api/oauth/requests/{flow.handle}").status_code == 401
    token = anonymous.get("/api/session").json()["csrfToken"]
    r = anonymous.post(
        f"/api/oauth/requests/{flow.handle}/approve",
        json={"workspaceId": site.team, "role": "viewer"},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 401
    assert site.connections() == []


def test_approval_and_denial_need_the_csrf_token(site: Site) -> None:
    flow = site.start(site.register())
    for path, body in (
        ("approve", {"workspaceId": site.team, "role": "viewer"}),
        ("deny", None),
    ):
        r = flow.browser.post(f"/api/oauth/requests/{flow.handle}/{path}", json=body)
        assert r.status_code == 403, path
    assert site.connections() == []
    assert site.decide(flow).status_code == 200


def test_only_the_browser_that_started_the_request_decides_it(site: Site) -> None:
    """A person sent the link of a consent page by someone else (the request of an attacker) finds
    nothing to approve: the browser of the person does not have the cookie of the request."""
    flow = site.start(site.register(), person="Ben")
    anna = site.browsers["Anna"]
    r = anna.get(f"/api/oauth/requests/{flow.handle}")
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "wrong_browser"
    r = anna.post(
        f"/api/oauth/requests/{flow.handle}/approve",
        json={"workspaceId": site.team, "role": "editor"},
        headers=site.csrf(anna),
    )
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "wrong_browser"
    # Neither with the cookie of another request of its own
    site.start(site.register(), person="Anna")
    r = anna.post(
        f"/api/oauth/requests/{flow.handle}/approve",
        json={"workspaceId": site.team, "role": "editor"},
        headers=site.csrf(anna),
    )
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "wrong_browser"
    assert site.connections() == []
    # The browser that started it decides it
    assert site.decide(flow).status_code == 200


HOST = urlsplit(BASE).hostname or ""


def binding_cookie(response: httpx.Response) -> tuple[str, str]:
    """The value of the cookie an authorization request set, and the whole header."""
    header = response.headers["set-cookie"]
    assert header.startswith("__Host-mp_oauth="), header
    return header.split(";")[0].split("=", 1)[1], header


def test_requests_of_the_same_browser_are_open_side_by_side(site: Site) -> None:
    """Every request of a browser is bound to the one value of its cookie: a newer request, also
    one that another site starts in this browser, leaves the older ones decidable."""
    older = site.start(site.register())
    value = site.browsers["Anna"].cookies.get("__Host-mp_oauth")
    newer = site.start(site.register())
    assert site.browsers["Anna"].cookies.get("__Host-mp_oauth") == value
    with site.db() as db:
        bound = set(db.scalars(select(OAuthRequest.browser_hash)).all())
    assert bound == {security.sha256_hex(value or "")}
    assert flow_is_open(site, older)
    assert flow_is_open(site, newer)
    assert site.decide(older).status_code == 200
    r = site.decide(newer, deny=True)
    assert r.status_code == 200
    assert query_of(r.json()["redirect"])["error"] == "access_denied"
    assert len(site.connections()) == 1


def flow_is_open(site: Site, flow: Flow) -> bool:
    return flow.browser.get(f"/api/oauth/requests/{flow.handle}").status_code == 200


def test_another_browser_decides_none_of_the_requests_of_a_browser(site: Site) -> None:
    first = site.start(site.register())
    second = site.start(site.register())
    anna = site.browsers["Anna"]
    value = anna.cookies.get("__Host-mp_oauth") or ""
    # Other browsers of the same account: one with a request of its own, one with a cookie in the
    # right form, and one without a cookie
    other = login(site.app, "Anna", "198.51.100.60")
    _, challenge = verifier_and_challenge()
    assert site.authorize(other, site.params(site.register(), challenge, "s")).status_code == 303
    assert other.cookies.get("__Host-mp_oauth") not in (None, value)
    forged = login(site.app, "Anna", "198.51.100.61")
    forged.cookies.set("__Host-mp_oauth", security.new_token(), domain=HOST)
    bare = login(site.app, "Anna", "198.51.100.62")
    for browser in (other, forged, bare):
        for flow in (first, second):
            r = browser.post(
                f"/api/oauth/requests/{flow.handle}/approve",
                json={"workspaceId": site.team, "role": "editor"},
                headers=site.csrf(browser),
            )
            assert r.status_code == 403, r.text
            assert r.json()["detail"]["code"] == "wrong_browser"
    assert site.connections() == []
    assert site.decide(first).status_code == 200
    assert site.decide(second).status_code == 200


@pytest.mark.parametrize(
    "value",
    ["short", "a" * 42, "a" * 44, "a" * 42 + "!", "a" * 42 + ".", " " + "a" * 42],
)
def test_a_cookie_not_in_the_form_the_server_hands_out_is_replaced(site: Site, value: str) -> None:
    anna = site.browsers["Anna"]
    anna.cookies.set("__Host-mp_oauth", value, domain=HOST)
    flow = site.start(site.register())
    new = anna.cookies.get("__Host-mp_oauth") or ""
    assert new != value
    assert oauth.BROWSER.fullmatch(new)
    with site.db() as db:
        assert db.scalars(select(OAuthRequest.browser_hash)).one() == security.sha256_hex(new)
    assert site.decide(flow).status_code == 200


def test_every_request_sets_the_cookie_again_with_its_full_lifetime(site: Site) -> None:
    client = site.register()
    anna = site.browsers["Anna"]
    _, challenge = verifier_and_challenge()
    first, header = binding_cookie(site.authorize(anna, site.params(client, challenge, "s-1")))
    for r in (
        site.authorize(anna, site.params(client, challenge, "s-2")),
        site.authorize(anna, site.params(client, challenge, "s-3")),
    ):
        value, again = binding_cookie(r)
        assert value == first
        for part in ("HttpOnly", "Secure", "SameSite=lax", "Path=/", "Max-Age=600"):
            assert part.lower() in again.lower(), part
    assert again == header


def test_an_unknown_handle_is_not_found(site: Site) -> None:
    site.start(site.register())
    browser = site.browsers["Anna"]
    for handle in ("a" * 43, "short", "x" * 2000):
        assert browser.get(f"/api/oauth/requests/{handle}").status_code == 404, handle


@pytest.mark.parametrize(
    ("person", "workspace", "role", "status", "code"),
    [
        ("Carla", "team", "editor", 403, "role_too_high"),
        ("Ben", "team", "owner", 422, "role_invalid"),
        ("Anna", "team", "owner", 422, "role_invalid"),
        ("Anna", "team", "admin", 422, "role_invalid"),
        ("Anna", "other", "viewer", 403, "workspace_unavailable"),
        ("Ada", "team", "viewer", 403, "workspace_unavailable"),
    ],
)
def test_the_role_is_at_most_the_own_and_never_owner_in_an_own_workspace(
    site: Site, person: str, workspace: str, role: str, status: int, code: str
) -> None:
    flow = site.start(site.register(), person=person)
    r = site.decide(flow, role, site.team if workspace == "team" else site.other)
    assert r.status_code == status, r.text
    assert r.json()["detail"]["code"] == code
    assert site.connections() == []
    # The request stays open for a correct decision
    if person in ("Carla", "Ben", "Anna"):
        assert site.decide(flow, "viewer").status_code == 200


def test_a_workspace_the_account_left_is_refused_and_the_request_stays_open(site: Site) -> None:
    """Ben is removed from the workspace he chose while the consent page is open: the approval is
    refused with a code of its own, and he can still approve the request in another workspace."""
    ben = site.accounts["Ben"]
    with site.db() as db, db.begin():
        db.add(Membership(workspace_id=uuid.UUID(site.other), account_id=ben, role="viewer"))
    flow = site.start(site.register(), person="Ben")
    anna = site.browsers["Anna"]
    r = anna.delete(f"/api/workspaces/{site.team}/members/{ben}", headers=site.csrf(anna))
    assert r.status_code in (200, 204), r.text
    r = site.decide(flow, "viewer", site.team)
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["code"] == "workspace_unavailable"
    assert site.connections() == []
    data = flow.browser.get(f"/api/oauth/requests/{flow.handle}").json()
    assert [w["id"] for w in data["workspaces"]] == [site.other]
    assert site.code(flow, "viewer", site.other).startswith("mpk_")
    assert str(site.connection().workspace_id) == site.other


def test_an_expired_request_cannot_be_decided(site: Site) -> None:
    flow = site.start(site.register())
    with site.db() as db, db.begin():
        db.execute(update(OAuthRequest).values(expires_at=utcnow() - timedelta(seconds=1)))
    assert flow.browser.get(f"/api/oauth/requests/{flow.handle}").status_code == 410
    r = site.decide(flow)
    assert r.status_code == 410
    assert r.json()["detail"]["code"] == "request_expired"
    assert site.connections() == []


def test_a_request_is_decided_once(site: Site) -> None:
    flow = site.start(site.register())
    assert site.decide(flow).status_code == 200
    for deny in (False, True):
        r = site.decide(flow, deny=deny)
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "request_decided"
    assert len(site.connections()) == 1


def test_two_approvals_at_the_same_time_connect_once(site: Site) -> None:
    flow = site.start(site.register())
    headers = site.csrf(flow.browser)
    path = f"/api/oauth/requests/{flow.handle}/approve"
    body = {"workspaceId": site.team, "role": "editor"}
    results = at_the_same_time(
        [lambda: flow.browser.post(path, json=body, headers=headers) for _ in range(4)]
    )
    assert sorted(r.status_code for r in results) == [200, 409, 409, 409]
    assert len(site.connections()) == 1


def test_a_disabled_account_cannot_approve(site: Site) -> None:
    flow = site.start(site.register(), person="Ben")
    ada = site.browsers["Ada"]
    r = ada.patch(
        f"/api/admin/accounts/{site.accounts['Ben']}",
        json={"disabled": True},
        headers=site.csrf(ada),
    )
    assert r.status_code == 200, r.text
    assert site.decide(flow).status_code in (401, 403)
    assert site.connections() == []


def test_an_account_has_at_most_twenty_active_connections(site: Site) -> None:
    client = site.register()
    for _ in range(20):
        site.code(site.start(client))
    r = site.decide(site.start(client))
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "too_many_connections"
    # A revoked connection makes room
    key = site.connections()[0]
    anna = site.browsers["Anna"]
    anna.delete(f"/api/oauth/connections/{key.id}", headers=site.csrf(anna))
    assert site.decide(site.start(client)).status_code == 200


def test_a_lowered_role_and_an_approval_at_the_same_time_never_leave_a_connection_above_it(
    site: Site,
) -> None:
    """The approval locks the membership as a change of the role does: either the approval comes
    first and the change revokes the new connection, or the change comes first and the approval is
    refused."""
    anna, ben = site.browsers["Anna"], site.accounts["Ben"]
    member = f"/api/workspaces/{site.team}/members/{ben}"
    for _ in range(4):
        assert (
            anna.patch(member, json={"role": "editor"}, headers=site.csrf(anna)).status_code == 200
        )
        flow = site.start(site.register(), person="Ben")
        approve_headers = site.csrf(flow.browser)
        lower_headers = site.csrf(anna)
        approve_path = f"/api/oauth/requests/{flow.handle}/approve"
        approve, lower = at_the_same_time(
            [
                partial(
                    flow.browser.post,
                    approve_path,
                    json={"workspaceId": site.team, "role": "editor"},
                    headers=approve_headers,
                ),
                partial(anna.patch, member, json={"role": "viewer"}, headers=lower_headers),
            ]
        )
        assert lower.status_code == 200, lower.text
        assert approve.status_code in (200, 403), approve.text
        with site.db() as db:
            active = db.scalars(
                select(ApiKey).where(
                    ApiKey.created_by == ben,
                    ApiKey.resource.is_not(None),
                    ApiKey.revoked_at.is_(None),
                )
            ).all()
        assert active == []


def active_connections_of(site: Site, account: uuid.UUID) -> list[ApiKey]:
    with site.db() as db:
        return list(
            db.scalars(
                select(ApiKey).where(
                    ApiKey.created_by == account,
                    ApiKey.resource.is_not(None),
                    ApiKey.revoked_at.is_(None),
                )
            ).all()
        )


def disable_keeping_the_sessions(site: Site, person: str) -> None:
    """Only the flag: the administration also ends the sessions, which the approval checks too."""
    with site.db() as db, db.begin():
        db.execute(update(Account).where(Account.id == site.accounts[person]).values(disabled=True))


def change_of(site: Site, how: str) -> Callable[[], None]:
    """A change for Ben that the approval of his request must not miss."""
    anna, ada = site.browsers["Anna"], site.browsers["Ada"]
    ben = site.accounts["Ben"]
    member = f"/api/workspaces/{site.team}/members/{ben}"

    def change() -> None:
        if how == "reset":
            site.reset_password("Ben")
            return
        if how == "flag":
            disable_keeping_the_sessions(site, "Ben")
            return
        if how == "disabled":
            r = ada.patch(
                f"/api/admin/accounts/{ben}", json={"disabled": True}, headers=site.csrf(ada)
            )
        elif how == "removed":
            r = anna.delete(member, headers=site.csrf(anna))
        else:
            r = anna.patch(member, json={"role": "viewer"}, headers=site.csrf(anna))
        assert r.status_code in (200, 204), r.text

    return change


@pytest.mark.parametrize(
    ("how", "status", "code"),
    [
        ("reset", 401, "not_authenticated"),
        ("disabled", 403, "forbidden"),
        ("flag", 403, "forbidden"),
        ("removed", 403, "workspace_unavailable"),
        ("lowered", 403, "role_too_high"),
    ],
)
def test_a_change_after_the_session_was_checked_still_stops_the_approval(
    site: Site, monkeypatch: pytest.MonkeyPatch, how: str, status: int, code: str
) -> None:
    """The change runs after the approval has checked the session and before it locks the pending
    request: what the approval reads under its locks has to stop it. A password reset leaves the
    account as it was apart from its password; only the ended session tells."""
    flow = site.start(site.register(), person="Ben")
    change = change_of(site, how)
    original = oauth._pending
    changed: list[bool] = []

    def pending(db: Any, request: Any, handle: str, *, lock: bool = False) -> Any:
        if lock and not changed:
            changed.append(True)
            change()
        return original(db, request, handle, lock=lock)

    monkeypatch.setattr(oauth, "_pending", pending)
    r = site.decide(flow)
    assert changed == [True]
    assert r.status_code == status, r.text
    assert r.json()["detail"]["code"] == code
    assert active_connections_of(site, site.accounts["Ben"]) == []


@pytest.mark.parametrize("how", ["reset", "disabled", "removed", "lowered"])
def test_a_change_after_the_approval_revokes_the_new_connection_before_its_code_is_used(
    site: Site, how: str
) -> None:
    flow = site.start(site.register(), person="Ben")
    code = site.code(flow)
    change_of(site, how)()
    assert active_connections_of(site, site.accounts["Ben"]) == []
    r = site.exchange(flow, code)
    assert r.status_code == 400, r.text
    assert r.json()["error"] == "invalid_grant"


def lock_waits(site: Site) -> int:
    with site.db() as db:
        return (
            db.scalar(
                text(
                    "SELECT count(*) FROM pg_stat_activity"
                    " WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
            )
            or 0
        )


@pytest.mark.skipif(
    SQLITE,
    reason="SQLite has one write lock for the whole database: the approval waits for every writer "
    "at its first lock, whatever rows it locks, so only PostgreSQL shows which rows it locks",
)
@pytest.mark.parametrize("row", ["membership", "account"])
def test_an_approval_waits_for_a_change_of_the_membership_or_the_account(
    site: Site, row: str
) -> None:
    """Another transaction holds the membership of Ben (as a change of his role does) or his
    account (as disabling it does) and changes it. The approval has to wait for it and then see the
    change; reading without the lock, it would connect with what was there before."""
    ben = site.accounts["Ben"]
    flow = site.start(site.register(), person="Ben")
    headers = site.csrf(flow.browser)
    path = f"/api/oauth/requests/{flow.handle}/approve"
    answer: dict[str, httpx.Response] = {}
    with site.db() as other:
        if row == "membership":
            member = other.get(Membership, (uuid.UUID(site.team), ben), with_for_update=True)
            assert member is not None
            member.role = "viewer"
        else:
            account = other.get(Account, ben, with_for_update=True)
            assert account is not None
            account.disabled = True
        other.flush()
        thread = threading.Thread(
            target=lambda: answer.update(
                r=flow.browser.post(
                    path, json={"workspaceId": site.team, "role": "editor"}, headers=headers
                )
            )
        )
        thread.start()
        # Until the approval either waits for the lock or is done without waiting
        deadline = time.monotonic() + 60
        while thread.is_alive() and not lock_waits(site) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert thread.is_alive(), answer["r"].text
        other.commit()
    thread.join(60)
    assert not thread.is_alive()
    r = answer["r"]
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["code"] == ("role_too_high" if row == "membership" else "forbidden")
    assert active_connections_of(site, ben) == []
