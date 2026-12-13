"""A workspace with roles in the browser: exactly its members see its boards, and the last owner stays."""

import re

import pytest
from playwright.sync_api import Browser, Page, expect
from playwright.sync_api import Error as PlaywrightError

from conftest import api_create_accounts, api_create_workspace, browser_login

pytestmark = pytest.mark.e2e


def login(browser: Browser, url: str, email: str) -> Page:
    page = browser.new_context().new_page()
    browser_login(page, url, email)
    return page


def boards(page: Page):
    return page.get_by_test_id("board-row")


def member_row(page: Page, email: str):
    """The row of a member in the member list. It shows the role: owners get a select there, everyone else the name
    of the role."""
    return page.get_by_test_id("member-row").filter(has_text=email)


def goto_settled(page, url: str) -> None:
    """Opens url. If Carla has a board open, it reloads itself after a change of her role; if that falls into the
    goto, the navigation is interrupted. Then the url is opened once more."""
    try:
        page.goto(url)
    except PlaywrightError as exc:
        if "interrupted by another navigation" not in str(exc):
            raise
        page.wait_for_load_state()
        page.goto(url)


def test_workspace_roles_and_boards(browser: Browser, fresh_instance):
    url = fresh_instance.url
    emails = api_create_accounts(fresh_instance, ["Anna", "Ben", "Carla", "Dora"])
    # An owner may add only accounts she already shares a workspace with: the administrator has put Anna, Ben and
    # Carla into "Company", Dora is in no workspace
    api_create_workspace(url, "Company", emails["Anna"], {emails["Ben"]: "viewer", emails["Carla"]: "viewer"})
    anna, ben, carla, dora = (login(browser, url, emails[n]) for n in ("Anna", "Ben", "Carla", "Dora"))

    def role_of(page: Page, name: str):
        return member_row(page, emails[name]).locator("select")

    # Anna creates "Team A" and is its owner
    expect(anna.locator("#ws-name")).to_have_accessible_name("Workspace name")
    anna.locator("#ws-name").fill("Team A")
    create_workspace = anna.get_by_test_id("home").locator("form button[type=submit]")
    expect(create_workspace).to_have_text("Create workspace")
    create_workspace.click()
    expect(anna.get_by_role("heading", name="Team A")).to_be_visible()
    expect(role_of(anna, "Anna")).to_have_accessible_name("Role of Anna")
    expect(role_of(anna, "Anna")).to_have_value("owner")
    # Below the name of the workspace there is no line of its own with the role: the head of the page holds the
    # tile with the initial and the name, nothing else
    expect(anna.get_by_test_id("workspace").locator(".page-head")).to_have_text("TTeam A")
    ws_url = anna.url
    assert re.fullmatch(rf"{url}/draw/w/[0-9a-f-]{{36}}", ws_url)

    # Add Ben as an editor and Carla as a viewer
    form = anna.get_by_test_id("add-member")
    expect(form.locator("#member-email")).to_have_accessible_name("Email")
    expect(form.locator("#member-role")).to_have_accessible_name("Role")
    expect(form.locator("#member-role option")).to_have_text(["Owner", "Editor", "Viewer"])
    expect(form.locator("button[type=submit]")).to_have_text("Add")
    # The form says whom Anna can add
    expect(form.locator(".info-tip")).to_have_accessible_name(
        "You can add people with an account who already share a workspace with you. For anyone else, an "
        "administrator can help."
    )
    # Dora shares no workspace with Anna: the message does not tell whether an account has her address
    form.locator("#member-email").fill(emails["Dora"])
    form.locator("button[type=submit]").click()
    expect(form.get_by_test_id("form-error")).to_have_text(
        "No account you can add has this address. You can add people who already share a workspace with you; an "
        "administrator can help with others."
    )
    expect(member_row(anna, emails["Dora"])).to_have_count(0)
    for name, role in (("Ben", "editor"), ("Carla", "viewer")):
        form.locator("#member-email").fill(emails[name])
        form.locator("#member-role").select_option(role)
        form.locator("button[type=submit]").click()
        expect(member_row(anna, emails[name])).to_be_visible()
    expect(role_of(anna, "Ben")).to_have_accessible_name("Role of Ben")
    expect(role_of(anna, "Ben")).to_have_value("editor")
    expect(role_of(anna, "Carla")).to_have_accessible_name("Role of Carla")
    expect(role_of(anna, "Carla")).to_have_value("viewer")
    expect(role_of(anna, "Anna")).to_have_value("owner")

    # Anna creates "Architecture" and renames it; Ben creates "Workflow"
    create_board = anna.get_by_test_id("create-board")
    expect(create_board.locator("#board-name")).to_have_accessible_name("Board name")
    create_board.locator("#board-name").fill("Architecture")
    expect(create_board.locator("button[type=submit]")).to_have_text("Create board")
    create_board.locator("button[type=submit]").click()
    expect(boards(anna).get_by_test_id("board-rename")).to_have_accessible_name("Rename: Architecture")
    boards(anna).get_by_test_id("board-rename").click()
    expect(boards(anna).locator("input")).to_have_accessible_name("New name for Architecture")
    boards(anna).locator("input").fill("Architecture 2027")
    expect(boards(anna).locator("button[type=submit]")).to_have_text("Save")
    boards(anna).locator("button[type=submit]").click()
    expect(boards(anna)).to_have_text([re.compile("^Architecture 2027")])
    ben.goto(ws_url)
    expect(member_row(ben, emails["Ben"])).to_contain_text("Editor")
    ben.get_by_test_id("create-board").locator("#board-name").fill("Workflow")
    ben.get_by_test_id("create-board").locator("button[type=submit]").click()
    expect(boards(ben).filter(has_text="Workflow")).to_be_visible()

    # Ben and Carla see both boards; Dora does not see the workspace and has no access
    for page in (ben, carla):
        page.goto(url)
        page.get_by_role("link", name="Team A").click()
        expect(boards(page)).to_have_count(2)
        expect(boards(page).filter(has_text="Workflow")).to_be_visible()
        expect(boards(page).filter(has_text="Architecture 2027")).to_be_visible()
    expect(carla.locator("#board-name")).to_have_count(0)  # a viewer creates nothing
    carla.get_by_role("link", name="Architecture 2027").click()
    expect(carla.get_by_role("heading", name="Architecture 2027")).to_be_visible()
    board_url = carla.url
    dora.goto(url)
    expect(dora.get_by_test_id("home").get_by_text("You are not in any workspace yet.")).to_be_visible()
    dora.goto(board_url)
    expect(dora.get_by_test_id("board-no-access")).to_be_visible()
    expect(dora.get_by_role("heading", name="Architecture 2027")).to_have_count(0)
    dora.goto(ws_url)
    expect(dora.get_by_test_id("workspace-no-access")).to_be_visible()

    # Change Carla's role and back; Ben manages no members and deletes no board
    role_of(anna, "Carla").select_option("editor")
    expect(role_of(anna, "Carla")).to_have_value("editor")
    goto_settled(carla, ws_url)
    expect(member_row(carla, emails["Carla"])).to_contain_text("Editor")
    role_of(anna, "Carla").select_option("viewer")
    expect(role_of(anna, "Carla")).to_have_value("viewer")
    carla.reload()
    expect(member_row(carla, emails["Carla"])).to_contain_text("Viewer")
    ben.goto(ws_url)
    # The lists are loaded: Ben sees the three members and, as an editor, may rename both boards
    expect(ben.get_by_test_id("member-row")).to_have_count(3)
    expect(ben.get_by_test_id("board-rename")).to_have_count(2)
    expect(ben.get_by_test_id("add-member")).to_have_count(0)
    expect(role_of(ben, "Carla")).to_have_count(0)
    expect(ben.get_by_test_id("board-delete")).to_have_count(0)
    anna.reload()
    workflow = boards(anna).filter(has_text="Workflow")
    expect(workflow.get_by_test_id("board-delete")).to_have_accessible_name("Delete: Workflow")
    workflow.get_by_test_id("board-delete").click()
    expect(workflow.get_by_test_id("board-delete-confirm")).to_have_text("Delete “Workflow” permanently")
    workflow.get_by_test_id("board-delete-confirm").click()
    expect(boards(anna)).to_have_count(1)
    for page in (ben, carla):
        page.reload()
        expect(boards(page)).to_have_count(1)
        expect(boards(page).filter(has_text="Workflow")).to_have_count(0)

    # Demoting or removing the last owner is refused
    role_of(anna, "Anna").select_option("editor")
    expect(anna.get_by_test_id("action-error")).to_have_text("A workspace needs at least one owner.")
    expect(role_of(anna, "Anna")).to_have_value("owner")
    remove_anna = member_row(anna, emails["Anna"]).get_by_test_id("member-remove")
    expect(remove_anna).to_have_accessible_name("Remove Anna")
    remove_anna.click()
    expect(anna.get_by_test_id("action-error")).to_have_text("A workspace needs at least one owner.")
    expect(member_row(anna, emails["Anna"])).to_be_visible()
