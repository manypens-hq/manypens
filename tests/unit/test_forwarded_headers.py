"""Behind a reverse proxy: X-Forwarded-For and X-Forwarded-Proto count only from the addresses in trusted_proxies
(none by default), the chain in X-Forwarded-For is read from the right, and the address of the client found that way
is the one the rate limits, the lock after failed sign-ins, and the limit of guests per address count. Over https
forwarded by a trusted proxy the cookies are secure (and the names match on every path that reads them), and the
realtime channel checks the scheme of the origin.

The application runs in the test process (TestClient), each client with an address of its own; the tests with a
real server and nginx are tests/unit/test_serve_forwarded_headers.py and tests/e2e/test_reverse_proxy.py."""

import os
import re
import uuid
from ipaddress import ip_address

import pytest
from fastapi.testclient import TestClient
from pycrdt import Doc, create_sync_message
from sqlalchemy.orm import Session as DbSession
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect
from test_config_order import home, write_toml  # noqa: F401  (fixture)

from manypens.core import security
from manypens.core.config import ConfigError, Settings, load_settings
from manypens.core.db import make_engine
from manypens.core.models import Account
from manypens.core.proxy import ForwardedHeaders, client_address, parse_address, parse_networks
from manypens.draw import boardio, images
from manypens.main import create_app
from nginx_proxy import directive, doc_config, duration_in_seconds, locations, proxy_config, size_in_bytes

PASSWORD = "a-long-password"
EMAIL = "anna@example.test"
PROXY = "10.0.0.1"  # the reverse proxy of the tests
OUTSIDE = "198.51.100.7"  # an address that is no trusted proxy
A, B = "203.0.113.1", "203.0.113.2"  # two clients behind the proxy
HTTPS = {"X-Forwarded-Proto": "https"}


# --- The chain in X-Forwarded-For ------------------------------------------------------------------------------


@pytest.mark.parametrize(("value", "expected"), [
    ("192.0.2.1", "192.0.2.1"),
    (" 192.0.2.1 ", "192.0.2.1"),
    ("192.0.2.1:4711", "192.0.2.1"),
    ("2001:db8::1", "2001:db8::1"),
    ("[2001:db8::1]", "2001:db8::1"),
    ("[2001:db8::1]:4711", "2001:db8::1"),
    ("::ffff:192.0.2.1", "192.0.2.1"),
    ("", None),
    ("unknown", None),
    ("board.example.org", None),
    ("_hidden", None),
    ("192.0.2.1:http", None),
    ("[2001:db8::1", None),
    ("[2001:db8::1]x", None),
    ("192.0.2.300", None),
])
def test_addresses_as_proxies_write_them(value, expected):
    address = parse_address(value)
    assert (str(address) if address else None) == expected


@pytest.mark.parametrize(("trusted", "peer", "forwarded_for", "client"), [
    # one proxy: the entry it wrote is the client
    (["10.0.0.1"], "10.0.0.1", "203.0.113.1", "203.0.113.1"),
    # the client slipped in an address of its own: the proxy appended the real one, which counts
    (["10.0.0.1"], "10.0.0.1", "198.51.100.200, 203.0.113.1", "203.0.113.1"),
    # two proxies (a load balancer before nginx): skipped from the right up to the first untrusted address
    (["10.0.0.0/8"], "10.0.0.1", "203.0.113.1, 10.0.0.2", "203.0.113.1"),
    (["10.0.0.0/8"], "10.0.0.1", "198.51.100.200, 203.0.113.1, 10.0.0.2", "203.0.113.1"),
    # a slipped-in address of a trusted proxy does not help: the walk stops at the client
    (["10.0.0.0/8"], "10.0.0.1", "10.0.0.9, 203.0.113.1", "203.0.113.1"),
    # every address is a trusted proxy: the first one
    (["10.0.0.0/8"], "10.0.0.1", "10.0.0.3, 10.0.0.2", "10.0.0.3"),
    # an entry that is not an address: the address known last (that of a trusted proxy) counts
    (["10.0.0.1"], "10.0.0.1", "garbage", "10.0.0.1"),
    (["10.0.0.1"], "10.0.0.1", "203.0.113.1, garbage", "10.0.0.1"),
    (["10.0.0.0/8"], "10.0.0.1", "garbage, 10.0.0.2", "10.0.0.2"),
    (["10.0.0.0/8"], "10.0.0.1", "203.0.113.1, , 10.0.0.2", "10.0.0.2"),
    (["10.0.0.1"], "10.0.0.1", "", "10.0.0.1"),
    (["10.0.0.1"], "10.0.0.1", "garbage, 203.0.113.1", "203.0.113.1"),
    # IPv6
    (["::1"], "::1", "[2001:db8::7]:4711", "2001:db8::7"),
    (["fd00::/8"], "fd00::1", "2001:db8::7, fd00::2", "2001:db8::7"),
])
def test_the_chain_is_read_from_the_right(trusted, peer, forwarded_for, client):
    found = client_address(ip_address(peer), forwarded_for.split(","), parse_networks(trusted))
    assert str(found) == client


# --- The middleware on its own ---------------------------------------------------------------------------------


def echo(trusted: list[str]) -> ForwardedHeaders:
    """An application that answers with the address and the scheme it sees, behind ForwardedHeaders."""

    async def http(request: Request) -> JSONResponse:
        return JSONResponse({"client": request.client.host, "scheme": request.url.scheme})

    async def ws(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_json({"client": websocket.client.host, "scheme": websocket.url.scheme})
        await websocket.close()

    return ForwardedHeaders(Starlette(routes=[Route("/", http), WebSocketRoute("/ws", ws)]), trusted)


def seen(trusted: list[str], peer: str, headers) -> dict:
    return TestClient(echo(trusted), client=(peer, 4711)).get("/", headers=headers).json()


FORWARDED = {"X-Forwarded-For": A, "X-Forwarded-Proto": "https"}


def test_without_trusted_proxies_nobody_is_believed_not_even_this_machine():
    for peer in ("127.0.0.1", "::1", PROXY):
        assert seen([], peer, FORWARDED) == {"client": peer, "scheme": "http"}


def test_headers_from_an_untrusted_address_are_ignored():
    assert seen(["10.0.0.0/8"], OUTSIDE, FORWARDED) == {"client": OUTSIDE, "scheme": "http"}
    assert seen(["10.0.0.1"], "10.0.0.2", FORWARDED) == {"client": "10.0.0.2", "scheme": "http"}
    # a host name or the test client's name is never trusted
    assert seen(["10.0.0.0/8"], "testclient", FORWARDED) == {"client": "testclient", "scheme": "http"}


def test_headers_from_a_trusted_proxy_count():
    assert seen(["10.0.0.0/8"], PROXY, FORWARDED) == {"client": A, "scheme": "https"}
    assert seen(["::1"], "::1", {"X-Forwarded-For": "2001:db8::7"}) == {"client": "2001:db8::7", "scheme": "http"}
    assert seen(["127.0.0.1"], "::ffff:127.0.0.1", FORWARDED) == {"client": A, "scheme": "https"}
    # without the headers the connection stays as it is
    assert seen([PROXY], PROXY, {}) == {"client": PROXY, "scheme": "http"}


def test_the_realtime_channel_gets_the_client_and_wss():
    client = TestClient(echo([PROXY]), client=(PROXY, 4711))
    with client.websocket_connect("/ws", headers=FORWARDED) as ws:
        assert ws.receive_json() == {"client": A, "scheme": "wss"}
    with TestClient(echo([PROXY]), client=(OUTSIDE, 4711)).websocket_connect("/ws", headers=FORWARDED) as ws:
        assert ws.receive_json() == {"client": OUTSIDE, "scheme": "ws"}


def test_several_header_lines_and_odd_schemes():
    headers = [("X-Forwarded-For", "198.51.100.200"), ("X-Forwarded-For", A)]
    assert seen([PROXY], PROXY, headers)["client"] == A
    assert seen([PROXY], PROXY, {"X-Forwarded-Proto": "HTTPS"})["scheme"] == "https"
    assert seen([PROXY], PROXY, {"X-Forwarded-Proto": "http, https"})["scheme"] == "https"
    for odd in ("ftp", "", "https x"):
        assert seen([PROXY], PROXY, {"X-Forwarded-Proto": odd})["scheme"] == "http"


# --- The setting ------------------------------------------------------------------------------------------------


@pytest.fixture
def secret(home, monkeypatch):  # noqa: F811  (fixture from test_config_order)
    monkeypatch.setenv("MP_SECRET_KEY", "s" * 40)
    return home


def test_trusted_proxies_is_empty_by_default(secret):
    assert load_settings().trusted_proxies == []


def test_trusted_proxies_from_the_environment_separated_by_commas(secret, monkeypatch):
    monkeypatch.setenv("MP_TRUSTED_PROXIES", " 127.0.0.1, 10.0.0.0/8 ,::1,fd00::/8,")
    assert load_settings().trusted_proxies == ["127.0.0.1", "10.0.0.0/8", "::1", "fd00::/8"]
    monkeypatch.setenv("MP_TRUSTED_PROXIES", "")
    assert load_settings().trusted_proxies == []


def test_trusted_proxies_from_manypens_toml(secret):
    write_toml(secret / "data", 'trusted_proxies = ["127.0.0.1", "192.168.0.0/16"]')
    assert load_settings(data_dir=secret / "data").trusted_proxies == ["127.0.0.1", "192.168.0.0/16"]


@pytest.mark.parametrize("entry", ["localhost", "*", "10.0.0.1/8", "10.0.0.0/33", "300.1.1.1", "nginx:80"])
def test_an_invalid_entry_stops_the_start(secret, monkeypatch, entry):
    monkeypatch.setenv("MP_TRUSTED_PROXIES", f"127.0.0.1,{entry}")
    with pytest.raises(ConfigError) as exc:
        load_settings()
    message = str(exc.value)
    assert "trusted_proxies" in message and repr(entry) in message, message
    assert "is not an IP address or network" in message


def test_an_invalid_entry_in_manypens_toml_stops_the_start(secret):
    write_toml(secret / "data", 'trusted_proxies = ["127.0.0.1", 5]')
    with pytest.raises(ConfigError, match="trusted_proxies"):
        load_settings(data_dir=secret / "data")


# --- The application behind a proxy -----------------------------------------------------------------------------


@pytest.fixture
def make_app(clean_db):
    """create_app with these settings (base URL http://testserver unless given) and the account of Anna."""

    def make(**given):
        settings = Settings(**{"database_url": clean_db, "secret_key": os.environ.get("MP_SECRET_KEY", "x" * 32),
                               "base_url": "http://testserver", **given})
        engine = make_engine(clean_db)
        with DbSession(engine) as db, db.begin():
            db.add(Account(email=EMAIL, name="Anna", password_hash=security.hash_password(PASSWORD)))
        engine.dispose()
        return create_app(settings, announce_setup_key=False)

    return make


def mcp_with_invalid_key(client: TestClient, forwarded_for: str | None = None) -> int:
    headers = {"Authorization": "Bearer mp_invalid", "Accept": "application/json, text/event-stream"}
    if forwarded_for is not None:
        headers["X-Forwarded-For"] = forwarded_for
    return client.post("/mcp", json={}, headers=headers).status_code


def test_invalid_keys_are_counted_per_client_behind_the_proxy(make_app):
    app = make_app(trusted_proxies=[PROXY], invalid_key_max=2)
    with TestClient(app, client=(PROXY, 4711)) as proxy:
        assert [mcp_with_invalid_key(proxy, A) for _ in range(3)] == [401, 401, 429]
        assert mcp_with_invalid_key(proxy, B) == 401  # another client behind the same proxy
        assert mcp_with_invalid_key(proxy, f"198.51.100.200, {A}") == 429  # a slipped-in address does not help
        assert mcp_with_invalid_key(proxy) == 401  # the proxy itself is not throttled


@pytest.mark.parametrize("trusted", [[], [PROXY]])
def test_changing_x_forwarded_for_does_not_dodge_the_limit_without_trust(make_app, trusted):
    app = make_app(trusted_proxies=trusted, invalid_key_max=2)
    peer = "127.0.0.1" if not trusted else OUTSIDE
    with TestClient(app, client=(peer, 4711)) as client:
        codes = [mcp_with_invalid_key(client, f"203.0.113.{n}") for n in range(1, 5)]
    assert codes == [401, 401, 429, 429]


def login(client: TestClient, password: str, headers: dict) -> int:
    token = client.get("/api/session").json()["csrfToken"]
    r = client.post("/api/auth/login", json={"email": EMAIL, "password": password},
                    headers={**headers, "X-CSRF-Token": token})
    return r.status_code


def test_the_sign_in_lock_holds_per_client_behind_the_proxy(make_app):
    app = make_app(trusted_proxies=[PROXY], login_max_failures=2)
    with TestClient(app, client=(PROXY, 4711)) as a, TestClient(app, client=(PROXY, 4712)) as b:
        assert [login(a, "wrong-password", {"X-Forwarded-For": A}) for _ in range(2)] == [401, 401]
        assert login(a, PASSWORD, {"X-Forwarded-For": A}) == 429  # locked, even with the right password
        assert login(b, PASSWORD, {"X-Forwarded-For": B}) == 200  # another client is not


def test_the_sign_in_lock_cannot_be_dodged_from_an_untrusted_address(make_app):
    app = make_app(trusted_proxies=[PROXY], login_max_failures=2)
    with TestClient(app, client=(OUTSIDE, 4711)) as c:
        assert login(c, "wrong-password", {"X-Forwarded-For": A}) == 401
        assert login(c, "wrong-password", {"X-Forwarded-For": B}) == 401
        assert login(c, PASSWORD, {"X-Forwarded-For": "203.0.113.99"}) == 429


def owner_with_board(app) -> tuple[TestClient, str]:
    anna = TestClient(app)
    anna.__enter__()
    assert login(anna, PASSWORD, {}) == 200
    csrf = {"X-CSRF-Token": anna.get("/api/session").json()["csrfToken"]}
    ws = anna.post("/api/workspaces", json={"name": "Team"}, headers=csrf).json()["id"]
    board = anna.post(f"/api/workspaces/{ws}/boards", json={"name": "Flow"}, headers=csrf).json()["id"]
    return anna, board


def read_link(anna: TestClient, board: str) -> dict:
    csrf = {"X-CSRF-Token": anna.get("/api/session").json()["csrfToken"]}
    r = anna.post(f"/api/boards/{board}/read-links", headers=csrf)
    assert r.status_code == 201, r.text
    return r.json()


def guest_groups(app) -> set[str]:
    return {c.state.identity.group for room in app.state.hub.rooms.values() for c in room.clients
            if c.state.identity.guest}


def test_the_guest_limit_counts_per_client_behind_the_proxy(make_app):
    """Guests of a read link count per address (presence.GUEST_MAX_PER_ADDRESS): behind the proxy per client, from
    an untrusted address per connection address."""
    app = make_app(trusted_proxies=[PROXY])
    anna, board = owner_with_board(app)
    link = read_link(anna, board)
    guests = []
    try:
        for peer, forwarded_for in ((PROXY, A), (PROXY, B), (OUTSIDE, A)):
            guest = TestClient(app, client=(peer, 4711))
            headers = {"X-Forwarded-For": forwarded_for}
            token = guest.get("/api/session", headers=headers).json()["csrfToken"]
            r = guest.post("/api/read-links/open", json={"token": link["token"]},
                           headers={**headers, "X-CSRF-Token": token})
            assert r.status_code == 200, r.text
            conn = guest.websocket_connect(f"/ws/boards/{board}",
                                           headers={**headers, "origin": "http://testserver"})
            conn.__enter__()
            conn.receive_bytes()  # the state of the board: the connection has joined
            guests.append(conn)
        assert guest_groups(app) == {f"link:{link['id']}:{address}" for address in (A, B, OUTSIDE)}
    finally:
        for conn in guests:
            conn.__exit__(None, None, None)
        anna.__exit__(None, None, None)


def test_the_guest_limit_counts_an_ipv6_client_per_64_network(make_app):
    """The limit of guests per address counts as the other limits per address do (ratelimit.client_key): an IPv6
    client by its /64 network, an IPv4 address also when it comes IPv4-mapped, and behind a trusted proxy the address
    it forwarded."""
    app = make_app(trusted_proxies=[PROXY])
    anna, board = owner_with_board(app)
    link = read_link(anna, board)
    clients = (
        ("2001:db8:1:2::10", None),
        ("2001:db8:1:2:aaaa:bbbb:cccc:20", None),  # the same /64 network
        (PROXY, "2001:db8:1:2::99"),  # the same network again, forwarded by the trusted proxy
        ("2001:db8:1:3::10", None),  # another /64 network
        ("192.0.2.7", None),
        ("::ffff:192.0.2.7", None),  # the same IPv4 address, IPv4-mapped
    )
    guests = []
    try:
        for peer, forwarded_for in clients:
            guest = TestClient(app, client=(peer, 4711))
            headers = {} if forwarded_for is None else {"X-Forwarded-For": forwarded_for}
            token = guest.get("/api/session", headers=headers).json()["csrfToken"]
            r = guest.post("/api/read-links/open", json={"token": link["token"]},
                           headers={**headers, "X-CSRF-Token": token})
            assert r.status_code == 200, r.text
            conn = guest.websocket_connect(f"/ws/boards/{board}",
                                           headers={**headers, "origin": "http://testserver"})
            conn.__enter__()
            conn.receive_bytes()  # the state of the board: the connection has joined
            guests.append(conn)
        groups = [c.state.identity.group for room in app.state.hub.rooms.values() for c in room.clients
                  if c.state.identity.guest]
        prefix = f"link:{link['id']}:"
        assert sorted(groups) == sorted([prefix + "2001:db8:1:2::/64"] * 3 + [prefix + "2001:db8:1:3::/64"]
                                        + [prefix + "192.0.2.7"] * 2)
    finally:
        for conn in guests:
            conn.__exit__(None, None, None)
        anna.__exit__(None, None, None)


# --- Secure cookies over https forwarded by a trusted proxy -----------------------------------------------------


def set_cookies(response) -> dict[str, str]:
    """name -> the whole Set-Cookie line."""
    lines = [v for k, v in response.headers.multi_items() if k.lower() == "set-cookie"]
    return {line.split("=", 1)[0]: line for line in lines}


def cookie_value(line: str) -> str:
    return line.split("=", 1)[1].split(";", 1)[0]


def https_login(client: TestClient, headers: dict) -> str:
    """Signs in over https through the proxy; the cookies are sent by hand (the test client sends secure cookies
    only over https, and its requests are http, as the proxy's are). Returns the session cookie."""
    r = client.get("/api/session", headers=headers)
    csrf = set_cookies(r)["__Host-mp_csrf"]
    assert "Secure" in csrf and "HttpOnly" in csrf, csrf
    r = client.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD},
                    headers={**headers, "X-CSRF-Token": r.json()["csrfToken"],
                             "Cookie": f"__Host-mp_csrf={cookie_value(csrf)}"})
    assert r.status_code == 200, r.text
    session = set_cookies(r)["__Host-mp_session"]
    assert "Secure" in session and "HttpOnly" in session and "SameSite=lax" in session, session
    return cookie_value(session)


def test_cookies_are_secure_over_https_through_a_trusted_proxy(make_app):
    app = make_app(trusted_proxies=[PROXY])  # base URL http://testserver
    via_https = {**HTTPS, "X-Forwarded-For": A}
    with TestClient(app, client=(PROXY, 4711), cookies=None) as proxy:
        token = https_login(proxy, via_https)
        cookie = {"Cookie": f"__Host-mp_session={token}"}
        assert proxy.get("/api/session", headers={**via_https, **cookie}).json()["account"]["email"] == EMAIL
        # the realtime channel reads the same cookie
        csrf = {"X-CSRF-Token": proxy.get("/api/session", headers={**via_https, **cookie}).json()["csrfToken"]}
        ws = proxy.post("/api/workspaces", json={"name": "Team"}, headers={**via_https, **cookie, **csrf}).json()
        board = proxy.post(f"/api/workspaces/{ws['id']}/boards", json={"name": "Flow"},
                           headers={**via_https, **cookie, **csrf}).json()["id"]
        with proxy.websocket_connect(f"/ws/boards/{board}",
                                     headers={**via_https, **cookie, "origin": "https://testserver"}) as conn:
            conn.send_bytes(create_sync_message(Doc()))
            assert conn.receive_bytes()  # open as a member
    # Plain http through the same proxy, and https claimed from an untrusted address: no secure cookies
    for peer, headers in ((PROXY, {"X-Forwarded-Proto": "http"}), (OUTSIDE, HTTPS)):
        with TestClient(app, client=(peer, 4711)) as client:
            cookies = set_cookies(client.get("/api/session", headers=headers))
            assert list(cookies) == ["mp_csrf"] and "Secure" not in cookies["mp_csrf"]


def test_read_link_cookies_are_secure_over_https_through_a_trusted_proxy(make_app):
    app = make_app(trusted_proxies=[PROXY])
    anna, board = owner_with_board(app)
    link = read_link(anna, board)
    try:
        with TestClient(app, client=(PROXY, 4711)) as guest:
            r = guest.get("/api/session", headers=HTTPS)
            csrf = cookie_value(set_cookies(r)["__Host-mp_csrf"])
            r = guest.post("/api/read-links/open", json={"token": link["token"]},
                           headers={**HTTPS, "X-CSRF-Token": r.json()["csrfToken"],
                                    "Cookie": f"__Host-mp_csrf={csrf}"})
            assert r.status_code == 200, r.text
            cookies = set_cookies(r)
            names = {f"__Host-mp_read_{board.replace('-', '')}", "__Host-mp_guest"}
            assert set(cookies) == names and all("Secure" in cookies[n] for n in names), cookies
            sent = "; ".join(f"{n}={cookie_value(cookies[n])}" for n in names)
            with guest.websocket_connect(f"/ws/boards/{board}",
                                         headers={**HTTPS, "Cookie": sent, "origin": "https://testserver"}) as conn:
                assert conn.receive_bytes()  # open as a guest
    finally:
        anna.__exit__(None, None, None)


def test_the_request_limit_counts_sessions_over_https_through_a_trusted_proxy(make_app):
    app = make_app(trusted_proxies=[PROXY], api_rate_limit=3)
    with TestClient(app, client=(PROXY, 4711)) as proxy:
        token = https_login(proxy, HTTPS)
        headers = {**HTTPS, "Cookie": f"__Host-mp_session={token}"}
        codes = [proxy.get("/api/workspaces", headers=headers).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]


# --- The origin of the realtime channel -------------------------------------------------------------------------


def channel_opens(client: TestClient, board: str, origin: str, headers: dict, host: str = "board.example.test") -> bool:
    """Whether the realtime channel opens for a page of this origin. The connection goes to `host` (the test client
    would send Host: testserver otherwise), so the check of the origin against Host is reached as well."""
    try:
        with client.websocket_connect(f"/ws/boards/{board}",
                                      headers={**headers, "host": host, "origin": origin}) as conn:
            conn.receive_bytes()
            return True
    except WebSocketDisconnect as exc:
        assert exc.code == 4403
        return False


def test_an_http_origin_is_rejected_under_an_https_base_url(make_app):
    """The page has to come from the address of the server, scheme included: a page sent over plain http (which
    anyone on the way can change) does not get the realtime channel of an https installation."""
    app = make_app(base_url="https://board.example.test")
    with TestClient(app, base_url="http://board.example.test") as client:
        r = client.get("/api/session")
        csrf = cookie_value(set_cookies(r)["__Host-mp_csrf"])
        r = client.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD},
                        headers={"X-CSRF-Token": r.json()["csrfToken"], "Cookie": f"__Host-mp_csrf={csrf}"})
        cookie = {"Cookie": f"__Host-mp_session={cookie_value(set_cookies(r)['__Host-mp_session'])}"}
        token = {"X-CSRF-Token": client.get("/api/session", headers=cookie).json()["csrfToken"]}
        ws = client.post("/api/workspaces", json={"name": "Team"}, headers={**cookie, **token}).json()["id"]
        board = client.post(f"/api/workspaces/{ws}/boards", json={"name": "Flow"},
                            headers={**cookie, **token}).json()["id"]
        assert channel_opens(client, board, "https://board.example.test", cookie)
        assert channel_opens(client, board, "https://board.example.test:443", cookie)
        assert not channel_opens(client, board, "http://board.example.test", cookie)
        assert not channel_opens(client, board, "https://board.example.test:8443", cookie)
        assert not channel_opens(client, board, "https://evil.example", cookie)


def test_the_origin_behind_a_trusted_proxy(make_app):
    """Behind a proxy that forwards https the page comes from https://<Host>; http, another host, or another port
    is rejected."""
    app = make_app(trusted_proxies=[PROXY], base_url="https://board.example.test")
    with TestClient(app, client=(PROXY, 4711), base_url="http://board.example.test") as proxy:
        token = https_login(proxy, HTTPS)
        cookie = {**HTTPS, "Cookie": f"__Host-mp_session={token}"}
        csrf = {"X-CSRF-Token": proxy.get("/api/session", headers=cookie).json()["csrfToken"]}
        ws = proxy.post("/api/workspaces", json={"name": "Team"}, headers={**cookie, **csrf}).json()["id"]
        board = proxy.post(f"/api/workspaces/{ws}/boards", json={"name": "Flow"},
                           headers={**cookie, **csrf}).json()["id"]
        assert channel_opens(proxy, board, "https://board.example.test", cookie)
        assert not channel_opens(proxy, board, "http://board.example.test", cookie)
        assert not channel_opens(proxy, board, "https://board.example.test:8443", cookie)


def test_the_origin_with_the_scheme_forwarded_by_a_trusted_proxy(make_app):
    """Under an http base URL behind a proxy that forwards https, the page comes from https://<Host>: the scheme of
    the origin is the one the proxy forwarded."""
    app = make_app(trusted_proxies=[PROXY], base_url="http://board.example.test")
    with TestClient(app, client=(PROXY, 4711), base_url="http://board.example.test") as proxy:
        token = https_login(proxy, HTTPS)
        cookie = {**HTTPS, "Cookie": f"__Host-mp_session={token}"}
        csrf = {"X-CSRF-Token": proxy.get("/api/session", headers=cookie).json()["csrfToken"]}
        ws = proxy.post("/api/workspaces", json={"name": "Team"}, headers={**cookie, **csrf}).json()["id"]
        board = proxy.post(f"/api/workspaces/{ws}/boards", json={"name": "Flow"},
                           headers={**cookie, **csrf}).json()["id"]
        assert channel_opens(proxy, board, "https://board.example.test", cookie)
        assert not channel_opens(proxy, board, "https://board.example.test:8443", cookie)
        assert not channel_opens(proxy, board, "https://evil.example", cookie)


# --- Deleting cookies -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("way", ["https base URL", "https through a trusted proxy"])
def test_secure_cookies_are_deleted_as_secure_cookies(make_app, way):
    """A browser ignores the deletion of a __Host- cookie without Secure: the CSRF cookie after signing in and the
    session cookie after signing out would stay."""
    if way == "https base URL":
        app, headers = make_app(base_url="https://board.example.test"), {}
    else:
        app, headers = make_app(trusted_proxies=[PROXY]), HTTPS
    with TestClient(app, client=(PROXY, 4711)) as client:
        r = client.get("/api/session", headers=headers)
        csrf = cookie_value(set_cookies(r)["__Host-mp_csrf"])
        r = client.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD},
                        headers={**headers, "X-CSRF-Token": r.json()["csrfToken"],
                                 "Cookie": f"__Host-mp_csrf={csrf}"})
        assert r.status_code == 200, r.text
        deleted = set_cookies(r)["__Host-mp_csrf"]
        session = f"__Host-mp_session={cookie_value(set_cookies(r)['__Host-mp_session'])}"
        token = client.get("/api/session", headers={**headers, "Cookie": session}).json()["csrfToken"]
        r = client.post("/api/auth/logout", headers={**headers, "Cookie": session, "X-CSRF-Token": token})
        assert r.status_code == 200, r.text
        logged_out = set_cookies(r)["__Host-mp_session"]
    for line in (deleted, logged_out):
        attributes = [a.strip().lower() for a in line.split(";")]
        assert "max-age=0" in attributes and "secure" in attributes and "path=/" in attributes, line


# --- The warning at startup -------------------------------------------------------------------------------------


@pytest.mark.parametrize(("trusted", "base_url", "warns"), [
    (["127.0.0.1"], "http://board.example.test", True),
    (["127.0.0.1"], "http://127.0.0.1:8100", True),
    (["127.0.0.1"], "https://board.example.test", False),
    ([], "http://127.0.0.1:8100", False),
])
def test_trusted_proxies_without_an_https_base_url_are_warned_about(trusted, base_url, warns):
    from manypens.cli import proxy_warning

    settings = Settings(database_url="sqlite:///unused.sqlite3", secret_key="s" * 40, base_url=base_url,
                        trusted_proxies=trusted)
    warning = proxy_warning(settings)
    assert (warning is not None) == warns
    if warns:
        assert base_url in warning and "https" in warning


# --- The example in docs/reverse-proxy.md -----------------------------------------------------------------------


def test_the_nginx_example_fits_the_application():
    """What the application needs from its proxy is in the example of the documentation; the end-to-end test
    (tests/e2e/test_reverse_proxy.py) runs nginx with it."""
    config = doc_config()
    body = re.search(r"^\s*client_max_body_size (\S+);", config, re.M)
    assert body and size_in_bytes(body.group(1)) >= max(boardio.MAX_IMPORT_BYTES, images.MAX_BYTES) * 1.01
    found = locations(config)
    assert set(found) == {"/", "/ws/", "/mcp", BOARD_FILES}, found
    for path, block in found.items():
        for header in ("Host $http_host", "X-Forwarded-For $remote_addr", "X-Forwarded-Proto $scheme"):
            assert f"proxy_set_header {header};" in block, (path, header)
        assert "proxy_pass http://127.0.0.1:8100;" in block and "proxy_http_version 1.1;" in block
    assert "proxy_set_header Upgrade $http_upgrade;" in found["/ws/"]
    assert "proxy_set_header Connection $connection_upgrade;" in found["/ws/"]
    assert "proxy_buffering off;" in found["/mcp"]



def test_the_nginx_example_passes_the_addresses_and_headers_of_oauth_on():
    """MCP clients that connect with OAuth read the metadata under /.well-known/ and use the endpoints under /oauth/;
    in the example they reach ManyPens through the location "/" like every page (nginx takes a matching regular
    expression first, otherwise the longest prefix). No directive drops or replaces the header Authorization of a
    request or WWW-Authenticate of an answer."""
    config = doc_config()
    found = locations(config)
    for path in ("/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource",
                 "/.well-known/oauth-authorization-server", "/oauth/authorize", "/oauth/token", "/oauth/register",
                 "/oauth/revoke", "/oauth/consent/x"):
        regex = [p for p in found if p.startswith("~ ") and re.search(p.removeprefix("~ "), path)]
        prefixes = [p for p in found if not p.startswith("~") and path.startswith(p)]
        chosen = regex[0] if regex else max(prefixes, key=len)
        assert chosen == "/", (path, chosen)
    for dropping in ("proxy_hide_header", "proxy_set_header Authorization", "proxy_pass_request_headers",
                     "add_header WWW-Authenticate", "more_clear_headers"):
        assert dropping.lower() not in config.lower(), dropping

# The location of the example for the import and the export of a board (a regular expression)
BOARD_FILES = "~ ^/api/(boards/[^/]+/(import|export)|workspaces/[^/]+/boards/import)$"
# Longest time a single import may take at the default limits of the application (measured: 641 s for a document
# part of 25 MB of freehand points); the proxy waits longer than that for the answer.
LONGEST_FILE_REQUEST_S = 15 * 60


def test_the_nginx_example_waits_for_imports_and_exports():
    """nginx answers 504 after 60 s without an answer from the server unless proxy_read_timeout says otherwise; a large
    import or export takes minutes. The location of the example covers exactly the routes of import and export."""
    found = locations(doc_config())
    block = found[BOARD_FILES]
    for name in ("proxy_read_timeout", "proxy_send_timeout"):
        assert duration_in_seconds(directive(block, name) or "0") >= LONGEST_FILE_REQUEST_S, name
    pattern = re.compile(BOARD_FILES.removeprefix("~ "))
    routes = {r.path for r in boardio.router.routes}
    file_routes = {"/api/boards/{board_id}/import", "/api/boards/{board_id}/export",
                   "/api/workspaces/{workspace_id}/boards/import"}
    assert file_routes <= routes
    some = str(uuid.uuid4())
    for route in routes:
        path = route.replace("{board_id}", some).replace("{workspace_id}", some)
        assert bool(pattern.fullmatch(path)) == (route in file_routes), route
    for other in (f"/api/boards/{some}/images", f"/api/workspaces/{some}/boards", f"/api/boards/{some}/import/x",
                  "/api/boards//import"):
        assert not pattern.fullmatch(other), other


def test_the_generated_configuration_keeps_what_the_channels_need(tmp_path):
    """The configuration the end-to-end test runs (the example with only addresses and ports replaced) keeps the
    WebSocket upgrade and a long timeout for the realtime channel (a quiet board would otherwise be cut off after
    nginx's default of 60 s), and no buffering and a long timeout for MCP (a PNG may wait 60 s for a renderer)."""
    found = locations(proxy_config(18100, 18101, tmp_path))
    ws, mcp = found["/ws/"], found["/mcp"]
    assert directive(ws, "proxy_set_header Upgrade") == "$http_upgrade"
    assert directive(ws, "proxy_set_header Connection") == "$connection_upgrade"
    assert directive(ws, "proxy_pass") == "http://127.0.0.1:18100"
    for name in ("proxy_read_timeout", "proxy_send_timeout"):
        assert duration_in_seconds(directive(ws, name) or "0") >= 3600, name
    assert directive(mcp, "proxy_buffering") == "off"
    assert directive(mcp, "proxy_cache") == "off"
    assert duration_in_seconds(directive(mcp, "proxy_read_timeout") or "0") >= 120


def test_the_settings_example_is_valid(secret):  # noqa: F811
    from nginx_proxy import DOC

    example = re.search(r"^```toml\n(.*?)^```", DOC.read_text(encoding="utf-8"), re.S | re.M).group(1)
    write_toml(secret / "data", example)
    settings = load_settings(data_dir=secret / "data")
    assert settings.trusted_proxies == ["127.0.0.1"]
    assert settings.base_url == "https://board.example.org"
