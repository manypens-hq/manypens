"""Leaving a board through the navigation of the shell ends the presence there: the shell unmounts the page of
Draw (web/src/tools.ts, ToolView.unmount), which closes the realtime connection of the board, and the others see
one participant less. On a board the top bar of the shell has its logo instead of the navigation."""

import pytest
from editor_helpers import create_board, open_board
from playwright.sync_api import Browser, expect

pytestmark = pytest.mark.e2e


def test_the_others_see_somebody_leave_a_board_through_the_shell(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Ben"))
    anna = open_board(browser, setup, "Anna")
    ben = open_board(browser, setup, "Ben")
    expect(ben.get_by_test_id("participant")).to_have_count(2, timeout=10000)

    # Anna leaves through the logo of the shell (the start page of the shell, then that of Draw)
    anna.get_by_test_id("header-logo").click()
    expect(anna.get_by_test_id("home")).to_be_visible()
    expect(ben.get_by_test_id("participant")).to_have_count(1, timeout=10000)

    # Back on the board (history of the browser), and away again
    anna.go_back()
    expect(anna.get_by_test_id("board-sync")).to_have_attribute("data-synced", "true", timeout=10000)
    expect(ben.get_by_test_id("participant")).to_have_count(2, timeout=10000)
    anna.get_by_test_id("header-logo").click()
    expect(anna.get_by_test_id("home")).to_be_visible()
    expect(ben.get_by_test_id("participant")).to_have_count(1, timeout=10000)
    anna.context.close()
    ben.context.close()
