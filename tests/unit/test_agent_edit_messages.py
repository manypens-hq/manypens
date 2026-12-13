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
