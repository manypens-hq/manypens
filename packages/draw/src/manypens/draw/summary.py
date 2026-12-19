"""Short description of a board as text.

Gives the number of elements per type, the texts of all labeled shapes and text elements, and every
arrow connection between two shapes as "label A" → "label B" (with the arrow's label in
parentheses). Shapes without a label appear with their type and the first characters of their id. A
list with more than 200 entries, or a description that would grow beyond 8,000 characters, is cut
short and says "truncated: n more …". The numbers per type are always complete.
"""

from __future__ import annotations

TYPE_NAMES = {
    "rectangle": "Rectangle",
    "ellipse": "Ellipse",
    "diamond": "Diamond",
    "line": "Line",
    "arrow": "Arrow",
    "freehand": "Freehand",
    "text": "Text",
    "image": "Image",
}
ORDER = ("rectangle", "ellipse", "diamond", "line", "arrow", "freehand", "text", "image")
SHAPES = ("rectangle", "ellipse", "diamond")
MAX_ITEMS = 200  # shapes, and entries per list
MAX_CHARS = 8000


def counted(n: int, singular: str, plural: str | None = None) -> str:
    """A number with its noun in the singular or the plural: 1 element, 2 elements."""
    return f"{n} {singular if n == 1 else plural or singular + 's'}"


def _one_line(text: str, limit: int = 200) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _name(el: dict) -> str:
    label = (el.get("label") or {}).get("text") if el["type"] in SHAPES else None
    if label and label.strip():
        return f'"{_one_line(label)}"'
    return f"{TYPE_NAMES[el['type']]} {el['id'][:8]}"


def describe(board_name: str, elements: list[dict]) -> str:
    counts = dict.fromkeys(ORDER, 0)
    for el in elements:
        counts[el["type"]] = counts.get(el["type"], 0) + 1
    parts = [f"{TYPE_NAMES[t]} {n}" for t, n in counts.items() if n]
    head = [
        f'Board "{_one_line(board_name)}" with {counted(len(elements), "element")}'
        + (": " + ", ".join(parts) + "." if parts else "."),
        "Elements by type: " + ", ".join(f"{TYPE_NAMES[t]} {counts[t]}" for t in ORDER) + ".",
    ]

    by_id = {el["id"]: el for el in elements}
    shapes = [el for el in elements if el["type"] in SHAPES]
    labeled = [
        f"- {TYPE_NAMES[el['type']]} {_name(el)} (id {el['id']})"
        for el in shapes
        if (el.get("label") or {}).get("text", "").strip()
    ]
    texts = [
        f'- "{_one_line(el["text"])}" (id {el["id"]})' for el in elements if el["type"] == "text"
    ]
    arrow_labels = [
        f'- Arrow "{_one_line(el["label"]["text"])}" (id {el["id"]})'
        for el in elements
        if el["type"] == "arrow" and (el.get("label") or {}).get("text", "").strip()
    ]
    connections = []
    for el in elements:
        if el["type"] != "arrow":
            continue
        a, b = el.get("startBinding"), el.get("endBinding")
        if not (a and b and a["elementId"] in by_id and b["elementId"] in by_id):
            continue
        line = f"- {_name(by_id[a['elementId']])} → {_name(by_id[b['elementId']])}"
        label = (el.get("label") or {}).get("text", "")
        if label.strip():
            line += f" ({_one_line(label)})"
        connections.append(line)

    out = list(head)
    used = sum(len(x) + 1 for x in out)
    truncated = False
    for title, one, items in (
        ("Labeled shapes", "labeled shape", labeled),
        ("Text elements", "text element", texts),
        ("Labeled arrows", "labeled arrow", arrow_labels),
        ("Arrow connections", "arrow connection", connections),
    ):
        if not items:
            continue
        out.append(f"{title} ({len(items)}):")
        used += len(out[-1]) + 1
        shown = 0
        for item in items:
            if shown >= MAX_ITEMS or used + len(item) + 1 > MAX_CHARS:
                break
            out.append(item)
            used += len(item) + 1
            shown += 1
        if shown < len(items):
            out.append(f"  truncated: {counted(len(items) - shown, 'more ' + one)} not listed")
            used += len(out[-1]) + 1
            truncated = True
    if truncated:
        out.append(
            f"Note: this description is truncated (at most {MAX_ITEMS} entries per list and "
            f"{MAX_CHARS} characters); the data in the manypens-board/v1 format is complete."
        )
    return "\n".join(out)
