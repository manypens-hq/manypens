"""The demo workspace in the browser: an administrator sets it up and saves its state in the administration area; a
visitor finds the way in on the sign-in page only from then on, enters without an account, sees the guest note and no
account pages, and draws on a board; a reset from the administration area brings the board back to the saved state
in the open editor, which says why; after the end of the demo its guests and visitors learn that there is none."""

import json
import re
import uuid

import pytest
from editor_helpers import canvas_box, drag, eventually, tool, wait_synced
from playwright.sync_api import Browser, Page, expect

from conftest import ADMIN_PASSWORD, api_client, api_create_accounts

pytestmark = pytest.mark.e2e


def rectangle(n: int) -> dict:
    return {
        "id": str(uuid.uuid4()),
        "type": "rectangle",
        "x": n * 200,
        "y": 0,
        "width": 120,
        "height": 80,
        "angle": 0,
        "z": n + 1,
        "groupIds": [],
        "seed": n + 1,
        "label": {"text": f"Start {n}", "fontSize": 20},
        "style": {
            "strokeColor": "#1e1e1e",
            "fill": {"color": None, "pattern": "hachure"},
            "strokeWidth": 2,
            "strokeStyle": "solid",
            "opacity": 1,
        },
    }


def admin_page(browser: Browser, url: str) -> Page:
    page = browser.new_context().new_page()
    page.goto(f"{url}/login")
    page.locator("#email").fill("admin@example.test")
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()
    page.get_by_test_id("admin-area").wait_for()
    return page


def test_a_visitor_enters_the_demo_draws_and_sees_the_reset(browser: Browser, fresh_instance):
    url = fresh_instance.url
    api_create_accounts(fresh_instance, [])
    admin = api_client(url)
    admin.post("/api/auth/login", json={"email": "admin@example.test", "password": ADMIN_PASSWORD}).raise_for_status()
    ws = admin.post("/api/workspaces", json={"name": "Demo"}).json()["id"]
    board = admin.post(f"/api/workspaces/{ws}/boards", json={"name": "Welcome"}).json()["id"]
    document = {
        "format": "manypens-board/v1",
        "name": "Welcome",
        "elements": [rectangle(0), rectangle(1)],
    }
    admin.post(
        f"/api/boards/{board}/import",
        content=json.dumps(document),
        headers={"Content-Type": "application/json"},
    ).raise_for_status()

    def stored() -> int:
        return len(admin.get(f"/api/boards/{board}/export").json()["elements"])

    try:
        # Without a demo the sign-in page has no way in
        visitor = browser.new_context(viewport={"width": 1280, "height": 800}).new_page()
        visitor.goto(f"{url}/login")
        expect(visitor.locator("#email")).to_be_visible()
        expect(visitor.get_by_test_id("demo-try")).to_have_count(0)

        # The administrator sets the workspace up as demo and saves its state
        page = admin_page(browser, url)
        section = page.get_by_test_id("admin-demo")
        expect(section.get_by_test_id("demo-none")).to_be_visible()
        section.get_by_test_id("demo-set").click()
        # It asks first, since the workspace becomes open to everyone without an account
        confirm = page.get_by_test_id("demo-set-confirm")
        expect(confirm).to_contain_text("open to everyone without an account")
        confirm.get_by_role("button", name="Set up as demo").click()
        expect(section.get_by_test_id("demo-state")).to_be_visible()
        section.get_by_test_id("demo-save-seed").click()
        expect(section.get_by_test_id("demo-admin-done")).to_contain_text("The current state is saved")
        log = page.get_by_test_id("admin-log")
        expect(log.locator('[data-action="core.demo.seed_saved"]')).to_have_count(1)

        # The visitor enters as a guest and lands in the boards of the demo
        visitor.evaluate("localStorage.setItem('manypens.grid', 'off')")
        visitor.goto(f"{url}/login")
        visitor.get_by_test_id("demo-try").click()
        visitor.wait_for_url(f"{url}/draw/w/{ws}")
        expect(visitor.get_by_test_id("demo-banner")).to_be_visible()
        expect(visitor.get_by_test_id("nav-settings")).to_have_count(0)
        expect(visitor.get_by_test_id("nav-admin")).to_have_count(0)
        expect(visitor.get_by_test_id("logout")).to_have_attribute("aria-label", "Leave the demo")
        expect(visitor.get_by_test_id("board-list")).to_contain_text("Welcome")
        # No account pages for a guest
        visitor.goto(f"{url}/settings")
        visitor.wait_for_url(re.compile(r".*/draw(/w/[^/]+)?$"))

        # The guest draws a rectangle
        visitor.goto(f"{url}/draw/b/{board}")
        wait_synced(visitor)
        tool(visitor, "rectangle")
        box = canvas_box(visitor)
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2 + 100
        drag(visitor, (x, y), (x + 140, y + 90))
        eventually(stored, lambda n: n == 3, page=visitor)

        # A reset brings the saved state back, also into the open editor, with a note
        page.get_by_test_id("demo-reset").click()
        # It asks first, since what the guests changed is lost
        confirm = page.get_by_test_id("demo-reset-confirm")
        expect(confirm).to_contain_text("Everything the guests changed")
        confirm.get_by_role("button", name="Reset now").click()
        expect(page.get_by_test_id("demo-admin-done")).to_contain_text("back at the saved state")
        expect(visitor.get_by_test_id("editor-message")).to_contain_text("The demo was reset", timeout=15000)
        wait_synced(visitor)
        assert stored() == 2
        # The guest is still in and can go on drawing
        tool(visitor, "rectangle")
        drag(visitor, (x, y), (x + 140, y + 90))
        eventually(stored, lambda n: n == 3, page=visitor)

        # Another visitor comes in by the address of the demo, a guest of their own
        other = browser.new_context(viewport={"width": 1280, "height": 800}).new_page()
        other.goto(f"{url}/demo")
        other.wait_for_url(f"{url}/draw/w/{ws}")
        expect(other.get_by_test_id("demo-banner")).to_be_visible()
        expect(other.get_by_test_id("board-list")).to_contain_text("Welcome")

        # The administrator ends the demo: a guest who goes on learns why, and so does whoever opens its address
        page.get_by_test_id("demo-end").click()
        page.get_by_test_id("demo-end-confirm").get_by_role("button", name="End the demo").click()
        expect(page.get_by_test_id("demo-none")).to_be_visible()
        other.reload()
        other.wait_for_url(f"{url}/demo")
        expect(other.get_by_test_id("demo-entry-error")).to_contain_text("offers no demo at the moment")
        late = browser.new_context().new_page()
        late.goto(f"{url}/demo")
        expect(late.get_by_test_id("demo-entry-error")).to_contain_text("offers no demo at the moment")
    finally:
        admin.close()
