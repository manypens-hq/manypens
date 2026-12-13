"""A guest in several tabs is one person: one entry, one color.

If every connection of a guest had an ID of its own, someone who opened the same read link in two tabs would appear
to everyone as two guests with two colors and would see the own second tab as another guest. So every browser has a
random guest ID (cookie); different browsers stay different guests with different colors.
"""

import pytest
from editor_helpers import create_board, open_board, wait_synced
from playwright.sync_api import Browser, expect

pytestmark = pytest.mark.e2e


def guest_colors(page) -> list[str]:
    return page.locator('[data-testid="participant"][data-guest="true"]').evaluate_all(
        "els => els.map(e => getComputedStyle(e.querySelector('.dot')).backgroundColor)"
    )


def test_one_guest_in_two_tabs_is_one_participant(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    anna = open_board(browser, setup, "Anna")
    owner = setup.client("Anna")
    csrf = {"X-CSRF-Token": owner.get("/api/session").json()["csrfToken"]}
    token = owner.post(f"/api/boards/{setup.board_id}/read-links", headers=csrf).json()["token"]
    owner.close()
    url = f"{setup.url}/draw/r#{token}"

    guest_ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    tabs = [guest_ctx.new_page(), guest_ctx.new_page()]
    for tab in tabs:
        tab.goto(url)
        wait_synced(tab)
        box = tab.get_by_test_id("board-canvas").bounding_box()
        tab.mouse.move(box["x"] + 200, box["y"] + 200)
        tab.mouse.move(box["x"] + 240, box["y"] + 220)
    other_ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    other = other_ctx.new_page()
    other.goto(url)
    wait_synced(other)
    box = other.get_by_test_id("board-canvas").bounding_box()
    other.mouse.move(box["x"] + 300, box["y"] + 300)

    # Anna sees two guests (two browsers), not three, with different colors
    expect(anna.get_by_test_id("participant")).to_have_count(3, timeout=10000)  # Anna (you) + 2 guests
    colors = guest_colors(anna)
    assert len(colors) == 2 and colors[0] != colors[1], colors
    # The guest does not see the own second tab as another guest: the guest, Anna, the other guest
    for tab in tabs:
        expect(tab.get_by_test_id("participant")).to_have_count(3, timeout=10000)
        expect(tab.get_by_test_id("participants")).to_contain_text("Guest")
        expect(tab.locator('[data-testid="participant"] .dot.self')).to_have_count(1)
    guest_ctx.close()
    other_ctx.close()
    anna.context.close()
