"""An owner creates a read link through which anyone follows the board live without an account; a revoked read
link gives no access any more at once. A link can expire and need a password, which the guest gives before the board
opens; owners allow agents to manage read links in the settings of the workspace."""

import time

import pytest
from editor_helpers import create_board, drag, open_board, to_screen, tool, wait_synced
from multi_helpers import local, wait_local
from playwright.sync_api import Browser, Page, expect

pytestmark = pytest.mark.e2e
GONE = "This read link is invalid, has expired, or has been revoked."


def create_link(page: Page) -> str:
    page.get_by_test_id("board-share").click()
    dialog = page.get_by_test_id("share-dialog")
    dialog.get_by_test_id("share-create").click()
    url = dialog.get_by_test_id("share-url").input_value()
    dialog.get_by_test_id("share-copy").click()
    expect(dialog.get_by_test_id("share-copy")).to_have_text("Copied")
    return url


def open_guest(browser: Browser, url: str) -> Page:
    """A private window without an account."""
    ctx = browser.new_context(viewport={"width": 1280, "height": 800}, device_scale_factor=1)
    page = ctx.new_page()
    page.goto(url)
    wait_synced(page)
    return page


def test_read_link_live_and_revoke(browser: Browser, fresh_instance, browser_name):
    setup = create_board(fresh_instance, ("Anna", "Ben", "Carla"), roles={"Carla": "viewer"})
    bid = setup.board_id
    anna = open_board(browser, setup, "Anna")
    if browser_name == "chromium":
        anna.context.grant_permissions(["clipboard-read", "clipboard-write"])

    # Anna creates a read link in the dialog of the board and copies it
    url = create_link(anna)
    assert url.startswith(f"{setup.url}/draw/r#") and len(url) > len(setup.url) + 40
    if browser_name == "chromium":
        assert anna.evaluate("navigator.clipboard.readText()") == url
    dialog = anna.get_by_test_id("share-dialog")
    expect(dialog.get_by_test_id("share-link")).to_have_count(1)
    dialog.get_by_test_id("share-close").click()

    # A private window without an account: the board is shown, Anna's changes arrive live, nothing can be changed
    guest = open_guest(browser, url)
    expect(guest.get_by_test_id("board-role")).to_have_text("Read link · View only")
    # A guest saves nothing and is not told so: the board is live
    expect(guest.get_by_test_id("board-sync")).to_have_text("Live")
    expect(guest.get_by_test_id("logout")).to_have_count(0)  # not signed in
    # No shell, no way back and no name of the workspace: the link shows the board alone
    expect(guest.get_by_test_id("sidebar")).to_have_count(0)
    expect(guest.get_by_test_id("board-back")).to_have_count(0)
    expect(guest.get_by_text("Team A")).to_have_count(0)
    tool(anna, "rectangle")
    drag(anna, to_screen(anna, bid, 300, 100), to_screen(anna, bid, 420, 180))
    anna.keyboard.press("Escape")
    wait_local(guest, lambda s: len(s) == 1, timeout=2.0)
    for kind in ("rectangle", "ellipse", "freehand", "text"):
        expect(guest.get_by_test_id(f"tool-{kind}")).to_have_count(0)
    # Attempts to change something: delete, drag, duplicate; nothing changes for Anna. The guest can select the
    # element, but gets no style panel for it
    shown = local(guest)
    box = guest.get_by_test_id("board-canvas").bounding_box()
    guest.mouse.click(box["x"] + 300, box["y"] + 140)
    expect(guest.get_by_test_id("board-canvas")).not_to_have_attribute("data-selected", "")
    expect(guest.get_by_test_id("style-panel")).to_have_count(0)
    guest.keyboard.press("Delete")
    drag(guest, (box["x"] + 300, box["y"] + 140), (box["x"] + 600, box["y"] + 400))
    guest.keyboard.press("Control+d")
    # The editor changes its own state in the handler of an input and sends the change from there: the state of the
    # guest is unchanged right after the inputs, so nothing went to Anna either
    assert local(guest) == shown
    assert len(local(anna)) == 1 and next(iter(local(anna).values()))["x"] == 300
    expect(guest.get_by_test_id("participants")).to_contain_text("Anna")
    # With Anna as the only other person the guest still gets the list (it was once hidden as "alone on the
    # board"); the guest is named in it as well
    expect(guest.get_by_test_id("participants")).to_be_visible()
    expect(guest.get_by_test_id("participants-toggle")).to_have_accessible_name(
        "On this board: Guest (you), Anna. Open the list of names"
    )

    # Editors and viewers do not get the read link dialog
    for name in ("Ben", "Carla"):
        p = open_board(browser, setup, name)
        expect(p.get_by_test_id("board-share")).to_have_count(0)
        p.context.close()

    # A second read link; Anna revokes the first one
    second_url = create_link(anna)
    guest2 = open_guest(browser, second_url)
    dialog = anna.get_by_test_id("share-dialog")
    expect(dialog.get_by_test_id("share-link")).to_have_count(2)
    first_id = dialog.get_by_test_id("share-link").first.get_attribute("data-id")
    revoke = dialog.locator(f'[data-testid="share-link"][data-id="{first_id}"]').get_by_test_id("share-revoke")
    # Revoking asks first; Cancel keeps the link
    revoke.click()
    confirm = anna.get_by_test_id("share-revoke-dialog")
    expect(confirm).to_contain_text("The link stops working at once")
    confirm.get_by_role("button", name="Cancel").click()
    expect(confirm).to_have_count(0)
    expect(dialog.get_by_test_id("share-link")).to_have_count(2)
    expect(guest.get_by_test_id("board-canvas")).to_be_visible()
    revoke.click()
    start = time.monotonic()
    confirm.get_by_role("button", name="Revoke").click()
    expect(guest.get_by_test_id("readlink-message")).to_have_text(
        "The read link has expired or has been revoked. The board can no longer be viewed through it.", timeout=2000
    )
    assert time.monotonic() - start < 2.5
    expect(guest.get_by_test_id("board-canvas")).to_have_count(0)  # the board is no longer shown
    expect(dialog.get_by_test_id("share-link")).to_have_count(1)
    # opening the link again: refused
    guest.goto("about:blank")
    guest.goto(url)
    expect(guest.get_by_test_id("readlink-message")).to_have_text(GONE)
    guest.reload()
    expect(guest.get_by_test_id("readlink-message")).to_have_text(GONE)
    # The second link stays valid and live
    dialog.get_by_test_id("share-close").click()
    tool(anna, "ellipse")
    drag(anna, to_screen(anna, bid, 600, 100), to_screen(anna, bid, 720, 180))
    wait_local(guest2, lambda s: len(s) == 2, timeout=2.0)
    for p in (anna, guest, guest2):
        p.context.close()


def test_guest_stays_live_when_the_cookie_lost_the_link(browser: Browser, fresh_instance, browser_name):
    """The cookie of the browser keeps the links opened last; another tab may replace it with its own links. A view
    whose channel is refused then opens its link once more and stays live."""
    setup = create_board(fresh_instance, ("Anna",))
    bid = setup.board_id
    anna = open_board(browser, setup, "Anna")
    if browser_name == "chromium":
        anna.context.grant_permissions(["clipboard-read", "clipboard-write"])
    url = create_link(anna)
    anna.get_by_test_id("share-dialog").get_by_test_id("share-close").click()
    guest = open_guest(browser, url)

    # The cookie no longer holds the link, only others; the next connection is refused
    guest.context.add_cookies([{"name": "mp_read", "value": "x" * 43, "url": setup.url}])
    guest.context.set_offline(True)
    expect(guest.get_by_test_id("offline-hint")).to_be_visible(timeout=5000)
    guest.context.set_offline(False)
    expect(guest.get_by_test_id("offline-hint")).to_have_count(0, timeout=10000)

    tool(anna, "rectangle")
    drag(anna, to_screen(anna, bid, 300, 100), to_screen(anna, bid, 420, 180))
    anna.keyboard.press("Escape")
    wait_local(guest, lambda s: len(s) == 1, timeout=5.0)
    expect(guest.get_by_test_id("readlink-message")).to_have_count(0)
    assert any(c["name"] == "mp_read" for c in guest.context.cookies())
    for p in (anna, guest):
        p.context.close()


def test_the_read_links_dialog_takes_the_focus_and_closes_with_escape(browser: Browser, fresh_instance):
    """The dialog opened from the keyboard: the focus moves into it and stays there with Tab, the page behind it is
    inert, and Escape closes it with the focus back on the button that opened it."""
    setup = create_board(fresh_instance, ("Anna",))
    anna = open_board(browser, setup, "Anna")
    opener = anna.get_by_test_id("board-share")
    opener.focus()
    anna.keyboard.press("Enter")
    dialog = anna.get_by_test_id("share-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_test_id("share-create")).to_be_focused()
    expect(dialog).to_have_attribute("aria-modal", "true")
    for _ in range(4):
        anna.keyboard.press("Tab")
        assert dialog.evaluate("d => d.contains(document.activeElement)")
    assert opener.evaluate("b => !!b.closest('[inert]')")
    anna.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(opener).to_be_focused()

    # On a low phone screen with several links the body of the dialog scrolls; its buttons keep their height
    opener.click()
    for count in range(1, 5):
        dialog.get_by_test_id("share-create").click()
        expect(dialog.get_by_test_id("share-link")).to_have_count(count)
    anna.set_viewport_size({"width": 390, "height": 600})
    body = dialog.locator(".modal-body")
    assert body.evaluate("b => b.scrollHeight > b.clientHeight")
    for button in (dialog.get_by_test_id("share-create"), dialog.get_by_test_id("share-revoke").first):
        assert button.evaluate("b => b.getBoundingClientRect().height") >= 32
    assert dialog.evaluate("d => d.scrollWidth <= d.clientWidth")
    anna.context.close()


def test_read_link_with_password_and_expiry(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Ben"))
    anna = open_board(browser, setup, "Anna")
    anna.get_by_test_id("board-share").click()
    dialog = anna.get_by_test_id("share-dialog")
    # Valid for 7 days, with a password
    dialog.get_by_test_id("share-expiry").click()
    anna.get_by_role("option", name="7 days").click()
    dialog.get_by_test_id("share-with-password").check()
    dialog.get_by_label("Password", exact=True).fill("short")
    dialog.get_by_test_id("share-create").click()
    expect(dialog.get_by_role("alert")).to_have_text("The password must be at least 10 characters long.")
    expect(dialog.get_by_test_id("share-link")).to_have_count(0)
    dialog.get_by_label("Password", exact=True).fill("a long secret phrase")
    dialog.get_by_test_id("share-create").click()
    url = dialog.get_by_test_id("share-url").input_value()
    expect(dialog.get_by_test_id("share-password-note")).to_be_visible()
    link = dialog.get_by_test_id("share-link")
    expect(link).to_have_count(1)
    expect(link.get_by_test_id("share-link-password")).to_have_text("with password")
    expect(link.get_by_test_id("share-link-expiry")).to_contain_text("expires")
    dialog.get_by_test_id("share-close").click()

    # The guest is asked for the password before the board opens
    ctx = browser.new_context(viewport={"width": 1280, "height": 800}, device_scale_factor=1)
    guest = ctx.new_page()
    guest.goto(url)
    form = guest.get_by_test_id("readlink-password")
    expect(form).to_be_visible()
    expect(guest.get_by_test_id("board-canvas")).to_have_count(0)
    form.get_by_label("Password", exact=True).fill("not the password")
    form.get_by_test_id("readlink-password-submit").click()
    expect(guest.get_by_test_id("readlink-password-error")).to_have_text(
        "The password is wrong, or the link is invalid."
    )
    form.get_by_label("Password", exact=True).fill("a long secret phrase")
    form.get_by_test_id("readlink-password-submit").click()
    wait_synced(guest)
    expect(guest.get_by_test_id("board-role")).to_have_text("Read link · View only")
    ctx.close()


def test_owner_allows_agents_to_manage_read_links(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Ben"))
    anna = open_board(browser, setup, "Anna")
    anna.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    anna.get_by_test_id("read-link-settings-open").click()
    dialog = anna.get_by_test_id("read-link-settings")
    switch = dialog.get_by_test_id("read-link-agents")
    expect(switch).not_to_be_checked()
    switch.check()
    expect(switch).to_be_checked()
    dialog.get_by_test_id("read-link-settings-close").click()
    anna.reload()
    anna.get_by_test_id("read-link-settings-open").click()
    expect(anna.get_by_test_id("read-link-agents")).to_be_checked()
    # An editor has no such button
    ben = open_board(browser, setup, "Ben")
    ben.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    expect(ben.get_by_test_id("workspace")).to_be_visible()
    expect(ben.get_by_test_id("read-link-settings-open")).to_have_count(0)
