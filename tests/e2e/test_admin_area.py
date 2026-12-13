"""The administration area shows every workspace with its members and roles, every account and every invitation;
without administrator rights there is no access and no menu entry."""

import pytest
from editor_helpers import create_board
from playwright.sync_api import Browser, expect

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


def test_account_without_admin_rights_has_no_access(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = browser.new_context().new_page()
    browser_login(page, setup.url, setup.emails["Anna"])
    expect(page.get_by_test_id("nav-settings")).to_be_visible()
    expect(page.get_by_test_id("nav-admin")).to_have_count(0)
    page.goto(f"{setup.url}/admin")
    expect(page.get_by_role("alert")).to_contain_text(
        "No access. The administration area is reserved for administrators."
    )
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
