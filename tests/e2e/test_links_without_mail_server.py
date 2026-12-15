"""An instance without a mail server (empty MP_SMTP_HOST): the administrator copies the invitation link from the
administration area and passes it on; the account is created through it. The administrator creates a password
reset link for an account; the person sets a new password through it and signs in. The links are also in the log of
the instance; no mail is sent."""

import re

import pytest
from playwright.sync_api import Browser, Page, expect

from conftest import (
    ADMIN_PASSWORD,
    FORGOT_INTRO,
    FORGOT_SENT,
    RESET_INVALID,
    api_client,
    browser_login,
    browser_setup_admin,
    unique_email,
)

pytestmark = pytest.mark.e2e

PASSWORD = "annas-long-password"
NEW_PASSWORD = "a-brand-new-password-123"
UNSENT = "MAIL (not sent, no SMTP server configured)"


def copy_link(page: Page, test_id: str, browser_name: str) -> str:
    """The link in the copy field: read from the field, copied with the button, and in Chromium read back from the
    clipboard."""
    box = page.get_by_test_id(test_id)
    link = box.get_by_test_id(f"{test_id}-url").input_value()
    box.get_by_test_id(f"{test_id}-copy").click()
    expect(box.get_by_test_id(f"{test_id}-copy")).to_have_text("Copied")
    if browser_name == "chromium":
        assert page.evaluate("navigator.clipboard.readText()") == link
    return link


def invite_and_register(page: Page, browser: Browser, url: str, email: str, browser_name: str) -> Page:
    """Invites `email` in the administration area, opens the link from the interface in another browser and creates
    the account there; returns the page of the new account (signed in)."""
    page.get_by_test_id("invite-open").click()
    page.locator("#invite-email").fill(email)
    page.get_by_test_id("invite-form").locator("button[type=submit]").click()
    expect(page.get_by_test_id("invite-sent")).to_have_text(f"Invitation created for {email}.")
    expect(page.get_by_test_id("invite-link-hint")).to_have_text(
        "No mail server is configured: send this link to the person yourself."
    )
    link = copy_link(page, "invite-link", browser_name)
    assert link.startswith(f"{url}/register#token=")
    expect(page.get_by_test_id("invitation-row").filter(has_text=email)).to_contain_text("open")

    other = browser.new_context().new_page()
    other.goto(link)
    expect(other.locator("#email")).to_have_value(email)
    other.locator("#name").fill("Anna")
    other.locator("#password").fill(PASSWORD)
    other.locator("button[type=submit]").click()
    expect(other.get_by_role("heading", name="Workspaces", level=1)).to_be_visible()
    expect(other.locator(".account-name")).to_have_text("Anna")
    return other


def test_invitation_link_from_the_interface_creates_the_account(
    page: Page, browser: Browser, instance_without_mail, browser_name
):
    instance = instance_without_mail
    if browser_name == "chromium":
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    browser_setup_admin(page, instance)
    anna = unique_email("anna")
    other = invite_and_register(page, browser, instance.url, anna, browser_name)
    link = page.get_by_test_id("invite-link-url").input_value()
    # The link is the one in the log; the invitation is used up
    assert f'{UNSENT} to={anna} subject="Invitation to ManyPens" link={link}' in instance.log.read_text()
    expect(page.get_by_test_id("invite-link-copy")).to_have_text("Copied")
    # The next invitation shows its own link, not yet copied
    ben = unique_email("ben")
    page.get_by_test_id("invite-open").click()
    page.locator("#invite-email").fill(ben)
    page.get_by_test_id("invite-form").locator("button[type=submit]").click()
    expect(page.get_by_test_id("invite-sent")).to_have_text(f"Invitation created for {ben}.")
    expect(page.get_by_test_id("invite-link-url")).not_to_have_value(link)
    expect(page.get_by_test_id("invite-link-url")).to_have_value(re.compile(rf"^{re.escape(instance.url)}/register#"))
    expect(page.get_by_test_id("invite-link-copy")).to_have_text("Copy")
    # A refused invitation shows no link: not the one before either
    page.get_by_test_id("invite-open").click()
    page.locator("#invite-email").fill("admin@example.test")
    page.get_by_test_id("invite-form").locator("button[type=submit]").click()
    expect(page.get_by_test_id("invite-form").get_by_test_id("form-error")).to_have_text(
        "There is already an account for this email address."
    )
    expect(page.get_by_test_id("invite-link")).to_have_count(0)
    expect(page.get_by_test_id("invite-sent")).to_have_count(0)
    page.reload()
    expect(page.get_by_test_id("invitation-row").filter(has_text=anna)).to_contain_text("used")
    third = browser.new_context().new_page()
    third.goto(link)
    expect(third.get_by_test_id("register-invalid")).to_contain_text("already been used")
    # Signed in as Anna afterwards as well
    other.get_by_test_id("logout").click()
    # Signed out before the page is left: going to the sign-in page earlier would cancel the sign-out or overtake
    # it, and the session that is still valid leads away from the sign-in page
    expect(other).to_have_url(f"{instance.url}/login")
    browser_login(other, instance.url, anna, PASSWORD)
    other.context.close()
    third.context.close()


def test_admin_creates_a_reset_link_and_the_person_sets_a_new_password(
    page: Page, browser: Browser, instance_without_mail, browser_name
):
    instance = instance_without_mail
    if browser_name == "chromium":
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    browser_setup_admin(page, instance)
    anna = unique_email("anna")
    other = invite_and_register(page, browser, instance.url, anna, browser_name)
    other.get_by_test_id("logout").click()
    expect(other).to_have_url(f"{instance.url}/login")  # signed out before the page is left (see above)

    # In the list of accounts: a reset link for Anna, with the explanation
    page.reload()
    row = page.locator(f'[data-testid="account-row"][data-email="{anna}"]')
    expect(row.get_by_test_id("account-reset-link")).to_have_text("Create password reset link")
    row.get_by_test_id("account-reset-link").click()
    box = page.get_by_test_id("reset-link")
    expect(box).to_contain_text("Password reset link for Anna")
    expect(page.get_by_test_id("reset-link-hint")).to_contain_text("send this link to the person yourself")
    first = copy_link(page, "reset-link", browser_name)
    assert first.startswith(f"{instance.url}/reset#token=")
    # A second link replaces the first: the field shows the new one, not yet copied; the first no longer works
    row.get_by_test_id("account-reset-link").click()
    expect(page.get_by_test_id("reset-link-url")).not_to_have_value(first)
    expect(page.get_by_test_id("reset-link-copy")).to_have_text("Copy")
    link = copy_link(page, "reset-link", browser_name)
    assert link.startswith(f"{instance.url}/reset#token=") and link != first
    log = instance.log.read_text()
    assert f"account={anna} link={first}" in log and f"account={anna} link={link}" in log
    other.goto(first)
    expect(other.get_by_test_id("reset-invalid")).to_contain_text("invalid")

    # Anna opens the link, sets a new password, and signs in with it; the old one no longer works
    other.goto(link)
    expect(other.locator("#email")).to_have_value(anna)
    other.locator("#password").fill(NEW_PASSWORD)
    other.locator("button[type=submit]").click()
    expect(other.get_by_test_id("login-notice")).to_have_text("Your new password has been saved. Sign in with it.")
    other.locator("#email").fill(anna)
    other.locator("#password").fill(PASSWORD)
    other.locator("button[type=submit]").click()
    expect(other.get_by_test_id("form-error")).to_have_text("Email or password is wrong.")
    browser_login(other, instance.url, anna, NEW_PASSWORD)
    expect(other.locator(".account-name")).to_have_text("Anna")
    # The link is used up
    third = browser.new_context().new_page()
    third.goto(link)
    expect(third.get_by_test_id("reset-invalid").get_by_role("alert")).to_have_text(RESET_INVALID)

    # Anna is disabled in another tab while the list still offers her a reset link: refused, no link shown (not the
    # one before either); after reloading, a disabled account has no reset button
    row.get_by_test_id("account-reset-link").click()
    expect(page.get_by_test_id("reset-link")).to_be_visible()
    admin = api_client(instance.url)
    admin.post("/api/auth/login", json={"email": "admin@example.test", "password": ADMIN_PASSWORD}).raise_for_status()
    accounts = {a["email"]: a["id"] for a in admin.get("/api/admin/accounts").json()["accounts"]}
    admin.patch(f"/api/admin/accounts/{accounts[anna]}", json={"disabled": True}).raise_for_status()
    admin.close()
    row.get_by_test_id("account-reset-link").click()
    expect(page.get_by_role("alert").filter(has_text="This account is disabled.")).to_be_visible()
    expect(page.get_by_test_id("reset-link")).to_have_count(0)
    page.reload()
    expect(row).to_have_attribute("data-disabled", "true")
    expect(row.get_by_test_id("account-reset-link")).to_have_count(0)
    admin_row = page.locator('[data-testid="account-row"][data-email="admin@example.test"]')
    expect(admin_row.get_by_test_id("account-reset-link")).to_have_count(1)

    log = instance.log.read_text()
    assert "Traceback" not in log
    assert ADMIN_PASSWORD not in log and PASSWORD not in log and NEW_PASSWORD not in log
    other.context.close()
    third.context.close()


def test_the_forgot_password_page_does_not_tell_that_there_is_no_mail_server(page: Page, instance_without_mail):
    """The same texts as with a mail server (test_password_reset_flow.py); the link goes to the log only."""
    instance = instance_without_mail
    browser_setup_admin(page, instance)
    page.get_by_test_id("logout").click()
    page.get_by_test_id("forgot-link").click()
    expect(page).to_have_url(f"{instance.url}/forgot")
    expect(page.locator("form.card > h1 + p")).to_have_text(FORGOT_INTRO)
    page.locator("#email").fill("admin@example.test")
    page.locator("button[type=submit]").click()
    expect(page.get_by_test_id("forgot-sent").get_by_role("status")).to_have_text(FORGOT_SENT)
    expect(page.get_by_test_id("forgot-sent")).not_to_contain_text("mail server")
