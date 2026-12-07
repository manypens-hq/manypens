"""Texts of Draw for agents count in the singular and the plural (1 element, 2 elements), and the
short description of a board (manypens.draw.summary) says it is truncated only when a list in it
is cut short. The texts of the MCP tools themselves: tests/unit/test_mcp_tools.py."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from manypens.draw import render, summary

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = json.loads((ROOT / "schema" / "examples" / "example-board.json").read_text("utf-8"))
RECTANGLE = next(el for el in EXAMPLE["elements"] if el["type"] == "rectangle")


def rectangles(n: int, label: bool) -> list[dict]:
    out = []
    for i in range(n):
        el = copy.deepcopy(RECTANGLE)
        el.update(
            id=f"00000000-0000-4000-8000-{i:012d}", x=(i % 50) * 220, y=(i // 50) * 120, z=i + 1
        )
        if label:
            el["label"] = {"text": f"Step {i}", "fontSize": 20}
        else:
            el.pop("label", None)
        out.append(el)
    return out


@pytest.mark.parametrize(
    ("n", "noun"), [(0, "0 elements"), (1, "1 element"), (2, "2 elements"), (21, "21 elements")]
)
def test_the_description_counts_the_elements(n: int, noun: str) -> None:
    text = summary.describe("Plan", rectangles(n, label=False))
    end = ":" if n else "."  # the numbers per type follow
    assert text.startswith(f'Board "Plan" with {noun}{end}'), text.splitlines()[0]


def test_counted() -> None:
    assert summary.counted(1, "board") == "1 board"
    assert summary.counted(0, "board") == "0 boards"
    assert summary.counted(3, "image") == "3 images"
    assert summary.counted(1, "element was", "elements were") == "1 element was"
    assert summary.counted(2, "element was", "elements were") == "2 elements were"


def test_many_shapes_without_labels_are_not_truncated() -> None:
    """More than 200 shapes, none of them with a label: no list is cut short, the description is
    complete and says nothing about truncation."""
    text = summary.describe("Grid", rectangles(300, label=False))
    assert "Rectangle 300" in text
    assert "truncated" not in text, text


@pytest.mark.parametrize(("n", "rest"), [(4, "1 more labeled shape"), (6, "3 more labeled shapes")])
def test_a_list_that_is_cut_short_says_so(
    monkeypatch: pytest.MonkeyPatch, n: int, rest: str
) -> None:
    monkeypatch.setattr(
        summary, "MAX_ITEMS", 3
    )  # 200 labeled shapes would hit the 8,000 characters first
    text = summary.describe("Steps", rectangles(n, label=True))
    lines = text.splitlines()
    assert f"Labeled shapes ({n}):" in lines
    assert f"  truncated: {rest} not listed" in lines, lines[-3:]
    assert lines[-1].startswith(
        "Note: this description is truncated (at most 3 entries per list"
    ), lines[-1]
    assert sum(1 for line in lines if line.startswith("- Rectangle")) == 3


def test_a_description_that_reaches_the_characters_is_cut_short() -> None:
    text = summary.describe("Steps", rectangles(300, label=True))
    lines = text.splitlines()
    assert len(text) <= summary.MAX_CHARS + 200
    assert any(
        line.startswith("  truncated: ") and "more labeled shapes not listed" in line
        for line in lines
    )
    assert lines[-1].startswith("Note: this description is truncated"), lines[-1]


def test_the_png_counts_the_elements_it_shows() -> None:
    one = rectangles(1, label=True)
    _, info = render.board_png(one, {}, None, None)
    assert info["text"].endswith(", 1 element"), info["text"]
    _, info = render.board_png(rectangles(2, label=True), {}, None, None)
    assert info["text"].endswith(", 2 elements"), info["text"]
