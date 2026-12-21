"""The ManyPens brand in the interface: favicon, logo on the sign-in page, the mark in the sidebar, colors."""

import re
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect

from conftest import api_create_accounts, browser_setup_admin

pytestmark = pytest.mark.e2e
WEB = Path(__file__).resolve().parents[2] / "web"
PUBLIC = WEB / "public"
BRAND_COLORS = WEB / "src" / "brand.css"
STYLES = WEB / "src" / "styles.css"


def image_box(page: Page, test_id: str) -> dict:
    """Rendered size, loaded image size and position of a logo."""
    return page.get_by_test_id(test_id).evaluate("""el => {
        const img = el.tagName === 'IMG' ? el : el.querySelector('img');
        const r = img.getBoundingClientRect();
        return { width: r.width, height: r.height, natural: img.naturalWidth, complete: img.complete,
                 src: img.getAttribute('src'), alt: img.alt,
                 top: r.top, left: r.left, bottom: r.bottom, right: r.right };
    }""")


def test_favicon_set_is_linked_and_served(page: Page, app_url: str):
    page.goto(f"{app_url}/login")
    expect(page).to_have_title("ManyPens")
    icons = page.eval_on_selector_all(
        "link[rel~=icon], link[rel=apple-touch-icon], link[rel=manifest]",
        "els => els.map(e => [e.rel, e.getAttribute('href')])",
    )
    assert ["icon", "/favicon.ico"] in icons and ["icon", "/favicon.svg"] in icons
    assert ["apple-touch-icon", "/apple-touch-icon.png"] in icons and [
        "manifest",
        "/manifest.webmanifest",
    ] in icons
    # Served as they are in web/public (ICO and PNG byte for byte)
    for name, kind in [("favicon.ico", "image/"), ("apple-touch-icon.png", "image/png")]:
        r = httpx.get(f"{app_url}/{name}")
        assert r.status_code == 200 and r.headers["content-type"].startswith(kind)
        assert r.content == (PUBLIC / name).read_bytes()
    manifest = httpx.get(f"{app_url}/manifest.webmanifest")
    assert manifest.headers["content-type"].startswith("application/manifest+json")
    assert manifest.json()["name"] == "ManyPens"
    # The browser loads the SVG favicon as an image
    assert (
        page.evaluate("""async () => { const i = new Image(); i.src = '/favicon.svg';
        await i.decode(); return i.naturalWidth; }""")
        > 0
    )


def test_login_page_shows_the_mark_with_clear_space(page: Page, fresh_instance):
    # An instance of its own with completed setup; otherwise /login redirects to /setup
    api_create_accounts(fresh_instance, [])
    page.goto(f"{fresh_instance.url}/login")
    logo = page.get_by_test_id("login-logo")
    expect(logo).to_be_visible()
    expect(page.get_by_role("heading", name="Sign in")).to_be_visible()
    # Below the heading: where people sign in, the name of the application and the host of this instance
    host = fresh_instance.url.split("://", 1)[1]
    expect(page.get_by_test_id("login-host")).to_have_text(f"ManyPens on {host}")
    # Right after it appears the form may still move by a few pixels under load. So wait until the position stays
    # the same across two frames, and measure mark, column and heading in one step.
    box, column, heading = page.evaluate("""async () => {
        const frame = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
        const img = document.querySelector('[data-testid="login-logo"]');
        const at = () => JSON.stringify([img.getBoundingClientRect(), document.querySelector('form.card h1')
            .getBoundingClientRect()]);
        for (let last = '', i = 0; i < 50; i++) {
            await frame(); const now = at(); if (now === last) break; last = now;
        }
        const rect = (el) => { const r = el.getBoundingClientRect(); return { x: r.x, y: r.y, width: r.width }; };
        const r = img.getBoundingClientRect();
        return [{ width: r.width, height: r.height, natural: img.naturalWidth, complete: img.complete,
                  src: img.getAttribute('src'), alt: img.alt, top: r.top, left: r.left, bottom: r.bottom },
                rect(document.querySelector('.auth-form')), rect(document.querySelector('form.card h1'))];
    }""")
    assert box["complete"] and box["natural"] > 0 and box["alt"] == "ManyPens"
    assert box["src"] == "/logo-mark.svg"
    assert box["width"] == pytest.approx(44, abs=0.5) and box["height"] == pytest.approx(44, abs=0.5)
    clear = box["width"] / 2  # clear space: the radius of the disc
    assert heading["y"] - box["bottom"] >= clear - 0.5
    assert box["left"] - column["x"] >= clear


def test_login_page_shows_the_light_mark_in_the_dark(browser, fresh_instance):
    api_create_accounts(fresh_instance, [])
    page = browser.new_context().new_page()
    page.goto(f"{fresh_instance.url}/login")
    expect(page.get_by_test_id("login-logo")).to_have_attribute("src", "/logo-mark.svg")
    # The dark scheme applies once it is chosen (it is kept in the browser)
    page.evaluate("localStorage.setItem('manypens.theme', 'dark')")
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    expect(page.get_by_test_id("login-logo")).to_have_attribute("src", "/logo-mark-reversed.svg")
    page.context.close()


def test_sidebar_shows_the_mark_and_brand_colors(page: Page, fresh_instance):
    browser_setup_admin(page, fresh_instance)
    link = page.get_by_test_id("header-logo")
    expect(link).to_be_visible()
    expect(link).to_have_text("ManyPens")
    expect(link.locator(".side-mark-image")).to_have_attribute("src", "/logo-mark.svg")
    mark = link.locator(".side-mark-image").bounding_box()
    assert mark["width"] == pytest.approx(22, abs=0.5) and mark["height"] == pytest.approx(22, abs=0.5)
    # The mark stands inside the sidebar, clear of its edges
    side = page.get_by_test_id("sidebar").bounding_box()
    assert mark["x"] - side["x"] >= 14 and mark["y"] - side["y"] >= 14
    # The logo leads to the start page
    link.click()
    expect(page).to_have_url(re.compile(r"/draw$"))
    # Colors: the page in the page color of the interface (a gray a step below the paper of the brand, so that
    # white cards stand out), buttons in the ink of brand.css
    tokens = dict(re.findall(r"(--mp-[a-z]+):\s*(#[0-9a-f]{6})", BRAND_COLORS.read_text()))
    page_color = re.search(r"--bg:\s*(#[0-9a-f]{6})", STYLES.read_text())[1]

    def rgb(hex_color: str) -> str:
        return "rgb({}, {}, {})".format(*(int(hex_color[i : i + 2], 16) for i in (1, 3, 5)))

    assert page.evaluate("getComputedStyle(document.documentElement).backgroundColor") == rgb(page_color)
    # Main button of the page (create workspace): ink; signing out is a quiet button without a background
    primary = page.get_by_test_id("create-workspace-open")
    expect(primary).to_have_text("Create workspace")
    assert primary.evaluate("e => getComputedStyle(e).backgroundColor") == rgb(tokens["--mp-ink"])
    assert page.get_by_test_id("logout").evaluate("e => getComputedStyle(e).backgroundColor") == "rgba(0, 0, 0, 0)"
    page.get_by_test_id("logout").focus()
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    assert page.get_by_test_id("logout").evaluate("e => getComputedStyle(e).outlineColor") == rgb(tokens["--mp-coral"])


@pytest.mark.parametrize("scheme, background", [("light", (0x1B, 0x1A, 0x18)), ("dark", (0xF6, 0xF4, 0xEF))])
def test_favicon_switches_with_color_scheme(browser, browser_name, app_url: str, scheme, background):
    """The favicon is built from the two small marks of the brand: dark on a light interface, light on a
    dark one. Firefox: the color scheme emulation of Playwright does not reach SVG images; there the test checks
    the rule in the served SVG (in a real Firefox the favicon follows the scheme)."""
    if browser_name == "firefox" and scheme == "dark":
        svg = httpx.get(f"{app_url}/favicon.svg").text
        assert "@media (prefers-color-scheme:dark){.b{fill:#f6f4ef}" in svg
        return
    ctx = browser.new_context(color_scheme=scheme)
    page = ctx.new_page()
    page.goto(f"{app_url}/login")
    rgb = page.evaluate("""async () => {
        const i = new Image(); i.src = '/favicon.svg'; await i.decode();
        const c = document.createElement('canvas'); c.width = 16; c.height = 16;
        const g = c.getContext('2d'); g.drawImage(i, 0, 0, 16, 16);
        return Array.from(g.getImageData(14, 2, 1, 1).data.slice(0, 3)); }""")
    assert all(abs(a - b) <= 8 for a, b in zip(rgb, background, strict=True)), (scheme, rgb)
    ctx.close()


def test_a_text_field_focused_when_a_page_loads_does_not_look_like_an_error(page: Page, fresh_instance):
    """Sign-in, the forgotten password, and the other forms put the focus into their first field. Its ring is the
    blue of the selection, not the coral of the focus ring of other controls, which next to a field reads as an
    error."""
    api_create_accounts(fresh_instance, [])
    tokens = dict(re.findall(r"(--mp-[a-z]+):\s*(#[0-9a-f]{6})", BRAND_COLORS.read_text()))
    coral = "rgb({}, {}, {})".format(*(int(tokens["--mp-coral"][i : i + 2], 16) for i in (1, 3, 5)))
    for path in ("/login", "/forgot"):
        page.goto(f"{fresh_instance.url}{path}")
        field = page.locator("#email")
        expect(field).to_be_focused()
        style = field.evaluate("e => [getComputedStyle(e).outlineColor, getComputedStyle(e).borderColor]")
        assert coral not in style, (path, style)
        assert field.evaluate("e => getComputedStyle(e).outlineStyle") == "solid"  # the focus is still visible
        assert field.get_attribute("aria-invalid") in (None, "false")
