"""The agent interface does not deviate silently from what an agent asked for.

The tests replay the steps of an agent that draws and revises a diagram through the MCP tools: where the server
stores or draws something other than what was sent, the answer or the tool description has to say so."""

import io
import threading

from PIL import Image as PilImage
from test_mcp_tools import ok, team  # noqa: F401  (fixture)

from manypens.draw import guide
from mcp_client import image_of, text_of


def read(agent, board) -> dict:
    return {e["id"]: e for e in ok(agent.call("draw_read_board", {"board_id": board}))["board"]["elements"]}


def test_fill_on_line_and_freehand_is_reported_not_silently_ignored(team):  # noqa: F811
    """The answer and the tool description say that fill is not drawn for line and freehand."""
    agent, board = team["agent"], team["boards"]["Architecture"]
    fill = {"fill": {"color": "#ffec99", "pattern": "solid"}}
    res = agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"type": "line", "x": 100, "y": 100, "points": [[0, 80], [40, 0], [80, 80], [0, 80]], "style": fill},
        {"type": "freehand", "x": 250, "y": 100, "points": [[0, 80, 0.5], [40, 0, 0.5], [80, 80, 0.5]],
         "style": fill},
        {"type": "rectangle", "x": 400, "y": 100, "width": 50, "height": 50, "style": fill}]})
    data = ok(res)
    hints = data["hints"]
    assert len(hints) == 2 and all("fill is not drawn for line and freehand" in h for h in hints), hints
    assert "Hints:" in text_of(res)
    line_id = data["ids"][0]
    upd = ok(agent.call("draw_update_elements", {"board_id": board, "elements": [
        {"id": line_id, "style": {"fill": {"color": "#a5d8ff"}}}]}))
    assert any("fill is not drawn for line" in h for h in upd["hints"])
    described = {t.name: t for t in agent.tool_list()}["draw_create_elements"]
    assert "without effect for line and freehand" in described.input_schema["properties"]["elements"]["description"]


def test_freehand_points_with_two_values_and_clear_format_errors(team):  # noqa: F811
    """Freehand accepts [x, y] points (pressure 0.5); a wrong point format names the expected format."""
    agent, board = team["agent"], team["boards"]["Architecture"]
    data = ok(agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"type": "freehand", "x": 100, "y": 100, "points": [[0, 0], [40, 20]]}]}))
    stored = read(agent, board)[data["ids"][0]]
    assert stored["points"] == [[0, 0, 0.5], [40, 20, 0.5]]
    bad = agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"type": "arrow", "x": 100, "y": 100, "points": [[0, 0, 0], [80, 0]]}]})
    assert bad.is_error and "$.elements[0].points[0]" in text_of(bad) and "expected [x, y]" in text_of(bad)
    bad = agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"type": "freehand", "x": 0, "y": 0, "points": [[0, 0, 0.5], [1]]}]})
    assert bad.is_error and "expected [x, y] or [x, y, pressure 0–1]" in text_of(bad)
    description = {t.name: t for t in agent.tool_list()}["draw_create_elements"].input_schema["properties"]["elements"]
    assert "freehand [x, y] or [x, y, pressure 0–1]" in description["description"]


def test_answers_name_type_stored_position_and_changed_fields(team):  # noqa: F811
    """create names the type and the stored position of each element (freehand with negative points: a hint about
    the converted position); update names the type, the position, and the changed fields, also for arrows that
    moved along."""
    agent, board = team["agent"], team["boards"]["Architecture"]
    res = agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"id": "box", "type": "rectangle", "x": 100, "y": 100, "width": 160, "height": 80},
        {"id": "stroke", "type": "freehand", "x": 400, "y": 100, "points": [[0, 0], [-40, 30], [-60, 80]]},
        {"id": "arrow", "type": "arrow", "startBinding": {"elementId": "box"}, "points": [[0, 0], [100, 0]],
         "x": 300, "y": 140}]})
    data = ok(res)
    details = {d["id"]: d for d in data["elements"]}
    box, stroke, arrow = (data["refs"][r] for r in ("box", "stroke", "arrow"))
    assert details[box] == {"id": box, "type": "rectangle", "x": 100, "y": 100, "width": 160, "height": 80}
    assert (details[stroke]["type"], details[stroke]["x"], details[stroke]["y"]) == ("freehand", 340, 100)
    assert any("stored with x 340, y 100" in h and stroke in h for h in data["hints"]), data["hints"]
    assert f"- {box} (box): rectangle at x 100, y 100, 160 × 80" in text_of(res)
    upd = agent.call("draw_update_elements", {"board_id": board, "elements": [{"id": box, "x": 120, "label": "New"}]})
    changed = {d["id"]: d for d in ok(upd)["elements"]}
    assert changed[box]["type"] == "rectangle" and changed[box]["x"] == 120
    assert changed[box]["changed"] == ["label", "x"]
    assert changed[arrow].get("followed") and "points" in changed[arrow]["changed"], changed
    assert "changed: label, x" in text_of(upd)


def test_png_of_an_arrow_shows_its_whole_label(team):  # noqa: F811
    """draw_render_png with element_ids includes the label in the rendered area."""
    agent, board = team["agent"], team["boards"]["Architecture"]
    arrow = ok(agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"type": "arrow", "x": 100, "y": 100, "points": [[0, 0], [80, 0]],
         "label": "A really long label on this arrow"}]}))["ids"][0]
    res = agent.call("draw_render_png", {"board_id": board, "element_ids": [arrow]})
    width = PilImage.open(io.BytesIO(image_of(res))).size[0]
    assert width > 80 + 2 * 40 + 100, (width, text_of(res))  # wider than the arrow plus margin: the label fits
    pixels = PilImage.open(io.BytesIO(image_of(res))).convert("L")
    w, h = pixels.size
    edge = [pixels.getpixel((x, y)) for x in (0, 1, w - 2, w - 1) for y in range(h)]
    assert min(edge) > 240, "nothing is cut off at the edge"


def test_two_parallel_pngs_of_one_key_both_arrive(team):  # noqa: F811
    """Two concurrent draw_render_png calls of the same key both return an image (the second one waits)."""
    agent, board = team["agent"], team["boards"]["Architecture"]
    ok(agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"type": "rectangle", "x": i * 30, "y": 0, "width": 20, "height": 20} for i in range(40)]}))
    results = []
    threads = [threading.Thread(target=lambda: results.append(agent.call("draw_render_png", {"board_id": board})))
               for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 2 and all(not r.is_error and image_of(r) for r in results), [text_of(r) for r in results]


def test_descriptions_name_font_size_opacity_and_the_room_for_arrow_labels(team):  # noqa: F811
    """The descriptions name fontSize, the behavior of opacity, and what an arrow label needs: the same advice as the
    drawing guide (a label on the arrow, 120 units between shapes for it), not a separate text element."""
    tools = {t.name: t for t in team["agent"].tool_list()}
    create = tools["draw_create_elements"].input_schema["properties"]["elements"]["description"]
    assert "fontSize 8–200" in create and "blends with" in create
    assert "label the arrow instead of adding a separate text" in create
    # the former advice, which contradicts the guide, is gone everywhere
    for text in (create, guide.GUIDE, guide.SHORT):
        assert "prefer a separate text element" not in text
        assert "separate text element above" not in text
    assert "at least 120 units between shapes for an arrow with a label, see draw_get_guide" in create
    assert "120 where an arrow between them has a label" in guide.GUIDE
    assert "fontSize 8–200" in tools["draw_update_elements"].input_schema["properties"]["elements"]["description"]
    assert "one after another" in tools["draw_render_png"].description


def test_font_size_alone_resizes_the_text_and_changed_lists_only_real_changes(team):  # noqa: F811
    """Changing only fontSize measures the text again (the answer and the PNG area fit); changed lists only fields
    whose value really changed."""
    agent, board = team["agent"], team["boards"]["Architecture"]
    created = ok(agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"id": "t", "type": "text", "x": 100, "y": 100, "text": "Smaller"},
        {"id": "a", "type": "rectangle", "x": 300, "y": 100, "width": 80, "height": 40},
        {"id": "p", "type": "arrow", "startBinding": {"elementId": "a"}, "points": [[0, 0], [120, 0]],
         "x": 400, "y": 120}]}))
    text, box, arrow = (created["refs"][r] for r in ("t", "a", "p"))
    small = next(d for d in created["elements"] if d["id"] == text)
    big = next(d for d in ok(agent.call("draw_update_elements", {"board_id": board, "elements": [
        {"id": text, "fontSize": 80}]}))["elements"] if d["id"] == text)
    assert big["width"] > 3 * small["width"] and big["height"] > 3 * small["height"], (small, big)
    assert set(big["changed"]) == {"fontSize", "width", "height"}
    res = agent.call("draw_render_png", {"board_id": board, "element_ids": [text]})
    assert PilImage.open(io.BytesIO(image_of(res))).size[0] >= big["width"]
    again = ok(agent.call("draw_update_elements", {"board_id": board, "elements": [{"id": text, "fontSize": 80}]}))
    assert again["elements"][0]["changed"] == [], again["elements"]
    moved = {d["id"]: d for d in ok(agent.call("draw_update_elements", {"board_id": board, "elements": [
        {"id": box, "x": 310}]}))["elements"]}
    assert moved[box]["changed"] == ["x"]
    assert "angle" not in moved[arrow]["changed"] and "height" not in moved[arrow]["changed"], moved[arrow]


def test_hints_for_fill_on_arrow_and_text_lost_bindings_and_reduced_png(team):  # noqa: F811
    """fill on arrow and text, an arrow that loses its bindings when it is moved on its own, a PNG that is scaled
    down because of the size limit: each gets a hint instead of only silent values."""
    agent, board = team["agent"], team["boards"]["Architecture"]
    fill = {"fill": {"color": "#ffec99", "pattern": "solid"}}
    data = ok(agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"id": "a", "type": "rectangle", "x": 0, "y": 0, "width": 80, "height": 40},
        {"id": "b", "type": "rectangle", "x": 300, "y": 0, "width": 80, "height": 40},
        {"id": "p", "type": "arrow", "startBinding": {"elementId": "a"}, "endBinding": {"elementId": "b"},
         "style": fill},
        {"type": "text", "x": 0, "y": 100, "text": "Hello", "style": fill}]}))
    assert sum("fill is not drawn" in h for h in data["hints"]) == 2, data["hints"]
    moved = ok(agent.call("draw_update_elements", {"board_id": board, "elements": [
        {"id": data["refs"]["p"], "x": 1000}]}))
    assert sum("released" in h for h in moved["hints"]) == 2, moved["hints"]
    ok(agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"type": "rectangle", "x": 9000, "y": 0, "width": 10, "height": 10}]}))
    res = agent.call("draw_render_png", {"board_id": board, "scale": 4})
    assert "scaled down: scale 4 was requested" in text_of(res), text_of(res)
