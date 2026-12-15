"""Creating an invitation, the mail in the test mailbox, exactly one registration, signing in. With a mail server the
administrator sees the invitation link as well (in case the mail does not arrive), but cannot create password reset
links: the person requests one by mail."""

import pytest
from playwright.sync_api import Browser, Page, expect

from conftest import browser_setup_admin, invitation_token, unique_email, wait_for_mail

pytestmark = pytest.mark.e2e

PASSWORD = "annas-long-password"


def test_invitation_allows_exactly_one_registration(page: Page, browser: Browser, fresh_instance):
    url = fresh_instance.url
    anna = unique_email("anna")
    browser_setup_admin(page, fresh_instance)

    # 1. Create the invitation: it appears in the list, a mail with the link is in the test mailbox
    # Inviting opens a dialog with the focus in the email field; after sending, the dialog closes
    page.get_by_test_id("invite-open").click()
    dialog = page.get_by_test_id("invite-form")
    expect(dialog).to_have_accessible_name("Invite someone")
    expect(page.locator("#invite-email")).to_have_accessible_name("Email")
    expect(page.locator("#invite-email")).to_be_focused()
    page.locator("#invite-email").fill(anna)
    invite = dialog.locator("button[type=submit]")
    expect(invite).to_have_text("Invite")
    invite.click()
    expect(dialog).to_have_count(0)
    expect(page.get_by_test_id("invite-sent")).to_have_text(f"Invitation sent to {anna}.")
    expect(page.get_by_test_id("invitation-row").filter(has_text=anna)).to_contain_text("open")
    mail = wait_for_mail(anna)
    link = f"{url}/register#token={invitation_token(mail)}"
    assert link in mail
    # The administrator sees the same link, to copy it in case the mail does not arrive
    expect(page.get_by_test_id("invite-link-hint")).to_have_text(
        "The email has been sent. In case it does not arrive (for example because it ends up in spam), you can copy "
        "the link and send it yourself."
    )
    expect(page.get_by_test_id("invite-link-url")).to_have_value(link)
    # No password reset links from the administrator with a mail server
    expect(page.get_by_test_id("account-row")).to_have_count(1)
    expect(page.get_by_test_id("account-reset-link")).to_have_count(0)

    # 2. Open the link in another browser, set name and password: the account is created and signed in
    other = browser.new_context()
    p2 = other.new_page()
    p2.goto(link)
    expect(p2.locator("#email")).to_have_value(anna)
    p2.locator("#name").fill("Anna")
    # A password that is too short: message
    p2.locator("#password").fill("short")
    expect(p2.locator("button[type=submit]")).to_have_text("Create account")
    p2.locator("button[type=submit]").click()
    expect(p2.get_by_test_id("form-error")).to_have_text("The password must be at least 10 characters long.")
    p2.locator("#password").fill(PASSWORD)
    p2.locator("button[type=submit]").click()
    expect(p2.get_by_role("heading", name="Workspaces", level=1)).to_be_visible()
    expect(p2.locator(".account-name")).to_have_text("Anna")
    expect(p2).to_have_url(f"{url}/draw")
    expect(p2.get_by_test_id("nav-admin")).to_have_count(0)

    # 3. Open the same link again: refused with a clear message
    third = browser.new_context()
    p3 = third.new_page()
    p3.goto(link)
    expect(p3.get_by_test_id("register-invalid")).to_contain_text("already been used")
    expect(p3.locator("#password")).to_have_count(0)
    page.reload()
    expect(page.get_by_test_id("invitation-row").filter(has_text=anna)).to_contain_text("used")

    # 4. Sign out, sign in with the right password; wrong password: neutral message
    p2.get_by_test_id("logout").click()
    expect(p2).to_have_url(f"{url}/login")
    p2.locator("#email").fill(anna)
    p2.locator("#password").fill("wrong-password")
    p2.locator("button[type=submit]").click()
    expect(p2.get_by_test_id("form-error")).to_have_text("Email or password is wrong.")
    p2.locator("#password").fill(PASSWORD)
    p2.locator("button[type=submit]").click()
    expect(p2.get_by_role("heading", name="Workspaces", level=1)).to_be_visible()
    expect(p2.locator(".account-name")).to_have_text("Anna")
    other.close()
    third.close()
