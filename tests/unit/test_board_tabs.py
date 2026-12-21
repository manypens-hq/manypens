"""Tabs of a board: the pages of a board, like the sheets of a spreadsheet.

A board without tabs of its own has one implicit tab, main; its elements carry no field tab, so
boards from before tabs read and behave as before. The tests cover the model (manypens.draw.tabs),
the check of the realtime channel, the MCP tools per tab and the tools for the tabs, the PNG of a
tab, a read link that opens at a tab, export and import as manypens-board/v3, the copy of a board,
and the search, which finds the content of every tab and names its tab.
"""

import io
import json
import time
import uuid
from pathlib import Path

import pytest
from PIL import Image as PilImage
from pycrdt import Doc, Map, YSyncMessageType, create_sync_message, create_update_message
from test_mcp_tools import csrf, ok, team  # noqa: F401  (fixture)
from websockets.exceptions import ConnectionClosed

from board_tools import channel, read_elements
from manypens.draw import agent_edits, boardio, realtime, tabs, yupdate
from mcp_client import image_of, text_of

ROOT = Path(__file__).resolve().parents[2]
RECT = {"type": "rectangle", "width": 160, "height": 80}
SEARCH_WAIT_S = 20
A = "6f9619ff-8b86-4011-b42d-00c04fc964ff"  # the ID of the one element of a file


# --- The model --------------------------------------------------------------------------------------------------------


def test_a_board_without_tabs_has_one_implicit_tab():
    doc = Doc()
    assert tabs.of(doc) == [tabs.Tab("main", "Page 1", 0)]
    assert tabs.tab_of({"type": "text"}, {"main"}, "main") == "main"


def test_creating_a_tab_writes_the_first_one_too_and_keeps_the_order():
    doc = Doc()
    with doc.transaction():
        second = tabs.create(doc, "  Details  ")
        third = tabs.create(doc, "More")
    assert [(t.id, t.name) for t in tabs.of(doc)] == [
        ("main", "Page 1"),
        (second.id, "Details"),
        (third.id, "More"),
    ]
    assert doc.get(tabs.ROOT, type=Map).to_py()["main"] == {"name": "Page 1", "order": 0.0}


@pytest.mark.parametrize("language", ["en", "de", None])
def test_the_first_tab_gets_its_entry_in_the_language_of_whoever_creates_the_second(language):
    name = tabs.FIRST_NAMES[language or "en"]
    doc = Doc()
    assert tabs.localized(tabs.of(doc), language) == [tabs.Tab("main", name, 0)]
    with doc.transaction():
        tabs.create(doc, "Details", language=language)
    assert doc.get(tabs.ROOT, type=Map).to_py()["main"] == {"name": name, "order": 0.0}
    # Once it has its entry, the first tab keeps its name in every language
    assert [t.name for t in tabs.localized(tabs.of(doc), "en")] == [name, "Details"]


def test_the_first_tab_of_the_server_is_named_like_the_one_of_the_editor():
    for language, name in tabs.FIRST_NAMES.items():
        text = (ROOT / "web" / "draw" / "locales" / f"{language}.ts").read_text(encoding="utf-8")
        assert f'"tabs.first": {json.dumps(name)},' in text


def test_renaming_deleting_and_the_limits():
    doc = Doc()
    with doc.transaction():
        tabs.rename(doc, "main", "Overview")
    assert tabs.of(doc)[0].name == "Overview"
    with doc.transaction():
        other = tabs.create(doc, "Other")
        tabs.rename(doc, other.id, "Renamed")
        tabs.rename(doc, "main", "Start")
    assert [t.name for t in tabs.of(doc)] == ["Start", "Renamed"]
    with doc.transaction():
        tabs.delete(doc, other.id)
    with pytest.raises(tabs.TabError) as err:
        tabs.delete(doc, "main")
    assert err.value.code == "last_tab"
    # The byte order mark counts as white space, as in the editor
    for bad in ("", "   ", "\ufeff", " \ufeff\u3000", "x" * (tabs.name_max() + 1)):
        with pytest.raises(tabs.TabError) as err:
            tabs.create(doc, bad)
        assert err.value.code == "invalid_name"
    with doc.transaction():
        for i in range(tabs.max_tabs() - 1):
            tabs.create(doc, f"Page {i + 2}")
    assert len(tabs.of(doc)) == tabs.max_tabs() == 50
    with pytest.raises(tabs.TabError) as err:
        tabs.create(doc, "One more")
    assert err.value.code == "too_many_tabs"
    with pytest.raises(tabs.TabError) as err:
        tabs.find(tabs.of(doc), "nope")
    assert err.value.code == "not_found"


def test_deleting_a_tab_deletes_its_elements_and_an_element_of_a_missing_tab_is_on_the_first():
    doc = Doc()
    doc.get("elements", type=Map)
    with doc.transaction():
        other = tabs.create(doc, "Other")
        first = agent_edits.create(doc, [{**RECT, "x": 0, "y": 0}], set())
        second = agent_edits.create(doc, [{**RECT, "x": 0, "y": 0}], set(), other.id)
    on_other = second.ids[0]
    elements = doc.get("elements", type=Map).to_py()
    assert elements[on_other]["tab"] == other.id
    assert "tab" not in elements[first.ids[0]]
    with doc.transaction():
        tab, gone = tabs.delete(doc, other.id)
    assert tab.id == other.id and gone == [on_other]
    assert list(doc.get("elements", type=Map).to_py()) == [first.ids[0]]
    assert tabs.tab_of({"tab": other.id}, {"main"}, "main") == "main"


def test_an_arrow_does_not_bind_to_a_shape_on_another_tab():
    doc = Doc()
    doc.get("elements", type=Map)
    with doc.transaction():
        other = tabs.create(doc, "Other")
        shape = agent_edits.create(doc, [{**RECT, "x": 0, "y": 0}], set()).ids[0]
    with pytest.raises(agent_edits.EditError):
        with doc.transaction():
            agent_edits.create(
                doc,
                [{"type": "arrow", "points": [[0, 0], [100, 0]], "startBinding": {"elementId": shape}}],
                set(),
                other.id,
            )


# --- The realtime channel ---------------------------------------------------------------------------------------------


def staged(write) -> None:
    doc = Doc()
    doc.get("elements", type=Map)
    realtime.stage(doc, write)


@pytest.mark.parametrize(
    "entry",
    [
        {"name": "", "order": 0},
        {"name": "x" * 101, "order": 0},
        {"name": "Page", "order": "first"},
        {"name": "Page"},
        {"name": "Page", "order": 0, "color": "red"},
    ],
    ids=["empty name", "long name", "order no number", "no order", "unknown field"],
)
def test_the_channel_refuses_a_tab_the_editor_would_not_write(entry):
    def write(d: Doc) -> None:
        d[tabs.ROOT] = Map({"main": Map(entry)})

    with pytest.raises(yupdate.Invalid):
        staged(write)


def test_the_channel_refuses_more_tabs_than_the_limit_and_a_tab_that_is_no_map():
    def too_many(d: Doc) -> None:
        d[tabs.ROOT] = Map(
            {f"00000000-0000-4000-8000-{i:012d}": Map({"name": "P", "order": i}) for i in range(51)}
        )

    def plain(d: Doc) -> None:
        d[tabs.ROOT] = Map({"main": {"name": "Page", "order": 0}})

    for write in (too_many, plain):
        with pytest.raises(yupdate.Invalid):
            staged(write)


def test_the_channel_takes_tabs_as_the_editor_writes_them():
    def write(d: Doc) -> None:
        d[tabs.ROOT] = Map(
            {
                "main": Map({"name": "Overview", "order": 0}),
                "0f4c3c5e-7f51-4f3d-9f0e-2a3b4c5d6e7f": Map({"name": "Details", "order": 1}),
            }
        )

    staged(write)


def test_two_participants_draw_on_different_tabs_at_the_same_time(team):  # noqa: F811
    """Anna and Ben each draw on their own tab over the realtime channel; both see both changes,
    and each tab reads only its own elements."""
    agent, anna, ben = team["agent"], team["users"]["Anna"], team["users"]["Ben"]
    board = team["boards"]["Architecture"]
    other = ok(agent.call("draw_create_tab", {"board_id": board, "name": "Ben's page"}))["tab"]["id"]

    def draw(client, eid: str, tab_id: str | None) -> None:
        with channel(client, board) as (ws, doc):
            target = doc.get("elements", type=Map)
            before = doc.get_state()
            fields = {
                "id": eid, "type": "rectangle", "x": 0, "y": 0, "width": 100, "height": 60, "z": 1,
                "seed": 1, "angle": 0, "groupIds": [],
                "style": Map({"strokeColor": "#1e1e1e", "fill": {"color": None, "pattern": "solid"},
                              "strokeWidth": 2, "strokeStyle": "solid", "opacity": 1}),
            }
            if tab_id:
                fields["tab"] = tab_id
            with doc.transaction():
                target[eid] = Map(fields)
            ws.send(create_update_message(doc.get_update(before)))
            ws.send(create_sync_message(doc))
            while True:
                msg = ws.recv(timeout=10)
                if msg[0] == 0 and msg[1] == YSyncMessageType.SYNC_STEP2:
                    break

    anna_shape, ben_shape = str(uuid.uuid4()), str(uuid.uuid4())
    draw(anna, anna_shape, None)
    draw(ben, ben_shape, other)
    for client in (anna, ben):
        seen = read_elements(client, board)
        assert "tab" not in seen[anna_shape]
        assert seen[ben_shape]["tab"] == other
    first = ok(agent.call("draw_read_board", {"board_id": board}))
    second = ok(agent.call("draw_read_board", {"board_id": board, "tab_id": other}))
    assert [e["id"] for e in first["board"]["elements"]] == [anna_shape]
    assert [e["id"] for e in second["board"]["elements"]] == [ben_shape]


def test_the_channel_closes_on_an_invalid_tab(team):  # noqa: F811
    anna, board = team["users"]["Anna"], team["boards"]["Architecture"]
    with channel(anna, board) as (ws, doc):
        before = doc.get_state()
        doc[tabs.ROOT] = Map({"main": Map({"name": "", "order": 0})})
        ws.send(create_update_message(doc.get_update(before)))
        with pytest.raises(ConnectionClosed) as closed:
            while True:
                ws.recv(timeout=10)
    assert closed.value.rcvd.code == realtime.CLOSE_REJECTED


# --- MCP --------------------------------------------------------------------------------------------------------------


def test_the_tab_tools_list_create_rename_and_delete(team):  # noqa: F811
    agent, board = team["agent"], team["boards"]["Architecture"]
    assert ok(agent.call("draw_list_tabs", {"board_id": board}))["tabs"] == [{"id": "main", "name": "Page 1"}]
    made = ok(agent.call("draw_create_tab", {"board_id": board, "name": "Details"}))
    tab = made["tab"]["id"]
    assert made["url"].endswith(f"/draw/b/{board}?tab={tab}")
    assert ok(agent.call("draw_rename_tab", {"board_id": board, "tab_id": tab, "name": "Notes"}))["tab"] == {
        "id": tab, "name": "Notes"}
    assert ok(agent.call("draw_list_tabs", {"board_id": board}))["tabs"] == [
        {"id": "main", "name": "Page 1"}, {"id": tab, "name": "Notes"}]
    ok(agent.call("draw_create_elements", {"board_id": board, "tab_id": tab, "elements": [{**RECT, "x": 0, "y": 0}]}))
    assert ok(agent.call("draw_delete_tab", {"board_id": board, "tab_id": tab})) == {
        "tab": {"id": tab, "name": "Notes"}, "elements": 1}
    last = agent.call("draw_delete_tab", {"board_id": board, "tab_id": "main"})
    assert last.is_error and text_of(last) == (
        "The tab is not deleted, nothing changed: the last tab of a board cannot be deleted")
    missing = agent.call("draw_rename_tab", {"board_id": board, "tab_id": tab, "name": "Back"})
    assert missing.is_error and text_of(missing).startswith("The tab is not renamed, nothing changed: $.tab_id: ")
    empty = agent.call("draw_create_tab", {"board_id": board, "name": "   "})
    assert empty.is_error and "$.name" in text_of(empty)


def test_the_tools_name_the_first_tab_in_the_language_of_the_account_of_the_key(team):  # noqa: F811
    """The key was created by Anna: with her interface in German the first tab has its German name, in the list of a
    board without tabs of its own and in the entry it gets when a second tab is created. A board that has its entry
    keeps its name."""
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Architecture"]
    german = tabs.FIRST_NAMES["de"]
    assert anna.patch("/api/account", json={"language": "de"}, headers=csrf(anna)).status_code == 200
    assert ok(agent.call("draw_list_tabs", {"board_id": board}))["tabs"] == [{"id": "main", "name": german}]
    read = ok(agent.call("draw_read_board", {"board_id": board}))
    assert (read["tab"], read["tabs"]) == ({"id": "main", "name": german}, [{"id": "main", "name": german}])
    ok(agent.call("draw_create_tab", {"board_id": board, "name": "Details"}))
    assert anna.patch("/api/account", json={"language": "en"}, headers=csrf(anna)).status_code == 200
    assert [t["name"] for t in ok(agent.call("draw_list_tabs", {"board_id": board}))["tabs"]] == [german, "Details"]


def test_the_element_tools_work_on_one_tab(team):  # noqa: F811
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Architecture"]
    tab = ok(agent.call("draw_create_tab", {"board_id": board, "name": "Second"}))["tab"]["id"]
    (on_first,) = ok(agent.call("draw_create_elements", {"board_id": board, "elements": [
        {**RECT, "x": 0, "y": 0, "label": "First"}]}))["ids"]
    created = ok(agent.call("draw_create_elements", {"board_id": board, "tab_id": tab, "elements": [
        {**RECT, "x": 0, "y": 0, "label": "Second"}]}))
    (on_second,) = created["ids"]
    assert created["url"].endswith(f"?tab={tab}")
    stored = read_elements(anna, board)
    assert stored[on_second]["tab"] == tab and "tab" not in stored[on_first]

    first = ok(agent.call("draw_read_board", {"board_id": board}))
    assert [e["id"] for e in first["board"]["elements"]] == [on_first]
    assert first["tab"] == {"id": "main", "name": "Page 1"} and len(first["tabs"]) == 2
    second = ok(agent.call("draw_read_board", {"board_id": board, "tab_id": tab}))
    assert [e["id"] for e in second["board"]["elements"]] == [on_second]
    assert "tab" not in second["board"]["elements"][0]
    assert 'Tab "Second"' in text_of(agent.call("draw_read_board", {"board_id": board, "tab_id": tab}))

    # Without tab_id an element is found on every tab; with tab_id only on that one
    ok(agent.call("draw_update_elements", {"board_id": board, "elements": [{"id": on_second, "x": 40}]}))
    wrong = agent.call("draw_update_elements", {"board_id": board, "tab_id": "main", "elements": [
        {"id": on_second, "x": 80}]})
    assert wrong.is_error
    assert read_elements(anna, board)[on_second]["x"] == 40
    assert agent.call("draw_delete_elements", {"board_id": board, "tab_id": "main", "ids": [on_second]}).is_error
    ok(agent.call("draw_delete_elements", {"board_id": board, "tab_id": tab, "ids": [on_second]}))
    assert on_second not in read_elements(anna, board)

    unknown = agent.call("draw_read_board", {"board_id": board, "tab_id": "main2"})
    assert unknown.is_error and "draw_list_tabs" in text_of(unknown)


def test_mermaid_and_the_png_work_on_one_tab(team):  # noqa: F811
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Architecture"]
    tab = ok(agent.call("draw_create_tab", {"board_id": board, "name": "Diagram"}))["tab"]["id"]
    drawn = ok(agent.call("draw_create_mermaid", {"board_id": board, "tab_id": tab,
                                                 "mermaid": "flowchart LR\n  a[Start] --> b[End]"}))
    stored = read_elements(anna, board)
    assert {stored[i]["tab"] for i in drawn["nodes"].values()} == {tab}
    empty = agent.call("draw_render_png", {"board_id": board})
    assert empty.is_error  # the first tab is empty
    png = PilImage.open(io.BytesIO(image_of(agent.call("draw_render_png", {"board_id": board, "tab_id": tab}))))
    box = drawn["box"]
    assert png.size == (int(box["width"]) + 80, int(box["height"]) + 80)


def test_a_read_link_opens_at_a_tab(team):  # noqa: F811
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Architecture"]
    r = anna.put(f"/api/workspaces/{team['ws_a']}/read-link-settings", json={"agents": True}, headers=csrf(anna))
    assert r.status_code == 200, r.text
    tab = ok(agent.call("draw_create_tab", {"board_id": board, "name": "Shared"}))["tab"]["id"]
    made = ok(agent.call("draw_create_read_link", {"board_id": board, "tab_id": tab}))
    assert made["link"].endswith(f"/draw/r#{made['token']}&tab={tab}")
    plain = ok(agent.call("draw_create_read_link", {"board_id": board}))
    assert plain["link"].endswith(f"/draw/r#{plain['token']}")
    assert agent.call("draw_create_read_link", {"board_id": board, "tab_id": "main2"}).is_error


# --- Export, import, copy, search -------------------------------------------------------------------------------------


def import_doc(client, board: str, doc: dict, tab: str | None = None):
    query = f"?tab={tab}" if tab else ""
    return client.post(f"/api/boards/{board}/import{query}", content=json.dumps(doc),
                       headers={**csrf(client), "Content-Type": "application/json"})


def text_el(eid: str, text: str, **more) -> dict:
    return {"id": eid, "type": "text", "x": 0, "y": 0, "width": 100, "height": 25, "z": 1, "seed": 1, "angle": 0,
            "groupIds": [], "text": text, "fontSize": 20, "textAlign": "left",
            "style": {"strokeColor": "#1e1e1e", "fill": {"color": None, "pattern": "solid"}, "strokeWidth": 2,
                      "strokeStyle": "solid", "opacity": 1}, **more}


def test_a_board_with_tabs_is_exported_as_v3_and_imported_again(team):  # noqa: F811
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Architecture"]
    one = anna.get(f"/api/boards/{board}/export").json()
    assert one["format"] == "manypens-board/v1" and "tabs" not in one
    tab = ok(agent.call("draw_create_tab", {"board_id": board, "name": "Details"}))["tab"]["id"]
    ok(agent.call("draw_rename_tab", {"board_id": board, "tab_id": "main", "name": "Overview"}))
    ok(agent.call("draw_create_elements", {"board_id": board, "elements": [{"type": "text", "x": 0, "y": 0,
                                                                            "text": "On the first"}]}))
    ok(agent.call("draw_create_elements", {"board_id": board, "tab_id": tab, "elements": [
        {"type": "text", "x": 0, "y": 0, "text": "On the second"}]}))
    file = anna.get(f"/api/boards/{board}/export").json()
    assert file["format"] == "manypens-board/v3"
    assert file["tabs"] == [{"id": "main", "name": "Overview"}, {"id": tab, "name": "Details"}]
    assert {e["text"]: e["tab"] for e in file["elements"]} == {"On the first": "main", "On the second": tab}
    boardio.validator().validate(file)

    # Into a new board: its tabs, with the names and the order of the file
    new = anna.post(f"/api/workspaces/{team['ws_a']}/boards", json={"name": "Again"}, headers=csrf(anna)).json()["id"]
    assert import_doc(anna, new, file).status_code == 200
    tabs_new = ok(agent.call("draw_list_tabs", {"board_id": new}))["tabs"]
    assert [t["name"] for t in tabs_new] == ["Overview", "Details"] and tabs_new[0]["id"] == "main"
    again = anna.get(f"/api/boards/{new}/export").json()
    assert [(e["text"], e["tab"]) for e in again["elements"]] == [
        ("On the first", "main"), ("On the second", tabs_new[1]["id"])]

    # Into an existing board: the tabs of the file after its own
    assert import_doc(anna, new, file).status_code == 200
    assert [t["name"] for t in ok(agent.call("draw_list_tabs", {"board_id": new}))["tabs"]] == [
        "Overview", "Details", "Overview", "Details"]


def test_a_file_with_one_tab_goes_onto_the_tab_asked_for(team):  # noqa: F811
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Flow"]
    tab = ok(agent.call("draw_create_tab", {"board_id": board, "name": "Target"}))["tab"]["id"]
    single = {"format": "manypens-board/v1", "name": "One", "elements": [text_el(A, "Imported")]}
    assert import_doc(anna, board, single, tab).status_code == 200
    (stored,) = read_elements(anna, board).values()
    assert stored["tab"] == tab
    missing = import_doc(anna, board, single, "00000000-0000-4000-8000-000000000000")
    assert (missing.status_code, missing.json()["detail"]["code"]) == (404, "tab_not_found")


def test_an_import_refuses_a_missing_tab_a_duplicate_tab_and_too_many_tabs(team):  # noqa: F811
    anna, board = team["users"]["Anna"], team["boards"]["Flow"]
    second = "0f4c3c5e-7f51-4f3d-9f0e-2a3b4c5d6e7f"
    base = {"format": "manypens-board/v3", "name": "Tabs",
            "tabs": [{"id": "main", "name": "A"}, {"id": second, "name": "B"}],
            "elements": [text_el(A, "x", tab="main")]}
    cases = [
        ({**base, "elements": [text_el(A, "x", tab="00000000-0000-4000-8000-000000000001")]},
         "$.elements[0].tab", "tab_missing"),
        ({**base, "tabs": [{"id": "main", "name": "A"}, {"id": "main", "name": "B"}]}, "$.tabs[1].id", "duplicate_id"),
        ({**base, "format": "manypens-board/v2"}, "$.tabs", "unknown_field"),
        ({**base, "tabs": [{"id": "main", "name": "A"}, {"id": second, "name": "   "}]}, "$.tabs[1].name",
         "invalid_value"),
    ]
    for doc, path, kind in cases:
        r = import_doc(anna, board, doc)
        assert r.status_code == 422, r.text
        assert (r.json()["detail"]["path"], r.json()["detail"]["kind"]) == (path, kind)
    many = {**base, "tabs": [{"id": "main", "name": "A"}] + [
        {"id": f"00000000-0000-4000-8000-{i:012d}", "name": "P"} for i in range(1, 50)]}
    assert import_doc(anna, board, many).status_code == 200  # 50 tabs, as many as a board may have
    r = import_doc(anna, board, base)
    assert r.status_code == 422 and r.json()["detail"]["kind"] == "too_many_tabs"
    assert read_elements(anna, board)  # the first import stays


@pytest.mark.parametrize("language", ["en", "de"])
def test_tabs_imported_into_a_board_with_content_name_its_first_tab_in_the_language_of_the_import(
        team, language):  # noqa: F811
    name = tabs.FIRST_NAMES[language]
    anna, board = team["users"]["Anna"], team["boards"]["Flow"]
    assert anna.patch("/api/account", json={"language": language}, headers=csrf(anna)).status_code == 200
    single = {"format": "manypens-board/v1", "name": "One", "elements": [text_el(A, "Already there")]}
    assert import_doc(anna, board, single).status_code == 200
    second = "0f4c3c5e-7f51-4f3d-9f0e-2a3b4c5d6e7f"
    pages = {"format": "manypens-board/v3", "name": "Pages",
             "tabs": [{"id": "main", "name": "Overview"}, {"id": second, "name": "Details"}],
             "elements": [text_el(A, "Imported", tab=second)]}
    assert import_doc(anna, board, pages).status_code == 200
    exported = anna.get(f"/api/boards/{board}/export").json()
    assert [t["name"] for t in exported["tabs"]] == [name, "Overview", "Details"]


def test_a_v3_file_without_tabs_is_a_board_with_one_tab(team):  # noqa: F811
    anna, board = team["users"]["Anna"], team["boards"]["Flow"]
    doc = {"format": "manypens-board/v3", "name": "Plain", "elements": [text_el(A, "Plain")]}
    assert import_doc(anna, board, doc).status_code == 200
    assert "tab" not in next(iter(read_elements(anna, board).values()))


def test_a_copy_keeps_the_tabs(team):  # noqa: F811
    agent, board = team["agent"], team["boards"]["Architecture"]
    tab = ok(agent.call("draw_create_tab", {"board_id": board, "name": "Second"}))["tab"]["id"]
    ok(agent.call("draw_create_elements", {"board_id": board, "tab_id": tab, "elements": [{**RECT, "x": 0, "y": 0}]}))
    copy = ok(agent.call("draw_copy_board", {"board_id": board, "name": "Copy"}))
    assert ok(agent.call("draw_list_tabs", {"board_id": copy["id"]}))["tabs"] == [
        {"id": "main", "name": "Page 1"}, {"id": tab, "name": "Second"}]
    assert len(ok(agent.call("draw_read_board", {"board_id": copy["id"], "tab_id": tab}))["board"]["elements"]) == 1


def test_a_copy_keeps_the_name_of_a_single_renamed_tab(team):  # noqa: F811
    agent, board = team["agent"], team["boards"]["Architecture"]
    ok(agent.call("draw_rename_tab", {"board_id": board, "tab_id": "main", "name": "Overview"}))
    copy = ok(agent.call("draw_copy_board", {"board_id": board, "name": "Copy"}))
    assert ok(agent.call("draw_list_tabs", {"board_id": copy["id"]}))["tabs"] == [{"id": "main", "name": "Overview"}]


def test_a_new_board_of_mermaid_takes_no_tab_and_is_not_created_for_one(team):  # noqa: F811
    agent = team["agent"]
    before = len(ok(agent.call("draw_list_boards"))["boards"])
    res = agent.call("draw_create_mermaid", {"name": "New", "tab_id": "main", "mermaid": "flowchart LR\n  a --> b"})
    assert res.is_error and "tab_id" in text_of(res)
    assert len(ok(agent.call("draw_list_boards"))["boards"]) == before


def test_an_import_drops_a_binding_to_a_shape_on_another_tab(team):  # noqa: F811
    anna, board = team["users"]["Anna"], team["boards"]["Flow"]
    second = "0f4c3c5e-7f51-4f3d-9f0e-2a3b4c5d6e7f"
    shape, arrow = "6f9619ff-8b86-4011-b42d-00c04fc96401", "6f9619ff-8b86-4011-b42d-00c04fc96402"
    base = text_el(shape, "x")
    rect = {k: v for k, v in base.items() if k not in ("text", "fontSize", "textAlign")}
    doc = {"format": "manypens-board/v3", "name": "Bound",
           "tabs": [{"id": "main", "name": "A"}, {"id": second, "name": "B"}],
           "elements": [
               {**rect, "type": "rectangle", "width": 100, "height": 60, "tab": "main"},
               {**{k: v for k, v in rect.items() if k not in ("width", "height")}, "id": arrow, "type": "arrow",
                "width": 100, "height": 0, "points": [[0, 0], [100, 0]], "tab": second,
                "startBinding": {"elementId": shape, "anchor": [0.5, 0.5]}, "endBinding": None,
                "startArrowhead": "none", "endArrowhead": "arrow"},
           ]}
    r = import_doc(anna, board, doc)
    assert r.status_code == 200, r.text
    arrows = [e for e in read_elements(anna, board).values() if e["type"] == "arrow"]
    assert [a["startBinding"] for a in arrows] == [None]


def test_the_search_finds_the_content_of_every_tab_and_names_it(team):  # noqa: F811
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Architecture"]
    tab = ok(agent.call("draw_create_tab", {"board_id": board, "name": "Backlog"}))["tab"]["id"]
    ok(agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"type": "text", "x": 0, "y": 0, "text": "Quokka on the first page"}]}))
    ok(agent.call("draw_create_elements", {"board_id": board, "tab_id": tab, "elements": [
        {"type": "text", "x": 0, "y": 0, "text": "Wombat on another page"}]}))
    found: dict[str, dict] = {}
    deadline = time.monotonic() + SEARCH_WAIT_S
    while time.monotonic() < deadline and len(found) < 2:
        for word in ("quokka", "wombat"):
            r = anna.get(f"/api/workspaces/{team['ws_a']}/search?q={word}&app=draw")
            assert r.status_code == 200, r.text
            elements = [h for h in r.json()["hits"] if h.get("ref", {}).get("element")]
            if elements:
                found[word] = elements[0]
        time.sleep(0.2)
    assert set(found) == {"quokka", "wombat"}, found
    assert found["wombat"]["ref"]["tab"] == {"id": tab, "name": "Backlog"} and "Backlog" in found["wombat"]["context"]
    assert found["quokka"]["ref"]["tab"] == {"id": "main", "name": "Page 1"}
