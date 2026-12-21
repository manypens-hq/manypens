"""The token endpoint, the revocation endpoint, and access tokens at /mcp (manypens.core.oauth).

A code is used once, by its client, within 60 seconds, with the verifier of its challenge; a refresh
token once, by its client, and replaced by a new one. A code or a refresh token used a second time
revokes the whole connection. An access token works at /mcp as the access key of its connection:
for its workspace and role only, recorded under its name, until it expires or the connection ends.
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import httpx
import pytest
from conftest import at_the_same_time
from oauth_site import BASE, REDIRECT, RESOURCE, Client, Flow, Site, open_site, site_factory
from sqlalchemy import delete, select, update

from manypens.core import oauth, security
from manypens.core.cleanup import remove_unused_oauth
from manypens.core.models import (
    Account,
    AgentAction,
    ApiKey,
    Membership,
    OAuthCode,
    OAuthToken,
    utcnow,
)


@pytest.fixture
def site(clean_db: str) -> Iterator[Site]:
    with open_site(clean_db) as site:
        yield site


@pytest.fixture
def site_with(clean_db: str) -> Iterator[Callable[..., Site]]:
    yield from site_factory(clean_db)


def boards(r: httpx.Response) -> list[str]:
    assert r.status_code == 200, (r.status_code, r.text)
    result: dict[str, Any] = r.json()["result"]
    assert not result.get("isError"), result
    return [b["name"] for b in result["structuredContent"]["boards"]]


def refused(r: httpx.Response, error: str, status: int = 400) -> None:
    assert r.status_code == status, (r.status_code, r.text)
    assert r.json()["error"] == error, r.json()
    assert r.headers["cache-control"] == "no-store"


def revocations(site: Site) -> list[AgentAction]:
    with site.db() as db:
        return list(
            db.scalars(select(AgentAction).where(AgentAction.action == "key_revoked")).all()
        )


def started(site: Site, client: Client | None = None, role: str = "editor") -> tuple[Flow, str]:
    flow = site.start(client or site.register())
    return flow, site.code(flow, role)


# --- The code -------------------------------------------------------------------------------------


@pytest.mark.parametrize("method", ["none", "client_secret_post", "client_secret_basic"])
def test_the_code_gets_tokens_that_work_at_mcp(site: Site, method: str) -> None:
    flow, code = started(site, site.register(method))
    r = site.exchange(flow, code)
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    tokens = r.json()
    assert tokens["token_type"] == "Bearer"
    assert tokens["expires_in"] == 3600
    assert tokens["scope"] == "mcp"
    assert tokens["access_token"].startswith("mpa_")
    assert tokens["refresh_token"].startswith("mpr_")
    assert boards(site.mcp(tokens["access_token"])) == ["Plan"]
    with site.db() as db:
        kinds = {row.kind: row for row in db.scalars(select(OAuthToken)).all()}
    assert kinds["access"].expires_at - kinds["access"].created_at == timedelta(hours=1)
    assert kinds["refresh"].expires_at - kinds["refresh"].created_at == timedelta(days=30)


def test_redirect_uri_and_resource_are_optional_at_the_token_endpoint(site: Site) -> None:
    flow, code = started(site)
    form = {"grant_type": "authorization_code", "code": code, "code_verifier": flow.verifier}
    r = site.token(flow.client, form)
    assert r.status_code == 200, r.text


def test_a_code_used_a_second_time_revokes_the_connection(site: Site) -> None:
    flow, code = started(site)
    tokens = site.exchange(flow, code).json()
    assert boards(site.mcp(tokens["access_token"])) == ["Plan"]
    refused(site.exchange(flow, code), "invalid_grant")
    assert site.mcp(tokens["access_token"]).status_code == 401
    refused(site.refresh(flow.client, tokens["refresh_token"]), "invalid_grant")
    (entry,) = revocations(site)
    assert (entry.message, entry.actor_kind) == ("token_reused", "system")
    assert site.connection().revoked_at is not None


def test_codes_redeemed_at_the_same_time_get_tokens_once(site: Site) -> None:
    flow, code = started(site)
    clients = [site.anonymous() for _ in range(4)]
    data, headers = flow.client.auth(
        {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": flow.verifier,
            "resource": RESOURCE,
        }
    )
    results = at_the_same_time(
        [lambda c=c: c.post("/oauth/token", data=data, headers=headers) for c in clients]
    )
    assert sorted(r.status_code for r in results) == [200, 400, 400, 400]
    # The others used it a second time: the connection is revoked
    (winner,) = [r for r in results if r.status_code == 200]
    assert site.mcp(winner.json()["access_token"]).status_code == 401


def test_a_code_expires_after_60_seconds(site: Site) -> None:
    flow, code = started(site)
    with site.db() as db:
        row = db.scalars(select(OAuthCode)).one()
        assert row.expires_at - row.created_at == timedelta(seconds=60)
    with site.db() as db, db.begin():
        db.execute(update(OAuthCode).values(expires_at=utcnow() - timedelta(seconds=1)))
    refused(site.exchange(flow, code), "invalid_grant")


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"code_verifier": "x" * 43}, "invalid_grant"),
        ({"code_verifier": "short"}, "invalid_grant"),
        ({"code_verifier": None}, "invalid_request"),
        ({"code": None}, "invalid_request"),
        ({"code": "mpk_unknown"}, "invalid_grant"),
        ({"redirect_uri": "http://127.0.0.1/callback"}, "invalid_grant"),
        ({"redirect_uri": REDIRECT + "/"}, "invalid_grant"),
        ({"resource": "https://other.example/mcp"}, "invalid_target"),
    ],
)
def test_a_code_needs_its_verifier_its_redirect_uri_and_its_resource(
    site: Site, change: dict[str, str | None], error: str
) -> None:
    flow, code = started(site)
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "code_verifier": flow.verifier,
        "redirect_uri": REDIRECT,
        "resource": RESOURCE,
    }
    for name, value in change.items():
        if value is None:
            del form[name]
        else:
            form[name] = value
    refused(site.token(flow.client, form), error)
    assert site.connection().revoked_at is None


def test_the_verifier_is_checked_with_s256_and_a_failed_try_uses_the_code(site: Site) -> None:
    flow, code = started(site)
    # The plain challenge, the verifier itself, does not count
    with site.db() as db:
        challenge = db.scalars(select(OAuthCode.code_challenge)).one()
    refused(site.exchange(flow, code, code_verifier=challenge), "invalid_grant")
    # The code is used up: also the right verifier is too late now
    refused(site.exchange(flow, code), "invalid_grant")


def test_a_code_works_only_for_its_client(site: Site) -> None:
    flow, code = started(site)
    other = site.register()
    form = {"grant_type": "authorization_code", "code": code, "code_verifier": flow.verifier}
    refused(site.token(other, form), "invalid_grant")


def test_the_client_authenticates_as_it_registered(site: Site) -> None:
    public = site.register("none")
    post = site.register("client_secret_post")
    basic = site.register("client_secret_basic")
    form = {"grant_type": "authorization_code", "code": "mpk_x", "code_verifier": "x" * 43}
    anonymous = site.anonymous()

    def answer(data: dict[str, str], headers: dict[str, str] | None = None) -> httpx.Response:
        return anonymous.post("/oauth/token", data={**form, **data}, headers=headers or {})

    def basic_auth(client_id: str, secret: str) -> dict[str, str]:
        raw = base64.b64encode(f"{client_id}:{secret}".encode()).decode()
        return {"Authorization": f"Basic {raw}"}

    # A confidential client without its secret, with a wrong one, or with another method
    refused(answer({"client_id": post.client_id}), "invalid_client", 401)
    refused(
        answer({"client_id": post.client_id, "client_secret": "mps_wrong"}), "invalid_client", 401
    )
    refused(answer({}, basic_auth(post.client_id, post.secret or "")), "invalid_client", 401)
    r = answer({}, basic_auth(basic.client_id, "mps_wrong"))
    refused(r, "invalid_client", 401)
    assert r.headers["www-authenticate"].startswith("Basic")
    refused(
        answer({"client_id": basic.client_id, "client_secret": basic.secret or ""}),
        "invalid_client",
        401,
    )
    # A public client with a secret, an unknown client, no client
    refused(
        answer({"client_id": public.client_id, "client_secret": "mps_x"}), "invalid_client", 401
    )
    refused(answer({"client_id": "mpc_unknown"}), "invalid_client", 401)
    refused(answer({}), "invalid_client", 401)
    # Two methods at once
    refused(
        answer({"client_secret": "x"}, basic_auth(basic.client_id, basic.secret or "")),
        "invalid_request",
    )
    # With the right secrets the code is what is wrong
    refused(
        answer({"client_id": post.client_id, "client_secret": post.secret or ""}), "invalid_grant"
    )
    refused(answer({}, basic_auth(basic.client_id, basic.secret or "")), "invalid_grant")
    refused(answer({"client_id": public.client_id}), "invalid_grant")


def test_requests_the_token_endpoint_cannot_serve(site: Site) -> None:
    client = site.register()
    anonymous = site.anonymous()
    base = {"client_id": client.client_id, "code": "mpk_x", "code_verifier": "x" * 43}
    refused(anonymous.post("/oauth/token", data=base), "invalid_request")
    refused(
        anonymous.post("/oauth/token", data={**base, "grant_type": "password"}),
        "unsupported_grant_type",
    )
    refused(
        anonymous.post("/oauth/token", data={**base, "grant_type": "client_credentials"}),
        "unsupported_grant_type",
    )
    refused(
        anonymous.post("/oauth/token", json={**base, "grant_type": "authorization_code"}),
        "invalid_request",
    )
    twice = "grant_type=authorization_code&grant_type=refresh_token&client_id=" + client.client_id
    refused(
        anonymous.post(
            "/oauth/token",
            content=twice,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        ),
        "invalid_request",
    )


# --- Refresh tokens -------------------------------------------------------------------------------


def test_a_refresh_token_is_replaced_by_a_new_one(site: Site) -> None:
    tokens = site.connect()
    client = tokens["client"]
    r = site.refresh(client, tokens["refresh_token"])
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    new = r.json()
    assert new["refresh_token"] != tokens["refresh_token"]
    assert new["access_token"] != tokens["access_token"]
    assert boards(site.mcp(new["access_token"])) == ["Plan"]
    r = site.refresh(client, new["refresh_token"], resource=RESOURCE)
    assert r.status_code == 200, r.text


def test_a_refresh_token_used_a_second_time_revokes_the_connection(site: Site) -> None:
    tokens = site.connect()
    client = tokens["client"]
    new = site.refresh(client, tokens["refresh_token"]).json()
    refused(site.refresh(client, tokens["refresh_token"]), "invalid_grant")
    # Everything of the connection stops working: the tokens of the thief and of the client
    assert site.mcp(new["access_token"]).status_code == 401
    refused(site.refresh(client, new["refresh_token"]), "invalid_grant")
    (entry,) = revocations(site)
    assert entry.message == "token_reused"


def test_the_cleanup_keeps_used_codes_and_refresh_tokens_until_they_expire(site: Site) -> None:
    """A used code or refresh token stays until it expires, so that its second use is still
    recognized after a cleanup; then the cleanup removes it."""
    flow, code = started(site)
    by_code = site.exchange(flow, code).json()
    by_refresh = site.connect()
    renewed = site.refresh(by_refresh["client"], by_refresh["refresh_token"])
    assert renewed.status_code == 200, renewed.text
    removed = remove_unused_oauth(site.app.state.sessionmaker)
    assert (removed["api_oauth_codes"], removed["api_oauth_tokens"]) == (0, 0)
    refused(site.exchange(flow, code), "invalid_grant")
    refused(site.refresh(by_refresh["client"], by_refresh["refresh_token"]), "invalid_grant")
    for tokens in (by_code, renewed.json()):
        assert site.mcp(tokens["access_token"]).status_code == 401
    assert [entry.message for entry in revocations(site)] == ["token_reused", "token_reused"]
    # Once expired, they go
    used = {security.sha256_hex(code), security.sha256_hex(by_refresh["refresh_token"])}
    removed = remove_unused_oauth(site.app.state.sessionmaker, utcnow() + timedelta(days=31))
    assert removed["api_oauth_codes"] > 0
    assert removed["api_oauth_tokens"] > 0
    with site.db() as db:
        left = set(db.scalars(select(OAuthCode.code_hash)).all())
        left |= set(db.scalars(select(OAuthToken.token_hash)).all())
    assert not used & left


def test_a_refresh_token_presented_by_another_client_revokes_the_connection(site: Site) -> None:
    tokens = site.connect()
    other = site.register()
    refused(site.refresh(other, tokens["refresh_token"]), "invalid_grant")
    assert site.mcp(tokens["access_token"]).status_code == 401
    assert site.connection().revoked_at is not None


def test_an_access_token_is_no_refresh_token_and_the_other_way_round(site: Site) -> None:
    tokens = site.connect()
    refused(site.refresh(tokens["client"], tokens["access_token"]), "invalid_grant")
    assert site.mcp(tokens["refresh_token"]).status_code == 401
    assert boards(site.mcp(tokens["access_token"])) == ["Plan"]


def test_an_expired_refresh_token_gets_nothing(site: Site) -> None:
    tokens = site.connect()
    with site.db() as db, db.begin():
        db.execute(
            update(OAuthToken)
            .where(OAuthToken.kind == "refresh")
            .values(expires_at=utcnow() - timedelta(seconds=1))
        )
    refused(site.refresh(tokens["client"], tokens["refresh_token"]), "invalid_grant")


def test_no_token_outlives_its_connection(site: Site) -> None:
    tokens = site.connect()
    end = utcnow() + timedelta(minutes=5)
    with site.db() as db, db.begin():
        db.execute(update(ApiKey).values(expires_at=end))
    new = site.refresh(tokens["client"], tokens["refresh_token"]).json()
    assert 0 < new["expires_in"] <= 300
    with site.db() as db:
        for token in (new["access_token"], new["refresh_token"]):
            row = db.get(OAuthToken, security.sha256_hex(token))
            assert row is not None
            assert row.expires_at <= end.replace(tzinfo=row.expires_at.tzinfo)
    with site.db() as db, db.begin():
        db.execute(update(ApiKey).values(expires_at=utcnow() - timedelta(seconds=1)))
    assert site.mcp(new["access_token"]).status_code == 401
    refused(site.refresh(tokens["client"], new["refresh_token"]), "invalid_grant")


def test_a_refresh_token_with_another_resource_is_refused(site: Site) -> None:
    tokens = site.connect()
    r = site.refresh(tokens["client"], tokens["refresh_token"], resource="https://x.example/mcp")
    refused(r, "invalid_target")


@pytest.mark.parametrize("change", ["viewer", "removed", "disabled"])
def test_a_connection_its_account_no_longer_stands_behind_gets_no_new_tokens(
    site: Site, change: str
) -> None:
    """Checked again at every exchange, also for a connection that was not revoked (the rows are
    changed directly here, as nothing in the application leaves them so)."""
    tokens = site.connect(person="Ben", role="editor")
    ben = site.accounts["Ben"]
    with site.db() as db, db.begin():
        if change == "disabled":
            db.execute(update(Account).where(Account.id == ben).values(disabled=True))
        elif change == "removed":
            db.execute(delete(Membership).where(Membership.account_id == ben))
        else:
            db.execute(update(Membership).where(Membership.account_id == ben).values(role=change))
    assert site.connection().revoked_at is None
    refused(site.refresh(tokens["client"], tokens["refresh_token"]), "invalid_grant")


@pytest.mark.parametrize("how", ["role", "removed", "disabled", "revoked", "reset"])
def test_a_connection_that_ended_gets_no_new_tokens(site: Site, how: str) -> None:
    tokens = site.connect(person="Ben", role="editor")
    anna, ada = site.browsers["Anna"], site.browsers["Ada"]
    member = f"/api/workspaces/{site.team}/members/{site.accounts['Ben']}"
    if how == "reset":
        site.reset_password("Ben")
        r = httpx.Response(200)
    elif how == "role":
        r = anna.patch(member, json={"role": "viewer"}, headers=site.csrf(anna))
    elif how == "removed":
        r = anna.delete(member, headers=site.csrf(anna))
    elif how == "disabled":
        r = ada.patch(
            f"/api/admin/accounts/{site.accounts['Ben']}",
            json={"disabled": True},
            headers=site.csrf(ada),
        )
    else:
        key = site.connection()
        r = anna.delete(f"/api/workspaces/{site.team}/keys/{key.id}", headers=site.csrf(anna))
    assert r.status_code in (200, 204), r.text
    assert site.mcp(tokens["access_token"]).status_code == 401
    refused(site.refresh(tokens["client"], tokens["refresh_token"]), "invalid_grant")


# --- Access tokens at /mcp ------------------------------------------------------------------------


def test_an_access_token_acts_with_the_role_of_its_connection_and_is_recorded_by_its_name(
    site: Site,
) -> None:
    viewer = site.connect(site.register(client_name="Reader"), role="viewer")
    editor = site.connect(site.register(client_name="Writer"), role="editor")
    create = {"name": "New"}
    r = site.mcp(viewer["access_token"], "draw_create_board", create)
    assert r.status_code == 200
    assert r.json()["result"]["isError"] is True
    # The refusal names the connection, without calling it a key
    assert r.json()["result"]["content"][0]["text"] == (
        '"Reader" has the viewer role and cannot make changes. Nothing changed.'
    )
    r = site.mcp(editor["access_token"], "draw_create_board", create)
    assert r.status_code == 200
    assert not r.json()["result"].get("isError"), r.text
    log = site.browsers["Anna"].get(f"/api/workspaces/{site.team}/agent-log").json()["actions"]
    entries = [(a["keyName"], a["keyPrefix"], a["action"], a["result"]) for a in log]
    assert ("Writer", "oauth", "draw_create_board", "ok") in entries
    assert ("Reader", "oauth", "draw_create_board", "ok") not in entries
    assert {a["keyName"] for a in log} == {"Reader", "Writer"}


def test_an_access_token_reaches_only_the_workspace_of_its_connection(site: Site) -> None:
    dora = site.browsers["Dora"]
    r = dora.post(
        f"/api/workspaces/{site.other}/boards", json={"name": "Elsewhere"}, headers=site.csrf(dora)
    )
    assert r.status_code in (200, 201), r.text
    tokens = site.connect(person="Anna")
    assert boards(site.mcp(tokens["access_token"])) == ["Plan"]


def test_an_access_token_has_the_limits_of_a_key(site_with: Callable[..., Site]) -> None:
    site = site_with(mcp_rate_limit=2)
    tokens = site.connect()
    for _ in range(2):
        assert boards(site.mcp(tokens["access_token"])) == ["Plan"]
    r = site.mcp(tokens["access_token"])
    assert r.status_code == 200
    assert r.json()["result"]["isError"] is True
    # A new access token of the same connection has the same limit
    new = site.refresh(tokens["client"], tokens["refresh_token"]).json()
    assert site.mcp(new["access_token"]).json()["result"]["isError"] is True


def test_an_expired_access_token_is_refused(site: Site) -> None:
    tokens = site.connect()
    with site.db() as db, db.begin():
        db.execute(
            update(OAuthToken)
            .where(OAuthToken.kind == "access")
            .values(expires_at=utcnow() - timedelta(seconds=1))
        )
    r = site.mcp(tokens["access_token"])
    assert r.status_code == 401
    assert 'error="invalid_token"' in r.headers["www-authenticate"]


def test_an_access_token_for_another_address_of_the_server_is_refused(site: Site) -> None:
    """The audience of a token is the MCP endpoint of the base URL at its approval: after a change
    of the base URL, its tokens no longer work (the client connects again)."""
    tokens = site.connect()
    site.app.state.oauth = oauth.Server("https://new.example.org", "https://new.example.org", "")
    assert site.mcp(tokens["access_token"]).status_code == 401
    site.app.state.oauth = oauth.Server(BASE, BASE, "")
    assert boards(site.mcp(tokens["access_token"])) == ["Plan"]


def test_without_oauth_no_access_token_works(site: Site) -> None:
    tokens = site.connect()
    site.app.state.oauth = None
    r = site.mcp(tokens["access_token"])
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == 'Bearer error="invalid_token"'


def test_a_revoked_connection_stops_at_once(site: Site) -> None:
    tokens = site.connect()
    assert boards(site.mcp(tokens["access_token"])) == ["Plan"]
    key = site.connection()
    anna = site.browsers["Anna"]
    r = anna.delete(f"/api/oauth/connections/{key.id}", headers=site.csrf(anna))
    assert r.status_code == 200
    assert r.json()["status"] == "revoked"
    assert site.mcp(tokens["access_token"]).status_code == 401


def test_failed_token_requests_are_limited_per_address(site_with: Callable[..., Site]) -> None:
    site = site_with(oauth_token_max=3)
    tokens = site.connect()
    client = tokens["client"]
    # Successes do not count
    for _ in range(4):
        tokens = site.refresh(client, tokens["refresh_token"]).json()
    for _ in range(3):
        refused(site.refresh(client, "mpr_wrong"), "invalid_grant")
    r = site.refresh(client, tokens["refresh_token"])
    assert r.status_code == 429
    assert int(r.headers["retry-after"]) > 0
    r = site.anonymous().post("/oauth/revoke", data={"token": "x", "client_id": client.client_id})
    assert r.status_code == 429
    # The refresh token was not looked at: from another address it still works
    r = site.token(
        client,
        {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]},
        address="198.51.100.99",
    )
    assert r.status_code == 200, r.text


# --- Revocation (RFC 7009) ------------------------------------------------------------------------


def revoke(site: Site, client: Client, token: str) -> httpx.Response:
    data, headers = client.auth({"token": token})
    return site.anonymous().post("/oauth/revoke", data=data, headers=headers)


def test_revoking_an_access_token_ends_only_that_token(site: Site) -> None:
    tokens = site.connect()
    r = revoke(site, tokens["client"], tokens["access_token"])
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    assert site.mcp(tokens["access_token"]).status_code == 401
    new = site.refresh(tokens["client"], tokens["refresh_token"]).json()
    assert boards(site.mcp(new["access_token"])) == ["Plan"]
    assert revocations(site) == []


@pytest.mark.parametrize("method", ["none", "client_secret_basic"])
def test_revoking_a_refresh_token_ends_the_connection(site: Site, method: str) -> None:
    tokens = site.connect(site.register(method))
    assert revoke(site, tokens["client"], tokens["refresh_token"]).status_code == 200
    assert site.mcp(tokens["access_token"]).status_code == 401
    refused(site.refresh(tokens["client"], tokens["refresh_token"]), "invalid_grant")
    (entry,) = revocations(site)
    key = site.connection()
    assert (entry.message, entry.actor_kind, entry.actor_id) == ("by_client", "key", str(key.id))
    # Again: still 200, nothing more recorded
    assert revoke(site, tokens["client"], tokens["refresh_token"]).status_code == 200
    assert len(revocations(site)) == 1


def test_revocation_answers_200_for_unknown_tokens_and_those_of_other_clients(site: Site) -> None:
    tokens = site.connect()
    other = site.register()
    for token in ("mpr_unknown", "x" * 500, tokens["refresh_token"], tokens["access_token"]):
        assert revoke(site, other, token).status_code == 200
    assert boards(site.mcp(tokens["access_token"])) == ["Plan"]
    assert site.connection().revoked_at is None


def test_revocation_needs_the_client_and_a_token(site: Site) -> None:
    tokens = site.connect(site.register("client_secret_post"))
    client = tokens["client"]
    anonymous = site.anonymous()
    r = anonymous.post(
        "/oauth/revoke",
        data={"token": tokens["refresh_token"], "client_id": client.client_id},
    )
    refused(r, "invalid_client", 401)
    r = anonymous.post(
        "/oauth/revoke",
        data={
            "token": tokens["refresh_token"],
            "client_id": client.client_id,
            "client_secret": "mps_wrong",
        },
    )
    refused(r, "invalid_client", 401)
    refused(
        anonymous.post("/oauth/revoke", data={"client_id": client.client_id}), "invalid_request"
    )
    assert site.connection().revoked_at is None
