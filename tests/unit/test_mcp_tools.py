"""The tools of the MCP server, called through the test client.

Listing only within the workspace the key is bound to; reading as manypens-board/v1 with a summary; creating,
changing, and deleting by the rules of the editor (bound arrows, layers, normalization, empty text); PNG of the board
and of an area; the action log for owners. The live display in the browser is covered by tests/e2e/test_mcp_live.py.
"""

import io
import json
from pathlib import Path

import httpx
import jsonschema
import pytest
from PIL import Image as PilImage

from board_tools import login, read_elements, write_elements
from conftest import ADMIN_PASSWORD, api_create_accounts, api_create_workspace
from mcp_client import Agent, image_of, text_of

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = json.loads((ROOT / "schema" / "manypens-board-v1.json").read_text(encoding="utf-8"))
EXAMPLE = json.loads((ROOT / "schema" / "examples" / "example-board.json").read_text(encoding="utf-8"))


def csrf(c: httpx.Client) -> dict:
    return {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}


def new_key(c: httpx.Client, ws: str, name: str, role: str = "editor") -> dict:
    r = c.post(f"/api/workspaces/{ws}/keys", json={"name": name, "role": role, "expiresInDays": 30}, headers=csrf(c))
    r.raise_for_status()
    return r.json()


@pytest.fixture
def team(fresh_instance):
    emails = api_create_accounts(fresh_instance, ["Anna", "Ben", "Carla"])
    users = {n: login(fresh_instance.url, e, ADMIN_PASSWORD) for n, e in emails.items()}
    anna = users["Anna"]
    ws_a = api_create_workspace(fresh_instance.url, "Team A", emails["Anna"],
                                {emails["Ben"]: "editor", emails["Carla"]: "viewer"})
    ws_b = anna.post("/api/workspaces", json={"name": "Team B"}, headers=csrf(anna)).json()["id"]
    boards = {}
    for ws, name in ((ws_a, "Architecture"), (ws_a, "Flow"), (ws_b, "Secret")):
        boards[name] = anna.post(f"/api/workspaces/{ws}/boards", json={"name": name}, headers=csrf(anna)).json()["id"]
    key = new_key(anna, ws_a, "Build agent")
    yield {"instance": fresh_instance, "users": users, "ws_a": ws_a, "ws_b": ws_b, "boards": boards,
           "key": key, "agent": Agent(fresh_instance.url, key["key"])}
    for c in users.values():
        c.close()


def ok(res):
    assert not res.is_error, text_of(res)
    return res.structured_content


# --- draw_list_boards ------------------------------------------------------------------------------------------------


def test_list_boards_only_bound_workspace(team):
    agent, anna, boards = team["agent"], team["users"]["Anna"], team["boards"]
    listed = ok(agent.call("draw_list_boards"))["boards"]
    assert {b["name"] for b in listed} == {"Architecture", "Flow"}
    assert all({"id", "name", "updatedAt"} <= set(b) for b in listed)
    res = agent.call("draw_read_board", {"board_id": boards["Secret"]})
    assert res.is_error and "not found" in text_of(res)
    new = anna.post(f"/api/workspaces/{team['ws_a']}/boards", json={"name": "New"}, headers=csrf(anna)).json()["id"]
    assert new in {b["id"] for b in ok(agent.call("draw_list_boards"))["boards"]}


# --- draw_read_board -------------------------------------------------------------------------------------------------


def import_example(anna, board: str) -> None:
    r = anna.post(f"/api/boards/{board}/import", content=json.dumps(EXAMPLE),
                  headers={**csrf(anna), "Content-Type": "application/json"})
    r.raise_for_status()


def test_read_board_valid_and_summary_of_example(team):
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Architecture"]
    import_example(anna, board)
    data = ok(agent.call("draw_read_board", {"board_id": board}))
    jsonschema.validate(data["board"], SCHEMA)
    assert len(data["board"]["elements"]) == 12
    s = data["summary"]
    for part in ("Rectangle 2", "Ellipse 1", "Diamond 1", "Line 1", "Arrow 4", "Freehand 1", "Text 1", "Image 1"):
        assert part in s, part
    for label in ("Application received", "Complete?", "Technical review", "Follow-up"):
        assert f'"{label}"' in s
    assert '"Application received" → "Complete?"' in s
    assert '"Complete?" → "Technical review" (yes)' in s
    assert '"Complete?" → "Follow-up" (no)' in s
    assert '"Follow-up" → "Application received"' in s
    assert "truncated" not in s
    image = next(e for e in data["board"]["elements"] if e["type"] == "image")
    assert data["images"][image["imageId"]]["elementIds"] == [image["id"]]


def test_summary_of_large_board_is_truncated(team):
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Flow"]
    els = []
    for i in range(5000):
        els.append({**EXAMPLE["elements"][2], "id": f"00000000-0000-4000-8000-{i:012d}", "x": (i % 100) * 220,
                    "y": (i // 100) * 120, "z": i + 1, "label": {"text": f"Step {i}", "fontSize": 20}})
    write_elements(anna, board, els)
    res = agent.call("draw_read_board", {"board_id": board})
    data = ok(res)
    assert len(data["board"]["elements"]) == 5000
    assert "Rectangle 5000" in data["summary"]
    assert "truncated" in data["summary"] and len(data["summary"]) < 9000


# --- draw_create_elements, draw_update_elements, draw_delete_elements -------------------------------------------------


def test_create_bound_arrow_and_defaults(team):
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Architecture"]
    res = ok(agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"id": "a", "type": "rectangle", "x": 100, "y": 100, "width": 160, "height": 80, "label": "Start"},
        {"id": "b", "type": "ellipse", "x": 500, "y": 110, "width": 140, "height": 60},
        {"type": "arrow", "startBinding": {"elementId": "a"}, "endBinding": {"elementId": "b"}, "label": "next"},
    ]}))
    a, b, arrow_id = res["ids"]
    assert res["refs"] == {"a": a, "b": b}
    els = read_elements(anna, board)
    arrow = els[arrow_id]
    assert arrow["startBinding"]["elementId"] == a and arrow["endBinding"]["elementId"] == b
    assert arrow["angle"] == 0 and (arrow["points"][0] == [0, 0] or min(p[0] for p in arrow["points"]) == 0)
    start_x = arrow["x"] + arrow["points"][0][0]
    end_x = arrow["x"] + arrow["points"][-1][0]
    assert 260 < start_x < 270 and 490 < end_x < 500  # on the outline, at a distance of 4 units
    assert els[a]["label"] == {"text": "Start", "fontSize": 20}
    assert els[a]["style"]["strokeColor"] == "#1e1e1e" and els[a]["seed"] >= 1
    assert els[a]["z"] < els[b]["z"] < arrow["z"]  # stacked in the order of creation
    assert arrow["startArrowhead"] == "none" and arrow["endArrowhead"] == "arrow"


@pytest.mark.parametrize("bad, where", [
    ({"type": "rectangle", "x": 0, "y": 0, "width": 10, "height": 10, "style": {"strokeColor": "red"}}, "strokeColor"),
    ({"type": "rectangle", "x": 0, "y": 0, "width": -5, "height": 10}, "width"),
    ({"type": "hexagon", "x": 0, "y": 0}, "type"),
    ({"type": "rectangle", "x": 0, "y": 0, "width": 10, "height": 10, "onclick": "x"}, "$.elements[1]: unknown field"),
    ({"type": "text", "x": 0, "y": 0, "text": ""}, "text"),
    ({"type": "arrow", "startBinding": {"elementId": "missing"}, "endBinding": {"elementId": "missing2"}}, "elementId"),
    ({"type": "line", "x": 0, "y": 0, "points": [[0, 0], [2e9, 0]]}, "limits"),
])
def test_invalid_elements_rejected_board_unchanged(team, bad, where):
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Architecture"]
    write_elements(anna, board, EXAMPLE["elements"][:3])
    before = read_elements(anna, board)
    good = {"type": "rectangle", "x": 0, "y": 0, "width": 10, "height": 10}
    res = agent.call("draw_create_elements", {"board_id": board, "elements": [good, bad]})
    assert res.is_error and where in text_of(res), text_of(res)
    assert read_elements(anna, board) == before


def test_update_moves_bound_arrow_and_changes_text_and_style(team):
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Architecture"]
    a, b, arrow = ok(agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"id": "a", "type": "rectangle", "x": 100, "y": 100, "width": 160, "height": 80, "label": "Old"},
        {"id": "b", "type": "rectangle", "x": 500, "y": 100, "width": 160, "height": 80},
        {"type": "arrow", "startBinding": {"elementId": "a"}, "endBinding": {"elementId": "b"}}]}))["ids"]
    res = ok(agent.call("draw_update_elements", {"board_id": board, "elements": [
        {"id": a, "label": "New", "x": 100, "y": 400, "style": {"strokeColor": "#e03131"}}]}))
    assert res["ids"] == [a]
    els = read_elements(anna, board)
    assert els[a]["label"]["text"] == "New" and els[a]["y"] == 400 and els[a]["style"]["strokeColor"] == "#e03131"
    assert els[a]["style"]["strokeWidth"] == 2  # the rest of the style stays
    start_y = els[arrow]["y"] + els[arrow]["points"][0][1]
    assert 390 <= start_y <= 480  # the arrow now starts at the moved shape (outline, 4 units away)
    assert els[arrow]["startBinding"]["elementId"] == a  # stays bound
    data = ok(agent.call("draw_read_board", {"board_id": board}))
    moved = next(e for e in data["board"]["elements"] if e["id"] == a)
    assert moved["y"] == 400 and moved["label"]["text"] == "New"
    res = agent.call("draw_update_elements", {"board_id": board, "elements": [
        {"id": "00000000-0000-4000-8000-0000000000ff", "x": 1}]})
    assert res.is_error and "$.elements[0].id: unknown element" in text_of(res)


def test_the_texts_count_in_the_singular_and_the_plural(team):
    """1 board, 1 element: the texts of the tools use the singular for one and the plural otherwise."""
    anna, boards = team["users"]["Anna"], team["boards"]
    one = Agent(team["instance"].url, new_key(anna, team["ws_b"], "One board")["key"])  # Team B: only "Secret"
    assert text_of(one.call("draw_list_boards")).startswith("1 board in the workspace:\n")
    assert text_of(team["agent"].call("draw_list_boards")).startswith("2 boards in the workspace:\n")
    board = boards["Secret"]
    shape = {"type": "rectangle", "x": 0, "y": 0, "width": 160, "height": 80}
    created = one.call("draw_create_elements", {"board_id": board, "elements": [shape]})
    assert text_of(created).startswith("1 element created: "), text_of(created)
    assert ok(one.call("draw_read_board", {"board_id": board}))["summary"].startswith('Board "Secret" with 1 element:')
    png = one.call("draw_render_png", {"board_id": board})
    assert ", 1 element" in text_of(png) and ", 1 elements" not in text_of(png), text_of(png)
    created = one.call("draw_create_elements", {"board_id": board, "elements": [shape, {**shape, "x": 300}]})
    assert text_of(created).startswith("2 elements created: "), text_of(created)
    ids = ok(created)["ids"]
    deleted = one.call("draw_delete_elements", {"board_id": board, "ids": ids[:1]})
    assert text_of(deleted).startswith("1 element deleted: "), text_of(deleted)


def test_text_beyond_ascii_is_stored_and_read_as_it_is(team):
    """Labels and texts with letters beyond ASCII, other scripts, and emoji go through draw_create_elements and
    draw_update_elements unchanged, into the board, the short description, and the board file."""
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Architecture"]
    label = "R\u00e9sum\u00e9 \u00e9t\u00e9 \u65e5\u672c\u8a9e \U0001f680"
    text = "Caf\u00e9 \u2192 na\u00efve \u2713\nsecond line \u00df"
    res = ok(agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"id": "s", "type": "rectangle", "x": 0, "y": 0, "width": 200, "height": 80, "label": label},
        {"id": "t", "type": "text", "x": 0, "y": 200, "text": text},
    ]}))
    shape_id, text_id = res["ids"]
    els = read_elements(anna, board)
    assert els[shape_id]["label"]["text"] == label
    assert els[text_id]["text"] == text
    data = ok(agent.call("draw_read_board", {"board_id": board}))
    stored = {e["id"]: e for e in data["board"]["elements"]}
    assert stored[shape_id]["label"]["text"] == label and stored[text_id]["text"] == text
    assert f'"{label}"' in data["summary"]
    assert '"Caf\u00e9 \u2192 na\u00efve \u2713 second line \u00df"' in data["summary"]  # on one line
    new_label = "\u00c5ngstr\u00f6m \u00df \U0001f600"
    ok(agent.call("draw_update_elements", {"board_id": board, "elements": [{"id": shape_id, "label": new_label}]}))
    assert read_elements(anna, board)[shape_id]["label"]["text"] == new_label


def test_arrow_moved_alone_loses_binding_and_empty_text_deletes(team):
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Architecture"]
    a, b, arrow, t = ok(agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"id": "a", "type": "rectangle", "x": 0, "y": 0, "width": 100, "height": 50},
        {"id": "b", "type": "diamond", "x": 300, "y": 0, "width": 100, "height": 50},
        {"type": "arrow", "startBinding": {"elementId": "a"}, "endBinding": {"elementId": "b"}},
        {"type": "text", "x": 0, "y": 200, "text": "Note"}]}))["ids"]
    els = read_elements(anna, board)
    assert els[t]["width"] > 20 and els[t]["height"] == 25  # size measured from the font
    ok(agent.call("draw_update_elements", {"board_id": board, "elements": [{"id": arrow, "x": els[arrow]["x"] + 5,
                                                                       "y": 300}, {"id": t, "text": " "}]}))
    els = read_elements(anna, board)
    assert els[arrow]["startBinding"] is None and els[arrow]["endBinding"] is None  # moved on its own
    assert t not in els  # a text that becomes empty is deleted


def test_delete_unbinds_arrows(team):
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Architecture"]
    a, b, arrow = ok(agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"id": "a", "type": "rectangle", "x": 0, "y": 0, "width": 100, "height": 50},
        {"id": "b", "type": "ellipse", "x": 300, "y": 0, "width": 100, "height": 50},
        {"type": "arrow", "startBinding": {"elementId": "a"}, "endBinding": {"elementId": "b"}}]}))["ids"]
    assert ok(agent.call("draw_delete_elements", {"board_id": board, "ids": [b]}))["ids"] == [b]
    els = read_elements(anna, board)
    assert b not in els and els[arrow]["endBinding"] is None and els[arrow]["startBinding"]["elementId"] == a
    data = ok(agent.call("draw_read_board", {"board_id": board}))
    assert b not in {e["id"] for e in data["board"]["elements"]}
    res = agent.call("draw_delete_elements", {"board_id": board, "ids": [b]})
    assert res.is_error


# --- draw_render_png -------------------------------------------------------------------------------------------------


def test_render_png_board_area_and_elements(team):
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Architecture"]
    import_example(anna, board)
    res = agent.call("draw_render_png", {"board_id": board})
    assert not res.is_error, text_of(res)
    png = PilImage.open(io.BytesIO(image_of(res)))
    assert png.format == "PNG" and png.size[0] > 800 and png.size[1] > 400
    res = agent.call("draw_render_png", {"board_id": board, "area": {"x": 300, "y": 100, "width": 220, "height": 330}})
    assert PilImage.open(io.BytesIO(image_of(res))).size == (220, 330)
    els = read_elements(anna, board)
    some = [i for i, e in els.items() if e["type"] == "diamond"]
    res = agent.call("draw_render_png", {"board_id": board, "element_ids": some})
    assert PilImage.open(io.BytesIO(image_of(res))).size == (260, 200)  # diamond 180×120 plus a margin of 40
    assert agent.call("draw_render_png", {"board_id": team["boards"]["Flow"]}).is_error  # empty


def test_render_png_takes_numbers_only_like_the_elements(team):
    """A number given as a text is refused in the area and the scale, as in the fields of elements."""
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Architecture"]
    import_example(anna, board)
    texts = agent.call("draw_render_png", {"board_id": board, "area": {"x": "0", "y": 0, "width": 100, "height": 50}})
    assert texts.is_error and text_of(texts) == (
        "Invalid arguments for draw_render_png, nothing changed: area[…] must be a number (got a string of 1 "
        "character)."), text_of(texts)
    scale = agent.call("draw_render_png", {"board_id": board, "scale": "2"})
    assert scale.is_error and "scale must be a number (got a string" in text_of(scale), text_of(scale)
    # The position of a Mermaid diagram as well
    mermaid = agent.call("draw_create_mermaid", {"board_id": board, "mermaid": "flowchart TD\n  A --> B",
                                                 "x": "100", "y": 0})
    assert mermaid.is_error and "x must be a number (got a string" in text_of(mermaid), text_of(mermaid)
    # Whole numbers and fractions are both numbers.
    res = agent.call("draw_render_png", {"board_id": board, "area": {"x": 0, "y": 0.5, "width": 100, "height": 50},
                                         "scale": 1})
    assert PilImage.open(io.BytesIO(image_of(res))).size == (100, 50)


# --- action log -------------------------------------------------------------------------------------------------


def test_action_log_for_owner_only(team):
    anna, board = team["users"]["Anna"], team["boards"]["Architecture"]
    agent = team["agent"]
    viewer = Agent(team["instance"].url, new_key(anna, team["ws_a"], "Reader", "viewer")["key"])
    ok(agent.call("draw_list_boards"))
    ok(agent.call("draw_read_board", {"board_id": board}))
    ids = ok(agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"type": "rectangle", "x": 0, "y": 0, "width": 100, "height": 50}]}))["ids"]
    ok(agent.call("draw_update_elements", {"board_id": board, "elements": [{"id": ids[0], "x": 10}]}))
    assert viewer.call("draw_delete_elements", {"board_id": board, "ids": ids}).is_error
    ok(agent.call("draw_render_png", {"board_id": board}))
    ok(agent.call("draw_delete_elements", {"board_id": board, "ids": ids}))
    log = anna.get(f"/api/workspaces/{team['ws_a']}/agent-log").json()
    actions = list(reversed(log["actions"]))
    assert [a["action"] for a in actions] == ["draw_list_boards", "draw_read_board", "draw_create_elements",
                                              "draw_update_elements", "draw_delete_elements", "draw_render_png",
                                              "draw_delete_elements"]
    denied = actions[4]
    assert denied["keyName"] == "Reader" and denied["result"] == "denied" and denied["targetName"] == "Architecture"
    assert all(a["at"] and a["keyPrefix"].startswith("mp_") for a in actions)
    assert actions[2]["itemIds"] == ids and actions[2]["result"] == "ok"
    by_key = anna.get(f"/api/workspaces/{team['ws_a']}/agent-log", params={"key": team["key"]["id"]}).json()
    assert {a["keyName"] for a in by_key["actions"]} == {"Build agent"} and len(by_key["actions"]) == 6
    by_board = anna.get(f"/api/workspaces/{team['ws_a']}/agent-log", params={"target": board}).json()
    assert all(a["targetId"] == board for a in by_board["actions"]) and len(by_board["actions"]) == 6
    for who in ("Ben", "Carla"):
        assert team["users"][who].get(f"/api/workspaces/{team['ws_a']}/agent-log").status_code == 403
    assert team["key"]["key"] not in json.dumps(log)


def test_wrong_type_at_bound_shape_names_the_field(team):
    """A wrong data type on a shape with a bound arrow gives a message that names the place; nothing is changed."""
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Architecture"]
    a, _, _ = ok(agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"id": "a", "type": "rectangle", "x": 0, "y": 0, "width": 100, "height": 50},
        {"id": "b", "type": "rectangle", "x": 300, "y": 0, "width": 100, "height": 50},
        {"type": "arrow", "startBinding": {"elementId": "a"}, "endBinding": {"elementId": "b"}}]}))["ids"]
    before = read_elements(anna, board)
    res = agent.call("draw_update_elements", {"board_id": board, "elements": [{"id": a, "x": "ten"}]})
    assert res.is_error and "$.elements[0].x" in text_of(res) and "Internal error" not in text_of(res)
    assert read_elements(anna, board) == before


def test_large_render_does_not_stall_the_realtime_channel(team):
    """draw_render_png for 5,000 elements is computed in the worker process; meanwhile the realtime channel of another
    board keeps answering quickly."""
    import threading
    import time

    from pycrdt import create_sync_message
    from test_realtime_clients import Client

    agent, anna, boards = team["agent"], team["users"]["Anna"], team["boards"]
    els = [{**EXAMPLE["elements"][2], "id": f"00000000-0000-4000-8000-{i:012d}", "x": (i % 100) * 220,
            "y": (i // 100) * 120, "z": i + 1, "style": {**EXAMPLE["elements"][2]["style"],
                                                          "fill": {"color": "#a5d8ff", "pattern": "cross-hatch"}}}
           for i in range(5000)]
    write_elements(anna, boards["Flow"], els)
    other = Client(anna, boards["Architecture"])
    other.connect()
    result = {}
    worker = threading.Thread(target=lambda: result.setdefault("res", agent.call("draw_render_png",
                                                                                   {"board_id": boards["Flow"]})))
    worker.start()
    time.sleep(0.5)
    worst = 0.0
    while worker.is_alive():
        start = time.monotonic()
        other.ws.send(create_sync_message(other.doc))
        while True:
            msg = other.ws.recv(timeout=10)
            if msg[0] == 0 and msg[1] == 1:  # sync step 2 as the answer
                break
        worst = max(worst, time.monotonic() - start)
        time.sleep(0.1)
    worker.join()
    other.close()
    assert not result["res"].is_error, text_of(result["res"])
    assert worst < 1.0, f"the realtime channel stalled for {worst:.2f} s"


def test_calls_rejected_by_argument_checks_are_logged(team):
    """Calls that fail the argument check or name an unknown tool are in the action log as well."""
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Architecture"]
    calls = [("draw_render_png", {"board_id": board, "scale": 99}), ("draw_read_board", {}),
             ("draw_create_elements", {"board_id": board, "elements": "not an array"}), ("does_not_exist", {"x": 1})]
    for tool, args in calls:
        try:
            res = agent.call(tool, args)
            assert res.is_error, tool
        except Exception:  # noqa: S110 (the client may also report an unknown tool as an error)
            pass
    log = anna.get(f"/api/workspaces/{team['ws_a']}/agent-log").json()["actions"]
    got = {(a["action"], a["result"]) for a in log}
    assert ("draw_render_png", "invalid") in got and ("draw_read_board", "invalid") in got
    assert ("draw_create_elements", "invalid") in got
    assert ("does_not_exist", "not_found") in got or ("does_not_exist", "invalid") in got
    render = next(a for a in log if a["action"] == "draw_render_png")
    assert render["targetId"] == board and render["keyName"] == "Build agent"


def test_renders_do_not_delay_reading_and_are_limited_per_key(team):  # per key: account and workspace
    """PNG jobs run in a process of their own (draw_read_board does not wait behind them), at most one per key at a
    time; further ones wait behind it, and one that finds no free slot in time is refused as busy."""
    import threading
    import time

    agent, anna, boards = team["agent"], team["users"]["Anna"], team["boards"]
    els = [{**EXAMPLE["elements"][2], "id": f"00000000-0000-4000-8000-{i:012d}", "x": (i % 100) * 220,
            "y": (i // 100) * 120, "z": i + 1, "style": {**EXAMPLE["elements"][2]["style"],
                                                          "fill": {"color": "#a5d8ff", "pattern": "cross-hatch"}}}
           for i in range(3000)]
    write_elements(anna, boards["Flow"], els)
    other = Agent(team["instance"].url, new_key(anna, team["ws_b"], "Other", "viewer")["key"])
    results = []
    threads = [threading.Thread(target=lambda: results.append(agent.call("draw_render_png",
                                                                         {"board_id": boards["Flow"]})))
               for _ in range(3)]
    for t in threads:
        t.start()
    time.sleep(1.0)
    start = time.monotonic()
    res = other.call("draw_read_board", {"board_id": boards["Secret"]})
    waited = time.monotonic() - start
    for t in threads:
        t.join()
    assert not res.is_error and waited < 5, waited
    ok_count = sum(1 for r in results if not r.is_error)
    busy = [text_of(r) for r in results if r.is_error]
    assert ok_count >= 1 and all("PNG rendering is busy" in b for b in busy), busy


def _big_board(anna, board, n=5000):
    els = [{**EXAMPLE["elements"][2], "id": f"00000000-0000-4000-8000-{i:012d}", "x": (i % 100) * 220,
            "y": (i // 100) * 120, "z": i + 1} for i in range(n)]
    write_elements(anna, board, els)


def _bens_agent(team):
    ben = team["users"]["Ben"]
    ws_c = ben.post("/api/workspaces", json={"name": "Team C"}, headers=csrf(ben)).json()["id"]
    board = ben.post(f"/api/workspaces/{ws_c}/boards", json={"name": "Small"}, headers=csrf(ben)).json()["id"]
    write_elements(ben, board, [EXAMPLE["elements"][2]])
    return Agent(team["instance"].url, new_key(ben, ws_c, "Ben's agent", "viewer")["key"]), board


def test_many_reads_of_one_key_do_not_delay_other_workspaces(team):
    """Many concurrent draw_read_board calls of one key on 5,000 elements wait one behind the other; draw_read_board of
    another workspace (another account) waits for one job at most."""
    import threading
    import time

    agent, anna, boards = team["agent"], team["users"]["Anna"], team["boards"]
    _big_board(anna, boards["Flow"])
    bens, small = _bens_agent(team)
    start = time.monotonic()
    single = agent.call("draw_read_board", {"board_id": boards["Flow"]})
    one = time.monotonic() - start
    assert not single.is_error
    results = []
    threads = [threading.Thread(target=lambda: results.append(agent.call("draw_read_board",
                                                                         {"board_id": boards["Flow"]})))
               for _ in range(8)]
    for t in threads:
        t.start()
    time.sleep(0.5)
    start = time.monotonic()
    res = bens.call("draw_read_board", {"board_id": small})
    waited = time.monotonic() - start
    for t in threads:
        t.join()
    assert not res.is_error, text_of(res)
    assert all(not r.is_error for r in results)
    assert waited < max(3.0, 2 * one + 1), f"the other workspace waited {waited:.1f} s (one job takes {one:.1f} s)"


def test_png_from_a_third_workspace_is_served_while_two_others_flood(team):
    """Two accounts in two workspaces render PNGs of large boards without a pause and so occupy both slots; an agent
    of a third workspace still gets its PNGs, without being refused as busy, because a slot that becomes free goes to
    the one waiting first. A second key in the same workspace as one of the flooding keys reads without waiting
    behind that key's jobs."""
    import threading
    import time

    users, boards = team["users"], team["boards"]
    anna, carla = users["Anna"], users["Carla"]
    heavy = [{**EXAMPLE["elements"][2], "id": f"00000000-0000-4000-8000-{i:012d}", "x": (i % 50) * 220,
              "y": (i // 50) * 120, "z": i + 1, "style": {**EXAMPLE["elements"][2]["style"],
                                                           "fill": {"color": "#a5d8ff", "pattern": "cross-hatch"}}}
             for i in range(1500)]  # the PNG takes noticeable time: both slots are occupied almost always
    write_elements(anna, boards["Flow"], heavy)
    bens, bens_board = _bens_agent(team)  # Ben, in his own workspace "Team C"
    ben = users["Ben"]
    write_elements(ben, bens_board, heavy)
    ben_key = new_key(ben, _workspace_of(ben, bens_board), "Ben Editor")["key"]
    flooder_b = Agent(team["instance"].url, ben_key)
    csrf = {"X-CSRF-Token": carla.get("/api/session").json()["csrfToken"]}
    ws_d = carla.post("/api/workspaces", json={"name": "Team D"}, headers=csrf).json()["id"]
    small = carla.post(f"/api/workspaces/{ws_d}/boards", json={"name": "Small"}, headers=csrf).json()["id"]
    write_elements(carla, small, [EXAMPLE["elements"][2]])
    third = Agent(team["instance"].url, new_key(carla, ws_d, "Carla's agent", "viewer")["key"])
    stop = time.monotonic() + 15
    errors: list[str] = []

    def flood(agent, board):
        while time.monotonic() < stop:
            r = agent.call("draw_render_png", {"board_id": board})
            if r.is_error:  # one call after another: never more than one job of the key
                errors.append(text_of(r))

    threads = [threading.Thread(target=flood, args=(team["agent"], boards["Flow"])),
               threading.Thread(target=flood, args=(flooder_b, bens_board))]
    for t in threads:
        t.start()
    time.sleep(1.0)
    results = [third.call("draw_render_png", {"board_id": small}) for _ in range(3)]
    reader = Agent(team["instance"].url, new_key(anna, team["ws_a"], "Reader", "viewer")["key"])
    start = time.monotonic()
    read = reader.call("draw_read_board", {"board_id": boards["Architecture"]})
    waited = time.monotonic() - start
    for t in threads:
        t.join()
    assert all(not r.is_error for r in results), [text_of(r) for r in results if r.is_error]
    assert not read.is_error and waited < 5, waited
    assert not errors, errors[:3]


def _workspace_of(user, board_id: str) -> str:
    return user.get(f"/api/boards/{board_id}").json()["workspaceId"]

def test_example_return_arrow_bends_below_the_shapes(team):
    """A return arrow that an agent draws from the bottom of one shape back to the bottom of another runs as an arc
    visibly below the shapes, not along their bottom edge."""
    agent, board = team["agent"], team["boards"]["Architecture"]
    shape = {"type": "rectangle", "width": 180, "height": 80, "y": 100}
    res = ok(agent.call("draw_create_elements", {"board_id": board, "elements": [
        {**shape, "id": "draft", "x": 360, "label": {"text": "Draft"}},
        {**shape, "id": "review", "type": "diamond", "x": 620, "label": {"text": "Review"}},
        {"type": "arrow", "x": 710, "y": 180, "points": [[0, 0], [-130, 60], [-260, 0]],
         "label": {"text": "rework"}, "style": {"strokeColor": "#e03131"},
         "startBinding": {"elementId": "review", "anchor": [0.5, 1]},
         "endBinding": {"elementId": "draft", "anchor": [0.5, 1]}},
    ]}))
    els = {e["id"]: e for e in ok(agent.call("draw_read_board", {"board_id": board}))["board"]["elements"]}
    arrow = els[res["ids"][2]]
    ys = [arrow["y"] + p[1] for p in arrow["points"]]
    assert len(arrow["points"]) == 3
    assert max(ys) >= 180 + 50, ys  # the middle is clearly below the bottom edge (y = 180)
    assert min(ys) >= 180, ys  # the ends are at the bottom edge, not above it


def test_the_action_log_names_the_key_as_actor_and_the_tool_of_each_call(team):
    """Every entry of a call names its actor (the access key: kind and ID), the tool of the platform it belongs to,
    and the MCP tool. A call that no tool takes (an unknown name) belongs to the platform itself (core)."""
    agent, anna, board, key = team["agent"], team["users"]["Anna"], team["boards"]["Architecture"], team["key"]
    ok(agent.call("draw_read_board", {"board_id": board}))
    try:
        assert agent.call("nobody_reads", {"x": 1}).is_error
    except Exception:  # noqa: S110 (the client may also report an unknown tool as an error)
        pass
    log = anna.get(f"/api/workspaces/{team['ws_a']}/agent-log").json()["actions"]
    entries = [(a["actorKind"], a["actorId"], a["keyId"], a["tool"], a["action"], a["targetId"]) for a in log]
    assert ("key", key["id"], key["id"], "draw", "draw_read_board", board) in entries
    assert ("key", key["id"], key["id"], "core", "nobody_reads", None) in entries
    assert len(entries) == 2


def test_a_call_of_an_unknown_mcp_tool_belongs_to_no_tool(team):
    """A name no tool has (the former name of a board tool, or one of 64 characters) is refused and recorded with the
    whole name and the tool core, also when it names a board: the board is found as its target, but the call is not
    one of Draw."""
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Architecture"]
    longest = "draw_" + "y" * 59
    for name, args in (("read_board", {"board_id": board}), (longest, {"board_id": board}), (longest + "z", {})):
        try:
            assert agent.call(name, args).is_error, name
        except Exception:  # noqa: S110 (the client may also report an unknown tool as an error)
            pass
    log = anna.get(f"/api/workspaces/{team['ws_a']}/agent-log").json()["actions"]
    entries = sorted((a["action"], a["tool"], a["targetId"] or "") for a in log)
    assert entries == sorted([("read_board", "core", board), (longest, "core", board), (longest, "core", "")])
    assert all(a["result"] in ("not_found", "invalid") for a in log)


def test_an_unknown_argument_is_refused_and_named_with_the_arguments_of_the_tool(team):
    """An argument the tool does not have is refused instead of dropped: the board is not created.
    A key of the call that does not look like a name is counted, not named."""
    agent, anna = team["agent"], team["users"]["Anna"]
    res = agent.call("draw_create_board", {"name": "Unknown", "folder": "Archive"})
    assert res.is_error
    assert text_of(res) == (
        "Invalid arguments for draw_create_board, nothing changed: folder is not an argument of "
        "this tool. The arguments of draw_create_board are: name, and agent_token."
    )
    res = agent.call("draw_create_board", {"name": "Unknown", "a secret value!": 1})
    assert res.is_error
    assert "a secret value" not in text_of(res)
    assert "1 more unknown argument" in text_of(res)
    assert "Unknown" not in str(ok(agent.call("draw_list_boards", {})))
    log = anna.get(f"/api/workspaces/{team['ws_a']}/agent-log").json()["actions"]
    assert [a["result"] for a in log if a["action"] == "draw_create_board"] == ["invalid", "invalid"]
