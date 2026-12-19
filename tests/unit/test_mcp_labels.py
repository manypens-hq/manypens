"""Labels through the MCP tools: a long label of a shape created by an agent wraps inside the shape
in the PNG of the server, its text stays as written, and a label can have a text color of its own,
which draw_read_board returns (as manypens-board/v2) and draw_update_elements changes or removes."""

import io

import numpy as np
from PIL import Image as PilImage
from test_mcp_tools import ok, team  # noqa: F401  (fixture)

from board_tools import read_elements
from mcp_client import image_of, text_of

LONG = "Order received and checked by the warehouse team before it is shipped"
BLUE = (0x19, 0x71, 0xC2)


def blue_columns(png: PilImage.Image) -> np.ndarray:
    """The x of every column of the image with a pixel close to the text color."""
    rgb = np.asarray(png.convert("RGB")).astype(int)
    close = (np.abs(rgb - np.array(BLUE)).sum(axis=2) < 60).any(axis=0)
    return np.where(close)[0]


def test_a_long_label_of_an_agent_wraps_inside_its_shape_in_the_png(team):  # noqa: F811
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Architecture"]
    res = ok(agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"type": "rectangle", "x": 100, "y": 100, "width": 200, "height": 160,
         "label": {"text": LONG, "color": "#1971c2"}},
    ]}))
    (rect,) = res["ids"]
    stored = read_elements(anna, board)[rect]
    # wrapping is layout: the text and the size of the shape stay as given
    assert stored["label"] == {"text": LONG, "fontSize": 20, "color": "#1971c2"}
    assert (stored["width"], stored["height"]) == (200, 160)
    png = PilImage.open(io.BytesIO(image_of(agent.call("draw_render_png", {"board_id": board, "element_ids": [rect]}))))
    assert png.size == (280, 240)  # the shape and a margin of 40: the label is no wider than the shape
    cols = blue_columns(png)
    assert len(cols) > 0, "the label is drawn in its text color"
    assert cols.min() >= 40 + 8 - 2 and cols.max() <= 40 + 200 - 8 + 2  # inside the padding of the shape


def test_the_text_color_is_read_changed_and_removed(team):  # noqa: F811
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Architecture"]
    (rect,) = ok(agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"type": "rectangle", "x": 0, "y": 0, "width": 160, "height": 80, "label": "Late"}]}))["ids"]
    plain = ok(agent.call("draw_read_board", {"board_id": board}))
    assert plain["board"]["format"] == "manypens-board/v1"

    ok(agent.call("draw_update_elements", {"board_id": board, "elements": [
        {"id": rect, "label": {"text": "Late", "color": "#e03131"}}]}))
    data = ok(agent.call("draw_read_board", {"board_id": board}))
    assert data["board"]["format"] == "manypens-board/v2"
    assert data["board"]["elements"][0]["label"] == {"text": "Late", "fontSize": 20, "color": "#e03131"}
    assert "Board as manypens-board/v2:" in text_of(agent.call("draw_read_board", {"board_id": board}))

    ok(agent.call("draw_update_elements", {"board_id": board, "elements": [
        {"id": rect, "label": {"text": "Late", "color": None}}]}))
    assert read_elements(anna, board)[rect]["label"] == {"text": "Late", "fontSize": 20}
    assert ok(agent.call("draw_read_board", {"board_id": board}))["board"]["format"] == "manypens-board/v1"


def test_an_invalid_text_color_is_refused(team):  # noqa: F811
    agent, anna, board = team["agent"], team["users"]["Anna"], team["boards"]["Architecture"]
    res = agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"type": "rectangle", "x": 0, "y": 0, "width": 160, "height": 80, "label": {"text": "x", "color": "red"}}]})
    assert res.is_error and "label.color" in text_of(res), text_of(res)
    assert read_elements(anna, board) == {}
