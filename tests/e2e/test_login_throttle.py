"""After 10 failed attempts the sign-in page shows the throttling with the waiting time; afterwards signing in
works again. The time window for the test is 15 s (default 15 min); with 4 s the first failed attempts already
dropped out again before the tenth under load (Argon2, full parallel run)."""

import time

import pytest
from playwright.sync_api import Browser, expect

from conftest import ADMIN_PASSWORD, api_create_accounts

pytestmark = pytest.mark.e2e


@pytest.fixture
def instance(monkeypatch, request):
    monkeypatch.setenv("MP_LOGIN_WINDOW_SECONDS", "15")
    return request.getfixturevalue("fresh_instance")


def test_login_page_shows_throttling(browser: Browser, instance):
    email = api_create_accounts(instance, ["Anna"])["Anna"]
    page = browser.new_context().new_page()
    page.goto(f"{instance.url}/login")
    page.locator("#email").fill(email)
    for _ in range(10):
        page.locator("#password").fill("wrong-password")
        with page.expect_response("**/api/auth/login") as resp:
            page.locator("button[type=submit]").click()
        assert resp.value.status == 401
        expect(page.get_by_test_id("form-error")).to_have_text("Email or password is wrong.")
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()
    expect(page.get_by_test_id("form-error")).to_contain_text("Too many requests. Please try again in")
    # Once the window has passed signing in works again: keep trying until then (at most 30 s)
    welcome = page.get_by_role("heading", name="Workspaces", level=1)
    deadline = time.monotonic() + 30
    while not welcome.is_visible() and time.monotonic() < deadline:
        page.wait_for_timeout(2000)  # the window of the server is real time: try again every 2 s until it is over
        if not welcome.is_visible():
            page.locator("button[type=submit]").click()
    expect(welcome).to_be_visible()
    page.context.close()
