"""The dark color scheme can be chosen in the settings and applies per browser.

Checked: the choice in the settings takes effect at once and after a reload, the canvas turns dark, the logo changes
to the variant for a dark background, another browser stays light. That the export and the PNG of the server stay
light is checked by tests/e2e/test_grid.py.
"""

import pytest
from editor_helpers import canvas_pixels, create_board, open_board, wait_synced
from playwright.sync_api import Browser, expect

pytestmark = pytest.mark.e2e


def test_dark_scheme_from_the_settings_applies_to_pages_and_canvas_in_this_browser(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup, view={"x": 0, "y": 0, "zoom": 1})
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    light_canvas = int(canvas_pixels(page)[500:600, 300:700].mean())
    assert light_canvas > 240

    page.goto(f"{setup.url}/settings")
    page.get_by_test_id("settings-theme-dark").check()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    expect(page.get_by_test_id("settings-theme-dark")).to_be_checked()
    # The mark of the sidebar stays on its light disc
    disc = page.get_by_test_id("header-logo").locator(".side-mark-image")
    assert disc.evaluate("e => getComputedStyle(e).backgroundColor") == "rgb(246, 244, 239)"
    bg = page.evaluate("getComputedStyle(document.body).backgroundColor")
    r, g, b = (int(v) for v in bg[bg.index("(") + 1 : bg.index(")")].split(",")[:3])
    assert max(r, g, b) < 80, bg

    page.goto(f"{setup.url}/draw/b/{setup.board_id}")
    wait_synced(page)
    assert int(canvas_pixels(page)[500:600, 300:700].mean()) < 80
    # The handle of the bars: its line has a contrast of at least 3:1 against the bar
    ratio = page.evaluate("""() => {
      const lum = (c) => { const [r, g, b] = c.match(/[\\d.]+/g).slice(0, 3).map(Number).map((v) => {
        v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; });
        return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
      const grip = document.querySelector('[data-testid="viewbar-grip"]');
      const fg = lum(getComputedStyle(grip, '::before').backgroundColor);
      const bg = lum(getComputedStyle(grip.closest('.viewbar')).backgroundColor);
      return (Math.max(fg, bg) + 0.05) / (Math.min(fg, bg) + 0.05);
    }""")
    assert ratio >= 3, ratio

    # Another browser (a context of its own) stays light: the choice belongs to the device, not to the account
    other = open_board(browser, setup, view={"x": 0, "y": 0, "zoom": 1})
    expect(other.locator("html")).to_have_attribute("data-theme", "light")

    # Back to light
    page.goto(f"{setup.url}/settings")
    page.get_by_test_id("settings-theme-light").check()
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    for p in (page, other):
        p.context.close()


def test_a_dark_operating_system_alone_does_not_darken_the_canvas(browser: Browser, fresh_instance):
    """Without a choice of its own the scheme once followed the operating system; on a computer set to dark the
    elements showed in converted colors. Now light applies until someone chooses "Dark" or "System"."""
    from conftest import browser_login

    setup = create_board(fresh_instance, ("Anna",))
    ctx = browser.new_context(viewport={"width": 1280, "height": 800}, device_scale_factor=1, color_scheme="dark")
    page = ctx.new_page()
    browser_login(page, setup.url, setup.emails["Anna"])
    page.evaluate("localStorage.setItem('manypens.grid', 'off')")
    page.goto(f"{setup.url}/draw/b/{setup.board_id}")
    wait_synced(page)
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    assert int(canvas_pixels(page)[500:600, 300:700].mean()) > 240

    page.goto(f"{setup.url}/settings")
    expect(page.get_by_test_id("settings-theme-light")).to_be_checked()
    page.get_by_test_id("settings-theme-system").check()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    expect(page.get_by_test_id("settings-theme-system")).to_be_checked()
    ctx.close()
