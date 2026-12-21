"""The admin log in the administration area: an administrator disables and enables an account and sees both
actions at once at the top of the log, with who acted and the account; in English and in German. If the server could not
write entries, the page says so above the log."""

import json

import pytest
from playwright.sync_api import Browser, Route, expect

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
    page.get_by_test_id("account-confirm").get_by_role("button", name="Disable", exact=True).click()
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


def test_the_admin_log_says_when_entries_are_missing(browser: Browser, fresh_instance):
    api_create_accounts(fresh_instance, [])
    page = browser.new_context().new_page()
    page.goto(f"{fresh_instance.url}/login")
    page.locator("#email").fill("admin@example.test")
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()
    log = page.get_by_test_id("admin-log")
    expect(log.get_by_role("heading", name="Admin log")).to_be_visible()
    # Every entry was written: no notice
    expect(log).to_contain_text("No entries yet.")
    expect(log.get_by_test_id("admin-log-missed")).to_have_count(0)

    # The server reports entries it could not write (a database that failed for a moment): the log says it is
    # incomplete, and it keeps showing the entries it has
    def missing(route: Route) -> None:
        answer = route.fetch()
        body = answer.json()
        body["missedEntries"] = {"count": 2, "lastAt": "2026-03-02T10:15:00Z"}
        route.fulfill(response=answer, body=json.dumps(body))

    page.route("**/api/admin/actions", missing)
    log.get_by_test_id("admin-log-reload").click()
    notice = log.get_by_test_id("admin-log-missed")
    expect(notice).to_have_attribute("role", "status")
    expect(notice).to_contain_text(
        "2 entries could not be written to the log since the server started, so it is incomplete."
    )
    expect(notice).to_contain_text("The last one was due at")
    expect(log).to_contain_text("No entries yet.")
    page.context.close()
