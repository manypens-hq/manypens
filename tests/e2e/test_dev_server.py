"""The development server of the web interface (`npm run dev` in web/): it serves the shell from its source, with
the modules of Vite, and passes the API, the realtime channel, and the bundles of the tools on to the application on
MP_DEV_PORT. A board opens there: the shell signs in, loads the built bundle of the whiteboard through the server,
and the board synchronizes over the realtime channel.
"""

import dataclasses
import json
import os
import signal
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pytest
from editor_helpers import create_board, open_board
from playwright.sync_api import expect

from board_tools import write_elements
from conftest import _free_port

pytestmark = pytest.mark.e2e
ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "web"
EXAMPLE = json.loads((ROOT / "schema" / "examples" / "example-board.json").read_text())
RECTANGLE = next(e for e in EXAMPLE["elements"] if e["type"] == "rectangle")


@pytest.fixture
def dev_server(fresh_instance, tmp_path) -> Iterator[str]:
    """`npm run dev` on a free port, in front of the application of `fresh_instance`."""
    port = _free_port()
    log = tmp_path / "vite.log"
    env = {**os.environ, "MP_DEV_PORT": str(urlparse(fresh_instance.url).port)}
    command = ["npm", "run", "dev", "--", "--host", "127.0.0.1", "--port", str(port), "--strictPort"]
    with log.open("w") as out:
        # A process group of its own: npm starts Vite as a child, and both end with the test
        proc = subprocess.Popen(command, cwd=WEB, env=env, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 30
        while True:
            assert proc.poll() is None, log.read_text()
            try:
                if httpx.get(url, timeout=2).status_code == 200:
                    break
            except httpx.TransportError:
                pass
            assert time.monotonic() < deadline, log.read_text()
            time.sleep(0.2)
        yield url
    finally:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=10)


def test_npm_run_dev_starts_and_opens_a_board(browser, fresh_instance, dev_server):
    # The page comes from the development server: the shell from its source, with the client of Vite
    page_source = httpx.get(dev_server).text
    assert '<script type="module" src="/@vite/client"></script>' in page_source
    # The API answers through it, from the application
    assert [t["name"] for t in httpx.get(f"{dev_server}/api/tools").json()["tools"]] == ["draw", "projects"]

    setup = create_board(fresh_instance, ("Anna",))
    c = setup.client()
    try:
        write_elements(c, setup.board_id, [RECTANGLE])
    finally:
        c.close()
    bundles: list[str] = []
    page = open_board(browser, dataclasses.replace(setup, url=dev_server))
    page.on("request", lambda r: bundles.append(r.url) if "/assets/tools/" in r.url else None)
    page.reload()
    # Signed in, the board synchronized over the realtime channel and shows the element of the server
    expect(page.get_by_test_id("board-sync")).to_have_attribute("data-synced", "true", timeout=10000)
    assert page.url == f"{dev_server}/draw/b/{setup.board_id}"
    page.wait_for_function("id => window.__manypensElements?.()?.some((e) => e.id === id)", arg=RECTANGLE["id"])
    # The whiteboard is the bundle the application serves, loaded through the development server (which adds a query
    # to the address of a module it imports)
    assert any(url.split("?")[0] == f"{dev_server}/assets/tools/draw/draw.js" for url in bundles), bundles
    page.context.close()
