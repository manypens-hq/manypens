"""Exporting a board as JSON (manypens-board/v1), importing it into a new, empty board, refusing invalid files with
a message."""

import json
import socket
import time
from contextlib import contextmanager

import jsonschema
import pytest
from editor_helpers import (
    EXAMPLE,
    SCHEMA,
    create_board,
    export_file,
    import_file,
    open_board,
    wait_count,
    wait_synced,
)
from playwright.sync_api import Browser, expect

from board_tools import read_elements
from manypens.draw import boardio

pytestmark = pytest.mark.e2e


def test_export_import_round_trip_in_the_editor(browser: Browser, fresh_instance, tmp_path):
    setup = create_board(fresh_instance)
    page = open_board(browser, setup)
    source = json.loads(EXAMPLE.read_text(encoding="utf-8"))

    # Import the example board with all eight types, groups, labels, a bound arrow and an image
    import_file(page, EXAMPLE)
    wait_count(setup, setup.board_id, len(source["elements"]))
    assert page.get_by_test_id("editor-message").count() == 0
    # the new elements are selected in the editor, so they have arrived
    expect(page.get_by_test_id("board-canvas")).not_to_have_attribute("data-selected", "")

    # Export: the file validates against the schema
    exported = export_file(page, tmp_path)
    jsonschema.Draft202012Validator(SCHEMA).validate(exported)
    assert exported["name"] == "Sketch" and len(exported["elements"]) == len(source["elements"])

    # Import into a new, empty board: same position, size, rotation, style, layer, group and binding
    c = setup.client()
    csrf = {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}
    empty = c.post(f"/api/workspaces/{setup.workspace_id}/boards", json={"name": "Empty"}, headers=csrf).json()["id"]
    page.goto(f"{setup.url}/draw/b/{empty}")
    wait_synced(page)
    file = tmp_path / "export.json"
    file.write_text(json.dumps(exported), encoding="utf-8")
    import_file(page, file)
    wait_count(setup, empty, len(source["elements"]))
    again = export_file(page, tmp_path)
    by_z = lambda d: sorted(d["elements"], key=lambda el: (el["z"], el["type"], el["x"], el["y"]))  # noqa: E731
    keys = ("type", "x", "y", "width", "height", "angle", "z", "style", "label", "points", "text", "fontSize",
            "textAlign", "startArrowhead", "endArrowhead", "imageId", "seed")
    for a, b in zip(by_z(exported), by_z(again), strict=True):
        assert {k: a.get(k) for k in keys} == {k: b.get(k) for k in keys}
        assert len(a["groupIds"]) == len(b["groupIds"])
        assert bool(a.get("startBinding")) == bool(b.get("startBinding"))
        assert bool(a.get("endBinding")) == bool(b.get("endBinding"))
    assert again["images"] == exported["images"]
    stored = read_elements(c, empty)
    assert len(stored) == len(source["elements"])
    c.close()


def test_invalid_file_is_refused_with_message(browser: Browser, fresh_instance, tmp_path):
    setup = create_board(fresh_instance)
    page = open_board(browser, setup)
    bad = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    bad["format"] = "manypens-board/v9"
    file = tmp_path / "invalid.json"
    file.write_text(json.dumps(bad), encoding="utf-8")
    import_file(page, file)
    expect(page.get_by_test_id("editor-message")).to_have_text(
        "The file was not imported. Location $.format: This format version is not supported "
        "(expected: manypens-board/v1).×")
    del bad["elements"][2]["style"]
    bad["format"] = "manypens-board/v1"
    file.write_text(json.dumps(bad), encoding="utf-8")
    import_file(page, file)
    expect(page.get_by_test_id("editor-message")).to_contain_text(
        "Location $.elements[2].style: Required field “style” is missing.")
    assert setup.elements() == {}


def test_viewer_exports_but_cannot_import(browser: Browser, fresh_instance, tmp_path):
    setup = create_board(fresh_instance, ("Anna", "Carla"), {"Carla": "viewer"})
    page = open_board(browser, setup, "Carla")
    page.get_by_test_id("menu-file").click()
    expect(page.get_by_test_id("menu-exportJson")).to_be_visible()
    expect(page.get_by_test_id("menu-importJson")).to_have_count(0)
    page.keyboard.press("Escape")
    exported = export_file(page, tmp_path)
    assert exported["format"] == "manypens-board/v1" and exported["elements"] == []


def test_import_as_new_board_from_the_workspace(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance)
    page = open_board(browser, setup)
    page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    page.get_by_test_id("import-board-input").set_input_files(str(EXAMPLE))
    expect(page.get_by_role("heading", name="Example board: grant application")).to_be_visible(timeout=10000)
    wait_synced(page)
    board_id = page.url.rsplit("/", 1)[1]
    source = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    wait_count(setup, board_id, len(source["elements"]))


def test_long_text_is_limited_and_stays_in_the_export(browser: Browser, fresh_instance, tmp_path):
    """The editor accepts only as much text as the format holds (10,000 characters)."""
    from editor_helpers import to_screen, tool

    setup = create_board(fresh_instance)
    page = open_board(browser, setup, view={"x": 0, "y": 0, "zoom": 1})
    tool(page, "text")
    page.mouse.click(*to_screen(page, setup.board_id, 200, 200))
    editor = page.get_by_test_id("text-editor")
    expect(editor).to_be_focused()
    page.keyboard.insert_text("x" * 11000)
    assert len(editor.input_value()) == 10000
    page.keyboard.press("Escape")
    exported = export_file(page, tmp_path)
    texts = [el for el in exported["elements"] if el["type"] == "text"]
    assert len(texts) == 1 and len(texts[0]["text"]) == 10000
    jsonschema.Draft202012Validator(SCHEMA).validate(exported)


@contextmanager
def all_import_slots_taken(setup):
    """As many imports as the server runs at a time, each with its body still on the way: they hold every slot until
    their connections are closed."""
    c = setup.client()
    host, port = setup.url.removeprefix("http://").split(":")
    cookie = "; ".join(f"{k}={v}" for k, v in c.cookies.items())
    socks = []
    try:
        for _ in range(boardio.IMPORT_SLOTS):
            csrf = c.get("/api/session").json()["csrfToken"]
            sock = socket.create_connection((host, int(port)), timeout=30)
            sock.sendall((f"POST /api/boards/{setup.board_id}/import HTTP/1.1\r\nHost: {host}:{port}\r\n"
                          f"Cookie: {cookie}\r\nX-CSRF-Token: {csrf}\r\nContent-Type: application/json\r\n"
                          "Content-Length: 1000\r\n\r\n{").encode())
            socks.append(sock)
        time.sleep(0.5)  # the server has taken the slots
        yield
    finally:
        for sock in socks:
            sock.close()
        c.close()


def test_a_busy_server_says_so_and_imports_afterwards(browser: Browser, fresh_instance):
    """While the server runs as many imports as it allows at a time, an import in the editor and one as a new board
    are refused with a message that says why; afterwards the same file is imported."""
    setup = create_board(fresh_instance)
    page = open_board(browser, setup)
    busy = ("Too many imports are running on the server right now. The file was not imported. Please try again in "
            "a moment.")
    with all_import_slots_taken(setup):
        import_file(page, EXAMPLE)
        expect(page.get_by_test_id("editor-message")).to_have_text(busy + "×")
        assert setup.elements() == {}
        page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
        page.get_by_test_id("import-board-input").set_input_files(str(EXAMPLE))
        expect(page.get_by_test_id("action-error")).to_have_text(busy)
    page.get_by_test_id("import-board-input").set_input_files(str(EXAMPLE))
    expect(page.get_by_role("heading", name="Example board: grant application")).to_be_visible(timeout=10000)


def test_a_busy_server_says_so_on_export(browser: Browser, fresh_instance, tmp_path):
    """While the server runs as many exports as it allows at a time (each of a board with 10,000
    elements, some seconds), an export in the editor is refused with a message that says why; once
    they are done the export works."""
    import threading
    import uuid

    from pycrdt import Doc
    from sqlalchemy.orm import Session as DbSession

    from manypens.core.db import make_engine
    from manypens.draw.models import BoardUpdate

    setup = create_board(fresh_instance)
    style = {"strokeColor": "#1e1e1e", "fill": {"color": None, "pattern": "hachure"}, "strokeWidth": 2,
             "strokeStyle": "solid", "opacity": 1}
    full = Doc()
    elements = [{"id": str(uuid.uuid4()), "type": "rectangle", "x": i % 100 * 150, "y": i // 100 * 150,
                 "width": 120, "height": 80, "angle": 0, "z": i + 1, "groupIds": [], "seed": i + 1, "style": style}
                for i in range(10_000)]
    with full.transaction():
        boardio.write_elements(full, elements)
    engine = make_engine(fresh_instance.database_url)
    try:
        with DbSession(engine) as db, db.begin():
            db.add(BoardUpdate(board_id=uuid.UUID(setup.board_id), data=full.get_update()))
    finally:
        engine.dispose()
    page = open_board(browser, setup)
    clients = [setup.client() for _ in range(boardio.EXPORT_SLOTS)]
    answers: list[int] = []
    exporters = [threading.Thread(target=lambda c=c: answers.append(
        c.get(f"/api/boards/{setup.board_id}/export", timeout=300).status_code)) for c in clients]
    for t in exporters:
        t.start()
    try:
        time.sleep(1)  # the server has taken the slots and checks the board
        page.get_by_test_id("menu-file").click()
        page.get_by_test_id("menu-exportJson").click()
        expect(page.get_by_test_id("editor-message")).to_have_text(
            "Too many exports are running on the server right now. Please try again in a moment.×")
        assert any(t.is_alive() for t in exporters), "the exports were done before the editor asked"
    finally:
        for t in exporters:
            t.join(300)
        for c in clients:
            c.close()
    assert answers == [200] * boardio.EXPORT_SLOTS
    assert len(export_file(page, tmp_path)["elements"]) == 10_000
