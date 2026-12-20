"""An import of a file with several tabs while someone changes the tabs of the board.

The import works on a copy of the board, without holding it (manypens.draw.realtime.Hub.add): from
the copy it decides where the tabs of the file go. A board with nothing on it takes them as its own
(the first tab of the file becomes its first tab), any other board gets them after its own. A tab
created in between, in the editor or over MCP, makes an empty board one with tabs of its own; the
import then places the tabs of the file again, from the board as it is now, so that neither the new
tab nor a name of the file is lost. The change is made through a hook in the work of the import
(remap), not by timing.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import anyio.from_thread
import pytest
from test_import_recheck import Site, site  # noqa: F401  (site: fixture)

from manypens.draw import boardio, tabs

SECOND = "0f4c3c5e-7f51-4f3d-9f0e-2a3b4c5d6e7f"
FIRST_ELEMENT = "6f9619ff-8b86-4011-b42d-00c04fc964ff"
SECOND_ELEMENT = "7a9619ff-8b86-4011-b42d-00c04fc964ff"


def text_el(eid: str, text: str, tab: str) -> dict:
    return {
        "id": eid, "type": "text", "x": 0, "y": 0, "width": 100, "height": 25, "z": 1, "seed": 1,
        "angle": 0, "groupIds": [], "text": text, "fontSize": 20, "textAlign": "left", "tab": tab,
        "style": {"strokeColor": "#1e1e1e", "fill": {"color": None, "pattern": "solid"},
                  "strokeWidth": 2, "strokeStyle": "solid", "opacity": 1},
    }  # fmt: skip


FILE = {
    "format": "manypens-board/v3",
    "name": "Pages",
    "tabs": [{"id": "main", "name": "Overview"}, {"id": SECOND, "name": "Details"}],
    "elements": [
        text_el(FIRST_ELEMENT, "On the first", "main"),
        text_el(SECOND_ELEMENT, "On the second", SECOND),
    ],
}


def board_now(at: Site, board: str) -> tuple[list[tuple[str, str]], dict[str, str]]:
    """The tabs of the board (id, name) in their order, and the tab of each element by its text."""
    exported = at.editor.get(f"/api/boards/{board}/export").json()
    listed = [(t["id"], t["name"]) for t in exported.get("tabs", [])]
    on = {e["text"]: e.get("tab", "main") for e in exported["elements"]}
    return listed, on


def import_with(
    at: Site, board: str, meanwhile, monkeypatch: pytest.MonkeyPatch, every: bool = False
) -> list[Any]:
    """Import FILE into the board; `meanwhile(doc)` changes the board as one change of the room
    while the import works on its copy: once, or with `every` each time the import works on one."""
    made: list[Any] = []
    remap = boardio.remap
    hub = at.app.state.hub

    def hook(*args: Any, **kwargs: Any) -> Any:
        if every or not made:
            made.append(anyio.from_thread.run(hub.change, uuid.UUID(board), meanwhile))
        return remap(*args, **kwargs)

    monkeypatch.setattr(boardio, "remap", hook)
    r = at.editor.post(
        f"/api/boards/{board}/import",
        content=json.dumps(FILE),
        headers={"content-type": "application/json"},
    )
    assert r.status_code == 200, r.text
    assert made, "the hook in the work of the import did not run"
    return made


def test_a_tab_created_while_an_empty_board_takes_the_tabs_of_a_file(
    site: Site,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (created,) = import_with(
        site, site.board, lambda doc: tabs.create(doc, "Meanwhile"), monkeypatch
    )
    listed, on = board_now(site, site.board)
    names = [name for _, name in listed]
    assert names == ["Page 1", "Meanwhile", "Overview", "Details"]
    assert listed[1][0] == created.id
    assert on == {"On the first": listed[2][0], "On the second": listed[3][0]}


def test_without_a_change_meanwhile_an_empty_board_takes_the_tabs_of_the_file(
    site: Site,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import_with(site, site.board, lambda doc: None, monkeypatch)
    listed, on = board_now(site, site.board)
    assert [name for _, name in listed] == ["Overview", "Details"]
    assert listed[0][0] == "main"
    assert on == {"On the first": "main", "On the second": listed[1][0]}


def test_an_element_drawn_while_an_empty_board_takes_the_tabs_of_a_file(
    site: Site,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The board is no longer empty: the tabs of the file go after its first tab."""
    drawn = text_el("8b9619ff-8b86-4011-b42d-00c04fc964ff", "Drawn meanwhile", "main")

    def draw(doc: Any) -> None:
        del drawn["tab"]  # on the first tab of a board without tabs of its own
        boardio.write_elements(doc, [drawn])

    import_with(site, site.board, draw, monkeypatch)
    listed, on = board_now(site, site.board)
    assert [name for _, name in listed] == ["Page 1", "Overview", "Details"]
    assert on == {
        "Drawn meanwhile": "main",
        "On the first": listed[1][0],
        "On the second": listed[2][0],
    }


def test_tabs_that_change_at_every_attempt_do_not_stop_the_import(
    site: Site,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The import places the tabs of the file again at most TAB_ATTEMPTS times; the last attempt
    writes, and nothing of the file or of the board is lost."""
    made = import_with(
        site, site.board, lambda doc: tabs.create(doc, "Meanwhile"), monkeypatch, every=True
    )
    assert len(made) == boardio.TAB_ATTEMPTS
    listed, on = board_now(site, site.board)
    names = sorted(name for _, name in listed)
    assert names == sorted(["Page 1", "Overview", "Details"] + ["Meanwhile"] * len(made))
    named = dict(listed)
    assert (named[on["On the first"]], named[on["On the second"]]) == ("Overview", "Details")
