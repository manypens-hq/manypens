"""Folders on the boards page of a workspace, in the browser: an editor creates a folder, which opens; a board created
or imported there goes into it; a board moves into a folder through its menu or by dragging its card onto the
folder; the open folder is renamed and deleted through its menu, and its boards stay. A viewer sees the folders and
changes none. By finger every target is large enough, and by keyboard every step can be done."""

import json

import pytest
from editor_helpers import BOARD_NAME, create_board, drop_files
from playwright.sync_api import Browser, Page, expect
from select_helpers import choose
from touch_helpers import PHONE

from conftest import ADMIN_PASSWORD, api_client, browser_login

pytestmark = pytest.mark.e2e

# A target a fingertip hits safely; half a pixel less, for sizes the browser rounds
FINGER = 43.5


def open_workspace(browser: Browser, setup, name: str = "Anna", device: dict | None = None) -> Page:
    page = browser.new_context(**(device or {"viewport": {"width": 1280, "height": 800}})).new_page()
    # The previews are not what these tests look at: every board is empty
    page.route(
        "**/api/boards/*/preview",
        lambda route: route.fulfill(status=200, content_type="application/json", body='{"state":"empty"}'),
    )
    browser_login(page, setup.url, setup.emails[name])
    page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    expect(page.get_by_test_id("board-row")).not_to_have_count(0)
    return page


def tab(page: Page, key: str):
    """The button of a folder by its id, or "all" and "none"."""
    return page.locator(f'[data-testid=folder-tab][data-folder="{key}"]')


def folder_tab(page: Page, name: str):
    return page.get_by_test_id("folder-tab").filter(has_text=name)


def card(page: Page, name: str):
    return page.get_by_test_id("board-row").filter(has=page.get_by_role("link", name=name, exact=True))


def workspace(setup, name: str = "Anna") -> dict:
    c = api_client(setup.url)
    try:
        c.post("/api/auth/login", json={"email": setup.emails[name], "password": ADMIN_PASSWORD}).raise_for_status()
        return c.get(f"/api/workspaces/{setup.workspace_id}").json()
    finally:
        c.close()


def folder_of(setup, board: str) -> str | None:
    """The name of the folder of the board `board` (by its name), None for none."""
    ws = workspace(setup)
    names = {f["id"]: f["name"] for f in ws["folders"]}
    (found,) = [b for b in ws["boards"] if b["name"] == board]
    return names.get(found["folderId"]) if found["folderId"] else None


def create_folder(page: Page, name: str) -> None:
    page.get_by_test_id("folder-create-open").click()
    page.get_by_label("Folder name").fill(name)
    page.get_by_test_id("create-folder").get_by_role("button", name="Create", exact=True).click()
    expect(page.get_by_test_id("create-folder")).to_have_count(0)


def test_an_editor_files_boards_into_folders_and_deletes_a_folder(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Ben"))
    page = open_workspace(browser, setup, "Ben")
    # Without folders the row offers only to create one
    expect(page.get_by_test_id("folder-tab")).to_have_count(0)
    create_folder(page, "Plans")
    # The new folder opens: it is empty, and a board created now goes into it
    expect(folder_tab(page, "Plans")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_test_id("folder-empty")).to_contain_text("No boards in this folder.")
    page.get_by_test_id("create-board-open").click()
    page.get_by_label("Board name").fill("Roadmap")
    page.get_by_test_id("create-board").get_by_role("button", name="Create", exact=True).click()
    expect(card(page, "Roadmap")).to_be_visible()
    expect(card(page, BOARD_NAME)).to_have_count(0)
    assert folder_of(setup, "Roadmap") == "Plans"
    # All boards, then the other board moves into the folder through its menu
    tab(page, "all").click()
    expect(page.get_by_test_id("board-row")).to_have_count(2)
    card(page, BOARD_NAME).get_by_test_id("board-menu").click()
    page.get_by_test_id("board-menu-move").click()
    dialog = page.get_by_test_id("move-board")
    choose(dialog.get_by_test_id("move-board-folder"), label="Plans")
    dialog.get_by_role("button", name="Move", exact=True).click()
    expect(dialog).to_have_count(0)
    expect(folder_tab(page, "Plans").get_by_test_id("folder-count")).to_have_text("2")
    expect(folder_tab(page, "Plans")).to_have_accessible_name("Plans, 2 boards")
    expect(tab(page, "none").get_by_test_id("folder-count")).to_have_text("0")
    assert folder_of(setup, BOARD_NAME) == "Plans"
    # The open folder is renamed through its menu
    folder_tab(page, "Plans").click()
    page.get_by_test_id("folder-menu").click()
    page.get_by_test_id("folder-menu-rename").click()
    page.get_by_label("Folder name").fill("Archive")
    page.get_by_test_id("rename-folder").get_by_role("button", name="Save").click()
    expect(folder_tab(page, "Archive")).to_be_visible()
    # Deleting it names how many boards stay; they are then in no folder
    page.get_by_test_id("folder-menu").click()
    page.get_by_test_id("folder-menu-delete").click()
    expect(page.get_by_test_id("delete-folder")).to_contain_text("Its 2 boards stay and are then in no folder.")
    page.get_by_test_id("delete-folder").get_by_role("button", name="Delete folder").click()
    expect(page.get_by_test_id("folder-tab")).to_have_count(0)
    expect(page.get_by_test_id("board-row")).to_have_count(2)
    assert workspace(setup)["folders"] == []
    assert folder_of(setup, "Roadmap") is None
    page.context.close()


def test_a_card_dragged_onto_a_folder_moves_there(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_workspace(browser, setup)
    create_folder(page, "Ideas")
    tab(page, "all").click()
    card(page, BOARD_NAME).drag_to(folder_tab(page, "Ideas"))
    expect(folder_tab(page, "Ideas").get_by_test_id("folder-count")).to_have_text("1")
    assert folder_of(setup, BOARD_NAME) == "Ideas"
    # Onto "Without folder" it leaves the folder again
    card(page, BOARD_NAME).drag_to(tab(page, "none"))
    expect(tab(page, "none").get_by_test_id("folder-count")).to_have_text("1")
    assert folder_of(setup, BOARD_NAME) is None
    page.context.close()


def test_files_dropped_on_an_open_folder_are_imported_into_it(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_workspace(browser, setup)
    create_folder(page, "Imports")
    files = [
        (
            f"{name}.json",
            "application/json",
            json.dumps({"format": "manypens-board/v1", "name": name, "elements": []}).encode(),
        )
        for name in ("First", "Second")
    ]
    drop_files(page, files)
    expect(page.get_by_test_id("drop-summary")).to_have_text("2 of 2 files imported.")
    expect(page.get_by_test_id("board-row")).to_have_count(2)
    assert folder_of(setup, "First") == "Imports"
    assert folder_of(setup, "Second") == "Imports"
    assert folder_of(setup, BOARD_NAME) is None
    page.context.close()


def test_a_viewer_sees_the_folders_and_changes_none(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Carla"), roles={"Carla": "viewer"})
    owner = open_workspace(browser, setup)
    create_folder(owner, "Plans")
    owner.context.close()
    page = open_workspace(browser, setup, "Carla")
    expect(folder_tab(page, "Plans")).to_be_visible()
    expect(page.get_by_test_id("folder-create-open")).to_have_count(0)
    folder_tab(page, "Plans").click()
    expect(page.get_by_test_id("folder-empty")).to_contain_text("No boards in this folder.")
    expect(page.get_by_test_id("folder-menu")).to_have_count(0)
    tab(page, "all").click()
    card(page, BOARD_NAME).get_by_test_id("board-menu").click()
    expect(page.get_by_test_id("board-menu-move")).to_have_count(0)
    assert card(page, BOARD_NAME).get_attribute("draggable") is None
    page.context.close()


def test_folders_work_by_finger_and_by_keyboard(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_workspace(browser, setup, device=PHONE)
    page.get_by_test_id("folder-create-open").tap()
    page.get_by_label("Folder name").fill("Phone")
    page.get_by_test_id("create-folder").get_by_role("button", name="Create", exact=True).tap()
    for target in (
        tab(page, "all"),
        folder_tab(page, "Phone"),
        tab(page, "none"),
        page.get_by_test_id("folder-create-open"),
    ):
        assert target.bounding_box()["height"] >= FINGER
    assert page.get_by_test_id("folder-menu").bounding_box()["height"] >= FINGER
    tab(page, "all").tap()
    card(page, BOARD_NAME).get_by_test_id("board-menu").tap()
    page.get_by_test_id("board-menu-move").tap()
    dialog = page.get_by_test_id("move-board")
    dialog.get_by_test_id("move-board-folder").tap()
    page.get_by_role("option", name="Phone", exact=True).tap()
    dialog.get_by_role("button", name="Move", exact=True).tap()
    expect(folder_tab(page, "Phone").get_by_test_id("folder-count")).to_have_text("1")
    page.context.close()
    # By keyboard: the folders are buttons in the order of the tab key, Enter opens one
    page = open_workspace(browser, setup)
    tab(page, "all").focus()
    page.keyboard.press("Tab")
    expect(folder_tab(page, "Phone")).to_be_focused()
    page.keyboard.press("Enter")
    expect(folder_tab(page, "Phone")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_test_id("board-row")).to_have_count(1)
    page.keyboard.press("Tab")
    expect(page.get_by_test_id("folder-menu")).to_be_focused()
    page.context.close()


def test_files_dropped_right_after_a_folder_is_created_go_into_it(browser: Browser, fresh_instance):
    """The page learns of a new folder when it loads the workspace again. While that answer is on its way the folder
    is not open yet: the dialog stays until it is, so that files dropped at once go into the new folder and not into
    none."""
    setup = create_board(fresh_instance, ("Anna",))
    page = open_workspace(browser, setup)
    # The workspace answers late, as on a slow connection
    page.evaluate(
        """(path) => {
            const original = window.fetch;
            window.fetch = async (input, init) => {
                const answer = await original(input, init);
                const method = (init && init.method) || "GET";
                if (method === "GET" && String(input).endsWith(path)) await new Promise((r) => setTimeout(r, 1500));
                return answer;
            };
        }""",
        f"/api/workspaces/{setup.workspace_id}",
    )
    create_folder(page, "Imports")
    files = [
        (
            f"{name}.json",
            "application/json",
            json.dumps({"format": "manypens-board/v1", "name": name, "elements": []}).encode(),
        )
        for name in ("First", "Second")
    ]
    drop_files(page, files)
    expect(page.get_by_test_id("drop-summary")).to_have_text("2 of 2 files imported.")
    expect(folder_tab(page, "Imports")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_test_id("board-row")).to_have_count(2)
    assert folder_of(setup, "First") == "Imports"
    assert folder_of(setup, "Second") == "Imports"
    page.context.close()


def test_a_name_over_the_limit_is_called_too_long(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_workspace(browser, setup)
    page.get_by_test_id("folder-create-open").click()
    dialog = page.get_by_test_id("create-folder")
    dialog.get_by_label("Folder name").fill("F" * 101)
    dialog.get_by_role("button", name="Create", exact=True).click()
    expect(dialog.get_by_test_id("form-error")).to_have_text("The name may have at most 100 characters.")
    expect(dialog.get_by_label("Folder name")).to_be_focused()
    # Exactly 100 characters are a name like any other; white space at the ends does not count
    dialog.get_by_label("Folder name").fill(" " + "F" * 100 + " ")
    dialog.get_by_role("button", name="Create", exact=True).click()
    expect(dialog).to_have_count(0)
    assert [f["name"] for f in workspace(setup)["folders"]] == ["F" * 100]

    page.get_by_test_id("create-board-open").click()
    dialog = page.get_by_test_id("create-board")
    dialog.get_by_label("Board name").fill("B" * 101)
    dialog.get_by_role("button", name="Create", exact=True).click()
    expect(dialog.get_by_test_id("form-error")).to_have_text("The name may have at most 100 characters.")
    assert len(workspace(setup)["boards"]) == 1
    page.context.close()


@pytest.mark.parametrize("device", ["phone", "desktop"])
def test_every_folder_and_the_menu_of_the_open_one_stay_in_sight(browser: Browser, fresh_instance, device: str):
    setup = create_board(fresh_instance, ("Anna",))
    width = 390 if device == "phone" else 1280
    page = open_workspace(browser, setup, device=PHONE if device == "phone" else None)
    names = ["Getting started", "Templates", "Yet another very long folder name for archive and old material"]
    for name in names:
        if device == "phone":
            page.get_by_test_id("folder-create-open").tap()
        else:
            page.get_by_test_id("folder-create-open").click()
        page.get_by_label("Folder name").fill(name)
        page.get_by_test_id("create-folder").get_by_role("button", name="Create", exact=True).click()
        expect(page.get_by_test_id("create-folder")).to_have_count(0)
    # The last folder created is open
    expect(folder_tab(page, names[-1])).to_have_attribute("aria-pressed", "true")
    # No button is cut off or hidden in a row that scrolls: each lies whole inside the page
    tabs = page.get_by_test_id("folder-tab")
    expect(tabs).to_have_count(len(names) + 2)
    for i in range(tabs.count()):
        box = tabs.nth(i).bounding_box()
        assert box is not None and box["x"] >= 0 and box["x"] + box["width"] <= width, (i, box)
    row = page.locator(".folder-tabs")
    assert row.evaluate("e => e.scrollWidth <= e.clientWidth")
    # The menu of the open folder is in sight and opens
    menu = page.get_by_test_id("folder-menu")
    box = menu.bounding_box()
    assert box is not None and box["x"] + box["width"] <= width, box
    # The long name ends with an ellipsis inside its button
    name = folder_tab(page, names[-1]).locator(".folder-name")
    assert name.evaluate("e => getComputedStyle(e).textOverflow") == "ellipsis"
    assert name.evaluate("e => e.scrollWidth > e.clientWidth")
    page.context.close()
