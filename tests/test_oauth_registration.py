"""Registration of OAuth clients (RFC 7591, manypens.core.oauth): open to anyone, but only with the
redirect URIs of the setting oauth_redirect_uris, limited per address and in the number of clients
nobody connected, and clients nobody uses are removed (manypens.core.cleanup)."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import timedelta

import pytest
from oauth_site import REDIRECT, Client, Site, open_site, site_factory
from sqlalchemy import select, update

from manypens.core import oauth, security
from manypens.core.cleanup import remove_unused_oauth
from manypens.core.models import ApiKey, OAuthClient, utcnow


@pytest.fixture
def site(clean_db: str) -> Iterator[Site]:
    with open_site(clean_db) as site:
        yield site


@pytest.fixture
def site_with(clean_db: str) -> Iterator[Callable[..., Site]]:
    yield from site_factory(clean_db)


def body(**metadata: object) -> dict[str, object]:
    return {"redirect_uris": [REDIRECT], "client_name": "Notes app", **metadata}


def clients(site: Site) -> list[OAuthClient]:
    with site.db() as db:
        return list(db.scalars(select(OAuthClient)).all())


def test_a_public_client_registers_and_gets_no_secret(site: Site) -> None:
    r = site.anonymous().post(
        "/oauth/register", json=body(token_endpoint_auth_method="none", grant_types=None)
    )
    assert r.status_code == 201, r.text
    assert r.headers["cache-control"] == "no-store"
    data = r.json()
    assert data["client_id"].startswith("mpc_")
    assert len(data["client_id"]) == 26
    assert data["client_name"] == "Notes app"
    assert data["redirect_uris"] == [REDIRECT]
    assert data["token_endpoint_auth_method"] == "none"
    assert data["grant_types"] == ["authorization_code", "refresh_token"]
    assert data["response_types"] == ["code"]
    assert data["scope"] == "mcp"
    assert isinstance(data["client_id_issued_at"], int)
    assert "client_secret" not in data
    (client,) = clients(site)
    assert client.client_id == data["client_id"]
    assert client.secret_hash is None
    assert client.connected_at is None


@pytest.mark.parametrize("method", ["client_secret_post", "client_secret_basic", None])
def test_a_confidential_client_gets_its_secret_once_and_only_its_hash_is_stored(
    site: Site, method: str | None
) -> None:
    metadata = body() if method is None else body(token_endpoint_auth_method=method)
    r = site.anonymous().post("/oauth/register", json=metadata)
    assert r.status_code == 201, r.text
    data = r.json()
    # Without a method the client authenticates with HTTP Basic (RFC 7591, 2)
    assert data["token_endpoint_auth_method"] == (method or "client_secret_basic")
    secret = data["client_secret"]
    assert secret.startswith("mps_")
    assert len(secret) == 4 + 43
    assert data["client_secret_expires_at"] == 0
    (client,) = clients(site)
    assert client.secret_hash == security.sha256_hex(secret)
    assert secret not in json.dumps(
        {"name": client.name, "uris": client.redirect_uris, "id": client.client_id}
    )


def test_loopback_redirect_uris_are_allowed_with_any_port(site: Site) -> None:
    uris = ["http://127.0.0.1:53682/callback", "http://127.0.0.1/callback"]
    r = site.anonymous().post(
        "/oauth/register", json=body(redirect_uris=uris, token_endpoint_auth_method="none")
    )
    assert r.status_code == 201, r.text
    assert r.json()["redirect_uris"] == uris


@pytest.mark.parametrize(
    "uris",
    [
        ["https://evil.example/callback"],
        [REDIRECT, "https://evil.example/callback"],
        [REDIRECT + "/more"],
        [REDIRECT + "?x=1"],
        ["https://client.example.test/callbac"],
        [REDIRECT + "#fragment"],
        ["http://client.example.test/callback"],  # http only on a loopback host
        ["http://localhost/callback"],  # a loopback host the setting does not name
        ["http://127.0.0.1:53682/other"],
        ["http://user@127.0.0.1:53682/callback"],
        ["https://user@client.example.test/callback"],
        ["cursor://anysphere.cursor-retrieval/oauth/callback"],
        ["javascript:alert(1)"],
        [],
        [REDIRECT] * 11,
        "https://client.example.test/callback",
        [7],
    ],
)
def test_only_the_redirect_uris_of_the_setting_can_be_registered(site: Site, uris: object) -> None:
    r = site.anonymous().post("/oauth/register", json=body(redirect_uris=uris))
    assert r.status_code == 400, r.text
    assert r.json()["error"] == "invalid_redirect_uri"
    assert clients(site) == []


@pytest.mark.parametrize(
    ("metadata", "error"),
    [
        ({"token_endpoint_auth_method": "private_key_jwt"}, "invalid_client_metadata"),
        ({"grant_types": ["implicit"]}, "invalid_client_metadata"),
        ({"grant_types": ["refresh_token"]}, "invalid_client_metadata"),
        ({"grant_types": ["client_credentials", "authorization_code"]}, "invalid_client_metadata"),
        ({"grant_types": "authorization_code"}, "invalid_client_metadata"),
        ({"response_types": ["token"]}, "invalid_client_metadata"),
        ({"response_types": ["code", "token"]}, "invalid_client_metadata"),
        ({"client_name": "Notes\napp"}, "invalid_client_metadata"),
        ({"client_name": "Notes‮app"}, "invalid_client_metadata"),
        ({"client_name": "x" * 101}, "invalid_client_metadata"),
        ({"client_name": ["Notes"]}, "invalid_client_metadata"),
        ({"scope": 5}, "invalid_client_metadata"),
    ],
)
def test_metadata_this_server_cannot_serve_is_refused(
    site: Site, metadata: dict[str, object], error: str
) -> None:
    r = site.anonymous().post("/oauth/register", json=body(**metadata))
    assert r.status_code == 400, r.text
    assert r.json()["error"] == error
    assert r.headers["cache-control"] == "no-store"
    assert clients(site) == []


@pytest.mark.parametrize(
    "name",
    [
        name
        for mark in ("\u2028", "\u2029")
        for name in (f"{mark}Notes app", f"Notes{mark}app", f"Notes app{mark}")
    ],
)
def test_a_name_with_a_line_or_paragraph_separator_is_refused(site: Site, name: str) -> None:
    r = site.anonymous().post("/oauth/register", json=body(client_name=name))
    assert r.status_code == 400, r.text
    assert r.json()["error"] == "invalid_client_metadata"
    assert "separators of lines or paragraphs" in r.json()["error_description"]
    assert clients(site) == []


# Every mark that changes the direction of text (Unicode bidi controls), written out here: each one
# missing from the check of the server fails its own case.
DIRECTION_MARKS = "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"


@pytest.mark.parametrize("mark", list(DIRECTION_MARKS))
def test_a_name_with_a_mark_of_the_text_direction_is_refused(site: Site, mark: str) -> None:
    for name in (f"{mark}Notes app", f"Notes{mark}app", f"Notes app{mark}"):
        r = site.anonymous().post("/oauth/register", json=body(client_name=name))
        assert r.status_code == 400, (mark, name)
    assert clients(site) == []


def test_joiners_in_a_name_are_kept(site: Site) -> None:
    """The zero-width joiner and non-joiner belong to the spelling of some scripts and emoji."""
    for name in ("Notes\u200dapp", "Notes\u200capp", "\U0001f469\u200d\U0001f4bb Notes"):
        r = site.anonymous().post("/oauth/register", json=body(client_name=name))
        assert r.status_code == 201, r.text
        assert r.json()["client_name"] == name


def test_a_body_that_is_not_a_small_json_object_is_refused(site: Site) -> None:
    client = site.anonymous()
    for content, content_type in (
        ("redirect_uris=x", "application/x-www-form-urlencoded"),
        ("{not json", "application/json"),
        ("[1, 2]", "application/json"),
        ("[" * 8000 + "]" * 8000, "application/json"),  # deeper than the parser goes
    ):
        r = client.post("/oauth/register", content=content, headers={"Content-Type": content_type})
        assert r.status_code == 400, (content[:20], r.status_code)
        assert r.json()["error"] == "invalid_client_metadata"
    big = body(client_uri="https://a.example/" + "x" * (16 * 1024))
    r = client.post("/oauth/register", json=big)
    assert r.status_code == 413
    assert clients(site) == []


def test_fields_the_server_does_not_use_are_ignored_and_a_name_is_found(site: Site) -> None:
    r = site.anonymous().post(
        "/oauth/register",
        json={
            "redirect_uris": [REDIRECT],
            "logo_uri": "https://evil.example/logo.png",
            "client_uri": "https://evil.example",
            "contacts": ["a@evil.example"],
            "software_id": "x",
        },
    )
    assert r.status_code == 201, r.text
    data = r.json()
    # Without a name, the host of the redirect URI is the name
    assert data["client_name"] == "client.example.test"
    assert "logo_uri" not in data
    assert "client_uri" not in data


def test_registrations_are_limited_per_address(site_with: Callable[..., Site]) -> None:
    site = site_with(oauth_register_max=2)
    first, second = site.anonymous("203.0.113.1"), site.anonymous("203.0.113.2")
    for _ in range(2):
        assert first.post("/oauth/register", json=body()).status_code == 201
    r = first.post("/oauth/register", json=body())
    assert r.status_code == 429
    assert r.json()["error"] == "rate_limited"
    assert int(r.headers["retry-after"]) > 0
    # Refused registrations count as well; another address is not affected
    assert first.post("/oauth/register", json={}).status_code == 429
    assert second.post("/oauth/register", json=body()).status_code == 201
    assert len(clients(site)) == 3


def test_registrations_stop_at_the_number_of_clients_nobody_connected(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oauth, "MAX_UNUSED_CLIENTS", 2)
    used = site.register()
    site.connect(used)
    for _ in range(2):
        site.register()
    r = site.anonymous().post("/oauth/register", json=body())
    assert r.status_code == 429
    assert r.json()["error"] == "too_many_clients"
    assert len(clients(site)) == 3
    # Once the cleanup removed the clients nobody connected, there is room again
    removed = remove_unused_oauth(site.app.state.sessionmaker, utcnow() + timedelta(hours=25))
    assert removed["api_oauth_clients"] == 2
    assert site.anonymous().post("/oauth/register", json=body()).status_code == 201


def age(site: Site, client: Client, **values: object) -> None:
    with site.db() as db, db.begin():
        db.execute(
            update(OAuthClient).where(OAuthClient.client_id == client.client_id).values(**values)
        )


def test_the_cleanup_removes_only_the_clients_nobody_uses(site: Site) -> None:
    now = utcnow()
    long_ago = now - timedelta(days=200)
    fresh, never = site.register(), site.register()
    active, expired, revoked, recent = (site.register() for _ in range(4))
    for client in (active, expired, revoked, recent):
        site.connect(client)
    age(site, fresh, created_at=now - timedelta(hours=23))
    age(site, never, created_at=now - timedelta(hours=25))
    for client in (active, expired, revoked):
        age(
            site,
            client,
            created_at=long_ago,
            connected_at=long_ago,
            last_used_at=now - timedelta(days=91),
        )
    age(
        site,
        recent,
        created_at=long_ago,
        connected_at=long_ago,
        last_used_at=now - timedelta(days=89),
    )
    # Only `active` keeps an active connection
    ids = {c.client_id: c for c in (active, expired, revoked, recent)}
    with site.db() as db, db.begin():
        for key in db.scalars(select(ApiKey).where(ApiKey.resource.is_not(None))).all():
            client = db.get(OAuthClient, key.client_id)
            assert client is not None
            if ids[client.client_id] is expired:
                key.expires_at = now - timedelta(seconds=1)
            elif ids[client.client_id] in (revoked, recent):
                key.revoked_at = now - timedelta(days=95)
    removed = remove_unused_oauth(site.app.state.sessionmaker, now)
    assert removed["api_oauth_clients"] == 3
    left = {c.client_id for c in clients(site)}
    assert left == {fresh.client_id, active.client_id, recent.client_id}
    # The connections of removed clients stay in the list of keys, without their client
    orphans = [k for k in site.connections() if k.client_id is None]
    assert len(orphans) == 2
    assert all(k.revoked_at is not None or k.expires_at <= now for k in orphans)
