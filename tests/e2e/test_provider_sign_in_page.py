"""The sign-in page with another authentication than the password.

An authentication of a package (the stand-in `auth.token` of tests/providers/standin, in the shape
of single sign-on) signs people in through routes of its own; the password login
(POST /api/auth/login) is not there. The session tells the web interface which authentication the
application has (`signIn`), and the sign-in page shows a message instead of a form that could only
fail; so do the page for a forgotten password and the reset link, whose password could not sign in.
The setup and the invitation keep their forms, without a password: with them a person gets the
account that the authentication signs in, and there are no passwords. Neither does the
administration offer reset links. With the built-in authentication the pages keep their forms.
"""

import os
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlencode

import httpx
import pytest
from playwright.sync_api import Page, expect

from conftest import (
    Instance,
    _instance,
    browser_setup_admin,
    interface_texts,
    unique_email,
    wait_for_mail_matching,
)
from tool_site import STANDIN, STANDIN_ENTRY_POINTS, distribution

pytestmark = pytest.mark.e2e

ADMIN = "admin@example.test"
MESSAGE = "Sign-in is handled by your provider. Ask your administrator how to sign in."


@pytest.fixture
def token_auth(tmp_path: Path) -> Iterator[Instance]:
    """An instance with the authentication of the stand-in package; everything else built in."""
    site = distribution(tmp_path / "site", "manypens-standin", STANDIN_ENTRY_POINTS, [STANDIN])
    env = {
        "PYTHONPATH": os.pathsep.join(p for p in (str(site), os.environ.get("PYTHONPATH")) if p),
        "MP_DATA_DIR": str(tmp_path / "data"),
        "MP_SMTP_HOST": "",
        "MP_AUTH": "token",
    }
    yield from _instance(tmp_path, env)


def provider_setup_admin(page: Page, instance: Instance, email: str = ADMIN) -> None:
    """The setup of the first account with another authentication: no password; afterwards the page
    is signed in and shows the administration area."""
    page.goto(f"{instance.url}/setup")
    page.locator("#setupKey").fill(instance.setup_key or "")
    page.locator("#email").fill(email)
    page.locator("#name").fill("Ada Admin")
    expect(page.locator("#password")).to_have_count(0)
    page.locator("button[type=submit]").click()
    page.get_by_test_id("admin-area").wait_for()


def test_another_authentication_gets_a_message_instead_of_the_form(
    page: Page, token_auth: Instance
):
    url = token_auth.url
    assert httpx.get(f"{url}/api/session").json()["signIn"] == "token"
    # The setup of the first account stays with the platform
    provider_setup_admin(page, token_auth)
    page.get_by_test_id("logout").click()
    expect(page).to_have_url(f"{url}/login")

    card = page.get_by_test_id("login-provider")
    expect(card.locator("h1")).to_have_text("Sign in")
    expect(card.get_by_role("status")).to_have_text(MESSAGE)
    expect(page.get_by_test_id("login-logo")).to_be_visible()
    # Nothing to fill in or send: no fields, no submit button, no link for a forgotten password
    expect(page.locator("input")).to_have_count(0)
    expect(page.locator("button[type=submit]")).to_have_count(0)
    expect(page.get_by_test_id("forgot-link")).to_have_count(0)
    expect(page.get_by_test_id("form-error")).to_have_count(0)

    # The authentication itself signs people in, through its own routes
    page.goto(f"{url}/api/auth/token/start?email={ADMIN}")
    expect(page.get_by_test_id("home")).to_be_visible()


def test_the_message_is_in_both_languages():
    en, de = interface_texts("en")["login.provider"], interface_texts("de")["login.provider"]
    assert en == MESSAGE
    assert de
    assert de != en


def test_the_built_in_authentication_keeps_the_form(page: Page, fresh_instance: Instance):
    assert httpx.get(f"{fresh_instance.url}/api/session").json()["signIn"] == "password"
    browser_setup_admin(page, fresh_instance, ADMIN)
    page.get_by_test_id("logout").click()
    expect(page.locator("#email")).to_be_visible()
    expect(page.locator("#password")).to_be_visible()
    expect(page.get_by_test_id("login-provider")).to_have_count(0)


def expect_the_message(page: Page, text: str, heading: str) -> None:
    card = page.get_by_test_id("login-provider")
    expect(card.locator("h1")).to_have_text(heading)
    expect(card.get_by_role("status")).to_have_text(text)
    expect(page.locator("input")).to_have_count(0)
    expect(page.locator("button[type=submit]")).to_have_count(0)


def test_the_forgotten_password_and_the_reset_link_get_the_message(
    page: Page, token_auth: Instance
):
    url = token_auth.url
    provider_setup_admin(page, token_auth)
    page.get_by_test_id("logout").click()
    expect(page).to_have_url(f"{url}/login")
    # Under the heading of the page they stand for
    for path, heading in (("/forgot", "Forgot password"), ("/reset#token=a", "Set a new password")):
        page.goto(f"{url}{path}")
        expect_the_message(page, MESSAGE, heading)
    # The invitation keeps its page (here the notice without a link from an invitation; with one,
    # test_the_invitation_asks_for_no_password)
    page.goto(f"{url}/register")
    expect(page.get_by_test_id("login-provider")).to_have_count(0)
    expect(page.locator("h1")).to_have_text("Register")

    # A reset link opened while signed in, in the language of the account
    page.goto(f"{url}/api/auth/token/start?email={ADMIN}")
    expect(page.get_by_test_id("home")).to_be_visible()
    csrf = page.request.get(f"{url}/api/session").json()["csrfToken"]
    changed = page.request.patch(
        f"{url}/api/account", data={"language": "de"}, headers={"X-CSRF-Token": csrf}
    )
    assert changed.ok
    page.goto(f"{url}/reset#token=from-a-mail")
    de = interface_texts("de")
    expect_the_message(page, de["login.provider"], de["reset.title"])


def test_the_built_in_authentication_keeps_the_password_pages(page: Page, fresh_instance: Instance):
    url = fresh_instance.url
    email = unique_email("ada")  # the reset mail of this test, not one of another
    page.goto(f"{url}/forgot")
    expect(page).to_have_url(f"{url}/setup")  # a fresh instance leads to the setup first
    browser_setup_admin(page, fresh_instance, email)
    page.get_by_test_id("logout").click()
    # Signed out before the page is left: going to /forgot earlier would cancel the sign-out or
    # overtake it, and the session that is still valid leads from /forgot to the start page
    expect(page).to_have_url(f"{url}/login")
    page.goto(f"{url}/forgot")
    page.locator("#email").fill(email)
    page.locator("button[type=submit]").click()
    expect(page.get_by_test_id("forgot-sent")).to_be_visible()
    link = wait_for_mail_matching(email, r"/reset#token=[A-Za-z0-9_-]+").group(0)
    # The reset link from the mail opens the form for the new password
    page.goto(f"{url}{link}")
    expect(page.locator("h1")).to_have_text("Set a new password")
    expect(page.locator("#email")).to_have_value(email)
    expect(page.locator("#password")).to_be_visible()
    expect(page.locator("button[type=submit]")).to_be_visible()
    expect(page.get_by_test_id("login-provider")).to_have_count(0)
    # A link that is not valid gets the notice of the reset page
    page.goto(f"{url}/reset#token=from-a-mail")
    expect(page.get_by_test_id("reset-invalid")).to_be_visible()


def test_the_invitation_asks_for_no_password(page: Page, token_auth: Instance):
    url = token_auth.url
    provider_setup_admin(page, token_auth)
    # No reset links in the administration: there are no passwords (no mail server here, so the
    # built-in authentication offers them, test_links_without_mail_server.py)
    expect(page.get_by_test_id("account-row")).to_have_count(1)
    expect(page.get_by_test_id("account-toggle")).to_have_count(0)  # the own account
    expect(page.get_by_test_id("account-reset-link")).to_have_count(0)
    csrf = page.request.get(f"{url}/api/session").json()["csrfToken"]
    email = unique_email("ben")
    invited = page.request.post(
        f"{url}/api/admin/invitations", data={"email": email}, headers={"X-CSRF-Token": csrf}
    )
    assert invited.status == 201, invited.text()
    link = invited.json()["link"]
    page.get_by_test_id("logout").click()
    expect(page).to_have_url(f"{url}/login")

    page.goto(link)
    expect(page.locator("h1")).to_have_text("Register")
    intro = interface_texts("en")["register.introProvider"]
    expect(page.get_by_text(intro)).to_be_visible()
    expect(page.locator("#email")).to_have_value(email)
    expect(page.locator("#password")).to_have_count(0)
    page.locator("#name").fill("Ben")
    page.locator("button[type=submit]").click()
    expect(page.get_by_test_id("home")).to_be_visible()
    account = page.request.get(f"{url}/api/session").json()["account"]
    assert account["email"] == email
    assert account["name"] == "Ben"

    # From then on the authentication signs Ben in
    page.get_by_test_id("logout").click()
    expect(page).to_have_url(f"{url}/login")
    page.goto(f"{url}/api/auth/token/start?{urlencode({'email': email})}")
    expect(page.get_by_test_id("home")).to_be_visible()

    # The admin sees Ben, without a reset link
    page.goto(f"{url}/api/auth/token/start?email={ADMIN}")
    page.goto(f"{url}/admin")
    expect(page.get_by_test_id("account-row")).to_have_count(2)
    expect(page.get_by_test_id("account-toggle")).to_have_count(1)
    expect(page.get_by_test_id("account-reset-link")).to_have_count(0)


def test_the_page_of_the_invitation_without_a_password_is_in_both_languages():
    en, de = interface_texts("en"), interface_texts("de")
    for key in ("register.introProvider", "error.password_sign_in_disabled"):
        assert en[key]
        assert de[key]
        assert de[key] != en[key]
    assert en["register.introProvider"] != en["register.intro"]
