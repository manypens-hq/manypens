"""Forgotten password in the browser: the reset mail arrives in the test mailbox (through the configured SMTP
server), its link sets a new password once. The mail is written in the language of the account; the pages before
signing in are English."""

import re

import pytest
from playwright.sync_api import Browser, Page, expect

from conftest import (
    ADMIN_PASSWORD,
    FORGOT_INTRO,
    FORGOT_SENT,
    RESET_INVALID,
    api_set_language,
    browser_setup_admin,
    interface_texts,
    unique_email,
    wait_for_mail,
    wait_for_message,
)
from manypens.core.texts import mail_text

pytestmark = pytest.mark.e2e

NEW_PASSWORD = "a-brand-new-password-123"


def reset_link(mail: str) -> str:
    match = re.search(r"http://\S+/reset#token=[A-Za-z0-9_-]+", mail)
    assert match, mail
    return match.group(0)


def words(text: str) -> str:
    """The text with every run of white space as one blank (mails arrive with other line ends)."""
    return " ".join(text.split())


def sign_in(page: Page, email: str, password: str) -> None:
    page.locator("#email").fill(email)
    page.locator("#password").fill(password)
    page.locator("button[type=submit]").click()


def test_forgot_password_sets_new_password_once(page: Page, browser: Browser, fresh_instance):
    url = fresh_instance.url
    admin = unique_email("admin")
    browser_setup_admin(page, fresh_instance, admin)
    page.get_by_test_id("logout").click()
    expect(page).to_have_url(f"{url}/login")

    # On the sign-in page "Forgot your password?", the email of an existing account: a message, a mail with a link
    page.get_by_test_id("forgot-link").click()
    expect(page).to_have_url(f"{url}/forgot")
    # The texts do not tell whether a mail server is configured (the same as without one)
    expect(page.locator("form.card > h1 + p")).to_have_text(FORGOT_INTRO)
    page.locator("#email").fill(admin)
    page.locator("button[type=submit]").click()
    sent = page.get_by_test_id("forgot-sent")
    expect(sent.get_by_role("status")).to_have_text(FORGOT_SENT, timeout=15_000)  # after the mail is sent
    message = sent.text_content()
    mail = wait_for_mail(admin)
    assert "Use this link to set a new password" in mail
    link = reset_link(mail)
    assert link.startswith(f"{url}/reset#token=")

    # An unknown email: the same message, no mail
    page.get_by_test_id("to-login").click()
    page.get_by_test_id("forgot-link").click()
    nobody = unique_email("nobody")
    page.locator("#email").fill(nobody)
    page.locator("button[type=submit]").click()
    expect(page.get_by_test_id("forgot-sent")).to_have_text(message, timeout=15_000)
    with pytest.raises(AssertionError):
        wait_for_mail(nobody, timeout=2)

    # Open the link, set a new password; signing in works with the new one and not with the old one
    other = browser.new_context()
    p2 = other.new_page()
    p2.goto(link)
    expect(p2.locator("#email")).to_have_value(admin)
    p2.locator("#password").fill("short")
    p2.locator("button[type=submit]").click()
    expect(p2.get_by_test_id("form-error")).to_have_text("The password must be at least 10 characters long.")
    p2.locator("#password").fill(NEW_PASSWORD)
    p2.locator("button[type=submit]").click()
    expect(p2).to_have_url(f"{url}/login")
    expect(p2.get_by_test_id("login-notice")).to_have_text("Your new password has been saved. Sign in with it.")
    sign_in(p2, admin, ADMIN_PASSWORD)
    expect(p2.get_by_test_id("form-error")).to_have_text("Email or password is wrong.")
    sign_in(p2, admin, NEW_PASSWORD)
    expect(p2.get_by_test_id("admin-area")).to_be_visible()

    # Open the same link again: refused. The page with the refusal is loaded, and it has no password field
    third = browser.new_context()
    p3 = third.new_page()
    p3.goto(link)
    expect(p3.get_by_test_id("reset-invalid")).to_contain_text("already been used")
    expect(p3.locator("#password")).to_have_count(0)
    other.close()
    third.close()


@pytest.mark.parametrize("language", ["en", "de"])
def test_reset_mail_in_the_language_of_the_account_and_pages_in_english(browser: Browser, fresh_instance, language):
    """The reset mail is the mail text of the server in the language of the account, word for word. Nobody is signed
    in while the password is reset, so the pages are English for either account; after signing in with the new
    password the interface has the language of the account again."""
    url = fresh_instance.url
    ctx = browser.new_context()
    page = ctx.new_page()
    admin = unique_email(language)
    page.goto(f"{url}/setup")
    expect(page.locator("#setupKey")).to_have_accessible_name("Setup key")
    page.locator("#setupKey").fill(fresh_instance.setup_key)
    expect(page.locator("#email")).to_have_accessible_name("Email")
    page.locator("#email").fill(admin)
    expect(page.locator("#name")).to_have_accessible_name("Name")
    page.locator("#name").fill("Ada Admin")
    expect(page.locator("#password")).to_have_accessible_name("Password")
    page.locator("#password").fill(ADMIN_PASSWORD)
    expect(page.locator("button[type=submit]")).to_have_text("Create admin account")
    page.locator("button[type=submit]").click()
    page.get_by_test_id("admin-area").wait_for()
    if language != "en":
        api_set_language(url, admin, language)
    page.get_by_test_id("logout").click()

    expect(page.get_by_test_id("forgot-link")).to_have_text("Forgot your password?")
    page.get_by_test_id("forgot-link").click()
    expect(page.locator("#email")).to_have_accessible_name("Email")
    page.locator("#email").fill(admin)
    expect(page.locator("button[type=submit]")).to_have_text("Request link")
    page.locator("button[type=submit]").click()
    # The answer comes after the mail is sent; under load that took more than 5 s
    expect(page.get_by_test_id("forgot-sent")).to_contain_text(
        "If there is an account for this address", timeout=15_000
    )
    message = wait_for_message(admin)
    mail = message["Text"]
    link = reset_link(mail)
    assert words(mail) == words(mail_text("reset.body", language, link=link))
    subject = "Reset your ManyPens password" if language == "en" else mail_text("reset.subject", language)
    assert message["Subject"] == subject
    assert (subject == "Reset your ManyPens password") == (language == "en")
    other = "de" if language == "en" else "en"
    assert words(mail) != words(mail_text("reset.body", other, link=link))
    in_english = "Use this link to set a new password (valid for 1 hour, can be used once):" in mail
    assert in_english == (language == "en")
    in_german = "Mit diesem Link setzt du ein neues Passwort (gültig 1 Stunde, nur einmal verwendbar):" in mail
    assert in_german == (language == "de")

    page.goto(link)
    expect(page.locator("html")).to_have_attribute("lang", "en")
    expect(page.locator("h1")).to_have_text("Set a new password")
    expect(page.locator("#password")).to_have_accessible_name("New password")
    page.locator("#password").fill(NEW_PASSWORD)
    expect(page.locator("button[type=submit]")).to_have_text("Save password")
    page.locator("button[type=submit]").click()
    expect(page.get_by_test_id("login-notice")).to_have_text("Your new password has been saved. Sign in with it.")
    sign_in(page, admin, NEW_PASSWORD)
    title = "Administration" if language == "en" else interface_texts(language)["admin.title"]
    assert (title == "Administration") == (language == "en")
    expect(page.get_by_test_id("admin-area").locator("h1")).to_have_text(title)
    expect(page.locator("html")).to_have_attribute("lang", language)
    ctx.close()


def test_invalid_link_is_refused(page: Page, fresh_instance):
    browser_setup_admin(page, fresh_instance)
    page.get_by_test_id("logout").click()
    expect(page).to_have_url(f"{fresh_instance.url}/login")  # signed out before the page is left
    page.goto(f"{fresh_instance.url}/reset#token=made-up")
    expect(page.get_by_test_id("reset-invalid").get_by_role("alert")).to_have_text(RESET_INVALID)
    page.goto(f"{fresh_instance.url}/reset")
    expect(page.get_by_test_id("reset-invalid")).to_be_visible()


def test_new_link_in_the_same_tab_shows_the_form(page: Page, fresh_instance):
    """An invalid link is open, then a valid one is pasted into the same tab (only the fragment changes)."""
    admin = unique_email("tab")
    browser_setup_admin(page, fresh_instance, admin)
    page.get_by_test_id("logout").click()
    page.get_by_test_id("forgot-link").click()
    page.locator("#email").fill(admin)
    page.locator("button[type=submit]").click()
    expect(page.get_by_test_id("forgot-sent")).to_be_visible(timeout=15_000)  # the mail is sent
    link = reset_link(wait_for_mail(admin))
    page.goto(f"{fresh_instance.url}/reset#token=made-up")
    expect(page.get_by_test_id("reset-invalid")).to_be_visible()
    page.goto(link)
    expect(page.locator("#password")).to_be_visible()
    expect(page.locator("#password")).to_have_accessible_name("New password")
    expect(page.locator("#email")).to_have_value(admin)
