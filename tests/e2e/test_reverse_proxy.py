"""ManyPens behind nginx, configured exactly as docs/reverse-proxy.md says (tests/nginx_proxy.py takes the
configuration from there): the realtime channel between two browsers, an MCP call, an image upload close to its
limit, and an import and an export that take longer than nginx's default timeout of 60 s all work through the proxy,
and ManyPens sees the address of each client instead of that of the proxy. An MCP client connects with OAuth through
the proxy under an https address: the metadata, the registration, the exchange of tokens, and /mcp with the access
token, with the headers of OAuth passed on unchanged.

The instance runs as `manypens serve` with trusted_proxies = 127.0.0.1 (nginx connects from there) and base_url =
the address of nginx; for OAuth, a second instance behind nginx with TLS (a certificate of an authority of the test
for localhost) has base_url = https://localhost:<port>. Every request of the tests goes through nginx. Runs in the
section "proxy" of scripts/test.sh (marker "proxy"), in Chromium only; it needs nginx (tests/nginx_proxy.py says where
it comes from)."""

import base64
import hashlib
import io
import json
import os
import re
import secrets
import socket
import ssl
import time
import uuid
from collections.abc import Iterator
from urllib.parse import parse_qs, urlsplit

import httpx
import numpy as np
import pytest
from editor_helpers import BoardSetup, by_type, create_board, drag, open_board, to_screen, tool
from multi_helpers import local, wait_local
from PIL import Image as PilImage
from playwright.sync_api import Browser, expect

from conftest import (
    MANYPENS_COMMAND,
    Instance,
    _free_port,
    create_database,
    drop_database,
    start_serve,
    stop_serve,
)
from manypens.draw import boardio
from manypens.draw.images import MAX_BYTES
from manypens.draw.limits import limits
from mcp_client import Agent
from nginx_proxy import Nginx, NginxMissing
from smtp_test_server import CertificateAuthority

pytestmark = pytest.mark.proxy

INVALID_KEY_MAX = 3
# Addresses of the test clients: the tests send from them, and nginx sees each as a client of its own; the browsers
# and nginx itself use 127.0.0.1. On Linux every address of 127.0.0.0/8 is on the loopback interface; macOS has only
# those that were added to it (require_client_addresses).
CLIENT_A, CLIENT_B = "127.0.0.2", "127.0.0.3"


@pytest.fixture(scope="module")
def behind_nginx(tmp_path_factory) -> Iterator[tuple[Instance, Nginx]]:
    tmp = tmp_path_factory.mktemp("proxy")
    app_port, proxy_port = _free_port(), _free_port()
    proxy_url = f"http://127.0.0.1:{proxy_port}"
    db_url = create_database()
    env = {
        **os.environ,
        "MP_DATA_DIR": str(tmp / "data"),
        "MP_DATABASE_URL": db_url,
        "MP_BASE_URL": proxy_url,
        "MP_TRUSTED_PROXIES": "127.0.0.1",
        "MP_INVALID_KEY_MAX": str(INVALID_KEY_MAX),
    }
    env.pop("MP_HOST", None)
    env.pop("MP_PORT", None)
    log = tmp / "serve.log"
    assert MANYPENS_COMMAND.exists()
    proc, _ = start_serve(["--port", str(app_port)], env, log, app_port)
    try:
        text = log.read_text()
        assert proc.poll() is None, text[-3000:]
        key = re.search(r"Setup key \(one-time, for the first admin account\): (\S+)", text)
        assert key, text[-3000:]
        try:
            nginx = Nginx(app_port, proxy_port)
        except NginxMissing as exc:
            pytest.fail(str(exc))
        with nginx:
            yield Instance(url=proxy_url, database_url=db_url, setup_key=key.group(1), log=log), nginx
    finally:
        stop_serve(proc)
        drop_database(db_url)


@pytest.fixture(scope="module")
def board(behind_nginx) -> BoardSetup:
    instance, _ = behind_nginx
    return create_board(instance)


def key_for(setup: BoardSetup) -> str:
    c = setup.client("Anna")
    try:
        r = c.post(
            f"/api/workspaces/{setup.workspace_id}/keys",
            json={"name": "Planner", "role": "editor", "expiresInDays": 1},
            headers={"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]},
        )
        r.raise_for_status()
        return r.json()["key"]
    finally:
        c.close()


def test_the_example_is_what_runs(behind_nginx):
    """The proxy of these tests runs the block of the documentation (only addresses and ports replaced)."""
    _, nginx = behind_nginx
    conf = (nginx.dir / "nginx.conf").read_text()
    for directive in (
        "proxy_set_header Upgrade $http_upgrade;",
        "proxy_buffering off;",
        "client_max_body_size",
        "proxy_set_header X-Forwarded-For $remote_addr;",
    ):
        assert directive in conf


def test_realtime_between_two_browsers(browser: Browser, board):
    anna = open_board(browser, board, "Anna")
    ben = open_board(browser, board, "Ben")
    try:
        tool(anna, "rectangle")
        drag(anna, to_screen(anna, board.board_id, 200, 150), to_screen(anna, board.board_id, 320, 230))
        wait_local(anna, lambda els: len(by_type(els, "rectangle")) == 1)
        wait_local(ben, lambda els: len(by_type(els, "rectangle")) == 1, timeout=5.0)
        assert local(ben) == local(anna)
    finally:
        anna.context.close()
        ben.context.close()


def noise_png(side: int) -> bytes:
    """A PNG of random pixels, stored without compression: its size is about 3 * side² bytes, and it stays that
    large when ManyPens encodes it again."""
    pixels = np.random.default_rng(8).integers(0, 256, (side, side, 3), dtype=np.uint8)
    out = io.BytesIO()
    PilImage.fromarray(pixels, "RGB").save(out, "PNG", compress_level=0)
    return out.getvalue()


def test_image_upload_close_to_the_limit(browser: Browser, behind_nginx, board):
    """nginx accepts only 1 MB per request unless client_max_body_size says otherwise."""
    _, nginx = behind_nginx
    data = noise_png(1815)
    assert 0.98 * MAX_BYTES < len(data) <= MAX_BYTES
    anna = open_board(browser, board, "Anna")
    try:
        before = len(by_type(local(anna), "image"))
        tool(anna, "image")
        anna.get_by_test_id("image-input").set_input_files(
            files=[{"name": "large.png", "mimeType": "image/png", "buffer": data}]
        )
        wait_local(anna, lambda els: len(by_type(els, "image")) == before + 1, timeout=60.0)
        expect(anna.get_by_test_id("editor-message")).to_have_count(0)
    finally:
        anna.context.close()
    assert len(by_type(board.elements(), "image")) == before + 1
    assert re.search(r'"POST /api/boards/[^/]+/images HTTP/1\.1" 201', nginx.access_log), nginx.access_log[-2000:]


def test_mcp_call(board):
    agent = Agent(board.url, key_for(board))
    result = agent.call("draw_list_boards")
    assert not result.is_error, result
    assert board.board_id in str(result.structured_content)


def invalid_key(url: str, source: str, forwarded_for: str | None = None) -> httpx.Response:
    """A request to /mcp with an invalid access key, sent from the address `source`."""
    headers = {"Authorization": "Bearer mp_invalid", "Accept": "application/json, text/event-stream"}
    if forwarded_for:
        headers["X-Forwarded-For"] = forwarded_for
    with httpx.Client(transport=httpx.HTTPTransport(local_address=source), timeout=10) as client:
        return client.post(f"{url}/mcp", json={}, headers=headers)


def require_client_addresses() -> None:
    """Fails with the way out when this machine cannot send from the addresses of the test clients: Linux answers
    on every address of 127.0.0.0/8, macOS only on those its loopback interface carries, which is 127.0.0.1 unless
    more are added."""
    missing = {}
    for address in (CLIENT_A, CLIENT_B):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind((address, 0))
            except OSError as exc:
                missing[address] = exc.strerror
    if missing:
        cannot = " and ".join(f"{address} ({reason})" for address, reason in missing.items())
        commands = "".join(f"    sudo ifconfig lo0 alias {address} up\n" for address in missing)
        pytest.fail(
            f"This test sends requests from {CLIENT_A} and {CLIENT_B}, and this machine cannot send from {cannot}. "
            "On macOS, add the missing addresses to the loopback interface (they stay until the next restart):\n"
            f"{commands}",
            pytrace=False,
        )


def test_the_application_sees_the_address_of_each_client(behind_nginx, board):
    """The limit on requests with invalid access keys counts per address of the client: one client is throttled,
    another one behind the same proxy is not, and a client cannot shake off its limit by sending X-Forwarded-For
    itself (nginx replaces the header). The access log of ManyPens names the clients."""
    require_client_addresses()
    instance, _ = behind_nginx
    url = instance.url
    for _ in range(INVALID_KEY_MAX):
        assert invalid_key(url, CLIENT_A).status_code == 401
    assert invalid_key(url, CLIENT_A).status_code == 429
    assert invalid_key(url, CLIENT_A, forwarded_for="203.0.113.50").status_code == 429
    assert invalid_key(url, CLIENT_B).status_code == 401
    agent = Agent(board.url, key_for(board))  # the browsers and agents on 127.0.0.1 are not affected
    assert not agent.call("draw_list_boards").is_error
    log = instance.log.read_text(errors="replace")
    assert re.search(rf'{re.escape(CLIENT_A)}:\d+ - "POST /mcp HTTP/1\.1" 429', log), log[-3000:]
    assert re.search(rf'{re.escape(CLIENT_B)}:\d+ - "POST /mcp HTTP/1\.1" 401', log), log[-3000:]
    assert "203.0.113.50" not in log


def test_a_large_import_and_its_export_go_through(behind_nginx, board):
    """nginx waits for the answer of an import as large as the format allows (the server answers once the file is
    checked, here after more than a minute) and of its export; nginx's default would end both with 504 after 60 s."""
    _, nginx = behind_nginx
    n = limits().elements
    style = {
        "strokeColor": "#1e1e1e",
        "fill": {"color": None, "pattern": "hachure"},
        "strokeWidth": 2,
        "strokeStyle": "solid",
        "opacity": 1,
    }
    doc = {
        "format": boardio.FORMAT,
        "name": "Large",
        "elements": [
            {
                "id": str(uuid.uuid4()),
                "type": "rectangle",
                "x": i % 200 * 150,
                "y": i // 200 * 150,
                "width": 120,
                "height": 80,
                "angle": 0,
                "z": i + 1,
                "groupIds": [],
                "seed": i + 1,
                "style": style,
            }
            for i in range(n)
        ],
    }
    c = board.client("Anna")
    try:
        started = time.monotonic()
        r = c.post(
            f"/api/workspaces/{board.workspace_id}/boards/import",
            content=json.dumps(doc),
            timeout=1800,
            headers={"X-CSRF-Token": c.get("/api/session").json()["csrfToken"], "Content-Type": "application/json"},
        )
        took = time.monotonic() - started
        assert r.status_code == 201, (r.status_code, r.text[:300], took)
        started = time.monotonic()
        exported = c.get(f"/api/boards/{r.json()['id']}/export", timeout=1800)
        assert exported.status_code == 200, (exported.status_code, exported.text[:300])
        assert len(exported.json()["elements"]) == n
        print(f"through nginx: import {took:.0f} s, export {time.monotonic() - started:.0f} s")
    finally:
        c.close()
    assert re.search(r'"POST /api/workspaces/[^/]+/boards/import HTTP/1\.1" 201', nginx.access_log)


# --- OAuth through the proxy, under an https address ----------------------------------------------------------------

# Where the MCP client of these tests returns to; it never has to be reached, the answer is read from the API.
REDIRECT = "https://app.example.test/callback"
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture(scope="module")
def behind_nginx_with_tls(tmp_path_factory) -> Iterator[tuple[Instance, Nginx, ssl.SSLContext]]:
    """ManyPens behind nginx with TLS, with base_url = the https address of nginx: OAuth is on. Also the context that
    trusts the certificate authority of the test, and nothing else."""
    tmp = tmp_path_factory.mktemp("proxy-tls")
    authority = CertificateAuthority(tmp / "tls")
    app_port, proxy_port = _free_port(), _free_port()
    public = f"https://localhost:{proxy_port}"
    db_url = create_database()
    env = {
        **os.environ,
        "MP_DATA_DIR": str(tmp / "data"),
        "MP_DATABASE_URL": db_url,
        "MP_BASE_URL": public,
        "MP_TRUSTED_PROXIES": "127.0.0.1",
        "MP_OAUTH_REDIRECT_URIS": REDIRECT,
    }
    env.pop("MP_HOST", None)
    env.pop("MP_PORT", None)
    log = tmp / "serve.log"
    proc, _ = start_serve(["--port", str(app_port)], env, log, app_port)
    try:
        text = log.read_text()
        assert proc.poll() is None, text[-3000:]
        key = re.search(r"Setup key \(one-time, for the first admin account\): (\S+)", text)
        assert key, text[-3000:]
        try:
            nginx = Nginx(app_port, proxy_port, authority.cert_file, authority.key_file)
        except NginxMissing as exc:
            pytest.fail(str(exc))
        with nginx:
            assert nginx.url == public
            context = ssl.create_default_context(cafile=authority.ca_file)
            yield Instance(url=public, database_url=db_url, setup_key=key.group(1), log=log), nginx, context
    finally:
        stop_serve(proc)
        drop_database(db_url)


def public_client(url: str, context: ssl.SSLContext) -> httpx.Client:
    """A client of the public address: it trusts the authority of the test and takes no proxy or certificates from
    the environment."""
    return httpx.Client(base_url=url, verify=context, trust_env=False, timeout=30)


def csrf(client: httpx.Client) -> dict[str, str]:
    return {"X-CSRF-Token": client.get("/api/session").json()["csrfToken"]}


def test_the_example_with_tls_is_what_runs(behind_nginx_with_tls):
    """Only the listen directive differs from the example: TLS with the certificate, as certbot sets it up."""
    _, nginx, _ = behind_nginx_with_tls
    conf = (nginx.dir / "nginx.conf").read_text()
    assert re.search(rf"listen 127\.0\.0\.1:{nginx.port} ssl;", conf)
    assert "ssl_certificate " in conf and "ssl_certificate_key " in conf
    for directive in ("proxy_set_header X-Forwarded-Proto $scheme;", "proxy_buffering off;"):
        assert directive in conf


def test_an_mcp_client_connects_with_oauth_through_the_proxy(behind_nginx_with_tls):
    instance, nginx, context = behind_nginx_with_tls
    public = instance.url
    calls = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "draw_list_boards", "arguments": {}}}
    with public_client(public, context) as client:
        # Without a token: 401, and the header that leads the client to the metadata arrives as the application sent
        # it (compared with the answer of the application itself, without the proxy)
        r = client.post("/mcp", json=calls, headers=MCP_HEADERS)
        assert r.status_code == 401
        challenge = f'Bearer resource_metadata="{public}/.well-known/oauth-protected-resource/mcp", scope="mcp"'
        assert r.headers.get_list("www-authenticate") == [challenge]
        direct = httpx.post(
            f"http://127.0.0.1:{nginx.app_port}/mcp",
            json=calls,
            trust_env=False,
            headers={**MCP_HEADERS, "Host": f"localhost:{nginx.port}"},
        )
        assert direct.status_code == 401
        assert direct.headers.get_list("www-authenticate") == [challenge]

        # Both metadata documents, with the public https address in every address
        resource = client.get("/.well-known/oauth-protected-resource/mcp")
        assert resource.status_code == 200, resource.text
        assert resource.json()["resource"] == f"{public}/mcp"
        assert resource.json()["authorization_servers"] == [public]
        metadata = client.get("/.well-known/oauth-authorization-server")
        assert metadata.status_code == 200, metadata.text
        server = metadata.json()
        assert server["issuer"] == public
        for name in ("authorization_endpoint", "token_endpoint", "registration_endpoint", "revocation_endpoint"):
            assert server[name].startswith(f"{public}/oauth/"), (name, server[name])

        # The client registers itself
        r = client.post(
            server["registration_endpoint"],
            json={
                "client_name": "Proxy client",
                "redirect_uris": [REDIRECT],
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"],
            },
        )
        assert r.status_code == 201, r.text
        client_id = r.json()["client_id"]

        # A person signs in (the first administrator, here through the API), with a workspace and a board
        session = client.get("/api/session").json()
        assert session["setupRequired"]
        r = client.post(
            "/api/setup",
            headers=csrf(client),
            json={
                "setupKey": instance.setup_key,
                "email": "admin@example.test",
                "name": "Ada Admin",
                "password": "a-long-password-for-ada",
            },
        )
        assert r.status_code == 200, r.text
        r = client.post("/api/workspaces", json={"name": "Team"}, headers=csrf(client))
        assert r.status_code in (200, 201), r.text
        workspace = r.json()["id"]
        r = client.post(f"/api/workspaces/{workspace}/boards", json={"name": "Plan"}, headers=csrf(client))
        assert r.status_code in (200, 201), r.text

        # The authorization request in the browser of that person, and the approval on the consent page (its API)
        verifier = secrets.token_urlsafe(48)
        challenge_s256 = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        state = secrets.token_urlsafe(12)
        r = client.get(
            server["authorization_endpoint"],
            follow_redirects=False,
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": REDIRECT,
                "state": state,
                "code_challenge": challenge_s256,
                "code_challenge_method": "S256",
                "scope": "mcp",
                "resource": f"{public}/mcp",
            },
        )
        assert r.status_code == 303, r.text
        consent = r.headers["location"]
        assert consent.startswith(f"{public}/oauth/consent/"), consent
        # The cookie that binds the request to this browser, as under https
        assert "__Host-mp_oauth" in client.cookies
        handle = consent.rsplit("/", 1)[1]
        r = client.post(
            f"/api/oauth/requests/{handle}/approve",
            json={"workspaceId": workspace, "role": "editor"},
            headers=csrf(client),
        )
        assert r.status_code == 200, r.text
        answer = r.json()["redirect"]
        assert answer.startswith(f"{REDIRECT}?"), answer
        query = {k: v[0] for k, v in parse_qs(urlsplit(answer).query).items()}
        assert query["state"] == state
        assert query["iss"] == public

    # The client exchanges the code and calls MCP with the access token, without the cookies of the person
    with public_client(public, context) as app:
        r = app.post(
            server["token_endpoint"],
            data={
                "grant_type": "authorization_code",
                "code": query["code"],
                "redirect_uri": REDIRECT,
                "client_id": client_id,
                "code_verifier": verifier,
                "resource": f"{public}/mcp",
            },
        )
        assert r.status_code == 200, r.text
        assert r.headers["cache-control"] == "no-store"
        tokens = r.json()
        assert tokens["token_type"] == "Bearer"
        r = app.post("/mcp", json=calls, headers={**MCP_HEADERS, "Authorization": f"Bearer {tokens['access_token']}"})
        assert r.status_code == 200, r.text
        assert "Plan" in r.text
        # A new pair for the refresh token, and the revocation of the connection
        r = app.post(
            server["token_endpoint"],
            data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client_id},
        )
        assert r.status_code == 200, r.text
        renewed = r.json()
        r = app.post(server["revocation_endpoint"], data={"token": renewed["refresh_token"], "client_id": client_id})
        assert r.status_code == 200, r.text
        r = app.post("/mcp", json=calls, headers={**MCP_HEADERS, "Authorization": f"Bearer {renewed['access_token']}"})
        assert r.status_code == 401
        assert r.headers["www-authenticate"] == f'{challenge}, error="invalid_token"'

    # Every request went through nginx
    for line in (
        '"GET /.well-known/oauth-protected-resource/mcp HTTP/1.1" 200',
        '"GET /.well-known/oauth-authorization-server HTTP/1.1" 200',
        '"POST /oauth/register HTTP/1.1" 201',
        '"POST /oauth/token HTTP/1.1" 200',
        '"POST /oauth/revoke HTTP/1.1" 200',
        '"POST /mcp HTTP/1.1" 200',
    ):
        assert line in nginx.access_log, (line, nginx.access_log[-3000:])
