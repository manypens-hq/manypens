"""The administration area shows every workspace with its members and roles, every account and every invitation;
its lists show placeholders while they load; without administrator rights there is no access and no menu entry."""

import re

import pytest
from editor_helpers import create_board
from playwright.sync_api import Browser, Route, expect

from board_tools import login
from conftest import ADMIN_PASSWORD, browser_login

pytestmark = pytest.mark.e2e


def test_admin_sees_all_workspaces_members_accounts_and_invitations(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Ben", "Carla"), roles={"Ben": "editor", "Carla": "viewer"})
    # Second workspace: Ben owns it, Anna is a viewer
    ben = setup.client("Ben")
    csrf = {"X-CSRF-Token": ben.get("/api/session").json()["csrfToken"]}
    ws = ben.post("/api/workspaces", json={"name": "Team B"}, headers=csrf).json()["id"]
    ben.post(
        f"/api/workspaces/{ws}/members", json={"email": setup.emails["Anna"], "role": "viewer"}, headers=csrf
    ).raise_for_status()
    ben.close()

    page = browser.new_context().new_page()
    page.goto(f"{setup.url}/login")
    page.locator("#email").fill("admin@example.test")
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()
    page.get_by_test_id("admin-area").wait_for()
    page.goto(f"{setup.url}/")
    page.get_by_test_id("nav-admin").click()
    area = page.get_by_test_id("admin-area")
    expect(area).to_be_visible()
    expected = {
        "Team A": {"Anna": "owner", "Ben": "editor", "Carla": "viewer"},
        "Team B": {"Ben": "owner", "Anna": "viewer"},
    }
    for name, members in expected.items():
        block = page.locator(f'[data-testid="admin-workspace"][data-name="{name}"]')
        expect(block).to_be_visible()
        expect(block.get_by_test_id("admin-member")).to_have_count(len(members))
        # What the tools hold there, per tool by its display name: Team A has the board of the test
        boards = 1 if name == "Team A" else 0
        expect(block.get_by_test_id("admin-workspace-counts")).to_have_text(f"Draw {boards} · Projects 0")
        for person, role in members.items():
            row = block.locator(f'[data-testid="admin-member"][data-email="{setup.emails[person]}"]')
            expect(row).to_have_attribute("data-role", role)
            expect(row).to_contain_text({"owner": "Owner", "editor": "Editor", "viewer": "Viewer"}[role])
    rows = page.get_by_test_id("account-row")
    expect(rows).to_have_count(4)
    for email in [*setup.emails.values(), "admin@example.test"]:
        expect(page.locator(f'[data-testid="account-row"][data-email="{email}"]')).to_be_visible()
    expect(page.get_by_test_id("invitation-row")).to_have_count(3)
    page.context.close()


@pytest.mark.parametrize("address", ["/api/admin/workspaces", "/api/admin/accounts", "/api/admin/actions"])
def test_the_admin_lists_show_placeholders_while_they_load(browser: Browser, fresh_instance, address):
    setup = create_board(fresh_instance, ("Anna",))
    page = browser.new_context().new_page()
    page.goto(f"{setup.url}/login")
    page.locator("#email").fill("admin@example.test")
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()
    page.get_by_test_id("admin-area").wait_for()
    held: list[Route] = []
    pattern = re.compile(re.escape(setup.url + address) + r"(\?.*)?$")
    page.route(pattern, lambda route: held.append(route))
    page.goto(f"{setup.url}/admin")
    section = {"/api/admin/workspaces": "admin-workspaces", "/api/admin/accounts": "accounts"}.get(address, "admin-log")
    # The list is held back: its section shows a placeholder, the rest of the page is there
    expect(page.get_by_test_id(section).get_by_role("status")).to_have_attribute("data-late", "true")
    expect(page.get_by_role("heading", level=1)).to_be_visible()
    for route in held:
        route.continue_()
    page.unroute(pattern)
    expect(page.get_by_test_id(section).get_by_role("status")).to_have_count(0)
    page.context.close()


def test_account_without_admin_rights_has_no_access(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = browser.new_context().new_page()
    browser_login(page, setup.url, setup.emails["Anna"])
    expect(page.get_by_test_id("nav-settings")).to_be_visible()
    expect(page.get_by_test_id("nav-admin")).to_have_count(0)
    page.goto(f"{setup.url}/admin")
    # The page says so in its heading, announced as an alert
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_have_text("No access. The administration area is reserved for administrators.")
    expect(heading.get_by_role("alert")).to_have_count(1)
    expect(page.get_by_test_id("admin-area")).to_have_count(0)
    expect(page.get_by_test_id("account-list")).to_have_count(0)
    assert "Team A" not in page.content() and "admin@example.test" not in page.content()
    page.context.close()

    c = login(setup.url, setup.emails["Anna"], ADMIN_PASSWORD)
    try:
        for path in ("/api/admin/workspaces", "/api/admin/accounts", "/api/admin/invitations"):
            assert c.get(path).status_code == 403
    finally:
        c.close()
