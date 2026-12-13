"""The checks of the editor rules for the changes of an agent (manypens.draw.agent_edits) after the schema check of
the MCP tools: each refusal names the place in the input and the rule it breaks.

The rules are checked on a document of their own, without a server: the same functions run in the tools
draw_create_elements, draw_update_elements, and draw_delete_elements."""

import pytest
from pycrdt import Doc

from manypens.draw import agent_edits
from manypens.draw.agent_edits import EditError


def refusal(specs: list) -> EditError:
    with pytest.raises(EditError) as caught:
        agent_edits.create(Doc(), specs, set())
    return caught.value


def rectangle(**fields) -> dict:
    return {"type": "rectangle", "x": 100, "y": 100, "width": 160, "height": 80, **fields}


@pytest.mark.parametrize("number", [float("nan"), float("inf"), float("-inf"), 10**400],
                         ids=["NaN", "infinity", "-infinity", "integer too large for a float"])
@pytest.mark.parametrize("field", ["x", "z"])
def test_a_number_that_is_not_finite_is_refused_at_its_place(field, number):
    """NaN, infinity, and an integer too large for a float (it could not be stored in the document) are refused with
    the place of the number, in x (which has a range) and in z (which has none)."""
    error = refusal([rectangle(**{field: number})])
    assert (error.path, error.message) == (f"$.elements[0].{field}", "numbers must be finite")


def test_a_number_that_is_not_finite_in_a_list_is_refused_at_its_place():
    """Also inside a list: here one of texts, so that only the check for non-finite numbers names the number."""
    error = refusal([rectangle(groupIds=["a", float("nan")])])
    assert (error.path, error.message) == ("$.elements[0].groupIds[1]", "numbers must be finite")


# A value given in the wrong place may be a secret: no message quotes a value of the call
SECRET = "Quokka7-a-value-that-must-not-be-quoted"


def assert_without_secret(error: EditError) -> None:
    assert SECRET not in str(error) and SECRET[:12] not in str(error), str(error)


def board_with_a_rectangle() -> tuple[Doc, str]:
    doc = Doc()
    element_id = agent_edits.create(doc, [rectangle()], set()).ids[0]
    return doc, element_id


@pytest.mark.parametrize(("element", "path", "message"), [
    ({"type": "line", "x": 0, "y": 0, "points": [[0, 0], [SECRET, 1, 2]]}, "$.elements[0].points[1]",
     "expected [x, y] (coordinates relative to x, y), got a list of 3 items"),
    (rectangle(x=SECRET), "$.elements[0].x", f"must be a number (got a string of {len(SECRET)} characters)"),
    (rectangle(style={"strokeStyle": SECRET}), "$.elements[0].style.strokeStyle",
     f'must be one of "solid", "dashed", "dotted" (got a string of {len(SECRET)} characters)'),
    (rectangle(style={"strokeColor": SECRET}), "$.elements[0].style.strokeColor",
     f"does not have the form the format expects (got a string of {len(SECRET)} characters)"),
    (rectangle(label={"text": "A", SECRET: 1}), "$.elements[0].label", "has a field that is not allowed (the fields "),
    (rectangle(fontSize=20, **{SECRET: 1}), "$.elements[0]", "unknown field (the fields are "),
    (rectangle(style={"fill": {SECRET: 1}}), "$.elements[0].style.fill", "has a field that is not allowed"),
    (rectangle(style={"fill": {SECRET: float("nan")}}), "$.elements[0].style.fill[…]", "numbers must be finite"),
    (rectangle(**{SECRET: 1}), "$.elements[0]", "unknown field (the fields are angle, endArrowhead, "),
    (rectangle(style={SECRET: 1}), "$.elements[0].style", "unknown style property (the properties are "),
    ({"type": "arrow", "x": 0, "y": 0, "points": [[0, 0], [10, 0]], "startBinding": {"elementId": "a", SECRET: 1}},
     "$.elements[0].startBinding", "unknown field (the fields are elementId, anchor)"),
], ids=["point", "type", "enum", "pattern", "label field", "unknown key beside a field of the format", "fill field",
        "non-finite number in a fill field", "element field", "style property", "binding field"])
def test_a_refused_element_is_described_without_its_values(element, path, message):
    """The place names only fields of the format, and the message the rule and the kind of the value given: never the
    value, nor a key of the call that is not a field of the format."""
    error = refusal([element])
    assert error.path == path and error.message.startswith(message), (error.path, error.message)
    assert_without_secret(error)


def test_a_required_field_is_named():
    """A field that is missing is named in the place: its name comes from the format."""
    error = refusal([{"type": "rectangle", "x": 0, "y": 0, "width": 10}])
    assert (error.path, error.message) == ("$.elements[0].height", "is required")


def test_an_unknown_element_of_an_update_or_a_delete_is_not_quoted():
    """An ID that is not in the board is no ID of the board: the message gives its place, not the ID."""
    doc, element_id = board_with_a_rectangle()
    with pytest.raises(EditError) as caught:
        agent_edits.update(doc, [{"id": element_id, "x": 1}, {"id": SECRET, "x": 1}], set())
    assert (caught.value.path, caught.value.message) == (
        "$.elements[1].id", "unknown element (no element with this id in the board)")
    assert_without_secret(caught.value)
    with pytest.raises(EditError) as caught:
        agent_edits.update(doc, [{"id": element_id, SECRET: 1}], set())
    assert caught.value.path == "$.elements[0]" and caught.value.message.startswith("unknown field (the fields are ")
    assert_without_secret(caught.value)
    for ids, message in (([element_id, SECRET], "unknown element (no element with this id in the board)"),
                         ([element_id, {SECRET: 1}], "must be a string (got an object with 1 key)")):
        with pytest.raises(EditError) as caught:
            agent_edits.delete(doc, ids)
        assert (caught.value.path, caught.value.message) == ("$.ids[1]", message)
        assert_without_secret(caught.value)


@pytest.mark.parametrize(("element", "field"), [
    (rectangle(fontSize=20), "fontSize"),
    ({"type": "line", "x": 0, "y": 0, "points": [[0, 0], [10, 0]], "endArrowhead": "arrow"}, "endArrowhead"),
], ids=["fontSize on a rectangle", "arrowhead on a line"])
def test_a_field_of_the_format_that_does_not_belong_to_the_type_is_named(element, field):
    """A field of the format that the type does not take is named: it is a name of the format, not a value."""
    error = refusal([element])
    assert (error.path, error.message) == ("$.elements[0]", f"{field} is not allowed here")
