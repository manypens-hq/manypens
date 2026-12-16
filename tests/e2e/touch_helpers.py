"""Fingers and pens for the browser tests, through the DevTools protocol of Chromium: Playwright
itself taps with one finger only and has no pen. Firefox offers neither, so the tests that use these
helpers run in Chromium."""

import json

from editor_helpers import BoardSetup, wait_synced
from playwright.sync_api import Browser, Page

from conftest import browser_login

Point = tuple[float, float]

# A phone in portrait and a tablet; both with touch, so that the browser reports pointerType "touch"
# for fingers
PHONE = {
    "viewport": {"width": 412, "height": 839},
    "device_scale_factor": 1,
    "is_mobile": True,
    "has_touch": True,
}
TABLET = {
    "viewport": {"width": 1024, "height": 768},
    "device_scale_factor": 1,
    "is_mobile": True,
    "has_touch": True,
}


def open_touch_board(
    browser: Browser, setup: BoardSetup, device: dict, view: dict | None = None, tool: str | None = "select"
) -> Page:
    """Opens the board of `setup` on an emulated device with touch, without the dot grid, at `view`
    if given. An editor on a touch screen starts with the hand; on a device with touch `tool` is
    then chosen on the toolbar: selection, unless the test asks for another tool or for the one the
    board opens with (None)."""
    page = browser.new_context(**device).new_page()
    browser_login(page, setup.url, setup.emails["Anna"])
    page.evaluate("localStorage.setItem('manypens.grid', 'off')")
    if view is not None:
        page.evaluate(
            "([k, v]) => localStorage.setItem(k, v)",
            [f"mp-view-{setup.board_id}", json.dumps(view)],
        )
    page.goto(f"{setup.url}/draw/b/{setup.board_id}")
    wait_synced(page)
    if tool is not None and device.get("has_touch"):
        page.get_by_test_id(f"tool-{tool}").tap()
    return page


def shown_view(page: Page) -> dict:
    """The view the editor shows right now (the stored one follows a moment later)."""
    return page.evaluate("() => window.__manypensMeasure.view()")


class Fingers:
    """Touches on the page in page coordinates. Every call sends the complete list of fingers on the
    screen, as the protocol wants it: a finger that is no longer in the list has been lifted."""

    def __init__(self, page: Page):
        self.page = page
        self.cdp = page.context.new_cdp_session(page)

    def touch(self, kind: str, points: list[Point]) -> None:
        touch_points = [
            {"x": x, "y": y, "id": i, "radiusX": 8, "radiusY": 8, "force": 0.5} for i, (x, y) in enumerate(points)
        ]
        self.cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": touch_points})

    def path(self, frames: list[list[Point]], end: str = "touchEnd") -> None:
        """One gesture: the fingers of the first frame land, move through the frames, and leave (or
        are cancelled by the system with end="touchCancel")."""
        self.touch("touchStart", frames[0])
        for frame in frames[1:]:
            self.touch("touchMove", frame)
            self.page.wait_for_timeout(16)  # one frame of the screen between two movements, as with a real finger
        self.touch(end, [])

    def drag(self, a: Point, b: Point, steps: int = 10, end: str = "touchEnd") -> None:
        self.path([[lerp(a, b, k / steps)] for k in range(steps + 1)], end)

    def tap(self, p: Point) -> None:
        self.path([[p]])

    def two(self, a0: Point, b0: Point, a1: Point, b1: Point, steps: int = 12) -> None:
        """Two fingers: the first lands, then the second, both move from (a0, b0) to (a1, b1), both
        leave."""
        self.touch("touchStart", [a0])
        self.page.wait_for_timeout(30)  # a hand never puts two fingers down in the same instant
        self.path([[lerp(a0, a1, k / steps), lerp(b0, b1, k / steps)] for k in range(steps + 1)])


def lerp(a: Point, b: Point, t: float) -> Point:
    return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t


class Pen:
    """A pen on the page: presses with a pressure, moves, and lifts, reported as pointerType
    "pen"."""

    def __init__(self, page: Page):
        self.page = page
        self.cdp = page.context.new_cdp_session(page)

    def send(self, kind: str, p: Point, force: float, buttons: int) -> None:
        self.cdp.send(
            "Input.dispatchMouseEvent",
            {
                "type": kind,
                "x": p[0],
                "y": p[1],
                "pointerType": "pen",
                "button": "left",
                "buttons": buttons,
                "clickCount": 1,
                "force": force,
            },
        )

    def down(self, p: Point, force: float = 0.5) -> None:
        self.send("mousePressed", p, force, 1)

    def move(self, p: Point, force: float = 0.5) -> None:
        self.send("mouseMoved", p, force, 1)
        self.page.wait_for_timeout(16)

    def up(self, p: Point) -> None:
        self.send("mouseReleased", p, 0, 0)

    def stroke(self, points: list[Point], pressures: list[float] | None = None) -> None:
        pressures = pressures or [0.5] * len(points)
        self.down(points[0], pressures[0])
        for p, f in zip(points[1:], pressures[1:], strict=True):
            self.move(p, f)
        self.up(points[-1])
