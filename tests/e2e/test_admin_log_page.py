"""The admin log in the administration area: an administrator disables and enables an account and sees both
actions at once at the top of the log, with who acted and the account; in English and in German."""

import pytest
from playwright.sync_api import Browser, expect

from conftest import ADMIN_PASSWORD, api_create_accounts, api_set_language, interface_texts

pytestmark = pytest.mark.e2e


def test_the_admin_log_shows_the_actions_of_the_administrators(browser: Browser, fresh_instance):
    emails = api_create_accounts(fresh_instance, ["Ben"])
    page = browser.new_context().new_page()
    page.goto(f"{fresh_instance.url}/login")
    page.locator("#email").fill("admin@example.test")
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()
    page.get_by_test_id("admin-area").wait_for()
    log = page.get_by_test_id("admin-log")
    expect(log.get_by_role("heading", name="Admin log")).to_be_visible()
    expect(log).to_contain_text("No entries yet.")

    ben = page.locator(f'[data-testid="account-row"][data-email="{emails["Ben"]}"]')
    ben.get_by_test_id("account-toggle").click()
    expect(ben).to_have_attribute("data-disabled", "true")
    rows = log.get_by_test_id("admin-log-row")
    expect(rows).to_have_count(1)
    expect(rows.first).to_have_attribute("data-action", "core.account.disabled")
    expect(rows.first).to_contain_text("Ada Admin")
    expect(rows.first).to_contain_text("Account disabled")
    expect(rows.first).to_contain_text("Ben")
    ben.get_by_test_id("account-toggle").click()
    expect(rows).to_have_count(2)
    expect(rows.first).to_have_attribute("data-action", "core.account.enabled")
    expect(rows.first).to_contain_text("Account enabled")

    api_set_language(fresh_instance.url, "admin@example.test", "de")
    page.reload()
    german = interface_texts("de")
    expect(log.get_by_role("heading", name=german["admin.log.title"])).to_be_visible()
    for column in ("admin.log.time", "admin.log.actor", "admin.log.action", "admin.log.target"):
        expect(log.locator("thead")).to_contain_text(german[column])
    expect(rows.first).to_contain_text(german["admin.log.action.core.account.enabled"])
    expect(rows.nth(1)).to_contain_text(german["admin.log.action.core.account.disabled"])
    page.context.close()
