"""ManyPens behind nginx, configured exactly as docs/reverse-proxy.md says (tests/nginx_proxy.py takes the
configuration from there): the realtime channel between two browsers, an MCP call, an image upload close to its
limit, and an import and an export that take longer than nginx's default timeout of 60 s all work through the proxy,
and ManyPens sees the address of each client instead of that of the proxy.

The instance runs as `manypens serve` with trusted_proxies = 127.0.0.1 (nginx connects from there) and base_url =
the address of nginx. Every request of the tests goes through nginx. Runs in the section "proxy" of scripts/test.sh
(marker "proxy"), in Chromium only; it needs nginx (tests/nginx_proxy.py says where it comes from)."""

import io
import json
import os
import re
import socket
import time
import uuid
from collections.abc import Iterator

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

pytestmark = pytest.mark.proxy

INVALID_KEY_MAX = 3
# Addresses of the test clients: any address of 127.0.0.0/8 reaches 127.0.0.1, and nginx sees each as its own
# client; the browsers and nginx itself use 127.0.0.1.
CLIENT_A, CLIENT_B = "127.0.0.2", "127.0.0.3"


@pytest.fixture(scope="module")
def behind_nginx(tmp_path_factory) -> Iterator[tuple[Instance, Nginx]]:
    tmp = tmp_path_factory.mktemp("proxy")
    app_port, proxy_port = _free_port(), _free_port()
    proxy_url = f"http://127.0.0.1:{proxy_port}"
    db_url = create_database()
    env = {**os.environ, "MP_DATA_DIR": str(tmp / "data"), "MP_DATABASE_URL": db_url, "MP_BASE_URL": proxy_url,
           "MP_TRUSTED_PROXIES": "127.0.0.1", "MP_INVALID_KEY_MAX": str(INVALID_KEY_MAX)}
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
        r = c.post(f"/api/workspaces/{setup.workspace_id}/keys",
                   json={"name": "Planner", "role": "editor", "expiresInDays": 1},
                   headers={"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]})
        r.raise_for_status()
        return r.json()["key"]
    finally:
        c.close()


def test_the_example_is_what_runs(behind_nginx):
    """The proxy of these tests runs the block of the documentation (only addresses and ports replaced)."""
    _, nginx = behind_nginx
    conf = (nginx.dir / "nginx.conf").read_text()
    for directive in ("proxy_set_header Upgrade $http_upgrade;", "proxy_buffering off;", "client_max_body_size",
                      "proxy_set_header X-Forwarded-For $remote_addr;"):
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
            files=[{"name": "large.png", "mimeType": "image/png", "buffer": data}])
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
            f"{commands}", pytrace=False)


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
    style = {"strokeColor": "#1e1e1e", "fill": {"color": None, "pattern": "hachure"}, "strokeWidth": 2,
             "strokeStyle": "solid", "opacity": 1}
    doc = {"format": boardio.FORMAT, "name": "Large", "elements": [
        {"id": str(uuid.uuid4()), "type": "rectangle", "x": i % 200 * 150, "y": i // 200 * 150, "width": 120,
         "height": 80, "angle": 0, "z": i + 1, "groupIds": [], "seed": i + 1, "style": style} for i in range(n)]}
    c = board.client("Anna")
    try:
        started = time.monotonic()
        r = c.post(f"/api/workspaces/{board.workspace_id}/boards/import", content=json.dumps(doc), timeout=1800,
                   headers={"X-CSRF-Token": c.get("/api/session").json()["csrfToken"],
                            "Content-Type": "application/json"})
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
