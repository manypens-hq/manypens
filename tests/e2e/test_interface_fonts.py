"""The fonts of the pages come from this server: the font of the interface and the monospace font for
identifiers, key prefixes, times, and counts (the variable --mono of web/src/styles.css). The content
security policy allows fonts of the same origin only (font-src 'self'), so a font from elsewhere
would not load at all."""

from urllib.parse import urlsplit

import pytest
from playwright.sync_api import Browser

pytestmark = pytest.mark.e2e


def test_the_monospace_font_is_served_by_the_platform(browser: Browser, app_url: str):
    page = browser.new_context().new_page()
    fonts: list[str] = []
    page.on("request", lambda request: fonts.append(request.url) if request.resource_type == "font" else None)
    page.goto(f"{app_url}/login")
    page.locator("#root h1").first.wait_for()

    # --mono names the monospace font of the platform first, and the browser finds a face of it
    mono = page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--mono')")
    assert mono.strip().startswith('"Geist Mono"'), mono
    faces = page.evaluate(
        """async () => (await document.fonts.load('400 13px "Geist Mono"', "mp_7f3a 12:04"))
            .map((face) => ({ family: face.family, status: face.status }))"""
    )
    assert faces == [{"family": '"Geist Mono"', "status": "loaded"}] or faces == [
        {"family": "Geist Mono", "status": "loaded"}
    ], faces

    # Every font the page loaded came from this server, the monospace font among them
    origin = urlsplit(app_url).netloc
    assert fonts, "no font was requested"
    assert all(urlsplit(url).netloc == origin for url in fonts), fonts
    assert any("GeistMono" in urlsplit(url).path for url in fonts), fonts
    page.context.close()
