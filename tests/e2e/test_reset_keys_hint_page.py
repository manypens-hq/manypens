"""After a new password is set through a reset link, the access keys of the account stay valid. If it has valid keys,
the page after the reset says so next to the confirmation and names the section of the workspace where they are
revoked; without valid keys (none, or only revoked ones) there is no such hint. The same through a mailed link and
through a link of an administrator. Nobody is signed in during the reset, so the page is English for accounts of
either language; after signing in, the named section is there in the language of the account, the key still
active. The hint goes as soon as the page is left."""

import pytest
from playwright.sync_api import Browser, expect

from conftest import (
    ADMIN_PASSWORD,
    api_client,
    interface_texts,
    invitation_token,
    unique_email,
    wait_for_mail_matching,
)

pytestmark = pytest.mark.e2e

NEW_PASSWORD = "a-brand-new-password-123"
DONE = "Your new password has been saved. Sign in with it."
HINT = ("Your access keys remain valid. If you suspect misuse, revoke them in the workspace under "
        "“Access keys for agents (MCP)”.")


def create_account(admin, url: str, name: str, language: str) -> str:
    """Invites and registers an account through the invitation link of the answer (with and without mail), in
    `language`; it owns the workspace "Team <name>"."""
    email = unique_email(name.lower())
    link = admin.post("/api/admin/invitations", json={"email": email, "language": language}).json()["link"]
    client = api_client(url)
    try:
        client.post("/api/auth/register", json={"token": invitation_token(link), "name": name,
                                                "password": ADMIN_PASSWORD}).raise_for_status()
        assert client.get("/api/session").json()["account"]["language"] == language
        client.post("/api/workspaces", json={"name": f"Team {name}"}).raise_for_status()
    finally:
        client.close()
    return email


def create_key(url: str, email: str, *, revoke: bool) -> str:
    """A key of the account in its workspace, revoked at once if `revoke`; returns the ID of the workspace."""
    client = api_client(url)
    try:
        client.post("/api/auth/login", json={"email": email, "password": ADMIN_PASSWORD}).raise_for_status()
        (ws,) = [w["id"] for w in client.get("/api/workspaces").json()["workspaces"]]
        key = client.post(f"/api/workspaces/{ws}/keys", json={"name": "Agent", "role": "editor",
                                                              "expiresInDays": 30})
        key.raise_for_status()
        if revoke:
            client.delete(f"/api/workspaces/{ws}/keys/{key.json()['id']}").raise_for_status()
        return ws
    finally:
        client.close()


def reset_link(admin, url: str, email: str, way: str) -> str:
    if way == "mail":
        guest = api_client(url)
        try:
            guest.post("/api/auth/password-reset/request", json={"email": email}).raise_for_status()
        finally:
            guest.close()
        # The invitation mail went to the same address before; the reset mail is sent after the answer
        match = wait_for_mail_matching(email, r"http://\S+/reset#token=[A-Za-z0-9_-]+")
        return match.group(0)
    accounts = {a["email"]: a["id"] for a in admin.get("/api/admin/accounts").json()["accounts"]}
    return admin.post(f"/api/admin/accounts/{accounts[email]}/reset-link").json()["link"]


@pytest.mark.parametrize("language", ["en", "de"])
@pytest.mark.parametrize("way", ["mail", "admin"])
def test_the_page_after_the_reset_mentions_valid_access_keys(request, browser: Browser, way, language):
    instance = request.getfixturevalue("fresh_instance" if way == "mail" else "instance_without_mail")
    url = instance.url
    admin = api_client(url)
    admin.post("/api/setup", json={"setupKey": instance.setup_key, "email": "admin@example.test",
                                   "name": "Ada Admin", "password": ADMIN_PASSWORD}).raise_for_status()
    texts = interface_texts(language)
    keys = {"Kim": "valid", "Nils": "revoked", "Olga": "none"}
    emails = {name: create_account(admin, url, name, language) for name in keys}
    workspaces = {name: create_key(url, emails[name], revoke=kind == "revoked")
                  for name, kind in keys.items() if kind != "none"}

    for name, kind in keys.items():
        ctx = browser.new_context()
        page = ctx.new_page()
        page.goto(reset_link(admin, url, emails[name], way))
        expect(page.locator("#email")).to_have_value(emails[name])
        expect(page.locator("html")).to_have_attribute("lang", "en")
        page.locator("#password").fill(NEW_PASSWORD)
        page.locator("button[type=submit]").click()
        expect(page).to_have_url(f"{url}/login")
        expect(page.get_by_test_id("login-notice")).to_have_text(DONE)
        hint = page.get_by_test_id("login-keys-hint")
        if kind == "valid":
            expect(hint).to_have_text(HINT)
            expect(hint).to_have_attribute("role", "status")
            # Like the confirmation, the hint lasts only as long as the page is open: gone after leaving it,
            # coming back through the link, and going back in the history
            page.get_by_test_id("forgot-link").click()
            expect(page).to_have_url(f"{url}/forgot")
            expect(hint).to_have_count(0)
            page.get_by_test_id("to-login").click()
            expect(page).to_have_url(f"{url}/login")
            expect(page.locator("#email")).to_be_visible()
            expect(hint).to_have_count(0)
            expect(page.get_by_test_id("login-notice")).to_have_count(0)
            page.go_back()
            expect(page).to_have_url(f"{url}/forgot")
            page.go_back()
            expect(page).to_have_url(f"{url}/login")
            expect(page.locator("#email")).to_be_visible()
            expect(hint).to_have_count(0)
            expect(page.get_by_test_id("login-notice")).to_have_count(0)
        else:
            expect(hint).to_have_count(0)
            expect(page.get_by_text("access keys", exact=False)).to_have_count(0)

        # Signing in with the new password: the hint goes with the page; the interface has the language of the
        # account, the section the hint names is in the workspace, and the key in it is as it was
        page.locator("#email").fill(emails[name])
        page.locator("#password").fill(NEW_PASSWORD)
        page.locator("button[type=submit]").click()
        page.get_by_test_id("home").wait_for()
        expect(page.locator("html")).to_have_attribute("lang", language)
        expect(page.get_by_test_id("login-keys-hint")).to_have_count(0)
        if kind != "none":
            page.goto(f"{url}/draw/w/{workspaces[name]}")
            section = page.get_by_test_id("api-keys")
            expect(section.locator("h2").first).to_have_text(texts["keys.title"])
            status = "keys.status.active" if kind == "valid" else "keys.status.revoked"
            expect(section.get_by_test_id("key-status")).to_have_text(texts[status])
        ctx.close()
    admin.close()
    assert "Traceback" not in instance.log.read_text()


@pytest.mark.parametrize("language", ["en", "de"])
def test_the_reset_says_it_is_done_while_another_account_is_signed_in(browser: Browser, instance_without_mail,
                                                                       language):
    """Another account is signed in in this browser when the reset link is opened. Setting the password does not
    end that session, so there is no sign-in page to show the confirmation: the page of the link shows it, with the
    hint on the access keys, and names the account that is still signed in (in its language)."""
    url = instance_without_mail.url
    admin = api_client(url)
    admin.post("/api/setup", json={"setupKey": instance_without_mail.setup_key, "email": "admin@example.test",
                                   "name": "Ada Admin", "password": ADMIN_PASSWORD}).raise_for_status()
    kim = create_account(admin, url, "Kim", "en")
    create_key(url, kim, revoke=False)
    olga = create_account(admin, url, "Olga", language)
    texts = interface_texts(language)

    page = browser.new_context().new_page()
    page.goto(f"{url}/login")
    page.locator("#email").fill(olga)
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()
    page.get_by_test_id("home").wait_for()
    page.goto(reset_link(admin, url, kim, "admin"))
    expect(page.locator("#email")).to_have_value(kim)
    page.locator("#password").fill(NEW_PASSWORD)
    page.locator("button[type=submit]").click()

    done = page.get_by_test_id("reset-done")
    expect(done.get_by_test_id("reset-notice")).to_have_text(texts["reset.saved"])
    hint = texts["reset.keysHint"].replace("{section}", texts["keys.title"])
    expect(done.get_by_test_id("reset-keys-hint")).to_have_text(hint)
    expect(done.get_by_test_id("reset-signed-in")).to_have_text(texts["reset.otherAccount"].replace("{name}", "Olga"))
    expect(page).to_have_url(f"{url}/reset")
    expect(page.locator(".account-name")).to_have_text("Olga")

    # Signing out, then in with the new password
    page.get_by_test_id("logout").click()
    page.locator("#email").fill(kim)
    page.locator("#password").fill(NEW_PASSWORD)
    page.locator("button[type=submit]").click()
    expect(page.locator(".account-name")).to_have_text("Kim")
    page.context.close()
    admin.close()
