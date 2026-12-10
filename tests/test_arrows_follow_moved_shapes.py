"""Bound arrows follow their shapes: when both shapes of an arrow move in the same change, the
arrow lies as a newly bound one would between the shapes in their new places, also with a center
anchor, whose end aims at the other end.

- follow_arrows directly: both shapes moved (center anchors, other anchors, an ellipse, a rotated
  shape, a bend); only one shape moved (the other end stays, the moved end points to it);
- draw_update_elements over MCP with both shapes in one call, compared with an arrow bound anew at
  the new place.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from conftest import ADMIN_PASSWORD, _instance, api_client
from mcp_client import Agent, text_of

from manypens.draw.agent_edits import _snap_bound, binding_point, follow_arrows, world_points

CENTER = [0.5, 0.5]


def shape(eid: str, x: float, y: float, kind: str = "rectangle", angle: float = 0) -> dict:
    return {"id": eid, "type": kind, "x": x, "y": y, "width": 220, "height": 120, "angle": angle}


def bound_arrow(els: dict[str, dict], start_anchor=CENTER, end_anchor=CENTER, points=None) -> dict:
    """An arrow from shape a to shape b, bound as draw_create_elements binds it."""
    arrow = {
        "id": "r",
        "type": "arrow",
        "x": 0,
        "y": 0,
        "width": 0,
        "height": 0,
        "angle": 0,
        "points": points,
        "startBinding": {"elementId": "a", "anchor": start_anchor},
        "endBinding": {"elementId": "b", "anchor": end_anchor},
    }
    return _snap_bound(arrow, els, "$")


def geometry(el: dict) -> dict:
    return {k: el[k] for k in ("x", "y", "width", "height", "points", "angle")}


def moved(
    a: dict, b: dict, arrow: dict, dx: float = 0, dy: float = -1000, which=("a", "b")
) -> dict[str, dict]:
    els = {"a": a, "b": b}
    for eid in which:
        els[eid] = {**els[eid], "x": els[eid]["x"] + dx, "y": els[eid]["y"] + dy}
    return {**els, "r": arrow}


@pytest.mark.parametrize(
    ("a", "b", "start_anchor", "end_anchor"),
    [
        (shape("a", 0, 1200), shape("b", 280, 1200), CENTER, CENTER),
        (shape("a", 0, 1200), shape("b", 400, 1500), CENTER, CENTER),
        (shape("a", 0, 1200), shape("b", 400, 1500, "ellipse"), CENTER, CENTER),
        (shape("a", 0, 1200, angle=0.5), shape("b", 400, 1500, "diamond"), CENTER, CENTER),
        (shape("a", 0, 1200), shape("b", 400, 1500), [1, 0.5], [0, 0.25]),
        (
            shape("a", 0, 1200, angle=0.5),
            shape("b", 400, 1500, "ellipse", angle=-0.3),
            [0.5, 1],
            [0, 0.5],
        ),
    ],
    ids=[
        "side by side",
        "diagonal",
        "ellipse",
        "rotated and diamond",
        "other anchors",
        "rotated, other anchors",
    ],
)
def test_an_arrow_between_two_moved_shapes_lies_as_a_newly_bound_one(
    a, b, start_anchor, end_anchor
):
    arrow = bound_arrow({"a": a, "b": b}, start_anchor, end_anchor)
    els = moved(a, b, arrow, dx=40)

    followed = follow_arrows(els, {"a", "b"})

    assert followed["r"] == geometry(bound_arrow(els, start_anchor, end_anchor))


def test_the_arrow_between_two_shapes_side_by_side_stays_straight_when_both_move():
    a, b = shape("a", 0, 1200), shape("b", 280, 1200)
    arrow = bound_arrow({"a": a, "b": b})
    assert geometry(arrow) == {
        "x": 224,
        "y": 1260,
        "width": 52,
        "height": 0,
        "points": [[0, 0], [52, 0]],
        "angle": 0,
    }

    followed = follow_arrows(moved(a, b, arrow), {"a", "b"})

    assert followed["r"] == {**geometry(arrow), "y": 260}


@pytest.mark.parametrize("which", ["a", "b"])
def test_with_one_shape_moved_the_other_end_stays_and_the_moved_end_points_to_it(which):
    a, b = shape("a", 0, 1200), shape("b", 280, 1200)
    arrow = bound_arrow({"a": a, "b": b})
    before = world_points(arrow)
    els = moved(a, b, arrow, which=(which,))

    after = world_points({**arrow, **follow_arrows(els, {which})["r"]})

    still, moving = (1, 0) if which == "a" else (0, 1)
    assert after[still] == pytest.approx(before[still])
    assert after[moving] == pytest.approx(
        binding_point(els[which], CENTER, before[still]), abs=0.01
    )


def test_a_bend_stays_and_both_ends_aim_at_it_when_both_shapes_move():
    a, b = shape("a", 0, 1200), shape("b", 400, 1500)
    # Down from the bottom of a, then to the right into the left side of b
    arrow = bound_arrow({"a": a, "b": b}, points=[[110, 1320], [110, 1560], [400, 1560]])
    els = moved(a, b, arrow, dx=40)

    after = world_points({**arrow, **follow_arrows(els, {"a", "b"})["r"]})

    assert len(after) == 3
    assert after[1] == pytest.approx([110, 1560])
    assert after[0] == pytest.approx(binding_point(els["a"], CENTER, [110, 1560]), abs=0.01)
    assert after[2] == pytest.approx(binding_point(els["b"], CENTER, [110, 1560]), abs=0.01)


# --- Over MCP ------------------------------------------------------------------------------------


@dataclass
class Board:
    agent: Agent
    admin: httpx.Client
    ws: str

    def new_board(self) -> str:
        name = f"Flow {uuid.uuid4().hex[:6]}"
        r = self.admin.post(f"/api/workspaces/{self.ws}/boards", json={"name": name})
        r.raise_for_status()
        return r.json()["id"]

    def arrow(self, board: str) -> dict:
        result = self.agent.call("draw_read_board", {"board_id": board})
        assert not result.is_error, text_of(result)
        return next(
            e for e in result.structured_content["board"]["elements"] if e["type"] == "arrow"
        )


@pytest.fixture(scope="module")
def boards(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Board]:
    tmp: Path = tmp_path_factory.mktemp("arrows")
    for instance in _instance(tmp, {"MP_SMTP_HOST": "", "MP_DATA_DIR": str(tmp / "data")}):
        admin = api_client(instance.url)
        admin.post(
            "/api/setup",
            json={
                "setupKey": instance.setup_key,
                "email": "admin@example.test",
                "name": "Ada Admin",
                "password": ADMIN_PASSWORD,
            },
        ).raise_for_status()
        ws = admin.post("/api/workspaces", json={"name": "Team"}).json()["id"]
        key = admin.post(
            f"/api/workspaces/{ws}/keys",
            json={"name": "Editor agent", "role": "editor", "expiresInDays": 1},
        ).json()["key"]
        yield Board(Agent(instance.url, key), admin, ws)
        admin.close()


def draw(boards: Board, a: dict, b: dict) -> tuple[str, dict[str, str]]:
    """A new board with the shapes a and b and an arrow bound to the centers of both; returns
    the board and the IDs of a, b, and the arrow."""
    board = boards.new_board()
    arrow = {
        "id": "r",
        "type": "arrow",
        "startBinding": {"elementId": "a"},
        "endBinding": {"elementId": "b"},
    }
    created = boards.agent.call(
        "draw_create_elements", {"board_id": board, "elements": [a, b, arrow]}
    )
    assert not created.is_error, text_of(created)
    return board, created.structured_content["refs"]


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ({"x": 0, "y": 1200}, {"x": 280, "y": 1200}),
        ({"x": 0, "y": 1200}, {"x": 400, "y": 1500, "type": "ellipse"}),
    ],
    ids=["side by side", "diagonal to an ellipse"],
)
def test_moving_both_shapes_in_one_call_leaves_the_arrow_as_a_newly_bound_one(
    boards: Board, a: dict, b: dict
):
    def spec(eid: str, place: dict) -> dict:
        return {"id": eid, "type": "rectangle", "width": 220, "height": 120, **place}

    board, ids = draw(boards, spec("a", a), spec("b", b))
    up = [{"id": ids[eid], "y": place["y"] - 1000} for eid, place in (("a", a), ("b", b))]
    changed = boards.agent.call("draw_update_elements", {"board_id": board, "elements": up})
    assert not changed.is_error, text_of(changed)

    there, _ = draw(
        boards, spec("a", {**a, "y": a["y"] - 1000}), spec("b", {**b, "y": b["y"] - 1000})
    )
    followed, fresh = boards.arrow(board), boards.arrow(there)
    for field in ("x", "y", "width", "height"):
        assert math.isclose(followed[field], fresh[field], abs_tol=0.01), (field, followed, fresh)
    assert len(followed["points"]) == len(fresh["points"]) == 2
    for got, want in zip(followed["points"], fresh["points"], strict=True):
        assert got == pytest.approx(want, abs=0.01)
    if a["y"] == b["y"]:  # side by side: straight from the right side of a to the left side of b
        assert (followed["width"], followed["height"]) == (52, 0)
