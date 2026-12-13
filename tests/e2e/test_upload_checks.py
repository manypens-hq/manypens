"""Uploads are checked by the content of the file.

SVG, PDF, and HTML with the extension .png and the content type image/png are rejected without an element being
created; a real PNG with the extension .jpg is accepted; PNG, JPEG, and WebP below 10 MB are accepted; a valid image
of 10.5 MB and a decompression bomb are rejected. The same checks apply when pasting from the clipboard and to
images in JSON imports (server: tests/unit/test_board_import_export.py; here through the interface).
"""

import base64
import io
import json
from pathlib import Path

import numpy as np
import pytest
from editor_helpers import by_type, create_board, open_board, tool
from multi_helpers import wait_local
from PIL import Image as PilImage
from playwright.sync_api import Browser, Page, expect

pytestmark = pytest.mark.e2e
# The message line of the editor ends with its close button ("×").
INVALID = "The file is not a valid image. PNG, JPEG and WebP are allowed.×"
TOO_LARGE = "The image is larger than 10 MB.×"
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><script>alert(1)</script></svg>'
PDF = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\ntrailer << /Root 1 0 R >>\n%%EOF\n"
HTML = b"<!doctype html><html><body><script>alert(1)</script>Hello</body></html>"


def image(fmt: str, size=(120, 80), noise: bool = False) -> bytes:
    if noise:
        arr = np.random.default_rng(1).integers(0, 256, (size[1], size[0], 3), dtype=np.uint8)
        img = PilImage.fromarray(arr, "RGB")
    else:
        img = PilImage.new("RGB", size, (30, 120, 200))
    out = io.BytesIO()
    img.save(out, fmt, **({"compress_level": 0} if fmt == "PNG" and noise else {}))
    return out.getvalue()


def upload(page: Page, name: str, data: bytes, mime: str = "image/png") -> None:
    tool(page, "image")
    page.get_by_test_id("image-input").set_input_files(files=[{"name": name, "mimeType": mime, "buffer": data}])


def paste_file(page: Page, name: str, data: bytes, mime: str) -> None:
    """Pastes a file from the clipboard (like Ctrl+V with an image in the clipboard)."""
    page.get_by_test_id("board-canvas").focus()
    page.evaluate(
        """([name, b64, mime]) => {
        const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
        const dt = new DataTransfer();
        dt.items.add(new File([bytes], name, { type: mime }));
        // Firefox does not take clipboardData from the constructor, so it is set on the event
        const ev = new ClipboardEvent('paste', { bubbles: true, cancelable: true });
        Object.defineProperty(ev, 'clipboardData', { value: dt });
        document.dispatchEvent(ev);
    }""",
        [name, base64.b64encode(data).decode(), mime],
    )


def message(page: Page):
    return page.get_by_test_id("editor-message")


def count_images(setup) -> int:
    return len(by_type(setup.elements(), "image"))


def test_upload_checks_by_content(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup)
    for name, data in (("picture.png", SVG), ("picture.png", PDF), ("picture.png", HTML)):
        upload(page, name, data)
        expect(message(page)).to_have_text(INVALID)
        assert count_images(setup) == 0
    upload(page, "real.jpg", image("PNG"), "image/jpeg")  # a PNG with the wrong extension
    wait_local(page, lambda els: len(els) == 1)
    expect(page.get_by_test_id("editor-message")).to_have_count(0)  # the message of the rejected files is gone
    for fmt, mime, name in (
        ("PNG", "image/png", "a.png"),
        ("JPEG", "image/jpeg", "b.jpg"),
        ("WEBP", "image/webp", "c.webp"),
    ):
        upload(page, name, image(fmt), mime)
    wait_local(page, lambda els: len(els) == 4)
    assert count_images(setup) == 4
    big = image("PNG", (1950, 1900), noise=True)
    assert 10_500_000 <= len(big) <= 11_500_000
    upload(page, "large.png", big)
    expect(message(page)).to_have_text(TOO_LARGE)
    bomb = io.BytesIO()
    PilImage.new("1", (12000, 12000)).save(bomb, "PNG")  # small as a file, 144 million pixels unpacked
    assert len(bomb.getvalue()) < 1_000_000
    upload(page, "bomb.png", bomb.getvalue())
    expect(message(page)).to_have_text(INVALID)
    assert count_images(setup) == 4
    page.context.close()


def test_same_checks_for_clipboard_and_json_import(browser: Browser, fresh_instance, tmp_path: Path):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup)
    paste_file(page, "picture.png", SVG, "image/png")
    expect(message(page)).to_have_text(INVALID)
    paste_file(page, "large.png", image("PNG", (1950, 1900), noise=True), "image/png")
    expect(message(page)).to_have_text(TOO_LARGE)
    assert count_images(setup) == 0
    paste_file(page, "photo.webp", image("WEBP"), "image/webp")
    wait_local(page, lambda els: len(els) == 1)
    assert count_images(setup) == 1

    # A JSON import with an SVG disguised as a PNG: rejected, the board is unchanged
    doc = json.loads(
        Path(__file__)
        .resolve()
        .parents[2]
        .joinpath("schema", "examples", "example-board.json")
        .read_text(encoding="utf-8")
    )
    image_id = next(iter(doc["images"]))
    doc["images"][image_id]["data"] = base64.b64encode(SVG).decode()
    bad = tmp_path / "disguised.manypens.json"
    bad.write_text(json.dumps(doc), encoding="utf-8")

    # The browser hands a file dialog over to the test only while the page has a "filechooser" listener, and
    # switching that on takes a moment. `expect_file_chooser` alone switches it on in the same instant as the click
    # that follows. The listener is therefore registered here, before the menu is opened, and removed afterwards.
    def file_dialogs_reach_the_test(_chooser) -> None:
        pass

    page.on("filechooser", file_dialogs_reach_the_test)
    page.get_by_test_id("menu-file").click()
    with page.expect_file_chooser() as chooser:
        page.get_by_test_id("menu-importJson").click()
    page.remove_listener("filechooser", file_dialogs_reach_the_test)
    chooser.value.set_files(str(bad))
    expect(message(page)).to_contain_text("Not a valid image. PNG, JPEG and WebP are allowed.")
    assert len(setup.elements()) == 1
    page.context.close()
