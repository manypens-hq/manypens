"""Mermaid flowcharts read (manypens.draw.mermaid) and laid out (manypens.draw.diagram).

The reader takes the flowchart syntax with its shapes, edges, labels, chains, groups, and subgraphs,
names what it accepts without applying it, and refuses other diagram types and invalid text with the
line and the reason. The layout puts every shape on the grid of 20 with at least 60 units between
shapes, keeps every subgraph frame around its own nodes and clear of everything else, bends long
edges around the ranks they cross, and gives the same drawing for the same text (the boxes of fixed
examples are kept under fixtures/mermaid/). The elements it produces are valid for
draw_create_elements.
"""

from __future__ import annotations

import ast
import itertools
import json
from pathlib import Path

import pytest
from pycrdt import Doc

from conftest import interface_texts
from manypens.draw import agent_edits, diagram
from manypens.draw.mermaid import (
    MAX_EDGES,
    MAX_LENGTH,
    MAX_NODES,
    MAX_RAW_TEXT,
    MAX_TEXT,
    MermaidError,
    clean_text,
    parse,
)

FIXTURES = Path(__file__).parent / "fixtures" / "mermaid"
EXAMPLES = sorted(p.stem for p in FIXTURES.glob("*.mmd"))


# --- Reading ------------------------------------------------------------------------------------


def test_header_and_directions():
    assert parse("flowchart LR\nA").direction == "LR"
    assert parse("graph TD\nA").direction == "TB"
    assert parse("flowchart\nA").direction == "TB"
    assert parse("flowchart BT; A --> B").direction == "BT"
    chart = parse("---\ntitle: Release flow\n---\n%% a comment\nflowchart RL\nA")
    assert (chart.title, chart.direction) == ("Release flow", "RL")


def test_node_shapes_and_texts():
    chart = parse(
        "flowchart TD\n"
        "a[Rect] --> b(Round) --> c([Stadium]) --> d((Circle)) --> e(((Double)))\n"
        "f{Decision} --> g{{Hex}} --> h[(Cylinder)] --> i[[Sub]] --> j>Flag]\n"
        "k[/Lean/] --> l[\\Back\\] --> m[/Trap\\] --> n[\\Inv/]\n"
        'o["Quoted (with) [brackets]"] --> p["Two<br>lines"] --> q[#quot;Hi#quot; #35;1]\n'
        "r"
    )
    shapes = {n.id: n.shape for n in chart.nodes.values()}
    assert shapes == {
        "a": "rectangle", "b": "rounded", "c": "stadium", "d": "circle", "e": "double-circle",
        "f": "diamond", "g": "hexagon", "h": "cylinder", "i": "subroutine", "j": "asymmetric",
        "k": "parallelogram", "l": "parallelogram-alt", "m": "trapezoid", "n": "trapezoid-alt",
        "o": "rectangle", "p": "rectangle", "q": "rectangle", "r": "rectangle",
    }  # fmt: skip
    texts = {n.id: n.text for n in chart.nodes.values()}
    assert texts["o"] == "Quoted (with) [brackets]"
    assert texts["p"] == "Two\nlines"
    assert texts["q"] == '"Hi" #1'
    assert texts["r"] == "r"  # a node without text shows its id
    # The element types: rectangles, diamonds, ellipses
    shapes = ("diamond", "circle", "double-circle", "hexagon", "stadium")
    kinds = ["diamond", "ellipse", "ellipse", "rectangle", "rectangle"]
    assert [diagram.node_kind(s) for s in shapes] == kinds


def test_a_node_keeps_its_first_text_and_takes_one_given_later():
    chart = parse("flowchart TD\nA --> B\nA[Start]\nB --> A")
    assert chart.nodes["A"].text == "Start"
    assert list(chart.nodes) == ["A", "B"]


def test_edges_their_kinds_heads_lengths_and_labels():
    chart = parse(
        "flowchart LR\n"
        "a --> b\n"
        "a --- c\n"
        "a -.-> d\n"
        "a ==> e\n"
        "a ~~~ f\n"
        "a <--> g\n"
        "a --x h\n"
        "a o--o i\n"
        "a ----> j\n"
        "a -->|yes| k\n"
        "a -- no --> l\n"
        "a -. maybe .-> m\n"
        "a == sure ==> n\n"
        'a -->|"quoted | bar"| o\n'
    )
    got = [(e.target, e.line, e.start_head, e.end_head, e.length, e.label) for e in chart.edges]
    assert got == [
        ("b", "normal", "none", "arrow", 1, ""),
        ("c", "normal", "none", "none", 1, ""),
        ("d", "dotted", "none", "arrow", 1, ""),
        ("e", "thick", "none", "arrow", 1, ""),
        ("f", "invisible", "none", "none", 1, ""),
        ("g", "normal", "arrow", "arrow", 1, ""),
        ("h", "normal", "none", "cross", 1, ""),
        ("i", "normal", "circle", "circle", 1, ""),
        ("j", "normal", "none", "arrow", 3, ""),
        ("k", "normal", "none", "arrow", 1, "yes"),
        ("l", "normal", "none", "arrow", 1, "no"),
        ("m", "dotted", "none", "arrow", 1, "maybe"),
        ("n", "thick", "none", "arrow", 1, "sure"),
        ("o", "normal", "none", "arrow", 1, "quoted | bar"),
    ]


def test_edges_written_without_spaces_read_as_in_mermaid():
    """A label right after the opening marks, a head right after the marks, and a class name right
    before an edge: Mermaid reads them without spaces, and so does the parser."""
    chart = parse(
        "flowchart LR\n"
        "a--no-->b\n"
        "a==sure==>c\n"
        "a-.maybe.->d\n"
        "a---oe\n"
        "a--xf\n"
        "a:::done-->g\n"
        "a-- open label --- h\n"
    )
    assert sorted(chart.nodes) == ["a", "b", "c", "d", "e", "f", "g", "h"]
    got = [(e.target, e.line, e.end_head, e.length, e.label) for e in chart.edges]
    assert got == [
        ("b", "normal", "arrow", 1, "no"),
        ("c", "thick", "arrow", 1, "sure"),
        ("d", "dotted", "arrow", 1, "maybe"),
        ("e", "normal", "circle", 2, ""),
        ("f", "normal", "cross", 1, ""),
        ("g", "normal", "arrow", 1, ""),
        ("h", "normal", "none", 1, "open label"),
    ]


def test_a_byte_order_mark_and_a_description_over_several_lines_are_read():
    chart = parse("\ufeffflowchart LR\naccDescr {\n  first line\n  second line\n}\nA --> B")
    assert [(e.source, e.target) for e in chart.edges] == [("A", "B")]
    assert chart.hints == ["accDescr is not applied (once)"]


def test_chains_and_groups():
    chart = parse("flowchart TD\nA --> B --> C\nD & E --> F & G")
    pairs = [(e.source, e.target) for e in chart.edges]
    assert pairs == [("A", "B"), ("B", "C"), ("D", "F"), ("D", "G"), ("E", "F"), ("E", "G")]


def test_subgraphs_nesting_titles_and_membership():
    chart = parse(
        "flowchart TB\n"
        "outside --> inner1\n"
        "subgraph one [The first]\n"
        "  direction LR\n"
        "  inner1 --> inner2\n"
        '  subgraph two["Nested one"]\n'
        "    deep\n"
        "  end\n"
        "end\n"
        "subgraph Free title\n"
        "  inner1\n"  # already a member of one: stays there
        "  loose\n"
        "end\n"
        "inner2 --> one\n"
    )
    subs = chart.subgraphs
    assert [(s.id, s.title, s.parent, s.direction) for s in subs.values()] == [
        ("one", "The first", None, "LR"),
        ("two", "Nested one", "one", None),
        ("Free title", "Free title", None, None),
    ]
    assert {n.id: n.subgraph for n in chart.nodes.values()} == {
        "outside": None, "inner1": "one", "inner2": "one", "deep": "two", "loose": "Free title",
    }  # fmt: skip
    assert (chart.edges[-1].source, chart.edges[-1].target) == ("inner2", "one")


def test_an_edge_may_name_a_subgraph_before_it_is_opened():
    chart = parse("flowchart TD\nA --> box\nsubgraph box [Box]\n  B\nend")
    assert "box" not in chart.nodes
    assert chart.subgraphs["box"].title == "Box"


def test_shapes_by_name_edge_ids_and_markdown_over_several_lines():
    chart = parse(
        "flowchart LR\n"
        '  a@{ shape: diamond, label: "Paid, really?" }\n'
        "  b@{ shape: dbl-circ }\n"
        "  c@{ shape: doc,\n"
        '       label: "A document" }\n'
        '  d@{ icon: "fa:user", label: "User", h: 60 }\n'
        "  e@{ shape: blob }\n"
        "  a e1@--> b\n"
        "  e1@{ animate: true }\n"
        '  f["`A **bold**\n'
        '  _second_ line`"] --> a\n'
        "  g --> h\n"
    )
    got = {n.id: (n.shape, n.text) for n in chart.nodes.values()}
    assert got == {
        "a": ("diamond", "Paid, really?"),
        "b": ("circle", "b"),
        "c": ("rectangle", "A document"),
        "d": ("rectangle", "User"),
        "e": ("rectangle", "e"),
        "f": ("rectangle", "A bold\nsecond line"),
        "g": ("rectangle", "g"),
        "h": ("rectangle", "h"),
    }
    assert [(e.source, e.target) for e in chart.edges] == [("a", "b"), ("f", "a"), ("g", "h")]
    # Lines joined into one keep the numbers of the lines after them
    with pytest.raises(MermaidError, match=r"^line 5: "):
        parse('flowchart LR\n  c@{ shape: doc,\n  label: "x" }\n  ok\n  A -->')
    hints = "\n".join(chart.hints)
    assert "the icon or image of a node" in hints
    assert 'the field "h" in @{ ... }' in hints
    assert 'the unknown shape "blob"' in hints
    assert "the data @{ ... } of an edge or a subgraph" in hints
    with pytest.raises(MermaidError, match="is not closed with }"):
        parse("flowchart LR\n  a@{ shape: rect")
    with pytest.raises(MermaidError, match="has a shape and @"):
        parse("flowchart LR\n  a[x]@{ shape: rect }")


def test_data_over_several_lines_ends_at_its_brace_outside_quotes():
    chart = parse(
        "flowchart LR\n"
        '  a@{ shape: diamond,\n'
        '      label: "a } in quotes" }\n'
        "  b@{ label: 'one,\n"
        "      two' }\n"
        "  a --> b\n"
    )
    assert {n.id: n.text for n in chart.nodes.values()} == {"a": "a } in quotes", "b": "one, two"}
    assert [(e.source, e.target) for e in chart.edges] == [("a", "b")]


def test_a_label_far_too_long_is_refused_before_it_is_read():
    raw = "*a " * 2000  # markdown emphasis that never closes, far beyond the limit
    texts = {
        f'flowchart TD\nA["`{raw}`"]': "text_too_long",
        f'flowchart TD\nA@{{ label: "{raw}" }}': "text_too_long",
        f"flowchart TD\nA -->|{raw}| B": "edge_label_too_long",
    }
    for text, kind in texts.items():
        with pytest.raises(MermaidError, match=rf"^line 2: .* is longer than {MAX_TEXT} characters$") as refused:
            parse(text)
        assert refused.value.kind == kind
        assert refused.value.params["limit"] == MAX_TEXT
    # Titles are cut instead
    chart = parse(f"flowchart TD\nsubgraph s [{'x' * 6000}]\nA\nend")
    assert len(chart.subgraphs["s"].title) == MAX_TEXT
    chart = parse(f'flowchart TD\nsubgraph s ["{'x' * 6000}"]\nA\nend')
    assert chart.subgraphs["s"].title == "x" * MAX_TEXT
    assert len(clean_text("y" * 10 * MAX_TEXT)) == MAX_RAW_TEXT


CORPUS = FIXTURES / "corpus" / "flowchart-examples.txt"


def _corpus() -> list[str]:
    text = CORPUS.read_text(encoding="utf-8")
    return [part.split("\n", 1)[1] for part in text.split("==== example ")[1:]]


def test_the_examples_of_the_mermaid_documentation_are_drawn():
    examples = _corpus()
    assert len(examples) == 116
    for number, source in enumerate(examples, 1):
        done = diagram.convert(source)
        assert "error" not in done, (number, done)
        assert done["elements"], number
    # Where something is not applied, the answer says so
    icon = diagram.convert(next(e for e in examples if "fa:user" in e))
    assert any("icon or image" in h for h in icon["hints"])


def test_styles_and_other_statements_are_accepted_and_named():
    chart = parse(
        "%%{init: {'theme': 'dark'}}%%\n"
        "flowchart TD\n"
        "A:::hot --> B\n"
        "style A fill:#f9f,stroke:#333\n"
        "classDef hot fill:#f00\n"
        "class B hot\n"
        "linkStyle 0 stroke:#f00\n"
        "click A callback\n"
        "accTitle: A title\n"
        "accDescr { A description }\n"
        "B --> C %% a comment at the end\n"
    )
    assert [(e.source, e.target) for e in chart.edges] == [("A", "B"), ("B", "C")]
    hints = "\n".join(chart.hints)
    for kind in (
        "style",
        "classDef",
        "class",
        "linkStyle",
        "click",
        ":::class",
        "accTitle",
        "accDescr",
        "directive",
    ):
        assert kind in hints
    assert "colors of the drawing guide" in hints


@pytest.mark.parametrize(
    ("source", "line", "reason"),
    [
        ("", 0, "the diagram is empty"),
        ("%% only a comment", 0, "the diagram is empty"),
        (
            "sequenceDiagram\nA->>B: hi",
            1,
            "sequenceDiagram diagrams are not supported, only flowcharts",
        ),
        ("classDiagram\nA <|-- B", 1, "classDiagram diagrams are not supported"),
        ("\n\npie title Pets", 3, "pie diagrams are not supported"),
        ("hello world", 1, 'the diagram starts with "hello"; only flowcharts are supported'),
        ("flowchart XY\nA", 1, 'unknown direction "XY"'),
        ("flowchart TD\nA[open", 2, 'the text of node "A" is not closed'),
        ("flowchart TD\nA --> ", 2, "expected a node id"),
        ("flowchart TD\nA ->> B", 2, "expected an edge such as -->"),
        ("flowchart TD\nA -->|yes B", 2, "the label of the edge has no closing |"),
        ("flowchart TD\nA -- yes B", 2, "the edge with a label in the middle is not closed"),
        ("flowchart TD\nsubgraph s\nA", 3, 'subgraph "s" is not closed with end'),
        ("flowchart TD\nA\nend", 3, "end without an open subgraph"),
        ("flowchart TD\nsubgraph s\nend\nsubgraph s\nend", 4, 'subgraph "s" is defined twice'),
        ("flowchart TD\nA[x]\nsubgraph A\nend", 3, '"A" is a node already'),
        ("flowchart TD\nA --> end", 2, '"end" cannot be a node id'),
        ("flowchart TD\nA@{ shape rect }", 2, 'expected key: value in @{ ... } at "shape rect"'),
        ("flowchart TD\ndirection", 2, "direction needs TD, TB, BT, LR, or RL"),
        ("---\ntitle: x\nflowchart TD", 1, "front matter is not closed"),
        ("flowchart TD\n%% nothing", 0, "the diagram has no nodes"),
        ("flowchart TD\nA[" + "x" * 501 + "]", 2, "longer than 500 characters"),
        ("flowchart TD\nA --------> B", 2, "an edge spans at most 6 ranks"),
        ("flowchart TD\naccDescr {\nnever closed", 2, "accDescr { ... } is not closed with }"),
    ],
)
def test_invalid_text_names_the_line_and_the_reason(source, line, reason):
    with pytest.raises(MermaidError) as caught:
        parse(source)
    assert caught.value.line == line
    assert reason in caught.value.reason
    assert str(caught.value).startswith(f"line {line}: " if line else reason[:10])
    # The editor says the same reason from its kind and values: in English word for word
    assert editor_reason("en", caught.value.kind, caught.value.params) == caught.value.reason
    assert editor_reason("de", caught.value.kind, caught.value.params) != caught.value.reason


def editor_reason(language: str, kind: str, params: dict) -> str:
    """The reason as the editor words it (mermaidReason in web/draw/i18n.ts): the text of the kind
    with its values, numbers with the separators of English (both languages here use the comma only
    for numbers of five digits and more, which the cases above do not have)."""
    text = json.loads(f'"{interface_texts(language)[f"import.mermaidKind.{kind}"]}"')
    for name, value in params.items():
        text = text.replace(f"{{{name}}}", f"{value:,}" if isinstance(value, int) else value)
    return text


def raised_kinds(path: Path) -> set[str]:
    """The kinds of every MermaidError raised in a module, and of mermaid_error in the import."""
    kinds = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) in (
            "MermaidError",
            "mermaid_error",
        ):
            kind = node.args[2]
            # The import passes on the kind the layout gave
            if isinstance(kind, ast.Constant):
                kinds.add(kind.value)
    return kinds


def test_every_reason_has_a_text_in_each_language_of_the_editor():
    package = Path(diagram.__file__).parent
    kinds = raised_kinds(package / "mermaid.py") | raised_kinds(package / "boardio.py")
    kinds.add("too_many_ranks")  # given by the layout (diagram.convert)
    assert len(kinds) > 30
    for language in ("en", "de"):
        texts = interface_texts(language)
        missing = sorted(k for k in kinds if f"import.mermaidKind.{k}" not in texts)
        assert missing == [], (language, missing)
    assert (
        editor_reason("en", "too_many_ranks", {"limit": diagram.MAX_BENDS})
        == (
            diagram.convert(
                "flowchart TD\n"
                + "\n".join(f"N{i} --> N{i + 1}" for i in range(299))
                + "\nN0 --> N299" * (diagram.MAX_BENDS // 298 + 1)
            )["error"]["reason"]
        )
    )


def test_limits_of_a_diagram():
    nodes = "\n".join(f"n{i}" for i in range(MAX_NODES))
    assert len(parse(f"flowchart TD\n{nodes}").nodes) == MAX_NODES
    with pytest.raises(MermaidError, match="too many nodes"):
        parse(f"flowchart TD\n{nodes}\nextra")
    edges = "\n".join("a --> b" for _ in range(MAX_EDGES))
    assert len(parse(f"flowchart TD\n{edges}").edges) == MAX_EDGES
    with pytest.raises(MermaidError, match="too many edges"):
        parse(f"flowchart TD\n{edges}\na --> b")
    assert parse("flowchart TD\nA -------> B").edges[0].length == MAX_LENGTH
    with pytest.raises(MermaidError, match="longer than 100,000 characters"):
        parse("flowchart TD\n" + "%" * 100_000)


def test_clean_text():
    assert clean_text(' "a  <br/> b" ') == "a\nb"
    assert clean_text("<b>bold</b> and <i>it</i>") == "bold and it"
    assert clean_text('"`**Markdown** text`"') == "Markdown text"
    assert clean_text("#amp; #lt;tag#gt; #9829; #nope;") == "& <tag> \u2665 #nope;"


# --- Layout -------------------------------------------------------------------------------------


def _source(name: str) -> str:
    return (FIXTURES / f"{name}.mmd").read_text(encoding="utf-8")


def boxes(drawing: diagram.Drawing) -> dict:
    """The boxes of a drawing as lists, for comparing and for the stored examples."""

    def box(b: diagram.Box) -> list[float]:
        return [b.x, b.y, b.width, b.height]

    return {
        "nodes": {k: box(b) for k, b in drawing.nodes.items()},
        "frames": {k: box(b) for k, b in drawing.frames.items()},
        "bends": {str(i): [list(p) for p in pts] for i, pts in sorted(drawing.bends.items())},
        "size": [drawing.width, drawing.height],
    }


def _gap(a: list[float], b: list[float]) -> float:
    """The distance between two boxes along the axis where they are apart (negative: overlap)."""
    dx = max(b[0] - (a[0] + a[2]), a[0] - (b[0] + b[2]))
    dy = max(b[1] - (a[1] + a[3]), a[1] - (b[1] + b[3]))
    return max(dx, dy)


def _members(chart, frame: str) -> set[str]:
    """The nodes inside a subgraph, nested ones included."""
    inside = {frame} | {s for s in chart.subgraphs if _within(chart, s, frame)}
    return {n.id for n in chart.nodes.values() if n.subgraph in inside}


def _within(chart, sub: str, frame: str) -> bool:
    at = chart.subgraphs[sub].parent
    while at is not None:
        if at == frame:
            return True
        at = chart.subgraphs[at].parent
    return False


@pytest.mark.parametrize("name", EXAMPLES)
def test_examples_keep_their_layout(name):
    chart = parse(_source(name))
    got = boxes(diagram.lay_out(chart))
    expected = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    assert got == expected
    # The same text gives the same drawing every time
    assert boxes(diagram.lay_out(parse(_source(name)))) == got


@pytest.mark.parametrize("name", EXAMPLES)
def test_layout_follows_the_drawing_guide(name):
    chart = parse(_source(name))
    drawing = boxes(diagram.lay_out(chart))
    nodes, frames = drawing["nodes"], drawing["frames"]
    for box in [*nodes.values(), *frames.values()]:
        assert all(v % 20 == 0 for v in box), box
    # At least 60 between any two shapes
    for (a, ba), (b, bb) in itertools.combinations(nodes.items(), 2):
        assert _gap(ba, bb) >= 60, (a, b)
    for frame, fb in frames.items():
        members = _members(chart, frame)
        for node, nb in nodes.items():
            if node in members:  # inside its frame, below the title
                assert fb[0] + 40 <= nb[0], (frame, node)
                assert nb[0] + nb[2] <= fb[0] + fb[2] - 40, (frame, node)
                assert fb[1] + 80 <= nb[1], (frame, node)
                assert nb[1] + nb[3] <= fb[1] + fb[3] - 40, (frame, node)
            else:
                assert _gap(fb, nb) >= 60, (frame, node)
        for other, ob in frames.items():
            if (
                other != frame
                and not _within(chart, other, frame)
                and not _within(chart, frame, other)
            ):
                assert _gap(fb, ob) >= 60, (frame, other)


def test_direction_sets_the_flow():
    def centers(direction: str) -> list[tuple[float, float]]:
        drawing = diagram.lay_out(parse(f"flowchart {direction}\nA --> B --> C"))
        return [(b.x + b.width / 2, b.y + b.height / 2) for b in drawing.nodes.values()]

    down, up, right, left = (centers(d) for d in ("TB", "BT", "LR", "RL"))
    assert down[0][1] < down[1][1] < down[2][1]
    assert len({x for x, _ in down}) == 1
    assert up[0][1] > up[1][1] > up[2][1]
    assert right[0][0] < right[1][0] < right[2][0]
    assert len({y for _, y in right}) == 1
    assert left[0][0] > left[1][0] > left[2][0]
    # 100 between ranks, 120 where an edge between them has a label
    plain = diagram.lay_out(parse("flowchart TD\nA --> B")).nodes
    labeled = diagram.lay_out(parse("flowchart TD\nA -->|yes| B")).nodes
    assert plain["B"].y - (plain["A"].y + plain["A"].height) == 100
    assert labeled["B"].y - (labeled["A"].y + labeled["A"].height) == 120
    # From left to right, a long label widens the gap so that it does not cover the shapes
    wide = diagram.lay_out(parse("flowchart LR\nA -->|a rather long label| B")).nodes
    assert wide["B"].x - (wide["A"].x + wide["A"].width) > 200


def test_long_edges_bend_and_cycles_point_back():
    chart = parse("flowchart TD\nA --> B --> C --> D\nA --> D\nD --> A")
    drawing = diagram.lay_out(chart)
    ranks = [drawing.nodes[k].y for k in "ABCD"]
    assert ranks == sorted(ranks)  # the cycle back to A does not change the ranks
    # A --> D passes the two ranks between: it enters and leaves each, off the shapes there
    bends = drawing.bends[3]
    assert len(bends) == 4
    for x, y in bends:
        for key in "BC":
            b = drawing.nodes[key]
            assert not (b.x <= x <= b.x + b.width and b.y <= y <= b.y + b.height)
    # D --> A goes the other way: from D's side up to A
    back = drawing.bends[4]
    assert back[0][1] > back[-1][1]


def test_shapes_are_as_large_as_their_labels():
    for kind in ("rectangle", "ellipse", "diamond"):
        for text in (
            "Go",
            "Check the order",
            "A long label that has to wrap onto lines",
            "Two\nlines",
        ):
            width, height = diagram.shape_size(kind, text)
            assert width % 20 == 0
            assert height % 20 == 0
            lines = diagram.textlayout.wrap_label(text, kind, width, height, 20)
            assert len(lines) * 25 <= height - 20, (kind, text, width, height, lines)
    assert diagram.shape_size("rectangle", "Go") == (140, 80)
    assert diagram.shape_size("diamond", "Paid?")[1] == 120


def test_elements_are_valid_and_bound():
    chart = parse(_source("order"))
    made = diagram.elements(chart, diagram.lay_out(chart), 100, 200)
    doc = Doc()
    result = agent_edits.create(doc, made.specs, set())
    created = agent_edits.current(doc)
    ids = {ref: result.refs[ref] for ref in made.nodes.values()}
    arrows = [el for el in created.values() if el["type"] == "arrow"]
    assert len(arrows) == made.edges == len(chart.edges)
    for el in arrows:
        assert el["startBinding"]["elementId"] in created
        assert el["endBinding"]["elementId"] in created
    shapes = {el["id"]: el for el in created.values() if el.get("label")}
    assert {shapes[i]["label"]["text"] for i in ids.values()} >= {"Order received", "Paid?", "Wait"}
    title = next(
        el for el in created.values() if el["type"] == "text" and el["text"] == "Order flow"
    )
    assert (title["x"], title["y"], title["fontSize"]) == (100, 200, 28)
    frame = created[result.refs[made.frames["wh"]]]
    label = next(
        el for el in created.values() if el["type"] == "text" and el["text"] == "Warehouse"
    )
    assert frame["groupIds"] == label["groupIds"]
    assert len(frame["groupIds"]) == 1
    assert frame["style"]["strokeStyle"] == "dashed"
    assert frame["z"] < min(shapes[i]["z"] for i in ids.values())
    # Positions start at the given corner
    assert min(el["x"] for el in created.values() if el["type"] != "arrow") == 100


def test_convert_gives_checked_elements_or_the_error():
    done = diagram.convert(_source("services"))
    assert {"specs", "elements", "nodes", "frames", "refs", "edges", "hints"} <= set(done)
    assert len(done["elements"]) == len(done["specs"])
    assert diagram.convert("journey\ntitle x") == {
        "error": {
            "line": 1,
            "reason": "journey diagrams are not supported, only flowcharts (flowchart or graph)",
            "kind": "other_diagram",
            "params": {"name": "journey"},
        }
    }
    assert diagram.moved([{"type": "arrow"}, {"type": "text", "x": 1, "y": 2}], 10, 20) == [
        {"type": "arrow"},
        {"type": "text", "x": 11, "y": 22},
    ]
    assert diagram.free_place([]) == (0, 0)
    assert diagram.free_place([{"x": 13, "y": -50, "width": 100, "height": 70, "angle": 0}]) == (
        0,
        140,
    )


def test_a_diagram_whose_edges_pass_too_many_ranks_is_refused_before_its_layout():
    """Every rank an edge passes is a bend to place: a long chain with edges from its first to its
    last node would need more than MAX_BENDS of them and is refused at once, while the chain
    with fewer such edges is drawn."""
    chain = "flowchart TD\n" + "\n".join(f"N{i} --> N{i + 1}" for i in range(299))
    passed = 298  # ranks between N0 and N299
    fits = diagram.MAX_BENDS // passed
    drawn = diagram.convert(chain + "\nN0 --> N299" * fits)
    assert "error" not in drawn
    refused = diagram.convert(chain + "\nN0 --> N299" * (fits + 1))
    assert refused == {
        "error": {
            "line": 0,
            "reason": f"the edges pass more than {diagram.MAX_BENDS:,} ranks in all, too many to lay "
            "out: shorten the edges that skip many ranks or split the diagram",
            "kind": "too_many_ranks",
            "params": {"limit": diagram.MAX_BENDS},
        }
    }


def test_tool_guide_instructions_and_docs_name_the_same_syntax():
    """The texts an agent reads about Mermaid name the one supported diagram type and its version.

    The description of draw_create_mermaid and the drawing guide take mermaid.SYNTAX, and the short guide in the
    server instructions points to the tool, so that a change of the parser cannot leave one of them behind (the
    documentation is compared in tests/test_docs_match_code.py).
    """
    import asyncio
    from types import SimpleNamespace

    from manypens.draw import guide, mcp_tools, mermaid

    server = mcp_tools.build(SimpleNamespace(version="0.0.0", state=SimpleNamespace()))
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    description = tools["draw_create_mermaid"].description
    assert mermaid.SYNTAX in description
    assert "flowchart" in description
    assert "graph" in description
    assert "draw_render_png" in description
    assert "draw_create_elements" in description
    assert mermaid.SYNTAX in guide.guide()
    assert "draw_create_mermaid" in guide.SHORT
    assert "draw_create_mermaid" in (server.instructions or "")
