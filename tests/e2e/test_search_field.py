"""The search of the workspace in the web interface: the entry in the sidebar and the shortcuts Ctrl+K and "/" open
it (but "/" types a slash in a field), it searches as the person types and groups the hits by pen, the arrow keys and
Enter open a hit, a board opens at the element of the hit (selected and in the middle of the view, for a viewer too),
a task of Projects opens its page, and Escape closes it with the focus back where it was. On a phone the dialog fills
the screen and speaks the language of the account. A search that fails leaves no hits of an earlier query behind.
"""

import re
import uuid

import pytest
from editor_helpers import canvas_box, eventually, view, wait_animations, wait_synced
from manypens.projects.search import ProjectsSearch
from playwright.sync_api import Browser, Page, expect

from conftest import (
    ADMIN_PASSWORD,
    api_client,
    api_create_accounts,
    api_create_workspace,
    api_set_language,
    browser_login,
    interface_texts,
)

pytestmark = pytest.mark.e2e

WIDE = {"viewport": {"width": 1440, "height": 900}}
PHONE = {"viewport": {"width": 390, "height": 800}, "is_mobile": True, "has_touch": True}
STYLE = {
    "strokeColor": "#1e1e1e",
    "strokeWidth": 2,
    "strokeStyle": "solid",
    "opacity": 1,
    "fill": {"color": None, "pattern": "solid"},
}
# Far from the start of the board, so that opening the hit has to move the view
FAR = (2400, 1800)


def text_element(text: str, x: float, y: float) -> dict:
    return {
        "id": str(uuid.uuid4()),
        "type": "text",
        "x": x,
        "y": y,
        "width": 300,
        "height": 40,
        "angle": 0,
        "z": 1,
        "groupIds": [],
        "seed": 1,
        "style": STYLE,
        "text": text,
        "fontSize": 20,
        "textAlign": "left",
    }


def studio(instance) -> dict:
    """Owner Olga and viewer Vera in "Studio", with the board "Roadmap" (a text far from its start) and the project
    "Website roadmap" with the task "Write the start page"; returns the IDs, once the search finds both."""
    emails = api_create_accounts(instance, ["Olga", "Vera"])
    ws = api_create_workspace(instance.url, "Studio", emails["Olga"], {emails["Vera"]: "viewer"})
    olga = api_client(instance.url)
    try:
        login = {"email": emails["Olga"], "password": ADMIN_PASSWORD}
        olga.post("/api/auth/login", json=login).raise_for_status()
        element = text_element("Lighthouse keeper", *FAR)
        doc = {"format": "manypens-board/v1", "name": "Roadmap", "elements": [element]}
        board = olga.post(f"/api/workspaces/{ws}/boards/import", json=doc)
        board.raise_for_status()
        project = olga.post(f"/api/projects/workspaces/{ws}", json={"name": "Website roadmap"})
        project.raise_for_status()
        task = olga.post(f"/api/projects/{project.json()['id']}/tasks", json={"title": "Write the start page"})
        task.raise_for_status()

        def hits(query: str) -> dict[str, dict]:
            answer = olga.get(f"/api/workspaces/{ws}/search", params={"q": query})
            return {hit["title"]: hit for hit in answer.json()["hits"]}

        def indexed() -> bool:
            return "Lighthouse keeper" in hits("light") and "T-1 Write the start page" in hits("start")

        eventually(indexed, bool, timeout=20)
        # The import gives the elements IDs of their own
        found = hits("light")["Lighthouse keeper"]["ref"]["element"]["id"]
    finally:
        olga.close()
    return {
        "emails": emails,
        "ws": ws,
        "board": board.json()["id"],
        "element": found,
        "task": task.json()["id"],
    }


def signed_in(browser: Browser, instance, email: str, device: dict = WIDE) -> Page:
    page = browser.new_context(**device, device_scale_factor=1).new_page()
    browser_login(page, instance.url, email)
    return page


def test_the_keyboard_finds_and_opens_a_board_at_its_element_and_a_task(browser: Browser, fresh_instance):
    setup = studio(fresh_instance)
    page = signed_in(browser, fresh_instance, setup["emails"]["Vera"])
    page.goto(f"{fresh_instance.url}/draw/w/{setup['ws']}")
    expect(page.get_by_test_id("workspace")).to_be_visible()
    entry = page.get_by_test_id("search-open")
    expect(entry).to_be_visible()
    expect(entry).to_contain_text("Search")

    # "/" opens the search where nothing is typed; the field has the focus
    page.locator("body").press("/")
    dialog = page.get_by_test_id("search-dialog")
    expect(dialog).to_be_visible()
    field = page.get_by_test_id("search-input")
    expect(field).to_be_focused()
    expect(page.get_by_test_id("search-state")).to_have_text("Type to search everything in this workspace.")
    field.press_sequentially("light")
    expect(page.get_by_test_id("search-group-title")).to_have_text(["Draw"])
    hit = page.get_by_test_id("search-hit")
    expect(hit).to_have_count(1)
    expect(hit).to_contain_text("Lighthouse keeper")
    expect(hit).to_contain_text("Roadmap")
    expect(hit).to_have_attribute("aria-selected", "true")
    expect(page.get_by_test_id("search-state")).to_have_text("1 hit")

    # Enter opens the board at the element: selected, and in the middle of the view
    field.press("Enter")
    expect(dialog).to_have_count(0)
    expect(page).to_have_url(re.compile(rf"/draw/b/{setup['board']}\?element={setup['element']}$"))
    wait_synced(page)
    canvas = page.get_by_test_id("board-canvas")
    expect(canvas).to_have_attribute("data-selected", setup["element"])

    def centered() -> bool:
        v = view(page, setup["board"])
        box = canvas_box(page)
        cx = FAR[0] + 150
        cy = FAR[1] + 20
        x = box["x"] + (cx - v["x"]) * v["zoom"]
        y = box["y"] + (cy - v["y"]) * v["zoom"]
        return box["x"] < x < box["x"] + box["width"] and box["y"] < y < box["y"] + box["height"]

    eventually(centered, bool, timeout=10, page=page)

    # Ctrl+K opens it on the board too; the arrow keys move through the hits of both pens
    canvas.focus()
    page.keyboard.press("Control+k")
    expect(dialog).to_be_visible()
    field.fill("")
    field.press_sequentially("roadmap")
    expect(page.get_by_test_id("search-group-title")).to_have_count(2)
    expect(hit).to_have_count(2)
    expect(hit.first).to_have_attribute("aria-selected", "true")
    field.press("ArrowDown")
    expect(hit.nth(1)).to_have_attribute("aria-selected", "true")
    expect(hit.first).to_have_attribute("aria-selected", "false")
    field.press("ArrowUp")
    expect(hit.first).to_have_attribute("aria-selected", "true")
    field.fill("start page")
    expect(page.get_by_test_id("search-group-title")).to_have_text(["Projects"])
    expect(hit).to_have_count(1)
    expect(hit).to_contain_text("T-1 Write the start page")
    expect(hit).to_contain_text("Website")
    field.press("ArrowDown")
    expect(hit).to_have_attribute("aria-selected", "true")
    field.press("Enter")
    expect(page).to_have_url(re.compile(rf"/projects/t/{setup['task']}$"))
    expect(page.get_by_text("Write the start page").first).to_be_visible()

    # Escape closes it, and the focus goes back to the entry that opened it
    entry.click()
    expect(dialog).to_be_visible()
    field.fill("nothing like this")
    expect(page.get_by_test_id("search-state")).to_have_text("No hits for “nothing like this”.")
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(entry).to_be_focused()
    page.context.close()


def test_a_slash_in_a_field_is_typed(browser: Browser, fresh_instance):
    setup = studio(fresh_instance)
    page = signed_in(browser, fresh_instance, setup["emails"]["Olga"])
    page.goto(f"{fresh_instance.url}/projects/t/{setup['task']}")
    expect(page.get_by_test_id("search-open")).to_be_visible()
    # The field of a message to the task takes the slash; the search stays closed
    field = page.get_by_test_id("message-text-field")
    field.click()
    field.press_sequentially("see docs/")
    expect(page.get_by_test_id("search-dialog")).to_have_count(0)
    expect(field).to_have_value("see docs/")
    # Outside the field, the slash opens the search
    page.get_by_role("heading", level=1).click()
    page.keyboard.press("/")
    expect(page.get_by_test_id("search-dialog")).to_be_visible()
    expect(field).to_have_value("see docs/")
    # Enter right after typing, before the hits came, opens the first hit once they come
    search = page.get_by_test_id("search-input")
    search.fill("lighthouse")
    search.press("Enter")
    expect(page).to_have_url(re.compile(rf"/draw/b/{setup['board']}\?element={setup['element']}$"))
    page.context.close()


def test_on_a_phone_the_search_fills_the_screen_in_the_language_of_the_account(browser: Browser, fresh_instance):
    setup = studio(fresh_instance)
    api_set_language(fresh_instance.url, setup["emails"]["Vera"], "de")
    de = interface_texts("de")
    page = signed_in(browser, fresh_instance, setup["emails"]["Vera"], PHONE)
    page.goto(f"{fresh_instance.url}/draw/w/{setup['ws']}")
    expect(page.get_by_test_id("workspace")).to_be_visible()
    page.get_by_test_id("sidebar-open").click()
    page.get_by_test_id("search-open").click()
    dialog = page.get_by_test_id("search-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("heading")).to_have_text(de["search.title"])
    wait_animations(page, "[data-testid=search-dialog]")
    box = dialog.bounding_box()
    assert box is not None
    assert (box["x"], box["y"], box["width"], box["height"]) == (0, 0, 390, 800), box
    field = page.get_by_test_id("search-input")
    field.press_sequentially("zeppelin")
    expect(page.get_by_test_id("search-state")).to_have_text(de["search.none"].replace("{query}", "zeppelin"))
    hit = page.get_by_test_id("search-hit")
    # The kinds of the hits are named in German by the search source of their pen
    field.fill("website")
    expect(hit).to_have_count(1)
    expect(hit.locator(".search-hit-kind")).to_have_text(ProjectsSearch.kinds["project"]["de"])
    field.fill("keeper")
    expect(hit).to_have_count(1)
    expect(hit).to_contain_text("Lighthouse keeper")
    hit.click()
    expect(page).to_have_url(re.compile(rf"/draw/b/{setup['board']}\?element={setup['element']}$"))
    wait_synced(page)
    expect(page.get_by_test_id("board-canvas")).to_have_attribute("data-selected", setup["element"])
    page.context.close()


def test_a_failed_search_leaves_no_hits_of_the_query_before(browser: Browser, fresh_instance):
    setup = studio(fresh_instance)
    page = signed_in(browser, fresh_instance, setup["emails"]["Vera"])
    page.goto(f"{fresh_instance.url}/draw/w/{setup['ws']}")
    page.get_by_test_id("search-open").click()
    field = page.get_by_test_id("search-input")
    field.press_sequentially("light")
    hit = page.get_by_test_id("search-hit")
    expect(hit).to_have_count(1)
    expect(page.get_by_test_id("search-state")).to_have_text("1 hit")
    # The owner removes the viewer from the workspace while the search is open
    olga = api_client(fresh_instance.url)
    try:
        login = {"email": setup["emails"]["Olga"], "password": ADMIN_PASSWORD}
        olga.post("/api/auth/login", json=login).raise_for_status()
        members = olga.get(f"/api/workspaces/{setup['ws']}").json()["members"]
        vera = next(m for m in members if m["name"] == "Vera")
        olga.delete(f"/api/workspaces/{setup['ws']}/members/{vera['accountId']}").raise_for_status()
    finally:
        olga.close()
    field.fill("start")
    expect(page.get_by_test_id("search-error")).to_be_visible()
    expect(hit).to_have_count(0)
    expect(page.get_by_test_id("search-group-title")).to_have_count(0)
    expect(page.get_by_test_id("search-state")).to_have_text("")
    page.context.close()


def test_on_a_phone_the_search_closes_with_its_button(browser: Browser, fresh_instance):
    setup = studio(fresh_instance)
    page = signed_in(browser, fresh_instance, setup["emails"]["Vera"], PHONE)
    page.goto(f"{fresh_instance.url}/draw/w/{setup['ws']}")
    expect(page.get_by_test_id("workspace")).to_be_visible()
    page.get_by_test_id("sidebar-open").click()
    page.get_by_test_id("search-open").click()
    dialog = page.get_by_test_id("search-dialog")
    page.get_by_test_id("search-input").press_sequentially("keeper")
    expect(page.get_by_test_id("search-hit")).to_have_count(1)
    close = dialog.get_by_role("button", name="Close the search")
    box = close.bounding_box()
    assert box is not None and box["height"] >= 43.5 and box["x"] + box["width"] <= 390
    close.tap()
    expect(dialog).to_have_count(0)
    expect(page).to_have_url(re.compile(rf"/draw/w/{setup['ws']}$"))  # the page stays
    page.context.close()

    # Next to a dialog that does not fill the screen there is room to click: no button needed there
    page = signed_in(browser, fresh_instance, setup["emails"]["Vera"])
    page.goto(f"{fresh_instance.url}/draw/w/{setup['ws']}")
    expect(page.get_by_test_id("workspace")).to_be_visible()
    page.get_by_test_id("search-open").click()
    expect(page.get_by_test_id("search-dialog")).to_be_visible()
    expect(page.get_by_test_id("search-close")).to_be_hidden()
    page.context.close()
