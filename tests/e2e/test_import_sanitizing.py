"""Import files with script or event attributes.

The import refuses what the schema does not know: unknown fields such as `onload`, image references that are not an
imageId (`javascript:…`), and image types other than PNG, JPEG and WebP (an SVG, even when passed off as a PNG, does
not pass the image check). Texts with markup are valid and appear literally, the canvas draws them as text. During
the import, while displaying, editing and exporting again, no dialog opens and injected code reports no error in the
console."""

import base64
import copy
import json
from pathlib import Path

import jsonschema
import pytest
from editor_helpers import (
    EXAMPLE,
    SCHEMA,
    create_board,
    export_file,
    import_file,
    open_board,
    to_screen,
    wait_count,
    wait_saved,
    wait_synced,
)
from playwright.sync_api import Browser, Page, expect

pytestmark = pytest.mark.e2e
MARKUP = ["<script>alert(1)</script>", "<img src=x onerror=alert(1)>"]
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><script>alert(2)</script></svg>'


def example() -> dict:
    return json.loads(Path(EXAMPLE).read_text(encoding="utf-8"))


def index(doc: dict, kind: str) -> int:
    return next(i for i, el in enumerate(doc["elements"]) if el["type"] == kind)


def hostile() -> dict:
    """Every hostile part in one file."""
    doc = example()
    doc["elements"][index(doc, "rectangle")]["onload"] = "alert(1)"
    doc["elements"][index(doc, "ellipse")]["style"]["onclick"] = "alert(1)"
    image = doc["elements"][index(doc, "image")]
    old = image["imageId"]
    image["imageId"] = "javascript:alert(1)"
    doc["images"]["javascript:alert(1)"] = doc["images"].pop(old)
    doc["images"]["svg"] = {
        "mimeType": "image/svg+xml",
        "width": 10,
        "height": 10,
        "data": base64.b64encode(SVG).decode(),
    }
    doc["elements"][index(doc, "text")]["text"] = MARKUP[0]
    return doc


def one_at_a_time() -> list[tuple[str, dict, str]]:
    """Every part on its own: (name, file, expected location in the message)."""
    out = []
    doc = example()
    i = index(doc, "rectangle")
    doc["elements"][i]["onload"] = "alert(1)"
    out.append(("onload", doc, f"$.elements[{i}].onload"))
    doc = example()
    i = index(doc, "ellipse")
    doc["elements"][i]["style"]["onclick"] = "alert(1)"
    out.append(("onclick", doc, f"$.elements[{i}].style.onclick"))
    doc = example()
    i = index(doc, "image")
    old = doc["elements"][i]["imageId"]
    doc["elements"][i]["imageId"] = "javascript:alert(1)"
    doc["images"]["javascript:alert(1)"] = doc["images"].pop(old)
    out.append(("javascript", doc, '$.images["javascript:alert(1)"]'))  # the key is not an imageId
    doc = example()
    image = next(iter(doc["images"].values()))
    image["mimeType"] = "image/svg+xml"
    image["data"] = base64.b64encode(SVG).decode()
    out.append(("svg", doc, "mimeType"))
    doc = example()
    image = next(iter(doc["images"].values()))
    image["data"] = base64.b64encode(SVG).decode()  # an SVG passed off as a PNG
    out.append(("svg-as-png", doc, "$.images"))
    return out


def watch(page: Page) -> dict:
    """Records dialogs and console errors (a dialog would otherwise be closed silently)."""
    seen = {"dialogs": [], "errors": []}

    def on_dialog(dialog):
        seen["dialogs"].append(dialog.message)
        dialog.dismiss()

    page.on("dialog", on_dialog)
    page.on("pageerror", lambda exc: seen["errors"].append(str(exc)))
    # The browser reports the 422 of the refused import as "Failed to load resource"; that is not injected code
    page.on(
        "console",
        lambda msg: (
            msg.type == "error" and "Failed to load resource" not in msg.text and seen["errors"].append(msg.text)
        ),
    )
    return seen


def injected(page: Page) -> int:
    """Number of elements that injected markup would have created in the document."""
    return page.evaluate("document.querySelectorAll('img[src=\"x\"], script:not([src]), svg[onload]').length")


def test_hostile_file_is_refused_and_runs_nothing(browser: Browser, fresh_instance, tmp_path):
    setup = create_board(fresh_instance)
    page = open_board(browser, setup)
    seen = watch(page)
    file = tmp_path / "hostile.json"
    file.write_text(json.dumps(hostile()), encoding="utf-8")
    import_file(page, file)
    expect(page.get_by_test_id("editor-message")).to_contain_text("The file was not imported. Location $.")
    assert setup.elements() == {}

    for name, doc, where in one_at_a_time():
        page.get_by_test_id("editor-message").get_by_role("button").click()
        file = tmp_path / f"{name}.json"
        file.write_text(json.dumps(doc), encoding="utf-8")
        import_file(page, file)
        message = page.get_by_test_id("editor-message")
        expect(message).to_contain_text("The file was not imported.")
        expect(message).to_contain_text(where)
        assert setup.elements() == {}, name

    # Nothing may happen here: injected code would run a moment after the refused import, through a handler such as
    # the one of an image that does not load, and when none runs there is no event to wait for
    page.wait_for_timeout(500)
    assert seen == {"dialogs": [], "errors": []}
    assert injected(page) == 0


def test_markup_in_texts_stays_literal_text(browser: Browser, fresh_instance, tmp_path):
    setup = create_board(fresh_instance)
    # The view a little to the top left, so that the title of the example lies below the head of the board
    page = open_board(browser, setup, view={"x": -60, "y": -120, "zoom": 1})
    seen = watch(page)
    doc = example()
    t = index(doc, "text")
    r = index(doc, "rectangle")
    doc["elements"][t]["text"] = "\n".join(MARKUP)
    doc["elements"][r]["label"] = {"text": MARKUP[1], "fontSize": 20}
    source = copy.deepcopy(doc)
    file = tmp_path / "markup.json"
    file.write_text(json.dumps(doc), encoding="utf-8")

    # Import: accepted, texts unchanged
    import_file(page, file)
    stored = wait_count(setup, setup.board_id, len(source["elements"]))
    assert page.get_by_test_id("editor-message").count() == 0
    texts = sorted(
        el.get("text") or el.get("label", {}).get("text", "")
        for el in stored.values()
        if el["type"] == "text" or "label" in el
    )
    assert "\n".join(MARKUP) in texts and MARKUP[1] in texts

    # Displaying and editing: the text input shows the markup literally, writing on stores it literally
    text = next(el for el in stored.values() if el.get("text") == "\n".join(MARKUP))
    page.get_by_test_id("board-canvas").focus()
    page.keyboard.press("Escape")
    # double click on the text, left of the tool bar
    page.mouse.dblclick(*to_screen(page, setup.board_id, text["x"] + 340, text["y"] + 33))
    editor = page.get_by_test_id("text-editor")
    expect(editor).to_have_value("\n".join(MARKUP))
    page.keyboard.press("ControlOrMeta+End")
    page.keyboard.type("<b>x</b>")
    page.keyboard.press("Escape")
    expect(editor).to_have_count(0)
    assert wait_saved(page, setup)[text["id"]]["text"] == "\n".join(MARKUP) + "<b>x</b>"
    assert page.locator("b").count() == 0

    # Reload and export again: literally in the file, valid against the schema
    page.reload()
    wait_synced(page)
    exported = export_file(page, tmp_path)
    jsonschema.Draft202012Validator(SCHEMA).validate(exported)
    out = [el.get("text") or el.get("label", {}).get("text") for el in exported["elements"]]
    assert "\n".join(MARKUP) + "<b>x</b>" in out and MARKUP[1] in out

    assert seen == {"dialogs": [], "errors": []}
    assert injected(page) == 0
