"""Mermaid flowcharts drawn on boards: the MCP tool draw_create_mermaid and the import of a Mermaid
file on the boards page.

- draw_create_mermaid draws on a new board (name) or into an existing one (board_id): at x, y, or
  below what is on the board; the elements are ordinary ones, the arrows bound at both ends; the
  answer maps the Mermaid ids to the new elements and names the board with its link;
- a viewer key may not draw, a key of another workspace does not find the board, invalid text and
  wrong arguments change nothing, and every call is in the action log;
- the PNG of the server shows the shapes with their fills where the answer says they are;
- the web import makes a new board named after the file, in a folder if given, with the rights of
  an import (a viewer may not), and answers a text it cannot read with the line and the reason.
"""

from __future__ import annotations

import io

import httpx
import numpy as np
import pytest
from board_tools import login, read_elements
from conftest import ADMIN_PASSWORD, api_create_accounts, api_create_workspace
from mcp_client import Agent, image_of, text_of
from PIL import Image

ORDER = """flowchart TD
  A[Order received] --> B{Paid?}
  B -->|yes| C[Ship]
  B -->|no| D[Remind]
  D --> B
  subgraph store [Warehouse]
    C
  end
"""


def csrf(c: httpx.Client) -> dict:
    return {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}


def new_key(c: httpx.Client, ws: str, name: str, role: str = "editor") -> dict:
    r = c.post(
        f"/api/workspaces/{ws}/keys",
        json={"name": name, "role": role, "expiresInDays": 30},
        headers=csrf(c),
    )
    r.raise_for_status()
    return r.json()


def ok(res):
    assert not res.is_error, text_of(res)
    return res.structured_content


@pytest.fixture
def team(fresh_instance):
    emails = api_create_accounts(fresh_instance, ["Anna", "Carla"])
    users = {n: login(fresh_instance.url, e, ADMIN_PASSWORD) for n, e in emails.items()}
    anna = users["Anna"]
    ws_a = api_create_workspace(
        fresh_instance.url, "Team A", emails["Anna"], {emails["Carla"]: "viewer"}
    )
    ws_b = anna.post("/api/workspaces", json={"name": "Team B"}, headers=csrf(anna)).json()["id"]
    board = anna.post(
        f"/api/workspaces/{ws_a}/boards", json={"name": "Notes"}, headers=csrf(anna)
    ).json()["id"]
    yield {
        "instance": fresh_instance,
        "users": users,
        "ws_a": ws_a,
        "ws_b": ws_b,
        "board": board,
        "agent": Agent(fresh_instance.url, new_key(anna, ws_a, "Diagram agent")["key"]),
        "viewer": Agent(fresh_instance.url, new_key(anna, ws_a, "Reader", "viewer")["key"]),
        "other": Agent(fresh_instance.url, new_key(anna, ws_b, "Other team")["key"]),
    }
    for c in users.values():
        c.close()


def test_draw_on_a_new_board_and_read_it_back(team):
    agent, anna = team["agent"], team["users"]["Anna"]
    res = agent.call("draw_create_mermaid", {"mermaid": ORDER, "name": "  Orders  "})
    data = ok(res)
    board = data["board"]
    assert board["name"] == "Orders"
    assert board["created"] is True
    assert set(data["nodes"]) == {"A", "B", "C", "D"}
    assert set(data["subgraphs"]) == {"store"}
    assert data["edges"] == 4
    assert data["box"]["x"] == 0
    assert data["box"]["y"] == 0
    assert "Nodes (Mermaid id → element id): A → " in text_of(res)
    assert "draw_render_png" in text_of(res)
    listed = ok(agent.call("draw_list_boards"))["boards"]
    assert board["id"] in {b["id"] for b in listed}
    elements = read_elements(anna, board["id"])
    assert set(data["ids"]) == set(elements)
    shapes = {data["nodes"][k]: elements[data["nodes"][k]] for k in "ABCD"}
    assert shapes[data["nodes"]["B"]]["type"] == "diamond"
    assert shapes[data["nodes"]["A"]]["label"]["text"] == "Order received"
    arrows = [e for e in elements.values() if e["type"] == "arrow"]
    assert len(arrows) == 4
    assert all(a["startBinding"]["elementId"] in shapes for a in arrows)
    assert all(a["endBinding"]["elementId"] in shapes for a in arrows)
    assert sorted(a["label"]["text"] for a in arrows if a.get("label")) == ["no", "yes"]
    frame = elements[data["subgraphs"]["store"]]
    ship = shapes[data["nodes"]["C"]]
    assert frame["x"] < ship["x"]
    assert ship["x"] + ship["width"] < frame["x"] + frame["width"]
    # Ordinary elements: an agent changes them like any other
    ok(agent.call("draw_update_elements", {"board_id": board["id"], "elements": [
        {"id": data["nodes"]["C"], "label": "Ship today"}]}))  # fmt: skip
    assert read_elements(anna, board["id"])[data["nodes"]["C"]]["label"]["text"] == "Ship today"


def test_draw_into_an_existing_board(team):
    agent, anna, board = team["agent"], team["users"]["Anna"], team["board"]
    ok(agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"type": "rectangle", "x": 37, "y": 10, "width": 200, "height": 90}]}))  # fmt: skip
    below = ok(
        agent.call("draw_create_mermaid", {"mermaid": "flowchart LR\nA --> B", "board_id": board})
    )
    assert below["board"] == {"id": board, "name": "Notes", "created": False}
    # 120 below what was there, at its left edge on the grid
    assert below["box"]["x"] == 20
    assert below["box"]["y"] == 220
    first = read_elements(anna, board)[below["nodes"]["A"]]
    assert (first["x"], first["y"]) == (20, 220)
    placed = ok(
        agent.call(
            "draw_create_mermaid", {"mermaid": "graph TD\nX", "board_id": board, "x": -400, "y": 40}
        )
    )
    node = read_elements(anna, board)[placed["nodes"]["X"]]
    assert (node["x"], node["y"]) == (-400, 40)
    assert len(read_elements(anna, board)) == 1 + 3 + 1


def test_rights_arguments_and_errors_change_nothing(team):
    agent, viewer, other, anna, board = (
        team["agent"], team["viewer"], team["other"], team["users"]["Anna"], team["board"],
    )  # fmt: skip
    res = viewer.call("draw_create_mermaid", {"mermaid": ORDER, "board_id": board})
    assert res.is_error
    assert "viewer role" in text_of(res)
    res = viewer.call("draw_create_mermaid", {"mermaid": ORDER, "name": "Nope"})
    assert res.is_error
    res = other.call("draw_create_mermaid", {"mermaid": ORDER, "board_id": board})
    assert res.is_error
    assert "not found" in text_of(res)
    for args, message in [
        ({"mermaid": ORDER}, "Give either board_id"),
        ({"mermaid": ORDER, "board_id": board, "name": "Both"}, "Give either board_id"),
        ({"mermaid": ORDER, "name": "New", "x": 0, "y": 0}, "x and y place the diagram"),
        ({"mermaid": ORDER, "board_id": board, "x": 0}, "Give x and y together"),
        ({"mermaid": "sequenceDiagram\nA->>B: hi", "board_id": board},
         "line 1: sequenceDiagram diagrams are not supported, only flowcharts"),
        ({"mermaid": "flowchart TD\nA --> B\nB -->|open C", "name": "Broken"},
         "line 3: the label of the edge has no closing |"),
        ({"mermaid": "flowchart TD\nA[" + "x" * 600 + "]", "board_id": board},
         "longer than 500 characters"),
    ]:  # fmt: skip
        res = agent.call("draw_create_mermaid", args)
        assert res.is_error, args
        assert message in text_of(res), text_of(res)
        assert "othing changed" in text_of(res), text_of(res)
    assert read_elements(anna, board) == {}
    names = {b["name"] for b in ok(agent.call("draw_list_boards"))["boards"]}
    assert names == {"Notes"}  # no board was created by a refused call
    log = anna.get(f"/api/workspaces/{team['ws_a']}/agent-log").json()["actions"]
    mermaid_calls = [a for a in log if a["action"] == "draw_create_mermaid"]
    assert {a["result"] for a in mermaid_calls} == {"denied", "invalid"}
    assert any(a["keyName"] == "Reader" and a["result"] == "denied" for a in mermaid_calls)


def test_png_of_the_server_shows_the_diagram(team):
    agent = team["agent"]
    data = ok(agent.call("draw_create_mermaid", {"mermaid": ORDER, "name": "Picture"}))
    board = data["board"]["id"]
    res = agent.call("draw_render_png", {"board_id": board})
    picture = np.asarray(Image.open(io.BytesIO(image_of(res))).convert("RGB")).astype(int)
    elements = read_elements(team["users"]["Anna"], board)
    origin = (
        min(e["x"] for e in elements.values()) - 40,
        min(e["y"] for e in elements.values()) - 40,
    )
    fills = {
        "A": (0xA5, 0xD8, 0xFF),
        "B": (0xFF, 0xEC, 0x99),
        "C": (0xA5, 0xD8, 0xFF),
        "D": (0xA5, 0xD8, 0xFF),
    }
    for key, color in fills.items():
        el = elements[data["nodes"][key]]
        # A strip inside the shape between its label and its outline has the fill of its kind
        x = int(el["x"] + el["width"] / 2 - origin[0])
        y = int(el["y"] + el["height"] * (0.72 if el["type"] == "diamond" else 0.85) - origin[1])
        patch = picture[y - 2 : y + 3, x - 2 : x + 3].reshape(-1, 3)
        assert (np.abs(patch - np.array(color)).max(axis=1) < 24).mean() > 0.6, (key, patch[:3])
        # and its label in dark ink near the middle
        cy = int(el["y"] + el["height"] / 2 - origin[1])
        left, right = int(el["x"] + 10 - origin[0]), int(el["x"] + el["width"] - 10 - origin[0])
        middle = picture[cy - 12 : cy + 12, left:right]
        assert (middle.sum(axis=2) < 200).sum() > 20, key


def test_import_of_a_mermaid_file_in_the_web(team):
    anna, ws = team["users"]["Anna"], team["ws_a"]
    folder = anna.post(
        f"/api/workspaces/{ws}/folders", json={"name": "Flows"}, headers=csrf(anna)
    ).json()["id"]
    r = anna.post(
        f"/api/workspaces/{ws}/boards/mermaid", params={"name": "Order flow", "folder": folder},
        content=ORDER.encode(), headers=csrf(anna),
    )  # fmt: skip
    assert r.status_code == 201, r.text
    made = r.json()
    assert made["name"] == "Order flow"
    assert made["imported"] == 4 + 4 + 2
    elements = read_elements(anna, made["id"])
    labels = {e["label"]["text"] for e in elements.values() if e.get("label")}
    assert labels - {"yes", "no"} == {
        "Order received", "Paid?", "Ship", "Remind",
    }  # fmt: skip
    listed = {b["id"]: b for b in anna.get(f"/api/workspaces/{ws}").json()["boards"]}
    assert made["folderId"] == listed[made["id"]]["folderId"] == folder
    # Without a name: the default one
    r = anna.post(
        f"/api/workspaces/{ws}/boards/mermaid", content=b"graph LR\nA --> B", headers=csrf(anna)
    )
    assert r.status_code == 201
    assert r.json()["name"] == "Diagram"
    # Text it cannot draw: the line and the reason, no board
    count = len(anna.get(f"/api/workspaces/{ws}").json()["boards"])
    r = anna.post(f"/api/workspaces/{ws}/boards/mermaid", params={"name": "Bad"},
                  content=b"flowchart TD\nA --> B\nB --x", headers=csrf(anna))  # fmt: skip
    assert r.status_code == 422
    assert r.json()["detail"] == {
        "code": "mermaid_invalid",
        "line": 3,
        "reason": 'expected a node id at "the end of the line"',
        "kind": "node_id_at_end",
        "params": {},
    }
    r = anna.post(f"/api/workspaces/{ws}/boards/mermaid", content=b"\xff\xfe", headers=csrf(anna))
    assert r.status_code == 422
    assert r.json()["detail"]["line"] == 0
    assert len(anna.get(f"/api/workspaces/{ws}").json()["boards"]) == count
    # A viewer may not import
    carla = team["users"]["Carla"]
    r = carla.post(
        f"/api/workspaces/{ws}/boards/mermaid", content=ORDER.encode(), headers=csrf(carla)
    )
    assert r.status_code == 403
