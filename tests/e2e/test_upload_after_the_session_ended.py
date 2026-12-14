"""An upload after the session ended on the server leads to the sign-in.

The session of an open board ends on the server (here signed out from another client with the same
cookie; as well when it expires). The board stays open, and the next upload of an image gets
401 not_authenticated (tests/test_ended_session.py): the web interface ends the session and goes
to the sign-in page, as on any other request, instead of reporting an error in the editor.

A page that needs no account stays where it is: a request sent while signed in that is answered
with 401 only after the sign-out does not take the person from the page for a forgotten password
back to the sign-in page.
"""

import io
import re

import httpx
import pytest
from editor_helpers import create_board, eventually, open_board, tool
from PIL import Image as PilImage
from playwright.sync_api import Browser, Page, Route, expect

from conftest import browser_setup_admin

pytestmark = pytest.mark.e2e


def png() -> bytes:
    out = io.BytesIO()
    PilImage.new("RGB", (8, 8), (200, 40, 40)).save(out, "PNG")
    return out.getvalue()


def test_an_upload_after_the_session_ended_leads_to_the_sign_in(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup)
    cookies = {c["name"]: c["value"] for c in page.context.cookies()}
    assert "mp_csrf" not in cookies  # a signed-in browser has the token of its session only
    with httpx.Client(base_url=setup.url, cookies={"mp_session": cookies["mp_session"]}) as other:
        token = other.get("/api/session").json()["csrfToken"]
        other.post("/api/auth/logout", headers={"X-CSRF-Token": token}).raise_for_status()
    expect(page.get_by_test_id("board-sync")).to_have_attribute("data-synced", "true")

    tool(page, "image")
    image = {"name": "red.png", "mimeType": "image/png", "buffer": png()}
    page.get_by_test_id("image-input").set_input_files(files=[image])
    expect(page).to_have_url(re.compile(r"/login$"), timeout=10000)
    expect(page.locator("#email")).to_be_visible()
    page.context.close()


def test_a_late_answer_after_the_sign_out_keeps_the_page_without_an_account(page: Page, fresh_instance):
    url = fresh_instance.url
    browser_setup_admin(page, fresh_instance, "ada@example.test")
    # The requests of the start page for the workspaces (the page and the sidebar ask) wait in the browser until
    # the person is signed out
    held: list[Route] = []
    page.route(f"{url}/api/workspaces*", lambda route: held.append(route))
    with page.expect_request(f"{url}/api/workspaces*"):
        page.goto(f"{url}/")
    eventually(lambda: held, bool, timeout=5.0, page=page)  # its route follows right after the request
    page.get_by_test_id("logout").click()
    expect(page).to_have_url(f"{url}/login")
    page.get_by_test_id("forgot-link").click()
    expect(page).to_have_url(f"{url}/forgot")

    for route in list(held):
        with page.expect_response(f"{url}/api/workspaces*") as answer:
            route.continue_()
        assert answer.value.status == 401
    page.wait_for_load_state()
    page.locator("#email").fill("ada@example.test")
    page.locator("button[type=submit]").click()
    expect(page.get_by_test_id("forgot-sent")).to_be_visible()
    expect(page).to_have_url(f"{url}/forgot")
