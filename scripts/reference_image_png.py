#!/usr/bin/env python3
"""Render reference SVG files to PNG in headless Chromium with the bundled font.

Usage:
    uv run python scripts/reference_image_png.py SVG [SVG ...]

Each SVG file, as web/scripts/reference_image.mjs writes it, is placed in an
otherwise empty page that loads the Kalam font from assets/fonts, and the
SVG element is captured at a device scale factor of 1. The PNG is written next
to the SVG file, with the same name and the suffix .png.

Chromium runs with --disable-lcd-text: text is anti-aliased in gray levels,
and semi-transparent shapes come out the same on every display setting.

The shapes are rendered the same everywhere. The rasterization of the text
depends on the operating system and on the Chromium version, see
tests/fixtures/reference-image/README.md.
"""

import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

FONT = Path(__file__).resolve().parents[1] / "assets" / "fonts" / "Kalam-Regular.ttf"
CHROMIUM_ARGS = ["--disable-lcd-text"]
# Time for the font to be applied after it has loaded, in milliseconds.
SETTLE_MS = 300


def page_html(svg: str) -> str:
    return (
        "<html><head><style>"
        f"@font-face{{font-family:Kalam;src:url('{FONT.as_uri()}')}}"
        "body{margin:0}"
        f"</style></head><body>{svg}</body></html>"
    )


def main(svg_files: list[str]) -> int:
    if not svg_files:
        print(__doc__, file=sys.stderr)
        return 2
    with sync_playwright() as playwright, tempfile.TemporaryDirectory() as tmp:
        browser = playwright.chromium.launch(args=CHROMIUM_ARGS)
        html = Path(tmp) / "page.html"
        for svg in map(Path, svg_files):
            html.write_text(page_html(svg.read_text(encoding="utf-8")), encoding="utf-8")
            page = browser.new_page(device_scale_factor=1)
            page.goto(html.as_uri())
            page.evaluate("document.fonts.ready")
            page.wait_for_timeout(SETTLE_MS)
            png = svg.with_suffix(".png")
            page.locator("svg").screenshot(path=str(png))
            page.close()
            print(f"{png} (Chromium {browser.version})")
        browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
