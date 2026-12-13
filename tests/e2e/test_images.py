"""Uploading images (tool and drag and drop): checked on the server, movable and scalable as elements, unchanged
after a reload; files that are not images are rejected; images are served without metadata."""

import base64
import io
from pathlib import Path

import numpy as np
import pytest
from editor_helpers import by_type, canvas_pixels, create_board, drag, open_board, to_screen, tool, wait_synced
from PIL import ExifTags
from PIL import Image as PilImage
from playwright.sync_api import Browser, expect

pytestmark = pytest.mark.e2e


def make_image(tmp_path: Path, name: str, fmt: str, color, size=(160, 100), gps: bool = False) -> Path:
    img = PilImage.new("RGB", size, color)
    for x in range(0, size[0], 20):  # a pattern, so that position and scaling show in the picture
        for y in range(size[1]):
            img.putpixel((x, y), (255, 255, 255))
    kwargs = {}
    if gps:
        ex = PilImage.Exif()
        ex[ExifTags.IFD.GPSInfo] = {
            ExifTags.GPS.GPSLatitudeRef: "N",
            ExifTags.GPS.GPSLatitude: (52.0, 31.0, 7.0),
            ExifTags.GPS.GPSLongitudeRef: "E",
            ExifTags.GPS.GPSLongitude: (13.0, 24.0, 1.0),
        }
        ex[ExifTags.Base.ImageDescription] = "Location check"
        kwargs["exif"] = ex
    path = tmp_path / name
    img.save(path, fmt, **kwargs)
    return path


def test_images_upload_drop_move_scale_persist(browser: Browser, fresh_instance, tmp_path):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup)
    bid = setup.board_id
    files = [
        make_image(tmp_path, "red.png", "PNG", (224, 49, 49)),
        make_image(tmp_path, "photo.jpg", "JPEG", (47, 158, 68), gps=True),
        make_image(tmp_path, "blue.webp", "WEBP", (25, 113, 194)),
    ]
    for f in files:
        tool(page, "image")
        page.get_by_test_id("image-input").set_input_files(str(f))
        expect(page.get_by_test_id("tool-select")).to_have_attribute("aria-pressed", "true")
    # A PNG by drag and drop onto the canvas
    data = base64.b64encode(make_image(tmp_path, "dropped.png", "PNG", (240, 140, 0)).read_bytes()).decode()
    dt = page.evaluate_handle(
        """([b64, name]) => {
        const bin = atob(b64); const arr = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
        const dt = new DataTransfer(); dt.items.add(new File([arr], name, { type: "image/png" })); return dt; }""",
        [data, "dropped.png"],
    )
    drop_at = to_screen(page, bid, 900, 150)
    page.dispatch_event(".canvas-wrap", "dragover", {"dataTransfer": dt, "clientX": drop_at[0], "clientY": drop_at[1]})
    page.dispatch_event(".canvas-wrap", "drop", {"dataTransfer": dt, "clientX": drop_at[0], "clientY": drop_at[1]})
    for _ in range(50):
        if len(by_type(setup.elements(), "image")) == 4:
            break
        page.wait_for_timeout(100)
    images = by_type(setup.elements(), "image")
    assert len(images) == 4
    dropped = next(e for e in images if abs(e["x"] + e["width"] / 2 - 900) < 1)
    assert (dropped["width"], dropped["height"]) == (160, 100)

    # The uploaded images all lie around the center; move and scale the dropped one
    tool(page, "select")
    page.mouse.click(*to_screen(page, bid, 900, 150))
    drag(page, to_screen(page, bid, 900, 150), to_screen(page, bid, 1000, 400))
    moved = next(e for e in by_type(setup.elements(), "image") if e["id"] == dropped["id"])
    assert (moved["x"], moved["y"]) == (dropped["x"] + 100, dropped["y"] + 250)
    corner = to_screen(page, bid, moved["x"] + moved["width"], moved["y"] + moved["height"])
    drag(page, corner, (corner[0] + 80, corner[1] + 50))
    scaled = next(e for e in by_type(setup.elements(), "image") if e["id"] == dropped["id"])
    assert (scaled["x"], scaled["y"]) == (moved["x"], moved["y"])
    assert (scaled["width"], scaled["height"]) == (240, 150)

    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    before_els = setup.elements()
    before = canvas_pixels(page)
    page.reload()
    wait_synced(page)
    page.wait_for_timeout(500)  # the images load
    assert setup.elements() == before_els
    assert np.array_equal(before, canvas_pixels(page))

    # Served by the server: encoded anew, without EXIF and location data
    jpeg = next(
        e
        for e in before_els.values()
        if e["type"] == "image"
        and e["width"] == 160
        and page.request.get(f"{setup.url}/api/boards/{bid}/images/{e['imageId']}").headers["content-type"]
        == "image/jpeg"
    )
    body = page.request.get(f"{setup.url}/api/boards/{bid}/images/{jpeg['imageId']}").body()
    assert b"Location check" in files[1].read_bytes() and b"Location check" not in body
    with PilImage.open(io.BytesIO(body)) as img:
        assert not img.getexif() and img.size == (160, 100)


def test_text_file_with_png_extension_is_rejected(browser: Browser, fresh_instance, tmp_path):
    setup = create_board(fresh_instance, ("Anna",))
    page = open_board(browser, setup)
    fake = tmp_path / "not-an-image.png"
    fake.write_text("This is a text file with the extension .png\n")
    tool(page, "image")
    page.get_by_test_id("image-input").set_input_files(str(fake))
    msg = page.get_by_test_id("editor-message")
    expect(msg).to_have_text("The file is not a valid image. PNG, JPEG and WebP are allowed.×")
    assert setup.elements() == {}
