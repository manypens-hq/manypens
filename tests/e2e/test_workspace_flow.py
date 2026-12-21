"""A workspace with roles in the browser: exactly its members see its boards, its members are managed on a page of
their own, the last owner stays, and its owners rename it."""

import re

import pytest
from playwright.sync_api import Browser, Page, expect
from playwright.sync_api import Error as PlaywrightError
from select_helpers import choose, expect_options, expect_value

from conftest import ADMIN_PASSWORD, api_client, api_create_accounts, api_create_workspace, browser_login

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
        return member_row(page, emails[name]).get_by_role("combobox")

    # The workspace Anna already has is a card with her role in it
    company = anna.get_by_test_id("workspace-row").filter(has_text="Company")
    expect(company.get_by_test_id("workspace-role")).to_have_text("Owner")
    expect(anna.get_by_test_id("home").locator(".page-lead")).to_have_text("1 workspace you are a member of")

    # Anna creates "Team A" in a dialog and is its owner
    anna.get_by_test_id("create-workspace-open").click()
    dialog = anna.get_by_test_id("create-workspace")
    expect(dialog).to_have_accessible_name("Create workspace")
    expect(dialog.locator("#ws-name")).to_be_focused()
    expect(dialog.locator("#ws-name")).to_have_accessible_name("Workspace name")
    # Cancel creates nothing and puts the focus back on the button
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_have_count(0)
    expect(anna.get_by_test_id("create-workspace-open")).to_be_focused()
    anna.get_by_test_id("create-workspace-open").click()
    dialog.locator("#ws-name").fill("Team A")
    expect(dialog.locator("button[type=submit]")).to_have_text("Create")
    dialog.locator("button[type=submit]").click()
    # The page of the workspace is the list of its boards: its title names the boards, the switcher of the sidebar
    # names the workspace
    expect(anna.get_by_test_id("workspace").get_by_role("heading", level=1)).to_have_text("Boards")
    expect(anna.get_by_test_id("board-count")).to_have_text("0 boards")
    expect(anna.get_by_test_id("workspace-switcher")).to_contain_text("Team A")
    ws_url = anna.url
    assert re.fullmatch(rf"{url}/draw/w/[0-9a-f-]{{36}}", ws_url)
    ws_id = ws_url.rsplit("/", 1)[1]
    members_url = f"{url}/w/{ws_id}/members"

    # The members are a page of the shell, linked from the sidebar
    anna.get_by_test_id("nav-members").click()
    expect(anna).to_have_url(members_url)
    expect(anna.get_by_role("heading", level=1)).to_have_text("Members")
    expect(anna.get_by_test_id("members").locator(".page-lead")).to_have_text("1 member")
    expect(role_of(anna, "Anna")).to_have_accessible_name("Role of Anna")
    expect_value(role_of(anna, "Anna"), "owner")

    # Add Ben as an editor and Carla as a viewer, each in the dialog
    anna.get_by_test_id("add-member-open").click()
    form = anna.get_by_test_id("add-member")
    expect(form).to_have_accessible_name("Add member")
    expect(form.locator("#member-email")).to_have_accessible_name("Email")
    expect(form.locator("#member-role")).to_have_accessible_name("Role")
    expect_options(form.locator("#member-role"), ["Owner", "Editor", "Viewer"])
    expect(form.locator("button[type=submit]")).to_have_text("Add")
    # The dialog says whom Anna can add
    expect(form).to_contain_text(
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
    # The click sent the form with the button, which waited meanwhile: the focus is back on it, in the dialog, and
    # Escape closes the dialog
    expect(form.locator("button[type=submit]")).to_be_focused()
    anna.keyboard.press("Escape")
    expect(form).to_have_count(0)
    for name, role in (("Ben", "editor"), ("Carla", "viewer")):
        anna.get_by_test_id("add-member-open").click()
        form.locator("#member-email").fill(emails[name])
        choose(form.locator("#member-role"), role)
        form.locator("button[type=submit]").click()
        expect(form).to_have_count(0)
        expect(member_row(anna, emails[name])).to_be_visible()
    expect(role_of(anna, "Ben")).to_have_accessible_name("Role of Ben")
    expect_value(role_of(anna, "Ben"), "editor")
    expect(role_of(anna, "Carla")).to_have_accessible_name("Role of Carla")
    expect_value(role_of(anna, "Carla"), "viewer")
    expect_value(role_of(anna, "Anna"), "owner")

    # Anna creates "Architecture" and renames it; Ben creates "Workflow"
    anna.goto(ws_url)
    expect(anna.get_by_test_id("create-board-open")).to_have_text("Create board")
    anna.get_by_test_id("create-board-open").click()
    create_board = anna.get_by_test_id("create-board")
    expect(create_board.locator("#board-name")).to_have_accessible_name("Board name")
    create_board.locator("#board-name").fill("Architecture")
    expect(create_board.locator("button[type=submit]")).to_have_text("Create")
    create_board.locator("button[type=submit]").click()
    expect(create_board).to_have_count(0)
    menu = boards(anna).get_by_test_id("board-menu")
    expect(menu).to_have_accessible_name("More actions for Architecture")
    menu.click()
    boards(anna).get_by_test_id("board-menu-rename").click()
    rename = anna.get_by_test_id("rename-board")
    expect(rename.get_by_role("heading")).to_have_text("Rename board")
    expect(rename.locator("input")).to_have_accessible_name("Board name")
    expect(rename.locator("input")).to_have_value("Architecture")
    rename.locator("input").fill("Architecture 2027")
    expect(rename.locator("button[type=submit]")).to_have_text("Save")
    rename.locator("button[type=submit]").click()
    expect(rename).to_have_count(0)
    expect(boards(anna)).to_have_text([re.compile("Architecture 2027")])
    ben.goto(members_url)
    expect(member_row(ben, emails["Ben"])).to_contain_text("Editor")
    ben.goto(ws_url)
    ben.get_by_test_id("create-board-open").click()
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
    # A viewer creates nothing, and the menu of a board offers only the export
    expect(carla.get_by_test_id("create-board-open")).to_have_count(0)
    carla.get_by_test_id("board-menu").first.click()
    expect(carla.get_by_role("menuitem")).to_have_count(1)
    expect(carla.get_by_test_id("board-menu-export")).to_be_visible()
    carla.keyboard.press("Escape")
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
    dora.goto(members_url)
    expect(dora.get_by_test_id("workspace-no-access")).to_be_visible()
    expect(dora.get_by_test_id("member-row")).to_have_count(0)

    # Change Carla's role and back; Ben manages no members and deletes no board
    anna.goto(members_url)
    choose(role_of(anna, "Carla"), "editor")
    expect_value(role_of(anna, "Carla"), "editor")
    goto_settled(carla, members_url)
    expect(member_row(carla, emails["Carla"])).to_contain_text("Editor")
    choose(role_of(anna, "Carla"), "viewer")
    expect_value(role_of(anna, "Carla"), "viewer")
    carla.reload()
    expect(member_row(carla, emails["Carla"])).to_contain_text("Viewer")
    ben.goto(members_url)
    # The list is loaded: Ben sees the three members, but no way to change them
    expect(ben.get_by_test_id("member-row")).to_have_count(3)
    expect(ben.get_by_test_id("add-member-open")).to_have_count(0)
    expect(ben.get_by_test_id("member-remove")).to_have_count(0)
    expect(role_of(ben, "Carla")).to_have_count(0)
    ben.goto(ws_url)
    # As an editor Ben may rename, copy, move, and export both boards, but delete none
    expect(ben.get_by_test_id("board-menu")).to_have_count(2)
    ben.get_by_test_id("board-menu").first.click()
    editing = ["Rename", "Copy", "Move to folder", "Export as JSON"]
    expect(ben.get_by_role("menuitem")).to_have_text(editing)
    ben.keyboard.press("Escape")
    anna.goto(ws_url)
    workflow = boards(anna).filter(has_text="Workflow")
    workflow.get_by_test_id("board-menu").click()
    expect(anna.get_by_role("menuitem")).to_have_text([*editing, "Delete"])
    workflow.get_by_test_id("board-menu-delete").click()
    confirm = anna.get_by_test_id("delete-board")
    expect(confirm.get_by_role("heading")).to_have_text("Delete board")
    expect(confirm).to_contain_text("“Workflow” and everything on it are deleted permanently.")
    # Cancel keeps the board; the focus waits on Cancel
    expect(confirm.get_by_role("button", name="Cancel")).to_be_focused()
    confirm.get_by_role("button", name="Cancel").click()
    expect(boards(anna)).to_have_count(2)
    workflow.get_by_test_id("board-menu").click()
    workflow.get_by_test_id("board-menu-delete").click()
    confirm.get_by_role("button", name="Delete").click()
    expect(confirm).to_have_count(0)
    expect(boards(anna)).to_have_count(1)
    for page in (ben, carla):
        goto_settled(page, ws_url)
        expect(boards(page)).to_have_count(1)
        expect(boards(page).filter(has_text="Workflow")).to_have_count(0)

    # Demoting or removing the last owner is refused; removing asks first, and the dialog says why it failed
    anna.goto(members_url)
    choose(role_of(anna, "Anna"), "editor")
    expect(anna.get_by_test_id("action-error")).to_have_text("A workspace needs at least one owner.")
    expect_value(role_of(anna, "Anna"), "owner")
    remove_anna = member_row(anna, emails["Anna"]).get_by_test_id("member-remove")
    expect(remove_anna).to_have_accessible_name("Remove Anna")
    remove_anna.click()
    question = anna.get_by_test_id("member-confirm")
    expect(question).to_have_accessible_name("Remove Anna?")
    expect(question).to_contain_text("Anna loses access to this workspace.")
    question.get_by_role("button", name="Remove").click()
    expect(question.get_by_role("alert")).to_have_text("A workspace needs at least one owner.")
    # The buttons waited meanwhile: the focus is back in the dialog, on Cancel, and Escape closes it
    expect(question.get_by_role("button", name="Cancel")).to_be_focused()
    anna.keyboard.press("Escape")
    expect(question).to_have_count(0)
    expect(member_row(anna, emails["Anna"])).to_be_visible()
    # Cancel closes it after a failure as well
    remove_anna.click()
    question.get_by_role("button", name="Remove").click()
    expect(question.get_by_role("alert")).to_have_text("A workspace needs at least one owner.")
    question.get_by_role("button", name="Cancel").click()
    expect(question).to_have_count(0)

    # Removing a member without keys or apps asks as well; after the answer the member is gone
    member_row(anna, emails["Carla"]).get_by_test_id("member-remove").click()
    expect(question).to_have_accessible_name("Remove Carla?")
    question.get_by_role("button", name="Remove").click()
    expect(question).to_have_count(0)
    expect(member_row(anna, emails["Carla"])).to_have_count(0)
    expect(anna.get_by_test_id("members").locator(".page-lead")).to_have_text("2 members")


def test_an_owner_renames_the_workspace(browser: Browser, fresh_instance):
    """An owner renames the workspace on its members page in a dialog; the page and the switcher of the sidebar show
    the new name at once, other members see it on their next page. A refused name keeps the dialog open with the
    reason. Editors and viewers have no such button."""
    url = fresh_instance.url
    emails = api_create_accounts(fresh_instance, ["Anna", "Ben"])
    ws = api_create_workspace(url, "Team A", emails["Anna"], {emails["Ben"]: "editor"})
    anna, ben = (login(browser, url, emails[n]) for n in ("Anna", "Ben"))
    members_url = f"{url}/w/{ws}/members"
    anna.goto(members_url)
    expect(anna.get_by_test_id("workspace-name")).to_have_text("Team A")
    anna.get_by_test_id("rename-workspace-open").click()
    dialog = anna.get_by_test_id("rename-workspace")
    expect(dialog).to_have_accessible_name("Rename workspace")
    field = dialog.locator("#workspace-name")
    expect(field).to_have_accessible_name("Workspace name")
    expect(field).to_have_value("Team A")
    # A name of blanks only is refused, the dialog stays with the reason
    field.fill("   ")
    dialog.locator("button[type=submit]").click()
    expect(dialog.get_by_test_id("form-error")).to_be_visible()
    expect(dialog).to_have_count(1)
    # A name over 100 characters is called too long
    field.fill("S" * 101)
    dialog.locator("button[type=submit]").click()
    expect(dialog.get_by_test_id("form-error")).to_have_text("The name may have at most 100 characters.")
    field.fill("Studio")
    expect(dialog.locator("button[type=submit]")).to_have_text("Save")
    dialog.locator("button[type=submit]").click()
    expect(dialog).to_have_count(0)
    expect(anna.get_by_test_id("workspace-name")).to_have_text("Studio")
    expect(anna).to_have_title(re.compile(r"Members · Studio"))
    # Ben, an editor, sees the new name and has no button to rename
    ben.goto(members_url)
    expect(ben.get_by_test_id("workspace-name")).to_have_text("Studio")
    expect(ben.get_by_test_id("members")).to_be_visible()
    expect(ben.get_by_test_id("rename-workspace-open")).to_have_count(0)
    for page in (anna, ben):
        page.context.close()


def test_an_administrator_is_led_to_the_invitations_for_an_unknown_address(browser: Browser, fresh_instance):
    """An administrator may add every enabled account, also one that shares no workspace with them. For an address
    without such an account the dialog points to the invitations instead of to an administrator."""
    url = fresh_instance.url
    emails = api_create_accounts(fresh_instance, ["Dora"])
    admin = api_client(url)
    try:
        admin.post(
            "/api/auth/login", json={"email": "admin@example.test", "password": ADMIN_PASSWORD}
        ).raise_for_status()
        r = admin.post("/api/workspaces", json={"name": "Team A"})
        r.raise_for_status()
        ws = r.json()["id"]
    finally:
        admin.close()
    page = browser.new_context().new_page()
    page.goto(f"{url}/login")
    page.locator("#email").fill("admin@example.test")
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()
    page.get_by_test_id("admin-area").wait_for()
    page.goto(f"{url}/w/{ws}/members")
    page.get_by_test_id("add-member-open").click()
    form = page.get_by_test_id("add-member")
    form.locator("#member-email").fill("nobody@example.test")
    form.locator("button[type=submit]").click()
    expect(form.get_by_test_id("form-error")).to_have_text(
        "No active account has this address. If the person has no account yet, invite them under Administration → "
        "Invitations; if their account is disabled, enable it under Administration → Accounts. Then add them here."
    )
    # Dora shares no workspace with the administrator and is added all the same
    form.locator("#member-email").fill(emails["Dora"])
    form.locator("button[type=submit]").click()
    expect(form).to_have_count(0)
    expect(member_row(page, emails["Dora"])).to_be_visible()
    page.context.close()
