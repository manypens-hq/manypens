"""The picture of a board at the top of the README (docs/images/manypens-draw-board.png), made by this module: an agent
draws a flow chart over MCP, then a person adds a note, a hand-drawn circle around it, and an arrow in the browser,
and the window is taken as a PNG in the light theme at twice the pixels of the screen.

The test makes the picture and checks that it has the size of the one in the repository. With MP_WRITE_README_IMAGE=1
it writes the picture there instead, after a change to the look of a board:

    MP_WRITE_README_IMAGE=1 MP_TEST_BROWSERS=chromium scripts/test.sh e2e -- tests/e2e/test_readme_image.py

The pixels depend on the fonts and the version of the browser, and the colours of the agent and of the workspace on
their IDs, which are new in every run: so the pixels are not compared.
"""

import io
import math
import os
from pathlib import Path

import pytest
from editor_helpers import drag, to_screen, tool, wait_drawn
from PIL import Image
from playwright.sync_api import Browser, Page, expect

from conftest import (
    ADMIN_PASSWORD,
    Instance,
    api_client,
    api_create_accounts,
    api_create_workspace,
    browser_login,
)
from mcp_client import Agent, text_of

# Chromium only: the picture shows the browser most people use
pytestmark = [pytest.mark.e2e, pytest.mark.only_browser("chromium")]

IMAGE = Path(__file__).resolve().parents[2] / "docs" / "images" / "manypens-draw-board.png"
# The window in CSS pixels; the PNG has twice as many in each direction
WINDOW = {"width": 1280, "height": 720}
SCALE = 2
# The most a picture of this kind takes in the repository and on every page that shows the README
MAX_BYTES = 400_000

BLUE, GREEN, YELLOW = "#a5d8ff", "#b2f2bb", "#ffec99"


def filled(color: str) -> dict:
    return {"fill": {"color": color, "pattern": "solid"}}


# The flow chart of the agent, in board units. The board opens at the origin at 100 %: the canvas beside the sidebar
# shows about 1040 by 720 units, under the head of the board from about 100 down and right of the zoom controls.
FLOW_CHART = [
    {"type": "text", "x": 40, "y": 200, "text": "Order flow", "fontSize": 28},
    {
        "id": "received",
        "type": "rectangle",
        "x": 40,
        "y": 270,
        "width": 180,
        "height": 80,
        "label": "Order received",
        "style": filled(BLUE),
    },
    {"id": "paid", "type": "diamond", "x": 300, "y": 250, "width": 140, "height": 120, "label": "Paid?"},
    {
        "id": "ship",
        "type": "rectangle",
        "x": 520,
        "y": 270,
        "width": 180,
        "height": 80,
        "label": "Pack and ship",
        "style": filled(GREEN),
    },
    {"id": "done", "type": "ellipse", "x": 790, "y": 270, "width": 150, "height": 80, "label": "Done"},
    {
        "id": "reminder",
        "type": "rectangle",
        "x": 290,
        "y": 470,
        "width": 160,
        "height": 80,
        "label": "Send reminder",
        "style": filled(YELLOW),
    },
    {"type": "arrow", "startBinding": {"elementId": "received"}, "endBinding": {"elementId": "paid"}},
    {"type": "arrow", "startBinding": {"elementId": "paid"}, "endBinding": {"elementId": "ship"}, "label": "yes"},
    {"type": "arrow", "startBinding": {"elementId": "ship"}, "endBinding": {"elementId": "done"}},
    {"type": "arrow", "startBinding": {"elementId": "paid"}, "endBinding": {"elementId": "reminder"}, "label": "no"},
    {
        "type": "text",
        "x": 40,
        "y": 390,
        "text": 'Drawn over MCP\nby the agent "Planner"',
        "style": {"strokeColor": "#1971c2"},
    },
]
# The last element the agent draws, a line under its caption: the pointer of an agent stays at the center of the
# element it edited last, so its pointer and name rest below the caption, not on its letters
UNDERLINE = {"type": "line", "x": 40, "y": 446, "points": [[0, 0], [200, 0]], "style": {"strokeColor": "#1971c2"}}
# The note of the person and the loop around it
NOTE = (620, 450, 820, 540)
LOOP = (720, 495, 140, 80)  # center and radii


def make_board(instance: Instance) -> tuple[str, str, str]:
    """The person Maria, owner of the workspace "Product team" with the board "Order flow", and an access key of the
    agent "Planner" for the workspace. Returns the email of Maria, the ID of the board, and the key."""
    email = api_create_accounts(instance, ["Maria"])["Maria"]
    workspace = api_create_workspace(instance.url, "Product team", email)
    c = api_client(instance.url)
    try:
        c.post("/api/auth/login", json={"email": email, "password": ADMIN_PASSWORD}).raise_for_status()
        csrf = {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}
        board = c.post(f"/api/workspaces/{workspace}/boards", json={"name": "Order flow"}, headers=csrf)
        board.raise_for_status()
        key = c.post(
            f"/api/workspaces/{workspace}/keys",
            json={"name": "Planner", "role": "editor", "expiresInDays": 1},
            headers=csrf,
        )
        key.raise_for_status()
        return email, board.json()["id"], key.json()["key"]
    finally:
        c.close()


def agent_draws(agent: Agent, board: str, elements: list[dict]) -> None:
    result = agent.call("draw_create_elements", {"board_id": board, "elements": elements})
    assert not result.is_error, text_of(result)


def person_draws(page: Page, board: str) -> None:
    """The note "Who owns refunds?", a circle around it with the pen, and an arrow from it to "Pack and ship"."""

    def at(x: float, y: float) -> tuple[float, float]:
        return to_screen(page, board, x, y)

    tool(page, "rectangle")
    x0, y0, x1, y1 = NOTE
    drag(page, at(x0, y0), at(x1, y1))
    page.mouse.dblclick(*at((x0 + x1) / 2, (y0 + y1) / 2))
    editor = page.get_by_test_id("text-editor")
    expect(editor).to_be_focused()
    page.keyboard.type("Who owns refunds?")
    page.keyboard.press("Escape")
    expect(editor).to_have_count(0)

    # A loop with the pen that is not quite round, presses unevenly, and ends a little past its start, as a hand
    # draws it. Pen input with a pressure goes through the DevTools protocol: the mouse of Playwright always presses
    # with 0.5.
    tool(page, "freehand")
    cx, cy, rx, ry = LOOP
    turns = [i / 86 * 2.15 * math.pi for i in range(87)]
    wobble = [1 + 0.05 * math.sin(2 * t + 0.6) + 0.02 * math.sin(5 * t) + t / 200 for t in turns]
    points = [
        (cx + rx * w * math.cos(t - 2.2), cy + ry * w * math.sin(t - 2.2)) for t, w in zip(turns, wobble, strict=True)
    ]
    pen = page.context.new_cdp_session(page)

    def press(kind: str, point: tuple[float, float], pressure: float) -> None:
        x, y = at(*point)
        pen.send(
            "Input.dispatchMouseEvent",
            {
                "type": kind,
                "x": x,
                "y": y,
                "button": "left",
                "buttons": 1,
                "clickCount": 1,
                "pointerType": "pen",
                "force": pressure,
            },
        )

    press("mousePressed", points[0], 0.1)
    for i, point in enumerate(points[1:], start=1):
        press("mouseMoved", point, 0.22 + 0.1 * math.sin(i / 9) + 0.04 * math.sin(i / 2.3))
    press("mouseReleased", points[-1], 0.1)
    pen.detach()
    # the thinnest width of the style panel for the stroke, chosen on it
    tool(page, "select")
    page.mouse.click(*at(*points[20]))
    page.get_by_test_id("style-panel").get_by_test_id("style-width-1").click()
    page.keyboard.press("Escape")

    tool(page, "arrow")
    drag(page, at(700, 405), at(650, 355))
    page.keyboard.press("Escape")


def make_image(browser: Browser, instance: Instance) -> bytes:
    """The picture as an optimized PNG with a palette."""
    email, board, key = make_board(instance)
    context = browser.new_context(viewport=WINDOW, device_scale_factor=SCALE)
    context.add_init_script("localStorage.setItem('manypens.theme', 'light')")
    page = context.new_page()
    try:
        browser_login(page, instance.url, email)
        page.goto(f"{instance.url}/draw/b/{board}")
        page.get_by_test_id("board-head").wait_for()
        agent = Agent(instance.url, key)
        agent_draws(agent, board, FLOW_CHART)
        person_draws(page, board)
        agent_draws(agent, board, [UNDERLINE])
        expect(page.locator(".pointers").get_by_text("Planner")).to_be_visible()
        # the pointer of the person rests outside the board, nothing is selected or hovered
        page.mouse.move(0, WINDOW["height"] - 1)
        wait_drawn(page)
        page.wait_for_timeout(500)  # the last animations of the pointers and the presence have ended
        shot = page.screenshot(animations="disabled", caret="hide")
    finally:
        context.close()
    picture = Image.open(io.BytesIO(shot)).convert("RGB").quantize(colors=256)
    out = io.BytesIO()
    picture.save(out, format="PNG", optimize=True)
    return out.getvalue()


def test_the_readme_image_is_made_by_this_module(browser: Browser, fresh_instance: Instance, tmp_path: Path):
    target = IMAGE if os.environ.get("MP_WRITE_README_IMAGE") == "1" else tmp_path / IMAGE.name
    target.write_bytes(make_image(browser, fresh_instance))
    with Image.open(target) as made, Image.open(IMAGE) as kept:
        assert made.size == (WINDOW["width"] * SCALE, WINDOW["height"] * SCALE)
        assert kept.size == made.size, "docs/images/manypens-draw-board.png was not made by this module"
        assert made.mode == kept.mode == "P"
    assert target.stat().st_size <= MAX_BYTES
    assert IMAGE.stat().st_size <= MAX_BYTES
