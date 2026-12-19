"""Shared helpers for the editor tests: create a board, open it in the browser, draw on the canvas, import and
export a file."""

import io
import json
import time
from collections.abc import Callable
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


def eventually[T](
    read: Callable[[], T], check: Callable[[T], bool], timeout: float = 10.0, page: Page | None = None
) -> T:
    """Calls read() until check() holds for its value and returns that value; after the timeout the last value fails.
    For a state that follows an action a moment later, such as a change that reaches the server or another tab. With
    a page, the pause between two reads is one of Playwright, so that the events of the page are handled meanwhile:
    Playwright calls the handlers of a test (a route, the realtime channel held by multi_helpers.Channel) only while
    one of its calls runs."""
    deadline = time.monotonic() + timeout
    while True:
        value = read()
        if check(value):
            return value
        assert time.monotonic() < deadline, f"state not reached within {timeout} s, last: {value!r:.2000}"
        if page is None:
            time.sleep(0.05)
        else:
            page.wait_for_timeout(50)  # the pause between two reads, see above


def wait_count(setup, board_id: str, n: int, timeout: float = 10.0) -> dict:
    """Waits until the board has n elements (read over the realtime channel like a second client)."""
    c = setup.client()
    try:
        return eventually(lambda: read_elements(c, board_id), lambda elements: len(elements) == n, timeout)
    finally:
        c.close()


def wait_elements(setup, until: Callable[[dict], bool], timeout: float = 10.0, page: Page | None = None) -> dict:
    """Reads the elements of the board over the realtime channel like a second client until until(elements) holds;
    returns them."""
    c = setup.client()
    try:
        return eventually(lambda: read_elements(c, setup.board_id), until, timeout, page)
    finally:
        c.close()


# Only the test build of the web interface has the interfaces for the tests (web/draw/board/testHooks.ts).
NO_TEST_BUILD = "the web interface is not the test build (npm run build:test, which scripts/dev.sh runs)"


def local(page: Page) -> dict[str, dict]:
    """The elements as this tab has them right now (id -> element)."""
    elements = page.evaluate("window.__manypensElements ? window.__manypensElements() : null")
    assert elements is not None, NO_TEST_BUILD
    return {e["id"]: e for e in elements}


# Fields the editor fills in when an element it reads does not have them (readElement in web/draw/board/model.ts)
FILLED_IN = {"id", "angle", "groupIds"}


def shows_stored(shown: dict[str, dict], stored: dict[str, dict]) -> bool:
    """Whether a tab shows the elements stored on the server: the same elements with the same fields. A field the
    editor fills in by itself (FILLED_IN, the parts of a style) counts only where it is stored."""
    if shown.keys() != stored.keys():
        return False
    for key, element in stored.items():
        mine = shown[key]
        for field in mine.keys() | element.keys():
            if field == "style":
                if any(mine.get("style", {}).get(k) != v for k, v in (element.get("style") or {}).items()):
                    return False
            elif field in element:
                if mine.get(field) != element[field]:
                    return False
            elif field not in FILLED_IN:
                return False
    return True


def wait_saved(page: Page, setup, timeout: float = 10.0) -> dict:
    """Waits until the server stores what the page shows and returns the stored elements. The editor changes its own
    state in the handler of an input and sends the change from there; once both agree, every change of the page
    has arrived. An input that changes nothing leaves the state of the page as it was, so there is nothing to wait
    for then either. Not for a change that the editor makes only after an answer of the server (an upload, pasting
    images from another board): before it, the page and the server agree as well."""
    c = setup.client()
    try:
        _, stored = eventually(
            lambda: (local(page), read_elements(c, setup.board_id)), lambda s: shows_stored(*s), timeout, page
        )
        return stored
    finally:
        c.close()


def wait_drawn(page: Page) -> None:
    """Waits until the canvas shows the current state: the fonts of the page are loaded and two animation frames have
    passed. The editor draws a change in the next animation frame (schedule in web/draw/board/Editor.tsx); the
    second one makes sure that frame is over."""
    page.evaluate(
        """() => document.fonts.ready.then(() => new Promise((done) =>
            requestAnimationFrame(() => requestAnimationFrame(() => done(true)))))"""
    )


def wait_images(page: Page, board_id: str) -> None:
    """Waits until the canvas shows the images in the view: the editor loads an image once it draws it and draws
    again when it has loaded (web/draw/board/renderer.ts). Every image that lies in the view, at least in part, has to
    be loaded and decoded; then two more frames (wait_drawn)."""
    ids = page.evaluate(
        """() => {
            const measure = window.__manypensMeasure, elements = window.__manypensElements;
            if (!measure || !elements) return null;
            const view = measure.view(), size = measure.size();
            const right = view.x + size.width / view.zoom, bottom = view.y + size.height / view.zoom;
            const inView = (e) => {
                const cx = e.x + e.width / 2, cy = e.y + e.height / 2, a = e.angle || 0;
                const rx = (Math.abs(e.width * Math.cos(a)) + Math.abs(e.height * Math.sin(a))) / 2;
                const ry = (Math.abs(e.width * Math.sin(a)) + Math.abs(e.height * Math.cos(a))) / 2;
                return cx + rx > view.x && cx - rx < right && cy + ry > view.y && cy - ry < bottom;
            };
            return [...new Set(elements().filter((e) => e.type === "image" && inView(e)).map((e) => e.imageId))];
        }"""
    )
    assert ids is not None, NO_TEST_BUILD
    page.wait_for_function(
        """ids => ids.every((id) => performance.getEntriesByType("resource")
            .some((e) => new URL(e.name).pathname.endsWith(`/images/${id}`)))""",
        arg=ids,
    )
    page.evaluate(
        """([board, ids]) => Promise.all(ids.map((id) => {
            const img = new Image();
            img.src = `/api/boards/${board}/images/${id}`;
            return img.decode().catch(() => null);
        }))""",
        [board_id, ids],
    )
    wait_drawn(page)


def wait_animations(page: Page, selector: str) -> None:
    """Waits until the animations of the elements that match selector (and of their children) have finished, such as
    a menu that slides into place when it opens."""
    page.locator(selector).evaluate_all(
        "els => Promise.all(els.flatMap((e) => e.getAnimations({ subtree: true }).map((a) => a.finished)))"
    )


def import_file(page: Page, path: Path) -> None:
    """Through File → Import. Under load (Firefox, full parallel run) the file dialog once did not come because the
    click fell into the menu while it was opening; then the menu is opened once more and clicked again."""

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
            except PlaywrightTimeout:
                if attempt:
                    raise
                page.keyboard.press("Escape")
                continue
            fc.value.set_files(str(path))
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


def drop_files(page: Page, files: list[tuple[str, str, bytes]], check_hint: bool = True) -> None:
    """Drags files (name, type, content) from outside the browser over the page and drops them, as a file manager
    does: dragenter and dragover, then drop, each with the same DataTransfer. With check_hint, the hint of the drop
    must show while the files are over the page."""
    transfer = page.evaluate_handle(
        """(files) => {
            const transfer = new DataTransfer();
            for (const [name, type, text] of files) transfer.items.add(new File([text], name, { type }));
            return transfer;
        }""",
        [[name, kind, content.decode("utf-8", "replace")] for name, kind, content in files],
    )
    for kind in ("dragenter", "dragover"):
        page.dispatch_event("main", kind, {"dataTransfer": transfer})
    if check_hint:
        expect(page.get_by_test_id("board-drop-overlay")).to_be_visible()
    page.dispatch_event("main", "drop", {"dataTransfer": transfer})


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
    rail: bool = True,
) -> Page:
    """grid: the dot grid of the canvas. The application shows it as long as nothing was chosen. The tests that open
    a board through this function compare elements with reference images without a grid and pixels across moves; so
    they open the board like a user who switched the grid off. The grid itself is checked by
    tests/e2e/test_grid.py (grid=True: nothing chosen, so it is on).

    rail: the sidebar folded to its rail, as the person chose it in this browser. From 1280 px the sidebar lies beside
    the board in the form chosen; the points these tests press are measured for the canvas beside the rail. The
    unfolded sidebar beside a board is checked by tests/e2e/test_sidebar.py (rail=False). The choice is kept in
    the browser, so a test that goes on to use the sidebar of other pages opens the board with rail=False."""
    ctx = browser.new_context(viewport=viewport or {"width": 1280, "height": 800}, device_scale_factor=1)
    page = ctx.new_page()
    browser_login(page, setup.url, setup.emails[name])
    if not grid:
        page.evaluate("localStorage.setItem('manypens.grid', 'off')")
    if rail:
        page.evaluate("localStorage.setItem('manypens.sidebar', 'rail')")
    if view is not None:
        page.evaluate("([k, v]) => localStorage.setItem(k, v)", [f"mp-view-{setup.board_id}", json.dumps(view)])
    page.goto(f"{setup.url}/draw/b/{setup.board_id}")
    wait_synced(page)
    return page


def wait_synced(page: Page) -> None:
    """Waits until the board has its first synchronization and the canvas shows it."""
    expect(page.get_by_test_id("board-sync")).to_have_attribute("data-synced", "true", timeout=10000)
    wait_drawn(page)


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
    """Only the canvas: the head of the board, the tool bar, the view controls, the participant list and the pointers of
    others lie above it and are hidden."""
    overlays = "document.querySelectorAll('.board-head, .toolbar, .viewbar, .participants, .pointers')"
    page.evaluate(f"{overlays}.forEach(e => e.style.visibility = 'hidden')")
    try:
        png = page.get_by_test_id("board-canvas").screenshot()
    finally:
        page.evaluate(f"{overlays}.forEach(e => e.style.visibility = '')")
    return np.asarray(PilImage.open(io.BytesIO(png)).convert("RGB")).astype(np.int16)


def by_type(elements: dict[str, dict], kind: str) -> list[dict]:
    return [e for e in elements.values() if e["type"] == kind]
