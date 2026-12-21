"""A flowchart (manypens.draw.mermaid) laid out and turned into elements of a board.

The layout is layered, in the manner of Sugiyama:

1. Cycles are broken: edges that close a cycle in a depth-first search (in the order of the source)
   point backward for the layout and are drawn in their own direction.
2. Every node gets a rank, the length of the longest path to it (an edge spans at least its length,
   `--->` two ranks).
3. An edge across several ranks gets a point in every rank between: its bends.
4. The nodes of every rank are ordered so that few edges cross (barycenters, a fixed number of
   sweeps, ties kept in their order: the same text always gives the same drawing).
5. Positions across the ranks pull every node toward the nodes it is connected with, keeping the
   order and the gaps (isotonic regression), and lie on the grid of 20.

A subgraph is laid out on its own, in its own direction, and takes part in the layout around it as
one block: its frame never overlaps another shape. Edges into a subgraph are bound to the node
inside; for the layout they lead to the block.

Sizes and gaps follow the drawing guide: multiples of 20, 60 between shapes in a rank, 100 between
ranks (more where an edge between them has a label), shapes as large as their wrapped label needs.
The direction (TB, BT, LR, RL) turns the result. The elements are those of draw_create_elements:
shapes with labels, arrows bound at both ends with their bends as points, a dashed frame with a
title for every subgraph, and the title of the front matter above the diagram.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field

from . import textlayout
from .mermaid import Edge, Flowchart

GRID = 20
FONT_SIZE = 20
TITLE_SIZE = 28
LINE = 1.25 * FONT_SIZE  # height of a line of a label
GAP = 60  # between shapes in a rank
BEND_GAP = 40  # between a bend of an edge and anything else in a rank
RANK_GAP = 100  # between ranks
LABEL_RANK_GAP = 120  # between ranks with a labeled edge between them
LOOP = 40  # how far an edge from a node to itself reaches out
PARALLEL = 60  # between edges that join the same two shapes
FRAME_SIDE = 40  # inside a frame, around its content
FRAME_TOP = 80  # inside a frame above its content: room for its title
EMPTY_FRAME = (200, 120)
MAX_LABEL_WIDTH = 260  # a label wider than this wraps
SWEEPS = 12  # of the ordering
PLACEMENT_ROUNDS = 8  # of the positions across the ranks
# Bends of all edges together: an edge gets one for every rank it passes, so a few edges across a
# long diagram would make the layout and the board large; a diagram that needs more is refused
MAX_BENDS = 25_000


class TooLarge(Exception):
    """The diagram needs more bends than MAX_BENDS."""


FILL_STEP = "#a5d8ff"
FILL_DECISION = "#ffec99"
FILL_ROUND = "#b2f2bb"
FRAME_STROKE = "#868e96"

ELEMENT_TYPE = {
    "diamond": "diamond",
    "circle": "ellipse",
    "double-circle": "ellipse",
}


def ceil_grid(value: float) -> int:
    return int(math.ceil(value / GRID - 1e-9) * GRID)


def floor_grid(value: float) -> int:
    return int(math.floor(value / GRID + 1e-9) * GRID)


# --- Sizes ----------------------------------------------------------------------------------------


def _fits(text: str, kind: str, width: float, height: float, lines: int) -> bool:
    wrapped = textlayout.wrap_label(text, kind, width, height, FONT_SIZE)
    return len(wrapped) <= lines and len(wrapped) * LINE <= height - 20


def shape_size(kind: str, text: str) -> tuple[int, int]:
    """The size of a shape for its label: wide enough for its longest line up to MAX_LABEL_WIDTH
    (longer lines wrap), high enough for all lines, on the grid; the shape's wrapping of the label
    (textlayout.wrap_label) is checked, so the label stays inside."""
    lines = text.split("\n") if text else [""]
    widest = max(textlayout.line_width(line, FONT_SIZE) for line in lines)
    inner = min(widest, MAX_LABEL_WIDTH)
    width = max(140, ceil_grid(inner + 2 * textlayout.LABEL_PADDING + 24))
    count = len(textlayout.wrap_text(text, inner + 1, FONT_SIZE)) if text else 1
    if kind == "rectangle":
        height = max(80, ceil_grid(count * LINE + 30))
    elif kind == "ellipse":
        width = ceil_grid(width * 1.3)
        height = max(100, ceil_grid(count * LINE + 70))
    else:  # a diamond: its middle line is the widest
        height = 120 + 60 * (count - 1)
        width = max(
            120,
            ceil_grid((inner + 2 * textlayout.LABEL_PADDING) / (1 - count * LINE / height) + 20),
        )
    for _ in range(60):  # grow until the label fits as wrapped (a few steps at most)
        if not text or _fits(text, kind, width, height, count):
            break
        width += GRID
        if kind != "rectangle" and width % (4 * GRID) == 0:
            height += GRID
    else:
        count = len(textlayout.wrap_label(text, kind, width, height, FONT_SIZE))
        height = max(height, ceil_grid(count * LINE + 40))
    return width, height


# --- The layered layout of one level --------------------------------------------------------------


@dataclass
class Item:
    """Something laid out in a level: a node, a subgraph as a block, or a bend of an edge."""

    key: str
    width: float  # across the ranks and along them, before the direction turns them
    height: float
    bend: bool = False
    rank: int = 0
    cross: float = 0.0  # position of the left edge across, in the level
    main: float = 0.0  # position of the top edge along the ranks


@dataclass
class Route:
    """An edge of a level: the keys of the items it joins (after breaking cycles, from lower to
    higher rank), its bends, whether it was turned around, and the index of the edge."""

    index: int
    source: str
    target: str
    length: int
    labeled: bool
    reversed: bool = False
    bends: list[str] = field(default_factory=list)


def _break_cycles(keys: list[str], routes: list[Route]) -> None:
    """Turns around the edges that close a cycle in a depth-first search, in the order of the
    source."""
    out: dict[str, list[Route]] = {k: [] for k in keys}
    for r in routes:
        out[r.source].append(r)
    state: dict[str, int] = {}  # 1: on the path, 2: done
    for start in keys:
        if start in state:
            continue
        stack = [(start, iter(out[start]))]
        state[start] = 1
        while stack:
            node, edges = stack[-1]
            route = next(edges, None)
            if route is None:
                state[node] = 2
                stack.pop()
                continue
            nxt = route.target
            if state.get(nxt) == 1:
                route.reversed = True
            elif nxt not in state:
                state[nxt] = 1
                stack.append((nxt, iter(out[nxt])))
    for r in routes:
        if r.reversed:
            r.source, r.target = r.target, r.source


def _rank(keys: list[str], routes: list[Route]) -> dict[str, int]:
    """Longest path from the sources, every edge at least its length; in the order of the source
    where there is a choice."""
    incoming = dict.fromkeys(keys, 0)
    out: dict[str, list[Route]] = {k: [] for k in keys}
    for r in routes:
        incoming[r.target] += 1
        out[r.source].append(r)
    rank = dict.fromkeys(keys, 0)
    ready = [k for k in keys if incoming[k] == 0]
    done = 0
    while ready:
        node = ready.pop(0)
        done += 1
        for r in out[node]:
            rank[r.target] = max(rank[r.target], rank[node] + r.length)
            incoming[r.target] -= 1
            if incoming[r.target] == 0:
                ready.append(r.target)
    assert done == len(keys), "cycles are broken before ranking"
    # A node with only outgoing edges moves down next to the first node it leads to, so that a
    # source added late in the text does not hang at the top
    for k in reversed(keys):
        targets = [rank[r.target] - r.length for r in out[k]]
        if incoming_of(k, routes) == 0 and targets:
            rank[k] = max(rank[k], min(targets))
    return rank


def incoming_of(key: str, routes: list[Route]) -> int:
    return sum(1 for r in routes if r.target == key)


def _crossings(upper: list[str], lower: list[str], pairs: list[tuple[str, str]]) -> int:
    """The number of crossings between two neighboring ranks (merge-sort count of inversions)."""
    up = {k: i for i, k in enumerate(upper)}
    low = {k: i for i, k in enumerate(lower)}
    seq = sorted((up[a], low[b]) for a, b in pairs if a in up and b in low)
    values = [b for _, b in seq]

    def count(xs: list[int]) -> tuple[list[int], int]:
        if len(xs) <= 1:
            return xs, 0
        mid = len(xs) // 2
        left, a = count(xs[:mid])
        right, b = count(xs[mid:])
        merged, n, i, j = [], a + b, 0, 0
        while i < len(left) and j < len(right):
            if left[i] <= right[j]:
                merged.append(left[i])
                i += 1
            else:
                merged.append(right[j])
                n += len(left) - i
                j += 1
        merged += left[i:] + right[j:]
        return merged, n

    return count(values)[1]


def _order(layers: list[list[str]], pairs: list[tuple[str, str]]) -> list[list[str]]:
    """Barycenter ordering, down and up in turns; the order with the fewest crossings is kept."""
    up_n: dict[str, list[str]] = {}
    down_n: dict[str, list[str]] = {}
    for a, b in pairs:
        down_n.setdefault(a, []).append(b)
        up_n.setdefault(b, []).append(a)

    # The pairs between each rank and the next, found once: counting over all pairs for every
    # rank would make long diagrams quadratic
    rank_of = {k: i for i, layer in enumerate(layers) for k in layer}
    between: list[list[tuple[str, str]]] = [[] for _ in layers]
    for a, b in pairs:
        if a in rank_of and rank_of.get(b) == rank_of[a] + 1:
            between[rank_of[a]].append((a, b))

    def total(ls: list[list[str]]) -> int:
        return sum(_crossings(ls[i], ls[i + 1], between[i]) for i in range(len(ls) - 1))

    best = [list(layer) for layer in layers]
    best_count = total(best)
    current = [list(layer) for layer in layers]
    for sweep in range(SWEEPS):
        downward = sweep % 2 == 0
        indices = range(1, len(current)) if downward else range(len(current) - 2, -1, -1)
        for i in indices:
            fixed = current[i - 1] if downward else current[i + 1]
            neighbors = up_n if downward else down_n
            pos = {k: j for j, k in enumerate(fixed)}
            layer = current[i]
            centers: dict[str, float] = {}
            for k in layer:
                linked = [pos[n] for n in neighbors.get(k, []) if n in pos]
                if linked:
                    centers[k] = sum(linked) / len(linked)
            place = {k: j for j, k in enumerate(layer)}
            movable = sorted(
                (k for k in layer if k in centers), key=lambda k: (centers[k], place[k])
            )
            it = iter(movable)
            current[i] = [next(it) if k in centers else k for k in layer]
        count = total(current)
        if count < best_count:
            best, best_count = [list(layer) for layer in current], count
    return best


def _isotonic(targets: list[float], weights: list[float]) -> list[float]:
    """The non-decreasing sequence closest to `targets` (weighted least squares): pool adjacent
    violators."""
    blocks: list[list[float]] = []  # [value, weight, count]
    for t, w in zip(targets, weights, strict=True):
        blocks.append([t, w, 1])
        while len(blocks) > 1 and blocks[-2][0] > blocks[-1][0]:
            v2, w2, c2 = blocks.pop()
            v1, w1, c1 = blocks.pop()
            blocks.append([(v1 * w1 + v2 * w2) / (w1 + w2), w1 + w2, c1 + c2])
    out: list[float] = []
    for v, _, c in blocks:
        out += [v] * int(c)
    return out


def _gap(a: Item, b: Item) -> float:
    return GAP if not (a.bend or b.bend) else BEND_GAP


def _place_across(
    layers: list[list[str]], items: dict[str, Item], pairs: list[tuple[str, str]]
) -> None:
    """Positions across the ranks: every item toward the middle of its neighbors in the rank
    before and after, in turns, keeping order and gaps; on the grid."""
    up_n: dict[str, list[str]] = {}
    down_n: dict[str, list[str]] = {}
    for a, b in pairs:
        down_n.setdefault(a, []).append(b)
        up_n.setdefault(b, []).append(a)

    def offsets(layer: list[str]) -> list[float]:
        out, at = [], 0.0
        for i, k in enumerate(layer):
            if i:
                at += items[layer[i - 1]].width + _gap(items[layer[i - 1]], items[k])
            out.append(at)
        return out

    for layer in layers:
        for k, off in zip(layer, offsets(layer), strict=True):
            items[k].cross = off
    widest = max(
        range(len(layers)), key=lambda i: offsets(layers[i])[-1] + items[layers[i][-1]].width
    )
    # Center the other ranks on the widest one before pulling
    span = offsets(layers[widest])[-1] + items[layers[widest][-1]].width
    for layer in layers:
        width = offsets(layer)[-1] + items[layer[-1]].width
        for k in layer:
            items[k].cross += (span - width) / 2

    def middle(k: str) -> float:
        return items[k].cross + items[k].width / 2

    for round_ in range(PLACEMENT_ROUNDS):
        for layer in layers if round_ % 2 == 0 else list(reversed(layers)):
            offs = offsets(layer)
            targets, weights = [], []
            for k, off in zip(layer, offs, strict=True):
                linked = up_n.get(k, []) + down_n.get(k, [])
                if linked:
                    want = sum(middle(n) for n in linked) / len(linked) - items[k].width / 2
                    weight = 4.0 if items[k].bend else float(len(linked))
                else:
                    want, weight = items[k].cross, 0.5
                targets.append(want - off)
                weights.append(weight)
            for k, off, v in zip(layer, offs, _isotonic(targets, weights), strict=True):
                items[k].cross = off + v
    for layer in layers:
        offs = offsets(layer)
        base = [items[k].cross - off for k, off in zip(layer, offs, strict=True)]
        # Rounding a non-decreasing sequence keeps it non-decreasing; the offsets are on the grid
        for k, off, b in zip(layer, offs, base, strict=True):
            items[k].cross = off + round(b / GRID) * GRID
    least = min(it.cross for it in items.values())
    for it in items.values():
        it.cross -= least


@dataclass
class Level:
    """The layout of a level in its own coordinates (top left 0, 0, before turning): its size and
    the bends of its routes as points in the middle of their ranks."""

    width: float
    height: float
    items: dict[str, Item]
    routes: list[Route]


def layout_level(
    sizes: dict[str, tuple[float, float]],
    order: list[str],
    edges: list[tuple[int, str, str, int, str]],
    loops: set[str],
    horizontal: bool,
    label_size: dict[int, tuple[float, float]],
    budget: list[int] | None = None,
) -> Level:
    """Lays out the items of one level. sizes: the size of every item (width, height on the board);
    order: their keys in the order of the source; edges: (index, source, target, length, label)
    between different items; loops: items with an edge to themselves (room on one side);
    horizontal: ranks run from left to right; budget: the bends still allowed (one number in a
    list, shared by the levels of a diagram), TooLarge when they run out."""
    items: dict[str, Item] = {}
    for k in order:
        w, h = sizes[k]
        across, along = (h, w) if horizontal else (w, h)
        if k in loops:
            across += LOOP + GRID
        items[k] = Item(k, across, along)
    routes = [Route(i, s, t, max(1, length), bool(label)) for i, s, t, length, label in edges]
    _break_cycles(order, routes)
    rank = _rank(order, routes)
    for k, r in rank.items():
        items[k].rank = r
    if budget is not None:
        budget[0] -= sum(max(0, rank[r.target] - rank[r.source] - 1) for r in routes)
        if budget[0] < 0:
            raise TooLarge
    for route in routes:
        span = rank[route.target] - rank[route.source]
        for step in range(1, span):
            key = f"\x00{route.index}:{step}"
            items[key] = Item(key, 0, 0, bend=True, rank=rank[route.source] + step)
            route.bends.append(key)
    count = max(it.rank for it in items.values()) + 1
    layers: list[list[str]] = [[] for _ in range(count)]
    for k in order:  # nodes in the order of the source, bends after the node they leave
        layers[items[k].rank].append(k)
    for route in routes:
        for key in route.bends:
            layers[items[key].rank].append(key)
    pairs: list[tuple[str, str]] = []
    for route in routes:
        chain = [route.source, *route.bends, route.target]
        pairs += [(chain[i], chain[i + 1]) for i in range(len(chain) - 1)]
    layers = _order(layers, pairs)
    nonempty = [layer for layer in layers if layer]
    _place_across(nonempty, items, pairs)
    # Along the ranks: each rank as thick as its thickest item; the gap after it grows with labels
    at = 0.0
    for r, layer in enumerate(layers):
        thick = max((items[k].height for k in layer), default=0)
        for k in layer:
            if items[k].bend:  # a bend spans its rank, so that the edge runs straight through it
                items[k].main, items[k].height = at, thick
            else:
                items[k].main = at + floor_grid((thick - items[k].height) / 2)
        gap = RANK_GAP
        for route in routes:
            if route.labeled and _crosses(route, items, r):
                lw, lh = label_size[route.index]
                need = (lw if horizontal else lh) + 80
                gap = max(gap, LABEL_RANK_GAP, ceil_grid(need))
        at += thick + gap
    height = at - RANK_GAP if layers else 0
    width = max((it.cross + it.width for it in items.values()), default=0)
    return Level(width, max(0.0, height), items, routes)


def _crosses(route: Route, items: dict[str, Item], rank: int) -> bool:
    """Whether the edge runs from this rank to the next one."""
    return items[route.source].rank <= rank < items[route.target].rank


# --- The whole flowchart --------------------------------------------------------------------------


@dataclass
class Box:
    x: float
    y: float
    width: float
    height: float


@dataclass
class Drawing:
    """Where everything goes, in board units from the top left of the diagram: nodes and subgraph
    frames by id, and the bends of every edge by its index in the flowchart."""

    nodes: dict[str, Box] = field(default_factory=dict)
    frames: dict[str, Box] = field(default_factory=dict)
    bends: dict[int, list[tuple[float, float]]] = field(default_factory=dict)
    width: float = 0
    height: float = 0


def _turn(direction: str, level: Level, item: Item) -> Box:
    """The box of an item on the board, after turning the level for its direction."""
    if direction in ("LR", "RL"):
        x, y, w, h = item.main, item.cross, item.height, item.width
        if direction == "RL":
            x = level.height - item.main - item.height
    else:
        x, y, w, h = item.cross, item.main, item.width, item.height
        if direction == "BT":
            y = level.height - item.main - item.height
    return Box(x, y, w, h)


def _bend_points(direction: str, level: Level, item: Item) -> list[tuple[float, float]]:
    """Where an edge passes a rank: where it enters it and where it leaves it, one point if the rank
    has no thickness."""
    box = _turn(direction, level, item)
    if box.width == 0 and box.height == 0:
        return [(box.x, box.y)]
    return [(box.x, box.y), (box.x + box.width, box.y + box.height)]


def _ordered(direction: str, points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """The points of a bend in the order the edge passes them, from the lower rank to the higher."""
    return list(reversed(points)) if direction in ("BT", "RL") else points


def node_kind(shape: str) -> str:
    return ELEMENT_TYPE.get(shape, "rectangle")


def lay_out(chart: Flowchart) -> Drawing:
    """The positions of all nodes, frames, and bends of the flowchart; TooLarge if it needs more
    than MAX_BENDS bends."""
    budget = [MAX_BENDS]
    parents = {s.id: s.parent for s in chart.subgraphs.values()}
    children: dict[str | None, list[str]] = {None: []}
    for s in chart.subgraphs.values():
        children.setdefault(s.parent, []).append(s.id)
        children.setdefault(s.id, [])
    members: dict[str | None, list[str]] = {None: []}
    for s in chart.subgraphs:
        members[s] = []
    for n in chart.nodes.values():
        members[n.subgraph].append(n.id)

    def chain(key: str) -> list[str | None]:
        """The containers of a node or subgraph, innermost first, ending with None (the top)."""
        out: list[str | None] = []
        at = chart.nodes[key].subgraph if key in chart.nodes else parents[key]
        while at is not None:
            out.append(at)
            at = parents[at]
        return [*out, None]

    def item_in(key: str, container: str | None) -> str | None:
        """The item of `container` that holds `key` (key itself, or the subgraph around it)."""
        if key == container:
            return None
        at: str | None = key
        while at is not None:
            parent = chart.nodes[at].subgraph if at in chart.nodes else parents[at]
            if parent == container:
                return at
            at = parent
        return None

    # The level of every edge: the innermost container of both ends
    level_edges: dict[str | None, list[tuple[int, str, str, int, str]]] = {}
    loops: dict[str | None, set[str]] = {}
    for index, edge in enumerate(chart.edges):
        if edge.source == edge.target:
            if edge.source in chart.nodes:
                loops.setdefault(chart.nodes[edge.source].subgraph, set()).add(edge.source)
            continue
        source_chain = chain(edge.source)
        common = next(c for c in source_chain if c in chain(edge.target) or c == edge.target)
        if common == edge.target:  # from inside a subgraph to the subgraph itself
            continue
        if edge.source in chart.subgraphs and common == edge.source:
            continue
        a, b = item_in(edge.source, common), item_in(edge.target, common)
        if a is None or b is None or a == b:
            continue
        level_edges.setdefault(common, []).append((index, a, b, edge.length, edge.label))

    label_size = {
        i: _label_size(e.label)
        for i, e in enumerate(chart.edges)
        if e.label and e.line != "invisible"
    }
    sizes_of_node = {n.id: shape_size(node_kind(n.shape), n.text) for n in chart.nodes.values()}

    def place(container: str | None, direction: str) -> Drawing:
        """The drawing of a container, top left at 0, 0."""
        sub = Drawing()
        sizes: dict[str, tuple[float, float]] = {}
        inner: dict[str, Drawing] = {}
        order: list[str] = []
        seen: set[str] = set()
        for key in _source_order(chart, container, members, children):
            if key in seen:
                continue
            seen.add(key)
            order.append(key)
            if key in chart.nodes:
                sizes[key] = sizes_of_node[key]
            else:
                drawing = place(key, chart.subgraphs[key].direction or direction)
                inner[key] = drawing
                title_width = textlayout.line_width(chart.subgraphs[key].title, FONT_SIZE)
                if drawing.width == 0:
                    width, height = EMPTY_FRAME
                else:
                    width = drawing.width + 2 * FRAME_SIDE
                    height = drawing.height + FRAME_TOP + FRAME_SIDE
                sizes[key] = (max(width, ceil_grid(title_width + 2 * FRAME_SIDE)), height)
        if not order:
            return sub
        horizontal = direction in ("LR", "RL")
        level = layout_level(
            sizes,
            order,
            level_edges.get(container, []),
            loops.get(container, set()),
            horizontal,
            label_size,
            budget,
        )
        for key in order:
            box = _turn(direction, level, level.items[key])
            box.width, box.height = sizes[key]
            if key in chart.nodes:
                sub.nodes[key] = box
                continue
            sub.frames[key] = box
            drawing = inner[key]
            dx = box.x + floor_grid((box.width - drawing.width) / 2) if drawing.width else 0
            dy = box.y + FRAME_TOP
            for k, b in drawing.nodes.items():
                sub.nodes[k] = Box(b.x + dx, b.y + dy, b.width, b.height)
            for k, b in drawing.frames.items():
                sub.frames[k] = Box(b.x + dx, b.y + dy, b.width, b.height)
            for i, pts in drawing.bends.items():
                sub.bends[i] = [(x + dx, y + dy) for x, y in pts]
        for route in level.routes:
            if route.bends:
                pts = [
                    p
                    for k in route.bends
                    for p in _ordered(direction, _bend_points(direction, level, level.items[k]))
                ]
                sub.bends[route.index] = list(reversed(pts)) if route.reversed else pts
        sub.width = level.width if not horizontal else level.height
        sub.height = level.height if not horizontal else level.width
        return sub

    drawing = place(None, chart.direction)
    boxes = [*drawing.nodes.values(), *drawing.frames.values()]
    drawing.width = max((b.x + b.width for b in boxes), default=0)
    drawing.height = max((b.y + b.height for b in boxes), default=0)
    return drawing


def _source_order(
    chart: Flowchart,
    container: str | None,
    members: dict[str | None, list[str]],
    children: dict[str | None, list[str]],
) -> list[str]:
    """The items of a container in the order they appear in the source: nodes by the first mention,
    subgraphs where they are opened."""
    out: list[str] = []
    mine = set(members[container]) | set(children.get(container, []))
    positions = {k: i for i, k in enumerate(chart.nodes)}
    for k in chart.subgraphs:
        # a subgraph counts from where its first node or first nested subgraph is
        positions[k] = min(
            [positions.get(n, len(positions)) for n in members[k]]
            + [len(chart.nodes) + list(chart.subgraphs).index(k)]
        )
    for k in sorted(mine, key=lambda k: positions[k]):
        out.append(k)
    return out


def _label_size(text: str) -> tuple[float, float]:
    lines = text.split("\n")
    return max(textlayout.line_width(line, FONT_SIZE) for line in lines), len(lines) * LINE


# --- Elements -------------------------------------------------------------------------------------


def _shape_style(kind: str) -> dict:
    color = {"diamond": FILL_DECISION, "ellipse": FILL_ROUND}.get(kind, FILL_STEP)
    return {"fill": {"color": color, "pattern": "solid"}}


def _edge_style(edge: Edge) -> dict:
    style: dict = {}
    if edge.line == "dotted":
        style["strokeStyle"] = "dashed"
    if edge.line == "thick":
        style["strokeWidth"] = 4
    return style


def _head(kind: str) -> str:
    return "none" if kind == "none" else "arrow"


@dataclass
class Elements:
    """The elements of a drawing for draw_create_elements (references as ids), the reference of
    every node, and the box of all of it."""

    specs: list[dict]
    nodes: dict[str, str]  # mermaid id: reference
    frames: dict[str, str]
    edges: int
    width: float
    height: float


def elements(chart: Flowchart, drawing: Drawing, x: float = 0, y: float = 0) -> Elements:
    """The elements of a laid out flowchart with the top left of the diagram at x, y: frames first
    (they lie behind), then the title, the shapes, and the arrows. Every element gets a reference
    of its own as id (n1, n2 ... for nodes, f1 ... for frames)."""
    specs: list[dict] = []
    top = y
    if chart.title:
        specs.append({"type": "text", "x": x, "y": y, "text": chart.title, "fontSize": TITLE_SIZE})
        top = y + ceil_grid(TITLE_SIZE * 1.25 * (chart.title.count("\n") + 1)) + 40
    frames: dict[str, str] = {}
    for i, (key, box) in enumerate(_outer_first(chart, drawing), start=1):
        ref = f"f{i}"
        frames[key] = ref
        group = str(uuid.uuid4())  # the frame and its title move together
        specs.append(
            {
                "id": ref,
                "type": "rectangle",
                "x": x + box.x,
                "y": top + box.y,
                "width": box.width,
                "height": box.height,
                "groupIds": [group],
                "style": {
                    "strokeColor": FRAME_STROKE,
                    "strokeStyle": "dashed",
                    "fill": {"color": None, "pattern": "solid"},
                },
            }
        )
        specs.append(
            {
                "type": "text",
                "x": x + box.x + FRAME_SIDE / 2,
                "y": top + box.y + FRAME_SIDE / 2,
                "text": chart.subgraphs[key].title or key,
                "groupIds": [group],
            }
        )
    nodes: dict[str, str] = {}
    for i, node in enumerate(chart.nodes.values(), start=1):
        ref = f"n{i}"
        nodes[node.id] = ref
        box = drawing.nodes[node.id]
        kind = node_kind(node.shape)
        spec = {
            "id": ref,
            "type": kind,
            "x": x + box.x,
            "y": top + box.y,
            "width": box.width,
            "height": box.height,
            "style": _shape_style(kind),
        }
        if node.text:
            spec["label"] = node.text
        specs.append(spec)
    targets = {**nodes, **frames}
    # Straight edges between the same two shapes (in either direction), to spread them apart
    parallel: dict[tuple[str, str], list[int]] = {}
    for index, edge in enumerate(chart.edges):
        if edge.line != "invisible" and edge.source != edge.target and index not in drawing.bends:
            parallel.setdefault(_pair(edge.source, edge.target), []).append(index)
    edges = 0
    for index, edge in enumerate(chart.edges):
        if edge.line == "invisible":
            continue
        edges += 1
        spec: dict = {
            "type": "arrow",
            "startArrowhead": _head(edge.start_head),
            "endArrowhead": _head(edge.end_head),
        }
        if edge.label:
            spec["label"] = edge.label
        style = _edge_style(edge)
        if style:
            spec["style"] = style
        start, end = targets[edge.source], targets[edge.target]
        if edge.source == edge.target and edge.source in nodes:
            box = drawing.nodes[edge.source]
            spec.update(_loop(_direction_of(chart, edge.source), box, x, top))
            spec["startBinding"]["elementId"] = start
            spec["endBinding"]["elementId"] = end
            specs.append(spec)
            continue
        spec["startBinding"] = {"elementId": start}
        spec["endBinding"] = {"elementId": end}
        bends = [(x + bx, top + by) for bx, by in drawing.bends.get(index, [])]
        a = _center(drawing, edge.source, x, top)
        b = _center(drawing, edge.target, x, top)
        pair = _pair(edge.source, edge.target)
        others = parallel.get(pair, [])
        if not bends and len(others) > 1:
            # Several edges between the same two shapes: each bends off to its own side, PARALLEL
            # apart, measured across the line from the first shape of the pair to the second
            first = _center(drawing, pair[0], x, top)
            second = _center(drawing, pair[1], x, top)
            dx, dy = second[0] - first[0], second[1] - first[1]
            norm = math.hypot(dx, dy) or 1
            side = (others.index(index) - (len(others) - 1) / 2) * PARALLEL
            mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            bends = [(mid[0] - dy / norm * side, mid[1] + dx / norm * side)]
        if bends:
            points = [a, *bends, b]
            spec["x"], spec["y"] = a
            spec["points"] = [[px - a[0], py - a[1]] for px, py in points]
        specs.append(spec)
    return Elements(specs, nodes, frames, edges, drawing.width, drawing.height + (top - y))


def _pair(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a <= b else (b, a)


def _direction_of(chart: Flowchart, node_id: str) -> str:
    at = chart.nodes[node_id].subgraph
    while at is not None:
        sub = chart.subgraphs[at]
        if sub.direction:
            return sub.direction
        at = sub.parent
    return chart.direction


def _loop(direction: str, box: Box, x: float, top: float) -> dict:
    """An edge from a node to itself: out of one side and back in, on the side kept free for it
    (right for ranks from top to bottom, below for ranks from left to right)."""
    left, upper = x + box.x, top + box.y
    if direction in ("LR", "RL"):
        a = (left + box.width * 0.3, upper + box.height)
        b = (left + box.width * 0.7, upper + box.height)
        out = LOOP
        points = [a, (a[0], a[1] + out), (b[0], b[1] + out), b]
        anchors = ([0.3, 1], [0.7, 1])
    else:
        a = (left + box.width, upper + box.height * 0.3)
        b = (left + box.width, upper + box.height * 0.7)
        points = [a, (a[0] + LOOP, a[1]), (b[0] + LOOP, b[1]), b]
        anchors = ([1, 0.3], [1, 0.7])
    return {
        "x": a[0],
        "y": a[1],
        "points": [[px - a[0], py - a[1]] for px, py in points],
        "startBinding": {"elementId": "", "anchor": anchors[0]},
        "endBinding": {"elementId": "", "anchor": anchors[1]},
    }


def _center(drawing: Drawing, key: str, x: float, top: float) -> tuple[float, float]:
    box = drawing.nodes.get(key) or drawing.frames[key]
    return x + box.x + box.width / 2, top + box.y + box.height / 2


def _outer_first(chart: Flowchart, drawing: Drawing) -> list[tuple[str, Box]]:
    def depth(key: str) -> int:
        d, at = 0, chart.subgraphs[key].parent
        while at is not None:
            d, at = d + 1, chart.subgraphs[at].parent
        return d

    return sorted(
        drawing.frames.items(), key=lambda kv: (depth(kv[0]), list(chart.subgraphs).index(kv[0]))
    )


# --- From the text to the elements ----------------------------------------------------------------


def convert(source: str) -> dict:
    """The elements of a Mermaid flowchart, checked: they are created once in an empty board with
    the rules of draw_create_elements, so that a diagram that would be refused fails here, before
    anything is stored. A dict that pickles (it comes from a worker process): {"error": {"line",
    "reason"}} for a text that cannot be read or drawn; otherwise "specs" (for
    draw_create_elements, top left at 0, 0), "elements" (the created elements, complete, for a
    board file), "nodes" and "frames" (Mermaid id: reference in specs), "refs" (reference: id in
    "elements"), "edges" (the number of arrows), "width", "height", and "hints"."""
    from pycrdt import Doc

    from . import agent_edits
    from .boardio import export_elements
    from .mermaid import MermaidError, parse

    try:
        chart = parse(source)
    except MermaidError as exc:
        error = {"line": exc.line, "reason": exc.reason, "kind": exc.kind, "params": exc.params}
        return {"error": error}
    try:
        drawing = lay_out(chart)
    except TooLarge:
        return {
            "error": {
                "line": 0,
                "reason": f"the edges pass more than {MAX_BENDS:,} ranks in all, too many to "
                "lay out: shorten the edges that skip many ranks or split the diagram",
                "kind": "too_many_ranks",
                "params": {"limit": MAX_BENDS},
            }
        }
    made = elements(chart, drawing)
    doc = Doc()
    try:
        created = agent_edits.create(doc, made.specs, set())
    except agent_edits.EditError as exc:
        return {"error": {"line": 0, "reason": f"the drawing cannot be stored: {exc}"}}
    exported, _ = export_elements(doc)
    return {
        "specs": made.specs,
        "elements": exported,
        "nodes": made.nodes,
        "frames": made.frames,
        "refs": created.refs,
        "edges": made.edges,
        "width": made.width,
        "height": made.height,
        "hints": chart.hints,
    }


def moved(specs: list[dict], dx: float, dy: float) -> list[dict]:
    """The specs with every position shifted by dx, dy (an arrow without points has none: its bound
    ends follow its shapes)."""
    out = []
    for spec in specs:
        spec = dict(spec)
        if "x" in spec:
            spec["x"] += dx
            spec["y"] += dy
        out.append(spec)
    return out


def free_place(existing: list[dict]) -> tuple[int, int]:
    """Where a diagram goes on a board with these elements: 120 below all of them, at the left edge
    of the leftmost; 0, 0 on an empty board."""
    from .render import union

    box = union(
        [
            el
            for el in existing
            if all(isinstance(el.get(k), (int, float)) for k in ("x", "y", "width", "height"))
        ]
    )
    if box is None:
        return 0, 0
    return floor_grid(box[0]), ceil_grid(box[3] + 120)
