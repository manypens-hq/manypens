"""Helpers for multi-user tests in the browser: hold back and release the realtime channel of a tab, read the local
state of a tab."""

import re
import time

from editor_helpers import BoardSetup, wait_synced
from playwright.sync_api import Browser, Page, WebSocketRoute

from conftest import browser_login


class Channel:
    """Sits on the WebSocket connection of a tab. hold() holds back everything the tab sends to the server,
    release() sends it all at once. That produces truly concurrent changes: neither side knows those of the other."""

    def __init__(self, page: Page):
        self.held = False
        self.queue: list = []
        self.server = None
        self.connections = 0
        page.route_web_socket(re.compile(r"/ws/boards/"), self._route)

    def _route(self, ws: WebSocketRoute) -> None:
        server = ws.connect_to_server()
        self.server = server
        self.connections += 1

        def to_server(message) -> None:
            if self.held:
                self.queue.append(message)
            else:
                server.send(message)

        ws.on_message(to_server)

    def hold(self) -> None:
        self.held = True

    def release(self) -> None:
        self.held = False
        queue, self.queue = self.queue, []
        for message in queue:
            self.server.send(message)


def open_routed(browser: Browser, setup: BoardSetup, name: str) -> tuple[Page, Channel]:
    ctx = browser.new_context(viewport={"width": 1280, "height": 800}, device_scale_factor=1)
    page = ctx.new_page()
    browser_login(page, setup.url, setup.emails[name])
    channel = Channel(page)
    page.goto(f"{setup.url}/draw/b/{setup.board_id}")
    wait_synced(page)
    return page, channel


# Only the test build of the web interface has the interfaces for the tests (web/draw/board/testHooks.ts).
NO_TEST_BUILD = "the web interface is not the test build (npm run build:test, which scripts/dev.sh runs)"


def local(page: Page) -> dict[str, dict]:
    """The elements as this tab has them right now (id -> element)."""
    elements = page.evaluate("window.__manypensElements ? window.__manypensElements() : null")
    assert elements is not None, NO_TEST_BUILD
    return {e["id"]: e for e in elements}


def wait_local(page: Page, until, timeout: float = 5.0) -> float:
    """Waits until until(local(page)) holds; returns the waiting time in seconds."""
    start = time.monotonic()
    while True:
        state = local(page)
        if until(state):
            return time.monotonic() - start
        assert time.monotonic() - start < timeout, f"state not reached: {len(state)} elements"
        page.wait_for_timeout(20)
