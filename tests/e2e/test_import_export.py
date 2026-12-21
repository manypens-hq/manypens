"""Exporting a board as JSON (manypens-board/v1), importing it into a new, empty board, refusing invalid files with
a message, and saying so when an import ends without an answer of the server; on the boards page, importing files
dropped on the page."""

import json
import re
import socket
import time
from contextlib import contextmanager

import jsonschema
import pytest
from editor_helpers import (
    EXAMPLE,
    SCHEMA,
    create_board,
    drop_files,
    export_file,
    import_file,
    open_board,
    wait_count,
    wait_synced,
)
from playwright.sync_api import Browser, Route, expect

from board_tools import read_elements
from conftest import api_set_language, browser_login, interface_texts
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
    keys = (
        "type",
        "x",
        "y",
        "width",
        "height",
        "angle",
        "z",
        "style",
        "label",
        "points",
        "text",
        "fontSize",
        "textAlign",
        "startArrowhead",
        "endArrowhead",
        "imageId",
        "seed",
    )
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
        "(expected: manypens-board/v1, manypens-board/v2, or manypens-board/v3).×"
    )
    del bad["elements"][2]["style"]
    bad["format"] = "manypens-board/v1"
    file.write_text(json.dumps(bad), encoding="utf-8")
    import_file(page, file)
    expect(page.get_by_test_id("editor-message")).to_contain_text(
        "Location $.elements[2].style: Required field “style” is missing."
    )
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


MERMAID = b"flowchart LR\n  A[Order] --> B{Paid?}\n  B -- yes --> C([Ship])\n"


def test_a_mermaid_file_is_imported_as_a_diagram_on_a_new_board(browser: Browser, fresh_instance):
    """A Mermaid file from the Import button becomes a new board named after the file, with the diagram drawn as
    elements: three shapes and two arrows. A flowchart that cannot be read is refused with its line and reason, and a
    Mermaid file dropped on the page is imported like a JSON file."""
    setup = create_board(fresh_instance)
    page = boards_page(browser, setup)
    upload = page.get_by_test_id("import-board-input")
    upload.set_input_files({"name": "broken.mmd", "mimeType": "", "buffer": b"flowchart LR\n  A[Order --> B\n"})
    expect(page.get_by_test_id("action-error")).to_have_text(
        re.compile(r"^The Mermaid diagram was not imported\. Line 2: .+")
    )
    upload.set_input_files({"name": "sequence.mermaid", "mimeType": "", "buffer": b"sequenceDiagram\n  A->>B: hi\n"})
    expect(page.get_by_test_id("action-error")).to_contain_text("sequenceDiagram diagrams are not supported")
    expect(page.get_by_test_id("board-row")).to_have_count(1)
    upload.set_input_files({"name": "Order flow.mmd", "mimeType": "", "buffer": MERMAID})
    expect(page.get_by_role("heading", name="Order flow")).to_be_visible(timeout=10000)
    wait_synced(page)
    elements = wait_count(setup, page.url.rsplit("/", 1)[1], 5)
    kinds = sorted(element["type"] for element in elements.values())
    assert kinds == ["arrow", "arrow", "diamond", "rectangle", "rectangle"]
    page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    expect(page.get_by_test_id("board-row")).to_have_count(2)
    drop_files(page, [("first.mmd", "", MERMAID), ("second.mmd", "", MERMAID)])
    expect(page.get_by_test_id("drop-summary")).to_have_text("2 of 2 files imported.")
    expect(page.get_by_test_id("board-row")).to_have_count(4)
    page.context.close()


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
            sock.sendall(
                (
                    f"POST /api/boards/{setup.board_id}/import HTTP/1.1\r\nHost: {host}:{port}\r\n"
                    f"Cookie: {cookie}\r\nX-CSRF-Token: {csrf}\r\nContent-Type: application/json\r\n"
                    "Content-Length: 1000\r\n\r\n{"
                ).encode()
            )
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
    busy = (
        "Too many imports are running on the server right now. The file was not imported. Please try again in a moment."
    )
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
    style = {
        "strokeColor": "#1e1e1e",
        "fill": {"color": None, "pattern": "hachure"},
        "strokeWidth": 2,
        "strokeStyle": "solid",
        "opacity": 1,
    }
    full = Doc()
    elements = [
        {
            "id": str(uuid.uuid4()),
            "type": "rectangle",
            "x": i % 100 * 150,
            "y": i // 100 * 150,
            "width": 120,
            "height": 80,
            "angle": 0,
            "z": i + 1,
            "groupIds": [],
            "seed": i + 1,
            "style": style,
        }
        for i in range(10_000)
    ]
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
    exporters = [
        threading.Thread(
            target=lambda c=c: answers.append(c.get(f"/api/boards/{setup.board_id}/export", timeout=300).status_code)
        )
        for c in clients
    ]
    for t in exporters:
        t.start()
    try:
        time.sleep(1)  # the server has taken the slots and checks the board
        page.get_by_test_id("menu-file").click()
        page.get_by_test_id("menu-exportJson").click()
        expect(page.get_by_test_id("editor-message")).to_have_text(
            "Too many exports are running on the server right now. Please try again in a moment.×"
        )
        assert any(t.is_alive() for t in exporters), "the exports were done before the editor asked"
    finally:
        for t in exporters:
            t.join(300)
        for c in clients:
            c.close()
    assert answers == [200] * boardio.EXPORT_SLOTS
    assert len(export_file(page, tmp_path)["elements"]) == 10_000


def test_an_import_without_an_answer_says_that_the_connection_broke_off(browser: Browser, fresh_instance):
    """Without a reverse proxy, the server refuses a file above the limit before the browser has sent all of it, and
    Firefox then reports a network error instead of the answer. The interface says that the connection broke off and
    what the reason may be, in the editor and in the workspace; an answer of the server keeps its own message, the
    one that names the limit. The broken connection is simulated in the browser (Playwright route)."""
    setup = create_board(fresh_instance)
    page = open_board(browser, setup)
    texts = interface_texts("en")
    broke_off = texts["import.connectionLost"]
    too_large = "The file was not imported. Location $: The file is larger than 5 kB, the limit for a whole file."

    def refused_as_too_large(route: Route) -> None:
        detail = {"code": "import_invalid", "path": "$", "kind": "too_large", "field": "", "limit": 5000}
        route.fulfill(status=422, content_type="application/json", body=json.dumps({"detail": detail}))

    imports = re.compile(r"/api/(boards/[^/]+/import|workspaces/[^/]+/boards/import)$")
    page.route(imports, lambda route: route.abort("connectionreset"))
    import_file(page, EXAMPLE)
    expect(page.get_by_test_id("editor-message")).to_have_text(broke_off + "×")
    page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    page.get_by_test_id("import-board-input").set_input_files(str(EXAMPLE))
    expect(page.get_by_test_id("action-error")).to_have_text(broke_off)
    expect(page.get_by_test_id("board-row")).to_have_count(1)

    page.unroute(imports)
    page.route(imports, refused_as_too_large)
    page.get_by_test_id("import-board-input").set_input_files(str(EXAMPLE))
    expect(page.get_by_test_id("action-error")).to_have_text(too_large)
    page.goto(f"{setup.url}/draw/b/{setup.board_id}")
    wait_synced(page)
    import_file(page, EXAMPLE)
    expect(page.get_by_test_id("editor-message")).to_have_text(too_large + "×")
    assert setup.elements() == {}
    page.context.close()


def test_an_answer_that_cannot_be_handled_gets_the_general_message(browser: Browser, fresh_instance):
    """A successful answer of the import that does not have the expected shape (no board id, no element ids) cannot
    be handled by the editor or by the workspace. The interface says that something went wrong, in the language of
    the account, instead of saying nothing; the request was answered, so it does not claim that the connection broke
    off. The answer is simulated in the browser (Playwright route)."""
    setup = create_board(fresh_instance)
    imports = re.compile(r"/api/(boards/[^/]+/import|workspaces/[^/]+/boards/import)$")

    def unexpected_answer(route: Route) -> None:
        # The editor reads the ids of the new elements (an answer without them), the workspace the id of the new
        # board (an answer without anything to read it from; other answers without an id in the test below)
        body = "null" if "/workspaces/" in route.request.url else "{}"
        route.fulfill(status=200, content_type="application/json", body=body)

    def check(page, language: str) -> None:
        texts = interface_texts(language)
        general, broke_off = texts["error.unknown"], texts["import.connectionLost"]
        page.goto(f"{setup.url}/draw/b/{setup.board_id}")
        wait_synced(page)
        import_file(page, EXAMPLE)
        message = page.get_by_test_id("editor-message")
        expect(message).to_have_text(general + "×")
        expect(message).not_to_contain_text(broke_off)
        page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
        page.get_by_test_id("import-board-input").set_input_files(str(EXAMPLE))
        error = page.get_by_test_id("action-error")
        expect(error).to_have_text(general)
        expect(error).not_to_contain_text(broke_off)
        expect(page).to_have_url(re.compile(re.escape(f"/draw/w/{setup.workspace_id}") + "$"))

    page = open_board(browser, setup)
    page.route(imports, unexpected_answer)
    check(page, "en")
    api_set_language(setup.url, setup.emails["Anna"], "de")
    check(page, "de")
    page.unroute(imports)
    assert setup.elements() == {}
    expect(page.get_by_test_id("board-row")).to_have_count(1)
    page.context.close()


def test_an_answer_without_the_ids_of_the_import_leads_nowhere(browser: Browser, fresh_instance):
    """A successful answer that can be read but names no new board (no id, an empty one, one that is no string) or no
    new elements (ids that are no object of strings): the general message, without a way to a board that is not there
    and without selecting anything. The answer is simulated in the browser (Playwright route)."""
    setup = create_board(fresh_instance)
    workspace_import = re.compile(r"/api/workspaces/[^/]+/boards/import$")
    board_import = re.compile(r"/api/boards/[^/]+/import$")
    page = open_board(browser, setup)
    general = interface_texts("en")["error.unknown"]
    # Every address the page goes to, also those of the history of the page (a page of the tool)
    addresses: list[str] = []
    page.on("framenavigated", lambda frame: addresses.append(frame.url) if frame == page.main_frame else None)
    workspace = f"{setup.url}/draw/w/{setup.workspace_id}"

    def answer_with(body: str):
        return lambda route: route.fulfill(status=200, content_type="application/json", body=body)

    for body in ("{}", '{"id": ""}', '{"id": 7}', '{"id": null}', '{"name": "Plan"}'):
        page.route(workspace_import, answer_with(body))
        page.goto(workspace)
        expect(page.get_by_test_id("board-row")).to_have_count(1)
        addresses.clear()
        page.get_by_test_id("import-board-input").set_input_files(str(EXAMPLE))
        # The page shows the message instead of going to the board, in the same step: nothing follows it
        expect(page.get_by_test_id("action-error")).to_have_text(general)
        expect(page).to_have_url(workspace)
        assert addresses == [], (body, addresses)
        page.unroute(workspace_import)

    for body in ('{"ids": "abc"}', '{"ids": ["1"]}', '{"ids": {"a": 1}}', '{"ids": null}'):
        page.route(board_import, answer_with(body))
        page.goto(f"{setup.url}/draw/b/{setup.board_id}")
        wait_synced(page)
        import_file(page, EXAMPLE)
        expect(page.get_by_test_id("editor-message")).to_have_text(general + "×")
        expect(page.get_by_test_id("board-canvas")).to_have_attribute("data-selected", "")
        page.unroute(board_import)

    assert setup.elements() == {}
    page.goto(workspace)
    expect(page.get_by_test_id("board-row")).to_have_count(1)
    page.context.close()


def boards_page(browser: Browser, setup, name: str = "Anna"):
    page = browser.new_context(viewport={"width": 1280, "height": 800}).new_page()
    browser_login(page, setup.url, setup.emails[name])
    page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    expect(page.get_by_test_id("board-row")).to_have_count(1)
    return page


def count_imports(page) -> list[str]:
    """The paths of the imports into a workspace the page sends from now on."""
    sent: list[str] = []

    def note(request) -> None:
        if request.method == "POST" and request.url.endswith("/boards/import"):
            sent.append(request.url)

    page.on("request", note)
    return sent


def test_a_file_dropped_on_the_boards_page_is_imported_and_opens(browser: Browser, fresh_instance):
    """One JSON file dropped on the boards page does what the Import button does: the new board opens. While the file
    is over the page, a hint says what a drop does, also for screen readers."""
    setup = create_board(fresh_instance)
    page = boards_page(browser, setup)
    hint = "Drop JSON or Mermaid files to import them as boards"
    expect(page.get_by_test_id("board-drop-overlay")).to_have_count(0)
    drop_files(page, [("example.json", "application/json", EXAMPLE.read_bytes())], check_hint=False)
    expect(page.get_by_role("heading", name="Example board: grant application")).to_be_visible(timeout=10000)
    # The hint, checked on a second drag that is not dropped: it shows and is announced, and goes with the drag
    page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    expect(page.get_by_test_id("board-row")).to_have_count(2)
    transfer = page.evaluate_handle(
        "() => { const t = new DataTransfer(); t.items.add(new File(['{}'], 'a.json')); return t; }"
    )
    page.dispatch_event("main", "dragenter", {"dataTransfer": transfer})
    expect(page.get_by_test_id("board-drop-overlay")).to_have_text(hint)
    expect(page.get_by_test_id("board-drop-announce")).to_have_text(hint)
    page.dispatch_event("main", "dragleave", {"dataTransfer": transfer})
    expect(page.get_by_test_id("board-drop-overlay")).to_have_count(0)
    expect(page.get_by_test_id("board-drop-announce")).to_have_text("")
    # Dragging text of the page is no drop of files
    text = page.evaluate_handle("() => { const t = new DataTransfer(); t.setData('text/plain', 'x'); return t; }")
    page.dispatch_event("main", "dragenter", {"dataTransfer": text})
    expect(page.get_by_test_id("board-drop-overlay")).to_have_count(0)
    page.context.close()


def test_several_dropped_files_are_imported_one_after_another_on_the_page(browser: Browser, fresh_instance):
    """Several files dropped at once are imported one after another; the page stays, shows the new boards, and says
    how many files were imported and why the others were not. A file that is no JSON file is not sent."""
    setup = create_board(fresh_instance)
    page = boards_page(browser, setup)
    sent = count_imports(page)
    example = EXAMPLE.read_bytes()
    drop_files(
        page,
        [
            ("first.json", "application/json", example),
            ("picture.png", "image/png", b"no picture"),
            ("broken.json", "application/json", b"{ not json"),
            ("second.JSON", "", example),
        ],
    )
    results = page.get_by_test_id("drop-results")
    expect(results.get_by_test_id("drop-summary")).to_have_text("2 of 4 files imported.")
    failures = results.get_by_test_id("drop-failure")
    expect(failures).to_have_count(2)
    expect(failures.nth(0)).to_have_text("picture.png: Not a JSON or Mermaid file. It was not sent.")
    expect(failures.nth(1)).to_contain_text("broken.json: The file was not imported.")
    expect(page).to_have_url(f"{setup.url}/draw/w/{setup.workspace_id}")
    expect(page.get_by_test_id("board-row")).to_have_count(3)
    expect(page.get_by_test_id("board-count")).to_have_text("3 boards")
    assert len(sent) == 3
    # The result stays until it is dismissed
    results.get_by_test_id("drop-dismiss").click()
    expect(page.get_by_test_id("drop-results")).to_have_count(0)
    # The button is gone with the result: the heading of the page has the focus
    expect(page.get_by_role("heading", level=1, name="Boards")).to_be_focused()

    # Two files: both are imported, the page stays
    drop_files(page, [("a.json", "application/json", example), ("b.json", "application/json", example)])
    expect(page.get_by_test_id("drop-summary")).to_have_text("2 of 2 files imported.")
    expect(page.get_by_test_id("drop-failure")).to_have_count(0)
    expect(page.get_by_test_id("board-row")).to_have_count(5)

    # Only files that are no JSON files: nothing is sent, the message says why
    drop_files(page, [("notes.txt", "text/plain", b"notes")])
    expect(page.get_by_test_id("action-error")).to_have_text(
        "Only JSON and Mermaid files can be imported as boards. Nothing was sent."
    )
    assert len(sent) == 5
    page.context.close()


def test_a_viewer_has_no_place_to_drop_files(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Carla"), roles={"Carla": "viewer"})
    page = boards_page(browser, setup, "Carla")
    sent = count_imports(page)
    drop_files(page, [("example.json", "application/json", EXAMPLE.read_bytes())], check_hint=False)
    expect(page.get_by_test_id("board-drop-overlay")).to_have_count(0)
    page.wait_for_timeout(500)
    assert sent == []
    page.context.close()


def test_a_board_just_imported_opens_with_all_of_its_content_in_sight(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance)
    page = boards_page(browser, setup)
    flow = (
        b"flowchart TD\n  A[Order] --> B{Paid?}\n  B -->|yes| C[Ship]\n  B -->|no| D[Reminder]\n"
        b"  subgraph Store\n    C --> E[Pack]\n  end\n"
    )
    page.get_by_test_id("import-board-input").set_input_files({"name": "Flow.mmd", "mimeType": "", "buffer": flow})
    expect(page.get_by_role("heading", name="Flow")).to_be_visible(timeout=10000)
    wait_synced(page)
    board_id = page.url.rsplit("/", 1)[1]
    # The import is complete before the board opens: five shapes, four arrows, and the frame of the subgraph
    c = setup.client()
    try:
        elements = read_elements(c, board_id)
    finally:
        c.close()
    assert len(elements) >= 10
    stored = page.evaluate("k => JSON.parse(localStorage.getItem(k))", f"mp-view-{board_id}")
    shown = stored or {"x": 0, "y": 0, "zoom": 1}  # the view of a board never opened before
    assert shown["zoom"] <= 1
    canvas = page.get_by_test_id("board-canvas").bounding_box()
    bars = [
        page.get_by_role("toolbar", name="Tools").bounding_box(),
        page.locator(".board-head").bounding_box(),
    ]
    for el in elements.values():
        left = canvas["x"] + (el["x"] - shown["x"]) * shown["zoom"]
        top = canvas["y"] + (el["y"] - shown["y"]) * shown["zoom"]
        right = left + el["width"] * shown["zoom"]
        bottom = top + el["height"] * shown["zoom"]
        # Inside the canvas, and not under the head or the toolbar above it
        assert canvas["x"] <= left and right <= canvas["x"] + canvas["width"], el
        assert canvas["y"] <= top and bottom <= canvas["y"] + canvas["height"], el
        for bar in bars:
            above, below = bottom <= bar["y"], top >= bar["y"] + bar["height"]
            beside = right <= bar["x"] or left >= bar["x"] + bar["width"]
            assert above or below or beside, (el, bar)
    # The next time the board opens at the view it was left at, not fitted anew
    page.evaluate("k => localStorage.setItem(k, JSON.stringify({x: 0, y: 0, zoom: 1}))", f"mp-view-{board_id}")
    page.reload()
    wait_synced(page)
    again = page.evaluate("k => JSON.parse(localStorage.getItem(k))", f"mp-view-{board_id}")
    assert again == {"x": 0, "y": 0, "zoom": 1}
    page.context.close()
