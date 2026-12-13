"""Shared helpers for the editor tests: create a board, open it in the browser, draw on the canvas, import and
export a file."""

import io
import json
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import numpy as np
from PIL import Image as PilImage
from playwright.sync_api import Browser, Download, Page, expect
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from board_tools import login, read_elements
from conftest import ADMIN_PASSWORD, api_create_accounts, api_create_workspace, browser_login

BOARD_NAME = "Sketch"
ROOT = Path(__file__).resolve().parents[2]
SCHEMA = json.loads((ROOT / "schema" / "manypens-board-v1.json").read_text(encoding="utf-8"))
EXAMPLE = ROOT / "schema" / "examples" / "example-board.json"


def wait_count(setup, board_id: str, n: int, timeout: float = 10.0) -> dict:
    """Waits until the board has n elements (read over the realtime channel like a second client)."""
    deadline = time.monotonic() + timeout
    c = setup.client()
    try:
        while True:
            elements = read_elements(c, board_id)
            if len(elements) == n or time.monotonic() > deadline:
                assert len(elements) == n
                return elements
            time.sleep(0.2)
    finally:
        c.close()


def import_file(page: Page, path: Path) -> None:
    """Through File → Import. Under load (Firefox, full parallel run) the file dialog once did not come because the
    click fell into the menu while it was opening; then the menu is opened once more and clicked again, after that
    the file is put into the file input directly."""

    # The browser hands a file dialog over to the test only while the page has a "filechooser" listener, and
    # switching that on takes a moment. `expect_file_chooser` alone switches it on in the same instant as the click
    # that follows. The listener is therefore registered here, before the menu is opened, and removed at the end.
    def file_dialogs_reach_the_test(_chooser) -> None:
        pass

    page.on("filechooser", file_dialogs_reach_the_test)
    try:
        for attempt in range(2):
            page.get_by_test_id("menu-file").click()
            item = page.get_by_test_id("menu-importJson")
            item.wait_for(state="visible")
            try:
                with page.expect_file_chooser(timeout=15_000) as fc:
                    item.click()
                fc.value.set_files(str(path))
                return
            except PlaywrightTimeout:
                page.keyboard.press("Escape")
                if attempt:
                    # Under load Playwright now and then does not report the file dialog in Firefox although the
                    # menu entry opens the file input of the editor. Then the file is put into that input directly;
                    # the way through the dialog is checked in the other import tests.
                    page.get_by_test_id("json-input").set_input_files(str(path))
                    return
    finally:
        page.remove_listener("filechooser", file_dialogs_reach_the_test)


def export_file(page: Page, tmp_path: Path) -> dict:
    """Exports the board as JSON through the menu and returns the file. Waits for the whole answer of the server to
    the export first, as long as it takes (the time limit of the test applies): a board with many elements on a
    loaded machine can take longer than the 30 s Playwright waits for an event. Then waits for the download, which
    the editor starts as soon as it has the answer."""
    downloads: list[Download] = []

    def on_download(download: Download) -> None:
        downloads.append(download)

    page.on("download", on_download)
    try:
        page.get_by_test_id("menu-file").click()
        with page.expect_request_finished(
            lambda r: r.method == "GET" and urlsplit(r.url).path.endswith("/export"), timeout=0
        ):
            page.get_by_test_id("menu-exportJson").click()
        download = downloads[0] if downloads else page.wait_for_event("download")
    finally:
        page.remove_listener("download", on_download)
    target = tmp_path / download.suggested_filename
    download.save_as(target)
    return json.loads(target.read_text(encoding="utf-8"))


@dataclass
class BoardSetup:
    url: str
    board_id: str
    workspace_id: str
    emails: dict[str, str]

    def client(self, name: str = "Anna"):
        return login(self.url, self.emails[name], ADMIN_PASSWORD)

    def elements(self, name: str = "Anna") -> dict[str, dict]:
        c = self.client(name)
        try:
            return read_elements(c, self.board_id)
        finally:
            c.close()


def create_board(instance, names=("Anna", "Ben"), roles=None) -> BoardSetup:
    """Creates the accounts; the first one owns the workspace "Team A" with the board BOARD_NAME, all others are
    editors (or have the role given in roles)."""
    emails = api_create_accounts(instance, list(names))
    ws = api_create_workspace(
        instance.url, "Team A", emails[names[0]], {emails[n]: (roles or {}).get(n, "editor") for n in names[1:]}
    )
    c = login(instance.url, emails[names[0]], ADMIN_PASSWORD)
    try:

        def csrf():
            return {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}

        board = c.post(f"/api/workspaces/{ws}/boards", json={"name": BOARD_NAME}, headers=csrf()).json()["id"]
    finally:
        c.close()
    return BoardSetup(instance.url, board, ws, emails)


def open_board(
    browser: Browser,
    setup: BoardSetup,
    name: str = "Anna",
    view: dict | None = None,
    viewport: dict | None = None,
    grid: bool = False,
) -> Page:
    """grid: the dot grid of the canvas. The application shows it as long as nothing was chosen. The tests that open
    a board through this function compare elements with reference images without a grid and pixels across moves; so
    they open the board like a user who switched the grid off. The grid itself is checked by
    tests/e2e/test_grid.py (grid=True: nothing chosen, so it is on)."""
    ctx = browser.new_context(viewport=viewport or {"width": 1280, "height": 800}, device_scale_factor=1)
    page = ctx.new_page()
    browser_login(page, setup.url, setup.emails[name])
    if not grid:
        page.evaluate("localStorage.setItem('manypens.grid', 'off')")
    if view is not None:
        page.evaluate("([k, v]) => localStorage.setItem(k, v)", [f"mp-view-{setup.board_id}", json.dumps(view)])
    page.goto(f"{setup.url}/draw/b/{setup.board_id}")
    wait_synced(page)
    return page


def wait_synced(page: Page) -> None:
    expect(page.get_by_test_id("board-sync")).to_have_attribute("data-synced", "true", timeout=10000)
    page.evaluate("document.fonts.ready.then(() => true)")
    page.wait_for_timeout(150)


def canvas_box(page: Page) -> dict:
    return page.get_by_test_id("board-canvas").bounding_box()


def view(page: Page, board_id: str) -> dict:
    return json.loads(page.evaluate("k => localStorage.getItem(k)", f"mp-view-{board_id}") or "null") or {
        "x": 0,
        "y": 0,
        "zoom": 1,
    }


def to_screen(page: Page, board_id: str, bx: float, by: float) -> tuple[float, float]:
    """Board point -> page coordinates (for page.mouse)."""
    v = view(page, board_id)
    box = canvas_box(page)
    return box["x"] + (bx - v["x"]) * v["zoom"], box["y"] + (by - v["y"]) * v["zoom"]


def drag(page: Page, a: tuple[float, float], b: tuple[float, float], steps: int = 8) -> None:
    page.mouse.move(*a)
    page.mouse.down()
    page.mouse.move(*b, steps=steps)
    page.mouse.up()


def tool(page: Page, name: str) -> None:
    page.get_by_test_id(f"tool-{name}").click()


def canvas_pixels(page: Page) -> np.ndarray:
    """Only the canvas: the menu bar, the tool bar, the view controls, the participant list and the pointers of
    others lie above it and are hidden."""
    overlays = "document.querySelectorAll('.menubar, .toolbar, .viewbar, .participants, .pointers')"
    page.evaluate(f"{overlays}.forEach(e => e.style.visibility = 'hidden')")
    try:
        png = page.get_by_test_id("board-canvas").screenshot()
    finally:
        page.evaluate(f"{overlays}.forEach(e => e.style.visibility = '')")
    return np.asarray(PilImage.open(io.BytesIO(png)).convert("RGB")).astype(np.int16)


def by_type(elements: dict[str, dict], kind: str) -> list[dict]:
    return [e for e in elements.values() if e["type"] == kind]
