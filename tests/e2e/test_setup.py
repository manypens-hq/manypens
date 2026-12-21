"""Setup in the browser with the one-time setup key; there is no open registration."""

import httpx
import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.e2e


def test_first_admin_only_via_setup_key(page: Page, fresh_instance):
    url, key = fresh_instance.url, fresh_instance.setup_key
    assert key, f"no setup key in the log: {fresh_instance.log.read_text()}"

    # A freshly started instance: the setup page asks for the key, there is no preset account
    page.goto(url)
    expect(page).to_have_url(f"{url}/setup")
    expect(page.locator("#setupKey")).to_be_visible()
    # The password field says before sending how long the password must be, as on the registration page
    expect(page.locator("#password-hint")).to_have_text("At least 10 characters.")
    expect(page.locator("#password")).to_have_attribute("aria-describedby", "password-hint")

    # A wrong key: an error message, no account
    page.locator("#setupKey").fill("AAAA-BBBB-CCCC-DDDD-EEEE-FFFF-GG")
    page.locator("#email").fill("admin@example.test")
    page.locator("#name").fill("Ada Admin")
    page.locator("#password").fill("a-really-long-password")
    page.locator("button[type=submit]").click()
    expect(page.get_by_test_id("form-error")).to_have_text("The setup key is wrong.")
    assert httpx.get(f"{url}/api/session").json()["setupRequired"] is True

    # The right key: the account is created and signed in, the administration area is shown
    page.locator("#setupKey").fill(key)
    page.locator("button[type=submit]").click()
    expect(page.get_by_test_id("admin-area")).to_be_visible()
    expect(page).to_have_url(f"{url}/admin")
    expect(page.get_by_test_id("admin-area")).to_contain_text("admin@example.test")

    # Sign out, open the setup page again and use the key once more: refused
    page.get_by_test_id("logout").click()
    expect(page).to_have_url(f"{url}/login")
    page.goto(f"{url}/setup")
    expect(page.get_by_test_id("setup-closed")).to_be_visible()
    with httpx.Client(base_url=url) as c:
        token = c.get("/api/session").json()["csrfToken"]
        r = c.post(
            "/api/setup",
            json={
                "setupKey": key,
                "email": "second@example.test",
                "name": "Second",
                "password": "a-really-long-password",
            },
            headers={"X-CSRF-Token": token},
        )
    assert r.status_code == 409

    # Registration without an invitation: the page and the API refuse
    page.goto(f"{url}/register")
    expect(page.get_by_test_id("register-invite-only")).to_be_visible()
    expect(page.locator("#password")).to_have_count(0)
    with httpx.Client(base_url=url) as c:
        token = c.get("/api/session").json()["csrfToken"]
        r = c.post(
            "/api/auth/register",
            json={"name": "Eve", "password": "a-really-long-password"},
            headers={"X-CSRF-Token": token},
        )
    assert r.status_code == 403

    # Signing in with the created account works
    page.goto(f"{url}/login")
    page.locator("#email").fill("admin@example.test")
    page.locator("#password").fill("a-really-long-password")
    page.locator("button[type=submit]").click()
    expect(page.get_by_test_id("admin-area")).to_be_visible()
