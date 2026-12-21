"""Reading Mermaid flowcharts: the text of a `flowchart` or `graph` as nodes, edges, and subgraphs,
in the flowchart syntax as documented for Mermaid 13 (VERSION).

Only flowcharts are read; any other kind of Mermaid diagram (sequenceDiagram, classDiagram, ...) is
refused with an error that names it. The part of the flowchart syntax that is read:

- Header `flowchart` or `graph` with a direction (TD, TB, BT, LR, RL; TB without one), front matter
  between `---` lines with a `title`, `%%` comments, and `%%{...}%%` directives (skipped).
- Statements separated by line breaks or `;`: nodes, chains of edges (`A --> B --> C`), groups of
  nodes joined by `&` (`A & B --> C`).
- Nodes: an id alone, or an id with its text in one of the shapes of Mermaid: `[text]`, `(text)`,
  `([text])`, `((text))`, `(((text)))`, `{text}`, `{{text}}`, `[(text)]`, `[[text]]`, `>text]`,
  `[/text/]`, `[\\text\\]`, `[/text\\]`, `[\\text/]`, or as data `A@{ shape: name, label: "text" }`
  with the shape names of Mermaid (DATA_SHAPES). The text may be quoted ("..."), a markdown string
  ("`...`", also over several lines), `<br>` breaks a line, and `#quot;`-style entities and numeric
  ones (`#35;`) are decoded.
- Edges: `-->`, `---`, `-.->`, `-.-`, `==>`, `===`, `~~~` (invisible), the heads `>`, `o`, `x` at
  the end and `<`, `o`, `x` at the start, longer edges with more dashes, dots, or equal signs, and a
  label as `-->|text|` or `-- text -->` (also `-. text .->` and `== text ==>`).
- Subgraphs: `subgraph id [title]`, `subgraph id["title"]`, `subgraph title`, nested, with their own
  `direction`, closed by `end`. A node belongs to the first subgraph in which it is named.
- Accepted but not applied (each named in `hints`): `style`, `classDef`, `class`, `linkStyle`,
  `click`, `:::class` after a node, `accTitle`, `accDescr`, directives, configuration in front
  matter, edge ids (`A e1@--> B`), icons and images of nodes, and other fields of `@{ ... }`.

Errors name the line (1-based) and what was expected there.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field

# The Mermaid release whose flowchart syntax is read (the examples of its documentation are drawn)
VERSION = "13"
SYNTAX = f"flowchart syntax as documented for Mermaid {VERSION}"

# Limits of one diagram: the layout's work grows faster than its size
MAX_SOURCE = 100_000  # characters
MAX_NODES = 300  # nodes and subgraphs together
MAX_EDGES = 600
MAX_TEXT = 500  # characters of one label
# Characters of one label as written, before quotes, tags, and entities are taken out: a longer one
# is refused before any pattern reads it (the reading of markdown emphasis takes time that grows
# with the square of the length). Eight times the limit leaves room for the entities and the
# formatting tags of a label that is shown in full.
MAX_RAW_TEXT = 8 * MAX_TEXT
MAX_LENGTH = 6  # ranks one edge may span: every further mark adds a rank and a bend to lay out

# Statements about colors and lines, accepted but not applied
STYLING = ("style", "classDef", "class", "linkStyle", ":::class")

# The first word of the other kinds of Mermaid diagrams, for the error that refuses them
OTHER_DIAGRAMS = (
    "sequenceDiagram",
    "classDiagram",
    "classDiagram-v2",
    "stateDiagram",
    "stateDiagram-v2",
    "erDiagram",
    "journey",
    "gantt",
    "pie",
    "quadrantChart",
    "requirementDiagram",
    "gitGraph",
    "C4Context",
    "C4Container",
    "C4Component",
    "C4Dynamic",
    "C4Deployment",
    "mindmap",
    "timeline",
    "zenuml",
    "sankey-beta",
    "sankey",
    "xychart-beta",
    "xychart",
    "block-beta",
    "block",
    "packet-beta",
    "packet",
    "kanban",
    "architecture-beta",
    "architecture",
    "radar-beta",
    "treemap-beta",
)

# Shapes of Mermaid, longest opening first: (opening, closing, name of the shape)
SHAPES = (
    ("(((", ")))", "double-circle"),
    ("((", "))", "circle"),
    ("([", "])", "stadium"),
    ("[[", "]]", "subroutine"),
    ("[(", ")]", "cylinder"),
    ("{{", "}}", "hexagon"),
    ("[/", "/]", "parallelogram"),
    ("[\\", "\\]", "parallelogram-alt"),
    ("[/", "\\]", "trapezoid"),
    ("[\\", "/]", "trapezoid-alt"),
    ("[", "]", "rectangle"),
    ("(", ")", "rounded"),
    ("{", "}", "diamond"),
    (">", "]", "asymmetric"),
)

# The shapes of `A@{ shape: name }` by their names (and their aliases): the ones drawn as a diamond
# or an ellipse; every other known name is drawn as a rectangle without a hint
DATA_SHAPES = {
    **dict.fromkeys(("diam", "diamond", "decision", "question"), "diamond"),
    **dict.fromkeys(
        (
            "circle", "circ", "sm-circ", "small-circle", "start", "dbl-circ", "double-circle",
            "fr-circ", "framed-circle", "stop", "f-circ", "filled-circle", "junction",
            "cross-circ", "crossed-circle", "summary",
        ),
        "circle",
    ),
    **dict.fromkeys(
        (
            "rect", "rectangle", "proc", "process", "rounded", "event", "stadium", "pill",
            "terminal", "subproc", "subprocess", "subroutine", "fr-rect", "framed-rectangle",
            "cyl", "cylinder", "database", "db", "odd", "hex", "hexagon", "prepare", "lean-r",
            "lean-right", "in-out", "lean-l", "lean-left", "out-in", "trap-b", "trapezoid",
            "trapezoid-bottom", "priority", "trap-t", "inv-trapezoid", "trapezoid-top", "manual",
            "text", "notch-rect", "card", "notched-rectangle", "lin-rect", "lined-rectangle",
            "lin-proc", "lined-process", "shaded-process", "fork", "join", "hourglass", "collate",
            "comment", "brace", "brace-l", "brace-r", "braces", "bolt", "com-link",
            "lightning-bolt", "doc", "document", "delay", "half-rounded-rectangle", "das",
            "h-cyl", "horizontal-cylinder", "lin-cyl", "disk", "lined-cylinder", "curv-trap",
            "curved-trapezoid", "display", "div-rect", "div-proc", "divided-process",
            "divided-rectangle", "tri", "extract", "triangle", "win-pane", "internal-storage",
            "window-pane", "lin-doc", "lined-document", "notch-pent", "loop-limit",
            "notched-pentagon", "flip-tri", "flipped-triangle", "manual-file", "sl-rect",
            "manual-input", "sloped-rectangle", "docs", "documents", "st-doc", "stacked-document",
            "processes", "procs", "st-rect", "stacked-rectangle", "flag", "paper-tape",
            "bow-rect", "bow-tie-rectangle", "stored-data", "tag-doc", "tagged-document",
            "tag-rect", "tag-proc", "tagged-process", "tagged-rectangle", "datastore",
            "data-store",
        ),
        "rectangle",
    ),
}  # fmt: skip
EDGE_ID = re.compile(r"(\w+)@(?=[-=.~<ox])")
ID = re.compile(r"[\w$]+(?:[.$]\w+|-(?![-.>=])\w+)*", re.UNICODE)
KEYWORD_END = re.compile(r"end\b")
# A class name may hold hyphens, but not the marks of an edge that follows (A:::done-->B)
CLASS_SHORTHAND = re.compile(r":::\w+(?:-(?![-.>=])\w+)*")
# An edge without its label: start head, body, end head. The groups: start head, body, end head.
# As in Mermaid, an o or x right after the marks is a head: A---oB is a circle edge to B
EDGE = re.compile(r"([<ox])?(-{2,}|-\.+-|={2,}|~{3,})(>|[ox]|)")
# The opening of an edge with a label in the middle: `--`, `-.`, `==` (with a start head),
# followed by a space or by the label itself (A--text-->B), not by more marks or a head
LABEL_OPEN = re.compile(r"([<ox])?(--|-\.|==)(?=\s|[^-.=>ox|~\s])")
# The closing part after such a label, by the kind of edge
LABEL_CLOSE = {
    "normal": re.compile(r"-{2,}[>ox]|-{3,}"),
    "dotted": re.compile(r"(\.+-)([>ox])?"),
    "thick": re.compile(r"={2,}[>ox]|={3,}"),
}
MARKDOWN_EMPHASIS = re.compile(r"(\*\*|__|\*|_)(\S(?:.*?\S)?)\1")
ENTITY = re.compile(r"#(\w+);")
BREAK = re.compile(r"<br\s*/?>", re.IGNORECASE)
TAG = re.compile(r"</?(?:b|i|u|em|strong|small|big|sub|sup|span|code)\b[^>]*>", re.IGNORECASE)


# The reason for a text without a diagram
EMPTY = "the diagram is empty: start it with flowchart TD or flowchart LR"


class MermaidError(ValueError):
    """A diagram that cannot be read: the line (1-based, 0 for the whole text) and the reason, in
    English for agents and the API, and as a kind with its values (params), so that the editor
    can say the reason in the language of the person."""

    def __init__(self, line: int, message: str, kind: str, **params: str | int) -> None:
        super().__init__(f"line {line}: {message}" if line else message)
        self.line = line
        self.reason = message
        self.kind = kind
        self.params = params


@dataclass
class Node:
    id: str
    text: str
    shape: str = "rectangle"
    subgraph: str | None = None  # the id of the innermost subgraph it belongs to


@dataclass
class Edge:
    source: str  # node or subgraph id
    target: str
    label: str = ""
    line: str = "normal"  # normal, dotted, thick, invisible
    start_head: str = "none"  # none, arrow, circle, cross
    end_head: str = "arrow"
    length: int = 1  # the number of ranks it should span at least


@dataclass
class Subgraph:
    id: str
    title: str
    parent: str | None = None
    direction: str | None = None


@dataclass
class Flowchart:
    direction: str = "TB"
    title: str = ""
    nodes: dict[str, Node] = field(default_factory=dict)  # in the order they were first named
    edges: list[Edge] = field(default_factory=list)
    subgraphs: dict[str, Subgraph] = field(default_factory=dict)
    hints: list[str] = field(default_factory=list)


def clean_text(raw: str) -> str:
    """The text of a node, an edge, or a subgraph as it is shown: without the quotes and the
    backticks of a markdown string, `<br>` as a line break, simple formatting tags removed, entities
    decoded, white space around every line trimmed. Only the first MAX_RAW_TEXT characters are
    read: the callers refuse a longer label before, and longer titles are cut."""
    text = raw.strip()
    if len(text) >= 2 and text[0] == text[-1] == '"':
        text = text[1:-1]
    text = text[:MAX_RAW_TEXT]
    if len(text) >= 2 and text[0] == text[-1] == "`":  # a markdown string: without its emphasis
        text = MARKDOWN_EMPHASIS.sub(r"\2", text[1:-1])
    text = BREAK.sub("\n", text)
    text = TAG.sub("", text)
    text = ENTITY.sub(_entity, text)
    text = text.replace("\\n", "\n")
    return "\n".join(line.strip() for line in text.split("\n")).strip()


def _entity(match: re.Match) -> str:
    name = match.group(1)
    if name.isdigit():
        code = int(name)
        return chr(code) if 0 < code < 0x110000 else match.group(0)
    decoded = html.unescape(f"&{name};")
    return match.group(0) if decoded == f"&{name};" else decoded


class _Parser:
    def __init__(self, source: str) -> None:
        self.chart = Flowchart()
        self.lines = _joined(source.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
        self.stack: list[str] = []  # the subgraphs that are open, innermost last
        self.ignored: dict[str, int] = {}  # kind of statement accepted but not applied: count
        self.edge_count = 0
        self.shaped: set[str] = set()  # nodes that were given a text and shape
        self.edge_ids: set[str] = set()  # ids given to edges (`A e1@--> B`)

    # --- the whole text ------------------------------------------------------------------------

    def parse(self) -> Flowchart:
        number = self._front_matter()
        number = self._header(number)
        for index in range(number, len(self.lines)):
            self._line(self.lines[index], index + 1)
        if self.stack:
            raise MermaidError(
                len(self.lines),
                f'subgraph "{self.stack[-1]}" is not closed with end',
                "subgraph_not_closed",
                name=self.stack[-1],
            )
        for kind, count in self.ignored.items():
            times = "once" if count == 1 else f"{count} times"
            hint = f"{kind} is not applied ({times})"
            if kind in STYLING:
                hint += ": the shapes keep the colors of the drawing guide"
            self.chart.hints.append(hint)
        return self.chart

    def _front_matter(self) -> int:
        """Skips front matter (between two `---` lines) and takes its title; the index of the first
        line after it."""
        first = self._next_content(0)
        if first is None or self.lines[first].strip() != "---":
            return 0
        for index in range(first + 1, len(self.lines)):
            line = self.lines[index].strip()
            if line == "---":
                return index + 1
            if line.startswith("title:"):
                self.chart.title = clean_text(line[len("title:") :])
            elif line and not line.startswith("#"):
                self._ignore("front matter configuration")
        raise MermaidError(
            first + 1, "front matter is not closed with ---", "front_matter_not_closed"
        )

    def _next_content(self, start: int) -> int | None:
        for index in range(start, len(self.lines)):
            line = self.lines[index].strip()
            if line and not line.startswith("%%"):
                return index
        return None

    def _header(self, start: int) -> int:
        index = self._next_content(start)
        if index is None:
            raise MermaidError(0, EMPTY, "empty")
        for before in self.lines[start:index]:
            if before.strip().startswith("%%{"):
                self._ignore("a directive (%%{...}%%)")
        line = self.lines[index].strip()
        word = re.match(r"[\w-]+", line)
        kind = word.group(0) if word else line[:20]
        if kind not in ("flowchart", "graph", "flowchart-elk"):
            if kind in OTHER_DIAGRAMS:
                raise MermaidError(
                    index + 1,
                    f"{kind} diagrams are not supported, only flowcharts (flowchart or graph)",
                    "other_diagram",
                    name=kind,
                )
            raise MermaidError(
                index + 1,
                f'the diagram starts with "{kind}"; only flowcharts are supported: start it '
                "with flowchart TD or flowchart LR",
                "not_flowchart",
                name=kind,
            )
        rest = line[len(kind) :].strip()
        direction = re.match(r"(TB|TD|BT|LR|RL)\b", rest)
        if direction:
            self.chart.direction = "TB" if direction.group(1) == "TD" else direction.group(1)
            rest = rest[direction.end() :]
        elif rest and not rest.startswith(";"):
            word = rest.split()[0]
            raise MermaidError(
                index + 1,
                f'unknown direction "{word}"; use TD, TB, BT, LR, or RL',
                "unknown_direction",
                name=word,
            )
        rest = rest.lstrip().removeprefix(";")
        if rest.strip():
            self._line(rest, index + 1)
        return index + 1

    def _ignore(self, kind: str) -> None:
        self.ignored[kind] = self.ignored.get(kind, 0) + 1

    # --- one line --------------------------------------------------------------------------------

    def _line(self, text: str, number: int) -> None:
        stripped = text.strip()
        if not stripped or stripped.startswith("%%"):
            if stripped.startswith("%%{"):
                self._ignore("a directive (%%{...}%%)")
            return
        # A comment after a statement ends the line
        text = re.sub(r"\s%%(?!\{).*$", "", text)
        pos = 0
        while pos < len(text):
            pos = self._skip_space(text, pos)
            if pos >= len(text):
                break
            if text[pos] == ";":
                pos += 1
                continue
            pos = self._statement(text, pos, number)

    @staticmethod
    def _skip_space(text: str, pos: int) -> int:
        while pos < len(text) and text[pos] in " \t":
            pos += 1
        return pos

    def _statement(self, text: str, pos: int, number: int) -> int:
        rest = text[pos:]
        word = re.match(r"[A-Za-z]+", rest)
        keyword = word.group(0) if word else ""
        after = rest[len(keyword) : len(keyword) + 1]
        plain = after in ("", " ", "\t", ";")
        if keyword == "subgraph" and plain:
            return pos + self._subgraph(rest, number)
        if keyword == "end" and plain:
            if not self.stack:
                raise MermaidError(number, "end without an open subgraph", "end_without_subgraph")
            self.stack.pop()
            return pos + len(keyword)
        if keyword == "direction" and plain:
            found = re.match(r"direction\s+(TB|TD|BT|LR|RL)\b", rest)
            if not found:
                raise MermaidError(
                    number, "direction needs TD, TB, BT, LR, or RL", "direction_missing"
                )
            value = "TB" if found.group(1) == "TD" else found.group(1)
            if self.stack:
                self.chart.subgraphs[self.stack[-1]].direction = value
            else:
                self.chart.direction = value
            return pos + found.end()
        if keyword in ("style", "classDef", "class", "linkStyle", "click") and plain:
            self._ignore(keyword)
            return len(text)  # these statements take the rest of the line
        if keyword in ("accTitle", "accDescr") and (after in (":", " ", "\t", "{")):
            self._ignore(keyword)
            return self._skip_accessibility(rest, pos, text, number)
        return self._chain(text, pos, number)

    def _skip_accessibility(self, rest: str, pos: int, text: str, number: int) -> int:
        if re.match(r"accDescr\s*\{", rest):  # over several lines too: joined by _joined
            if "}" in rest:
                return pos + rest.index("}") + 1
            raise MermaidError(
                number, "accDescr { ... } is not closed with }", "description_not_closed"
            )
        return len(text)

    def _subgraph(self, rest: str, number: int) -> int:
        found = re.match(r"subgraph[ \t]+", rest)
        if not found:
            raise MermaidError(number, "subgraph needs an id or a title", "subgraph_name")
        pos = found.end()
        body = rest[pos:]
        end = len(body)
        semicolon = re.search(r";", body)
        if semicolon and '"' not in body[: semicolon.start()]:
            end = semicolon.start()
        body = body[:end].rstrip()
        ident = ID.match(body)
        title: str
        if body.startswith('"'):
            closing = body.find('"', 1)
            if closing < 0:
                raise MermaidError(
                    number, "the title of the subgraph has no closing quote", "title_quote"
                )
            title = clean_text(body[: closing + 1])
            sub_id = self._free_subgraph_id(title)
        elif ident and ident.end() < len(body) and body[ident.end() :].lstrip()[:1] == "[":
            sub_id = ident.group(0)
            bracket = body[ident.end() :].lstrip()
            if not bracket.endswith("]"):
                raise MermaidError(
                    number, "the title of the subgraph has no closing ]", "title_bracket"
                )
            title = clean_text(bracket[1:-1])
        elif ident and ident.end() == len(body):
            sub_id = ident.group(0)
            title = sub_id
        elif body:
            title = clean_text(body)
            sub_id = self._free_subgraph_id(title)
        else:
            raise MermaidError(number, "subgraph needs an id or a title", "subgraph_name")
        if sub_id in self.chart.subgraphs:
            raise MermaidError(
                number, f'subgraph "{sub_id}" is defined twice', "subgraph_twice", name=sub_id
            )
        if sub_id in self.chart.nodes and sub_id not in self.shaped:
            # Named in an edge before the subgraph was opened: the edge leads to the subgraph
            del self.chart.nodes[sub_id]
        if sub_id in self.chart.nodes:
            raise MermaidError(
                number,
                f'"{sub_id}" is a node already and cannot name a subgraph',
                "node_as_subgraph",
                name=sub_id,
            )
        self._count_nodes(number)
        parent = self.stack[-1] if self.stack else None
        self.chart.subgraphs[sub_id] = Subgraph(sub_id, title[:MAX_TEXT], parent)
        self.stack.append(sub_id)
        return pos + end

    def _free_subgraph_id(self, title: str) -> str:
        return (
            title if title not in self.chart.subgraphs else f"{title} ({len(self.chart.subgraphs)})"
        )

    def _count_nodes(self, number: int) -> None:
        if len(self.chart.nodes) + len(self.chart.subgraphs) >= MAX_NODES:
            raise MermaidError(
                number,
                f"too many nodes: at most {MAX_NODES} nodes and subgraphs",
                "too_many_nodes",
                limit=MAX_NODES,
            )

    # --- chains of nodes and edges ---------------------------------------------------------------

    def _chain(self, text: str, pos: int, number: int) -> int:
        group, pos = self._group(text, pos, number)
        while True:
            pos = self._skip_space(text, pos)
            if pos >= len(text) or text[pos] == ";":
                return pos
            edge, pos = self._edge(text, pos, number)
            if edge.length > MAX_LENGTH:
                raise MermaidError(
                    number,
                    f"an edge spans at most {MAX_LENGTH} ranks: write it with fewer marks",
                    "edge_too_long",
                    limit=MAX_LENGTH,
                )
            pos = self._skip_space(text, pos)
            following, pos = self._group(text, pos, number)
            for source in group:
                for target in following:
                    self.edge_count += 1
                    if self.edge_count > MAX_EDGES:
                        raise MermaidError(
                            number,
                            f"too many edges: at most {MAX_EDGES}",
                            "too_many_edges",
                            limit=MAX_EDGES,
                        )
                    self.chart.edges.append(
                        Edge(
                            source,
                            target,
                            edge.label,
                            edge.line,
                            edge.start_head,
                            edge.end_head,
                            edge.length,
                        )
                    )
            group = following

    def _group(self, text: str, pos: int, number: int) -> tuple[list[str], int]:
        ids = []
        while True:
            node, pos = self._node(text, pos, number)
            ids.append(node)
            after = self._skip_space(text, pos)
            if after < len(text) and text[after] == "&":
                pos = self._skip_space(text, after + 1)
                continue
            return ids, pos

    def _node(self, text: str, pos: int, number: int) -> tuple[str, int]:
        found = ID.match(text, pos)
        if not found:
            shown = text[pos : pos + 20].strip()
            if not shown:
                raise MermaidError(
                    number, 'expected a node id at "the end of the line"', "node_id_at_end"
                )
            raise MermaidError(
                number, f'expected a node id at "{shown}"', "node_id_expected", at=shown
            )
        ident = found.group(0)
        if KEYWORD_END.fullmatch(ident):
            raise MermaidError(
                number, '"end" cannot be a node id (write End or end_ instead)', "end_as_id"
            )
        pos = found.end()
        shape, label = None, None
        found_shape = self._shape(text, pos)
        if found_shape is not None:
            shape, start, end, after = found_shape
            label, pos = text[start:end], after
        elif pos < len(text) and text[pos] in "[({>":
            raise MermaidError(
                number, f'the text of node "{ident}" is not closed', "text_not_closed", name=ident
            )
        classes = CLASS_SHORTHAND.match(text, pos)
        if classes:
            self._ignore(":::class")
            pos = classes.end()
        if pos < len(text) and text.startswith("@{", pos):
            close = _data_end(text, pos + 2)
            if close is None:
                raise MermaidError(
                    number,
                    f'the data @{{ ... }} of "{ident}" is not closed with }}',
                    "data_not_closed",
                    name=ident,
                )
            data = _data(text[pos + 2 : close], number)
            pos = close + 1
            if ident in self.edge_ids or ident in self.chart.subgraphs:
                # Animation of an edge, or the view of a subgraph: nothing to draw
                self._ignore("the data @{ ... } of an edge or a subgraph")
                return ident, pos
            if shape is not None:
                raise MermaidError(
                    number,
                    f'node "{ident}" has a shape and @{{ ... }} at once',
                    "shape_and_data",
                    name=ident,
                )
            shape, label = self._shape_of_data(ident, data)
            self._add_node(ident, None, None, number)
            self._set_text(ident, shape, label, number)
            return ident, pos
        self._add_node(ident, shape, label, number)
        return ident, pos

    def _shape_of_data(self, ident: str, data: dict[str, str]) -> tuple[str, str | None]:
        """The shape and the text of a node given as `A@{ shape: ..., label: ... }`: the shapes of
        Mermaid by their names, mapped onto the three shapes of a board; an icon or an image is
        drawn as a rectangle with its label."""
        name = data.get("shape", "rect").strip().lower()
        if "icon" in data or "img" in data:
            self._ignore("the icon or image of a node (drawn as a rectangle with its label)")
            name = "rect"
        if name not in DATA_SHAPES:
            self._ignore(f'the unknown shape "{name}" (drawn as a rectangle)')
        for key in data:
            if key not in ("shape", "label", "icon", "img"):
                self._ignore(f'the field "{key}" in @{{ ... }}')
        return DATA_SHAPES.get(name, "rectangle"), data.get("label")

    def _set_text(self, ident: str, shape: str, label: str | None, number: int) -> None:
        """Shape and text of a node given by @{ ... }; without a label it keeps its text."""
        node = self.chart.nodes[ident]
        text = node.text if label is None else _label_text(label)
        if text is None or len(text) > MAX_TEXT:
            raise MermaidError(
                number,
                f'the text of node "{ident}" is longer than {MAX_TEXT} characters',
                "text_too_long",
                name=ident,
                limit=MAX_TEXT,
            )
        node.text, node.shape = text, shape
        self.shaped.add(ident)

    def _shape(self, text: str, pos: int) -> tuple[str, int, int, int] | None:
        """The shape that starts at pos: its name, where its text starts and ends, and where the
        shape ends. The longest opening wins; among shapes with the same opening (`[/` of a
        parallelogram and of a trapezoid), the one whose closing comes first."""
        for size in (3, 2, 1):
            found = []
            for opening, closing, name in SHAPES:
                if len(opening) == size and text.startswith(opening, pos):
                    end = self._closing(text, pos + size, closing)
                    if end is not None:
                        found.append((end, name, end + len(closing)))
            if found:
                end, name, after = min(found)
                return name, pos + size, end, after
        return None

    @staticmethod
    def _closing(text: str, start: int, closing: str) -> int | None:
        """Where the text of a shape ends: after a quoted text the closing must follow; otherwise
        the first closing."""
        rest = text[start:]
        quoted = re.match(r'\s*"[^"]*"\s*', rest)
        if quoted and rest[quoted.end() :].startswith(closing):
            return start + quoted.end()
        index = text.find(closing, start)
        return None if index < 0 else index

    def _add_node(self, ident: str, shape: str | None, label: str | None, number: int) -> None:
        if ident in self.chart.subgraphs:
            if shape is not None:
                raise MermaidError(
                    number,
                    f'"{ident}" is a subgraph and cannot have a shape',
                    "subgraph_shape",
                    name=ident,
                )
            return
        node = self.chart.nodes.get(ident)
        if node is None:
            self._count_nodes(number)
            node = self.chart.nodes[ident] = Node(ident, ident)
        if shape is not None and label is not None:
            text = _label_text(label)
            if text is None or len(text) > MAX_TEXT:
                raise MermaidError(
                    number,
                    f'the text of node "{ident}" is longer than {MAX_TEXT} characters',
                    "text_too_long",
                    name=ident,
                    limit=MAX_TEXT,
                )
            node.text = text
            node.shape = shape
            self.shaped.add(ident)
        if node.subgraph is None and self.stack:
            node.subgraph = self.stack[-1]

    def _edge(self, text: str, pos: int, number: int) -> tuple[Edge, int]:
        named = EDGE_ID.match(text, pos)
        if named:  # an id for the edge, for animations: the edge is drawn without it
            self.edge_ids.add(named.group(1))
            pos = named.end()
        opening = LABEL_OPEN.match(text, pos)
        if opening:
            return self._labeled_edge(text, pos, opening, number)
        found = EDGE.match(text, pos)
        if not found:
            shown = text[pos : pos + 20].strip()
            raise MermaidError(
                number, f'expected an edge such as --> at "{shown}"', "edge_expected", at=shown
            )
        edge = _edge_of(found.group(1), found.group(2), found.group(3) or None)
        pos = found.end()
        after = self._skip_space(text, pos)
        if after < len(text) and text[after] == "|":
            quoted = re.match(r'\|\s*"[^"]*"\s*\|', text[after:])
            closing = after + quoted.end() - 1 if quoted else text.find("|", after + 1)
            if closing < 0:
                raise MermaidError(
                    number, "the label of the edge has no closing |", "edge_label_pipe"
                )
            edge.label = self._label(text[after + 1 : closing], number)
            pos = closing + 1
        return edge, pos

    def _labeled_edge(
        self, text: str, pos: int, opening: re.Match, number: int
    ) -> tuple[Edge, int]:
        start, kind_mark = opening.group(1), opening.group(2)
        kind = {"--": "normal", "-.": "dotted", "==": "thick"}[kind_mark]
        closer = LABEL_CLOSE[kind]
        found = closer.search(text, opening.end())
        if not found:
            raise MermaidError(
                number,
                "the edge with a label in the middle is not closed (e.g. -- text -->)",
                "edge_label_middle",
            )
        label = text[opening.end() : found.start()]
        tail = found.group(0)
        head = tail[-1] if tail[-1] in ">ox" and len(tail) > 1 else None
        if kind == "dotted":
            length = max(1, len(tail.rstrip(">ox").rstrip("-")))
        else:  # --> and ==> span one rank, each further mark one more; --- and === too
            marks = len(tail.rstrip(">ox"))
            length = max(1, marks - (1 if head else 2))
        edge = Edge("", "", "", kind, _head(start), _head(head), length)
        edge.label = self._label(label, number)
        return edge, found.end()

    def _label(self, raw: str, number: int) -> str:
        text = _label_text(raw)
        if text is None or len(text) > MAX_TEXT:
            raise MermaidError(
                number,
                f"the label of an edge is longer than {MAX_TEXT} characters",
                "edge_label_too_long",
                limit=MAX_TEXT,
            )
        return text


def _label_text(raw: str) -> str | None:
    """The text of a label as shown (clean_text), or None for one longer than MAX_RAW_TEXT as
    written: the caller refuses it as too long without any pattern reading it."""
    return None if len(raw) > MAX_RAW_TEXT else clean_text(raw)


def _joined(lines: list[str]) -> list[str]:
    """The lines with multi-line parts joined into the line where they start: a markdown string
    ("`...`") over several lines (its line breaks become <br>), data @{ ... } over several lines,
    and an accessible description accDescr { ... } over several lines.
    Every joined line is replaced by an empty one, so that the lines after keep their numbers.

    Each piece is read once (_OpenParts): a part that is never closed joins every line after it,
    and looking at the whole joined line again after each piece would take time that grows with
    the square of its length."""
    out: list[str] = []
    i = 0
    while i < len(lines):
        parts = [lines[i]]
        state = _OpenParts(lines[i])
        j = i
        while j + 1 < len(lines) and state.open():
            j += 1
            piece = ("<br>" if state.ticks else " ") + lines[j].strip()
            parts.append(piece)
            state.read(piece)
        out.append("".join(parts))
        out += [""] * (j - i)
        i = j + 1
    return out


class _OpenParts:
    """What is still open at the end of a line that grows piece by piece: a markdown string (an odd
    number of backticks), the data of its last @{ (no closing brace outside quotes after it, as
    _data_end reads it), or an accessible description accDescr { without a closing brace. Each
    piece is read once."""

    def __init__(self, first: str) -> None:
        self.ticks = False
        self.data = False  # after the last @{ and before its closing brace
        self.quote: str | None = None  # the open quote inside that data
        self.description = re.match(r"\s*accDescr\s*\{", first) is not None
        self.closed_brace = False  # a closing brace anywhere in the line
        self.last = ""
        self.read(first)

    def read(self, piece: str) -> None:
        self.ticks ^= piece.count("`") % 2 == 1
        self.closed_brace = self.closed_brace or "}" in piece
        before = self.last
        for c in piece:
            if before == "@" and c == "{":
                # The last @{ is the one that counts: its data starts after it
                self.data, self.quote = True, None
            elif self.data:
                if self.quote:
                    if c == self.quote:
                        self.quote = None
                elif c in "\"'":
                    self.quote = c
                elif c == "}":
                    self.data = False
            before = c
        self.last = before

    def open(self) -> bool:
        return self.ticks or self.data or (self.description and not self.closed_brace)


def _data_end(text: str, start: int) -> int | None:
    """Where the data of @{ ... } that starts at `start` ends (its closing brace), quoted text
    skipped."""
    quote = None
    for i in range(start, len(text)):
        c = text[i]
        if quote:
            if c == quote:
                quote = None
        elif c in "\"'":
            quote = c
        elif c == "}":
            return i
    return None


def _data(inner: str, number: int) -> dict[str, str]:
    """The pairs `key: value` of @{ ... }, separated by commas outside quotes; values without their
    quotes."""
    pairs: dict[str, str] = {}
    for part in re.findall(r"""(?:[^,"']|"[^"]*"|'[^']*')+""", inner):
        if not part.strip():
            continue
        key, colon, value = part.partition(":")
        if not colon or not re.fullmatch(r"\s*[\w-]+\s*", key):
            raise MermaidError(
                number,
                f'expected key: value in @{{ ... }} at "{part.strip()[:20]}"',
                "data_key_value",
                at=part.strip()[:20],
            )
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        pairs[key.strip()] = value
    return pairs


def _head(mark: str | None) -> str:
    if mark is None:
        return "none"
    return {"<": "arrow", ">": "arrow", "o": "circle", "x": "cross"}[mark]


def _edge_of(start: str | None, body: str, end: str | None) -> Edge:
    if body.startswith("~"):
        return Edge(
            "",
            "",
            line="invisible",
            start_head="none",
            end_head="none",
            length=max(1, len(body) - 2),
        )
    if body.startswith("="):
        kind, length = "thick", len(body) - (1 if end else 2)
    elif "." in body:
        kind, length = "dotted", body.count(".")
    else:
        kind, length = "normal", len(body) - (1 if end else 2)
    return Edge("", "", "", kind, _head(start), _head(end), max(1, length))


def parse(source: str) -> Flowchart:
    """The flowchart of a Mermaid text; MermaidError if it is not one or cannot be read."""
    if isinstance(source, str):
        source = source.removeprefix("\ufeff")  # a byte order mark of the file it came from
    if not isinstance(source, str) or not source.strip():
        raise MermaidError(0, EMPTY, "empty")
    if len(source) > MAX_SOURCE:
        raise MermaidError(
            0, f"the diagram is longer than {MAX_SOURCE:,} characters", "too_long", limit=MAX_SOURCE
        )
    chart = _Parser(source).parse()
    if not chart.nodes and not chart.subgraphs:
        raise MermaidError(0, "the diagram has no nodes", "no_nodes")
    return chart
