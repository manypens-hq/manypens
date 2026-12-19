"""The boards of a workspace in the browser: cards with the preview the server draws (or the reason there is none),
the time of the last change, the order and the view kept by the browser, the menu of a board per role with the
export of a board as a file, and all of it by finger as well. The answers of the preview address are given by the
test (page.route), so that no test waits for the server to draw."""

import base64
import json
import re

import pytest
from editor_helpers import create_board
from playwright.sync_api import Browser, Page, Route, expect
from select_helpers import choose, expect_value
from touch_helpers import PHONE

from conftest import ADMIN_PASSWORD, api_client, browser_login

pytestmark = pytest.mark.e2e

# A PNG of one white pixel: what the server answers for a board it has drawn
PIXEL = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=")
PREVIEW = re.compile(r"/api/boards/([0-9a-f-]+)/preview$")
# A target a fingertip hits safely; half a pixel less, for sizes the browser rounds
FINGER = 43.5


def owner_client(setup):
    c = api_client(setup.url)
    c.post("/api/auth/login", json={"email": setup.emails["Anna"], "password": ADMIN_PASSWORD}).raise_for_status()
    return c


def add_boards(setup, names: list[str]) -> dict[str, str]:
    """Creates boards in the workspace of `setup`, one after the other; returns name -> id, with the first board."""
    c = owner_client(setup)
    try:
        ids = {b["name"]: b["id"] for b in c.get(f"/api/workspaces/{setup.workspace_id}").json()["boards"]}
        for name in names:
            ids[name] = c.post(f"/api/workspaces/{setup.workspace_id}/boards", json={"name": name}).json()["id"]
    finally:
        c.close()
    return ids


def open_workspace(browser: Browser, setup, name: str = "Anna", device: dict | None = None) -> Page:
    page = browser.new_context(**(device or {"viewport": {"width": 1280, "height": 800}})).new_page()
    browser_login(page, setup.url, setup.emails[name])
    return page


def answer_previews(page: Page, answers: dict[str, list[tuple[int, dict | None]]]) -> dict[str, int]:
    """Answers the preview address per board id with the next of its answers (status, JSON body, or None for the
    picture); the last one repeats. Returns the number of requests per board id."""
    asked: dict[str, int] = {}

    def handle(route: Route) -> None:
        board = PREVIEW.search(route.request.url).group(1)
        n = asked.get(board, 0)
        asked[board] = n + 1
        status, body = answers[board][min(n, len(answers[board]) - 1)]
        if body is None:
            route.fulfill(
                status=200,
                content_type="image/png",
                body=PIXEL,
                headers={"X-Preview-State": "current" if status == 200 else "outdated"},
            )
        else:
            headers = {"Retry-After": "1"} if status == 202 else {}
            route.fulfill(status=status, content_type="application/json", body=json.dumps(body), headers=headers)

    page.route(PREVIEW, handle)
    return asked


def all_empty(route: Route) -> None:
    route.fulfill(status=200, content_type="application/json", body='{"state":"empty"}')


def card(page: Page, name: str):
    return page.get_by_test_id("board-row").filter(has=page.get_by_role("link", name=name, exact=True))


def test_cards_show_the_preview_or_why_there_is_none(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    ids = add_boards(setup, ["Drawn", "Busy", "Empty", "Huge", "Gone"])
    page = open_workspace(browser, setup)
    asked = answer_previews(
        page,
        {
            ids["Drawn"]: [(200, None)],
            # Being drawn: the card asks again after the wait the server names, and then shows the picture
            ids["Busy"]: [(202, {"state": "drawing"}), (200, None)],
            ids["Empty"]: [(200, {"state": "empty"})],
            ids["Huge"]: [(200, {"state": "too_large"})],
            ids["Gone"]: [(404, {"detail": {"code": "not_found"}})],
            setup.board_id: [(200, None)],
        },
    )
    page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    expect(page.get_by_test_id("board-count")).to_have_text("6 boards")
    expect(card(page, "Drawn").get_by_test_id("board-preview").locator("img")).to_have_count(1)
    expect(card(page, "Drawn").get_by_test_id("board-preview").locator("img")).to_have_attribute("alt", "")
    expect(card(page, "Empty").get_by_test_id("board-preview")).to_have_text("Empty board")
    expect(card(page, "Huge").get_by_test_id("board-preview")).to_have_text("No preview: the board is too large")
    expect(card(page, "Gone").get_by_test_id("board-preview")).to_have_text("No preview")
    busy = card(page, "Busy").get_by_test_id("board-preview")
    expect(busy).to_have_text("Preview is being drawn")
    expect(busy.locator("img")).to_have_count(1, timeout=5000)
    # A final answer is not asked for again
    page.wait_for_timeout(1500)
    assert asked[ids["Busy"]] == 2
    assert asked[ids["Empty"]] == 1
    assert asked[ids["Drawn"]] == 1
    # The whole card leads to the board
    card(page, "Drawn").click()
    expect(page).to_have_url(f"{setup.url}/draw/b/{ids['Drawn']}")
    page.context.close()


def test_the_order_and_the_view_are_chosen_and_kept(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    add_boards(setup, ["alpha", "Zeta", "Middle"])
    # A change moves a board to the front of "Last changed"
    c = owner_client(setup)
    try:
        c.patch(f"/api/boards/{setup.board_id}", json={"name": "Renamed"}).raise_for_status()
    finally:
        c.close()
    page = open_workspace(browser, setup)
    page.route(PREVIEW, all_empty)
    page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    names = page.get_by_test_id("board-row").locator(".board-link")
    expect(names).to_have_text(["Renamed", "Middle", "Zeta", "alpha"])
    expect(page.get_by_test_id("board-row").first.get_by_test_id("board-when")).to_have_text("Changed just now")
    expect(page.get_by_test_id("board-row").last.get_by_test_id("board-when")).to_have_text("Created just now")
    expect(page.get_by_test_id("board-sort")).to_have_accessible_name("Sort boards")
    choose(page.get_by_test_id("board-sort"), "name")
    expect(names).to_have_text(["alpha", "Middle", "Renamed", "Zeta"])
    choose(page.get_by_test_id("board-sort"), "created")
    expect(names).to_have_text(["Middle", "Zeta", "alpha", "Renamed"])
    expect(page.get_by_test_id("board-list")).to_have_attribute("data-view", "grid")
    page.get_by_role("radio", name="List").check()
    expect(page.get_by_test_id("board-list")).to_have_attribute("data-view", "list")
    expect(page.get_by_test_id("board-preview")).to_have_count(0)

    # After a reload the choice is still there
    page.reload()
    expect(page.get_by_test_id("board-list")).to_have_attribute("data-view", "list")
    expect_value(page.get_by_test_id("board-sort"), "created")
    expect(names).to_have_text(["Middle", "Zeta", "alpha", "Renamed"])
    page.get_by_role("radio", name="Grid").check()
    expect(page.get_by_test_id("board-list")).to_have_attribute("data-view", "grid")
    page.context.close()


def test_a_workspace_without_boards_says_what_to_do(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Carla"), roles={"Carla": "viewer"})
    c = owner_client(setup)
    try:
        c.delete(f"/api/boards/{setup.board_id}").raise_for_status()
    finally:
        c.close()
    for name, hint in (("Anna", "Create the first one or import a JSON or Mermaid file."), ("Carla", None)):
        page = open_workspace(browser, setup, name)
        page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
        empty = page.get_by_test_id("workspace").locator(".card")
        expect(empty).to_contain_text("No boards yet.")
        if hint:
            expect(empty).to_contain_text(hint)
        else:
            expect(empty).not_to_contain_text("Create")
        # No choice of view or order without boards
        expect(page.get_by_test_id("board-sort")).to_have_count(0)
        expect(page.get_by_test_id("board-count")).to_have_text("0 boards")
        page.context.close()


@pytest.mark.parametrize(
    ("after", "kept"),
    [
        # Still being drawn, or no answer that can be read: the picture stays
        ((202, {"state": "drawing"}), True),
        ((503, {"detail": {"code": "unavailable"}}), True),
        # The changed board is empty now: the text replaces the picture
        ((200, {"state": "empty"}), False),
    ],
)
def test_a_picture_stays_until_the_changed_board_has_a_new_one(browser: Browser, fresh_instance, after, kept):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_workspace(browser, setup)
    asked = answer_previews(page, {setup.board_id: [(200, None), after]})
    page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    preview = page.get_by_test_id("board-preview")
    expect(preview.locator("img")).to_have_count(1)
    page.get_by_test_id("board-menu").click()
    page.get_by_test_id("board-menu-rename").click()
    dialog = page.get_by_test_id("rename-board")
    dialog.locator("input").fill("Changed")
    dialog.locator("button[type=submit]").click()
    expect(card(page, "Changed")).to_have_count(1)
    # The changed board is asked for again
    for _ in range(50):
        if asked.get(setup.board_id, 0) >= 2:
            break
        page.wait_for_timeout(100)
    assert asked[setup.board_id] >= 2
    if kept:
        page.wait_for_timeout(300)
        expect(preview.locator("img")).to_have_count(1)
        expect(preview).to_have_attribute("data-state", "image")
    else:
        expect(preview).to_have_text("Empty board")
        expect(preview.locator("img")).to_have_count(0)
    page.context.close()


def test_after_a_delete_the_focus_goes_to_the_heading(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    add_boards(setup, ["Second"])
    page = open_workspace(browser, setup)
    page.route(PREVIEW, all_empty)
    page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    menu = card(page, "Second").get_by_test_id("board-menu")
    menu.focus()
    page.keyboard.press("Enter")
    page.get_by_test_id("board-menu-delete").focus()
    page.keyboard.press("Enter")
    page.get_by_test_id("delete-board").get_by_role("button", name="Delete").focus()
    page.keyboard.press("Enter")
    expect(page.get_by_test_id("board-row")).to_have_count(1)
    # The menu that opened the dialog is gone with its board; the keyboard goes on from the heading
    expect(page.get_by_role("heading", name="Boards", level=1)).to_be_focused()
    page.context.close()


def test_a_failed_rename_keeps_the_dialog_open_with_the_reason(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_workspace(browser, setup)
    page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    page.get_by_test_id("board-menu").click()
    page.get_by_test_id("board-menu-rename").click()
    dialog = page.get_by_test_id("rename-board")
    expect(dialog.locator("input")).to_be_focused()
    dialog.locator("input").fill("   ")
    dialog.locator("button[type=submit]").click()
    expect(dialog.get_by_test_id("form-error")).to_be_visible()
    # The field has the focus again, to correct the name; Escape closes the dialog, and the focus goes back to
    # the menu of the board
    expect(dialog.locator("input")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(page.get_by_test_id("board-menu")).to_be_focused()
    page.context.close()


def test_the_board_list_and_its_dialogs_work_by_finger(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_workspace(browser, setup, device=PHONE)
    page.route(PREVIEW, all_empty)
    page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    menu = page.get_by_test_id("board-menu")
    box = menu.bounding_box()
    assert box["width"] >= FINGER and box["height"] >= FINGER, box
    targets = [page.get_by_test_id(t) for t in ("board-sort", "create-board-open", "import-board")]
    targets.append(page.locator(".board-controls .segment span").first)
    for target in targets:
        assert target.bounding_box()["height"] >= FINGER, target

    page.get_by_test_id("create-board-open").tap()
    dialog = page.get_by_test_id("create-board")
    for target in (dialog.locator("#board-name"), *dialog.get_by_role("button").all()):
        assert target.bounding_box()["height"] >= FINGER, target
    dialog.locator("#board-name").fill("By finger")
    dialog.locator("button[type=submit]").tap()
    expect(dialog).to_have_count(0)
    expect(page.get_by_test_id("board-row")).to_have_count(2)

    card(page, "By finger").get_by_test_id("board-menu").tap()
    for entry in ("rename", "delete"):
        assert page.get_by_test_id(f"board-menu-{entry}").bounding_box()["height"] >= FINGER
    page.get_by_test_id("board-menu-rename").tap()
    rename = page.get_by_test_id("rename-board")
    rename.locator("input").fill("Renamed by finger")
    rename.locator("button[type=submit]").tap()
    expect(card(page, "Renamed by finger")).to_have_count(1)

    card(page, "Renamed by finger").get_by_test_id("board-menu").tap()
    page.get_by_test_id("board-menu-delete").tap()
    for button in page.get_by_test_id("delete-board").get_by_role("button").all():
        assert button.bounding_box()["height"] >= FINGER
    page.get_by_test_id("delete-board").get_by_role("button", name="Delete").tap()
    expect(page.get_by_test_id("board-row")).to_have_count(1)
    # A tap on a card opens its board
    page.get_by_test_id("board-row").tap()
    expect(page).to_have_url(f"{setup.url}/draw/b/{setup.board_id}")
    page.context.close()


def test_an_editor_copies_a_board_from_its_menu(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Ben"))
    page = open_workspace(browser, setup, "Ben")
    page.route(PREVIEW, all_empty)
    page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    page.get_by_test_id("board-menu").click()
    # An editor may rename and copy, but not delete
    expect(page.get_by_test_id("board-menu-copy")).to_have_text("Copy")
    expect(page.get_by_test_id("board-menu-delete")).to_have_count(0)
    page.get_by_test_id("board-menu-copy").click()
    dialog = page.get_by_test_id("copy-board")
    expect(dialog.get_by_role("heading")).to_have_text("Copy board")
    # The name of the original with a note is offered
    expect(dialog.locator("input")).to_have_value("Sketch (copy)")
    expect(dialog.locator("input")).to_be_focused()
    dialog.locator("button[type=submit]").click()
    expect(dialog).to_have_count(0)
    expect(page.get_by_test_id("board-row")).to_have_count(2)
    expect(card(page, "Sketch")).to_have_count(1)
    card(page, "Sketch (copy)").get_by_role("link", name="Sketch (copy)").click()
    expect(page).to_have_url(re.compile(r"/draw/b/[0-9a-f-]+$"))
    assert not page.url.endswith(setup.board_id)
    page.context.close()


def test_a_failed_copy_keeps_the_dialog_open_with_the_reason(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_workspace(browser, setup)
    page.route(PREVIEW, all_empty)
    page.route(
        re.compile(r"/api/boards/[0-9a-f-]+/copy$"),
        lambda route: route.fulfill(
            status=503,
            content_type="application/json",
            headers={"Retry-After": "5"},
            body=json.dumps({"detail": {"code": "copy_busy"}}),
        ),
    )
    page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    page.get_by_test_id("board-menu").click()
    page.get_by_test_id("board-menu-copy").click()
    dialog = page.get_by_test_id("copy-board")
    dialog.locator("button[type=submit]").click()
    expect(dialog.get_by_test_id("form-error")).to_have_text(
        "A copy of yours is still being made. No board was created. Please try again in a moment."
    )
    # The focus waits in the field, to change the name or to try again
    expect(dialog.locator("input")).to_be_focused()
    expect(page.get_by_test_id("board-row")).to_have_count(1)
    page.context.close()


def export_from_menu(page: Page, name: str, tmp_path) -> dict:
    """Exports the board `name` through the menu of its card and returns the file and its name."""
    card(page, name).get_by_test_id("board-menu").click()
    with page.expect_download() as info:
        page.get_by_test_id("board-menu-export").click()
    target = tmp_path / info.value.suggested_filename
    info.value.save_as(target)
    return {"file": info.value.suggested_filename, "board": json.loads(target.read_text(encoding="utf-8"))}


def test_a_board_is_exported_as_json_from_its_menu(browser: Browser, fresh_instance, tmp_path):
    """The menu of a board exports it as a JSON file without opening it, under the name the editor gives the file;
    a viewer, who changes nothing, gets a menu with the export alone."""
    setup = create_board(fresh_instance, ("Anna", "Carla"), roles={"Carla": "viewer"})
    for name, entries in (("Anna", ["rename", "copy", "move", "export", "delete"]), ("Carla", ["export"])):
        page = open_workspace(browser, setup, name)
        page.route(PREVIEW, all_empty)
        page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
        page.get_by_test_id("board-menu").click()
        shown = page.locator("[data-testid^=board-menu-]")
        expect(shown).to_have_count(len(entries))
        assert [e.get_attribute("data-testid") for e in shown.all()] == [f"board-menu-{e}" for e in entries]
        expect(page.get_by_test_id("board-menu-export")).to_have_text("Export as JSON")
        page.keyboard.press("Escape")
        exported = export_from_menu(page, "Sketch", tmp_path)
        assert exported["file"] == "Sketch.manypens.json"
        assert exported["board"]["format"] == "manypens-board/v1"
        assert exported["board"]["name"] == "Sketch"
        # The page stays, without a message: nothing was left out of the file
        expect(page).to_have_url(f"{setup.url}/draw/w/{setup.workspace_id}")
        expect(page.get_by_test_id("action-error")).to_have_count(0)
        expect(page.get_by_test_id("board-status")).to_have_text("")
        page.context.close()


def test_a_busy_export_from_the_menu_says_so(browser: Browser, fresh_instance):
    """An export the server refuses because too many run at the moment gets the message the editor shows."""
    setup = create_board(fresh_instance)
    page = open_workspace(browser, setup)
    page.route(PREVIEW, all_empty)
    page.route(
        re.compile(r"/api/boards/[0-9a-f-]+/export$"),
        lambda route: route.fulfill(
            status=503, content_type="application/json", body=json.dumps({"detail": {"code": "export_busy"}})
        ),
    )
    page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    page.get_by_test_id("board-menu").click()
    page.get_by_test_id("board-menu-export").click()
    expect(page.get_by_test_id("action-error")).to_have_text(
        "Too many exports are running on the server right now. Please try again in a moment."
    )
    page.context.close()
