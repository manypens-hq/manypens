"""The owner of a workspace creates an access key for an agent in the workspace settings and revokes it; the
plaintext appears exactly once; editors and viewers do not see the section."""

import pytest
from editor_helpers import create_board
from playwright.sync_api import Browser, expect

from conftest import api_set_language, browser_login, interface_texts

pytestmark = pytest.mark.e2e


def open_workspace(browser: Browser, setup, name: str):
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    browser_login(page, setup.url, setup.emails[name])
    page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    expect(page.get_by_test_id("workspace")).to_be_visible()
    return page


def test_owner_creates_and_revokes_key(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Ben", "Carla"), roles={"Carla": "viewer"})
    anna = open_workspace(browser, setup, "Anna")
    keys = anna.get_by_test_id("api-keys")
    expect(keys.get_by_test_id("key-list-empty")).to_be_visible()
    expect(keys.get_by_test_id("key-list-empty")).to_have_text("No keys yet.")
    form = keys.get_by_test_id("create-key")
    expect(form.locator("#key-name")).to_have_accessible_name("Name")
    form.locator("#key-name").fill("Research agent")
    expect(form.locator("#key-role")).to_have_accessible_name("Role")
    form.locator("#key-role").select_option("editor")
    expect(form.locator("#key-days")).to_have_accessible_name("Valid (days)")
    form.locator("#key-days").fill("30")
    expect(form.locator("button[type=submit]")).to_have_text("Create key")
    form.locator("button[type=submit]").click()

    plaintext = keys.get_by_test_id("key-plaintext").input_value()
    assert plaintext.startswith("mp_") and len(plaintext) > 40
    row = keys.get_by_test_id("key-row")
    expect(row).to_have_count(1)
    expect(row).to_contain_text("Research agent")
    expect(row).to_contain_text("Editor")
    expect(row).to_contain_text(plaintext[:9] + "…")
    expect(row.get_by_test_id("key-status")).to_have_text("active")
    keys.get_by_test_id("key-done").click()
    expect(keys.get_by_test_id("key-plaintext")).to_have_count(0)
    assert plaintext not in anna.content()

    anna.reload()
    expect(anna.get_by_test_id("key-row")).to_have_count(1)
    assert plaintext not in anna.content()

    expect(anna.get_by_test_id("key-revoke")).to_have_accessible_name("Revoke key Research agent")
    anna.get_by_test_id("key-revoke").click()
    expect(anna.get_by_test_id("key-row").get_by_test_id("key-status")).to_have_text("revoked")
    # The revocation by hand is in the action log, with Anna as the actor and the revoked key
    anna.reload()
    entry = anna.locator('[data-testid="log-row"][data-action="key_revoked"]')
    expect(entry).to_have_count(1)
    expect(entry.get_by_test_id("log-actor")).to_have_attribute("data-actor", "account")
    expect(entry.get_by_test_id("log-actor")).to_contain_text("Account Anna")
    expect(entry.get_by_test_id("log-actor")).to_contain_text("Research agent")
    expect(entry).to_contain_text("Key revoked")
    expect(entry).to_contain_text("revoked: By hand")
    api_set_language(setup.url, setup.emails["Anna"], "de")
    anna.reload()
    de = interface_texts("de")
    expect(entry.get_by_test_id("log-actor")).to_contain_text(de["log.actor.accountNamed"].replace("{name}", "Anna"))
    expect(entry).to_contain_text(f'{de["log.result.revoked"]}: {de["log.reason.by_hand"]}')
    anna.context.close()

    for name in ("Ben", "Carla"):
        page = open_workspace(browser, setup, name)
        expect(page.get_by_test_id("members")).to_be_visible()
        expect(page.get_by_test_id("api-keys")).to_have_count(0)
        page.context.close()


def test_removing_an_owner_asks_first_and_revokes_his_keys(browser: Browser, fresh_instance):
    """If an owner created keys, the interface names their number before the owner is removed; after the
    confirmation they are revoked and appear in the activity log. Canceling changes nothing."""
    from board_tools import login
    from conftest import ADMIN_PASSWORD

    setup = create_board(fresh_instance, ("Anna", "Ben"), roles={"Ben": "owner"})
    ben = login(setup.url, setup.emails["Ben"], ADMIN_PASSWORD)
    csrf = {"X-CSRF-Token": ben.get("/api/session").json()["csrfToken"]}
    ben.post(f"/api/workspaces/{setup.workspace_id}/keys", json={"name": "Ben's agent", "role": "editor",
                                                                 "expiresInDays": 30}, headers=csrf).raise_for_status()
    anna = open_workspace(browser, setup, "Anna")
    members = anna.get_by_test_id("members")
    remove_ben = members.get_by_test_id("member-row").filter(has_text=setup.emails["Ben"]).get_by_test_id(
        "member-remove")
    expect(remove_ben).to_have_accessible_name("Remove Ben")
    remove_ben.click()
    confirm = members.get_by_test_id("member-confirm")
    expect(confirm).to_contain_text("Ben created 1 valid access key in this workspace. Removing them revokes this key;")
    expect(confirm.get_by_test_id("member-confirm-cancel")).to_have_text("Cancel")
    confirm.get_by_test_id("member-confirm-cancel").click()
    expect(members.get_by_test_id("member-confirm")).to_have_count(0)
    expect(members.get_by_test_id("member-row")).to_have_count(2)

    remove_ben.click()
    expect(members.get_by_test_id("member-confirm-accept")).to_have_text("Remove and revoke keys")
    members.get_by_test_id("member-confirm-accept").click()
    expect(members.get_by_test_id("member-row")).to_have_count(1)
    anna.reload()
    expect(anna.get_by_test_id("key-row").get_by_test_id("key-status")).to_have_text("revoked")
    expect(anna.get_by_test_id("log-row")).to_contain_text("revoked: Removed from the workspace")
    anna.context.close()


def test_disabling_an_account_names_it_in_the_action_log(browser: Browser, fresh_instance):
    """The administrator disables an account that created keys; the owner of the workspace finds the revocation in
    the action log with the name of the account, in English and, after switching the language, in German."""
    from board_tools import login
    from conftest import ADMIN_PASSWORD, api_set_language, interface_texts

    setup = create_board(fresh_instance, ("Anna", "Ben"), roles={"Ben": "owner"})
    ben = login(setup.url, setup.emails["Ben"], ADMIN_PASSWORD)
    csrf = {"X-CSRF-Token": ben.get("/api/session").json()["csrfToken"]}
    ben.post(f"/api/workspaces/{setup.workspace_id}/keys", json={"name": "Ben's agent", "role": "editor",
                                                                 "expiresInDays": 30}, headers=csrf).raise_for_status()
    ben.close()

    admin = browser.new_context().new_page()
    admin.goto(f"{setup.url}/login")
    admin.locator("#email").fill("admin@example.test")
    admin.locator("#password").fill(ADMIN_PASSWORD)
    admin.locator("button[type=submit]").click()
    admin.get_by_test_id("admin-area").wait_for()
    row = admin.locator(f'[data-testid="account-row"][data-email="{setup.emails["Ben"]}"]')
    row.get_by_test_id("account-toggle").click()
    confirm = admin.get_by_test_id("account-confirm")
    expect(confirm).to_contain_text("Ben created 1 valid access key. Disabling the account revokes it;")
    confirm.get_by_role("button", name=interface_texts("en")["admin.accounts.confirmDisableButton"]).click()
    expect(row.get_by_test_id("account-status")).to_have_attribute("data-status", "off")
    admin.context.close()

    anna = open_workspace(browser, setup, "Anna")
    entry = anna.locator('[data-testid="log-row"][data-action="key_revoked"]')
    expect(entry).to_have_count(1)
    expect(entry).to_have_attribute("data-result", "revoked")
    expect(entry).to_contain_text("Ben's agent")
    expect(entry).to_contain_text("revoked: Account Ben disabled")

    api_set_language(setup.url, setup.emails["Anna"], "de")
    anna.reload()
    expect(entry).to_contain_text(interface_texts("de")["log.reason.account_disabled"].replace("{name}", "Ben"))
    anna.context.close()
