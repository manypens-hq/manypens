"""The drawing guide for agents: how to draw a clear diagram with the MCP tools of Draw.

The MCP tool draw_get_guide and the MCP prompt draw_guide return GUIDE (`guide()`, one text for
both): agents call tools by themselves, while an MCP client offers prompts to the person who uses
it. The instructions of the MCP server carry SHORT, which points to the tool. Both stay within what
the manypens-board format and the MCP tools can do: bound arrows, labels of shapes, font sizes 8
to 200 (20 by default), the colors of the editor, and draw_render_png to look at the result. Every
JSON object in GUIDE uses the field names of the format at their place (colors in `style`), and
its example is one draw_create_elements call as it stands (both tested).
"""

from . import mermaid

NAME = "draw_guide"  # the prompt
TOOL = "draw_get_guide"  # the tool

DESCRIPTION = (
    "Guide for drawing a clear diagram on a board with the draw_ tools: grid and spacing, readable "
    "text sizes, few colors, arrows bound to shapes, labels inside shapes, checking the result "
    "with draw_render_png, and telling the person the link to the board."
)

TOOL_DESCRIPTION = (
    "Read the drawing guide before you draw: how to draw a clear diagram on a board with the "
    "draw_ tools (grid and spacing, readable text sizes, few colors, arrows bound to shapes, "
    "labels inside shapes, checking the result with draw_render_png, telling the person the link "
    "to the board), with an example of a "
    "draw_create_elements call. Returns the guide as text. Changes nothing; every access key can "
    "read it, also one with the viewer role."
)

GUIDE = (
    """How to draw a clear diagram on a ManyPens board

1. Look first. Read the board (draw_read_board) or render it (draw_render_png) and put new \
content into free space, not on top of what is there.
2. Grid and spacing. Use multiples of 20 for x, y, width, and height. Give shapes of the same \
kind the same size (for example 180 x 80 for a step) and line them up in rows or columns. Leave \
at least 60 units between shapes, and 120 where an arrow between them has a label.
3. Readable text. Keep the font size at 20 (the default) for labels and notes, never below 16; \
use 28 to 36 for a title. The label of a rectangle, ellipse, or diamond wraps at spaces to the \
inside of its shape (a line break "\\n" stays); the shape keeps the size you give it, so size it \
for the wrapped lines: about 0.5 x font size per character and line plus 40 wide, and 1.25 x font \
size per line plus 20 high for a rectangle. In an ellipse and a diamond the lines get narrower \
toward the top and the bottom, so that they stay inside the outline: give an ellipse about 40 more \
height than a rectangle; make a diamond about 0.8 x font size per character plus 40 wide and 120 \
high for one line, 60 more for each further line (120 x 120 for "Paid?" in the example). Keep \
labels to a few words; arrow labels do not wrap.
4. Labels inside shapes. Write the text of a shape as its label ({"type": "rectangle", \
"label": "Order received"}) instead of a separate text element on top: the label stays centered \
when the shape moves. Use text elements only for titles and notes.
5. Bound arrows. Connect shapes with arrows bound at both ends: {"type": "arrow", \
"startBinding": {"elementId": "a"}, "endBinding": {"elementId": "b"}}; a straight one needs no \
points. Bindings \
work on rectangles, ellipses, and diamonds. Create the shapes and their arrows in one \
draw_create_elements call and give the shapes your own ids ({"id": "a"}) to refer to them. A \
bound arrow follows its shapes when they move; a free arrow does not. An anchor picks the side: \
[1, 0.5] is the middle of the right side, [0, 0.5] of the left, [0.5, 0] of the top, and \
[0.5, 1] of the bottom; the default [0.5, 0.5] aims at the center. An arrow is straight from \
point to point: put the shapes it connects in one row or column where you can, and lead it around \
a corner with the points of its bends in addition to both bindings, relative to its x, y ({"type": \
"arrow", "x": 80, "y": 80, "points": [[0, 0], [0, 160], [220, 160]]}). The bound ends move onto \
the shapes; the points between stay where they are, also when a shape moves.
6. Few colors. Colors are part of the style of an element: {"style": {"strokeColor": \
"#1e1e1e", "fill": {"color": "#a5d8ff", "pattern": "solid"}}}; give only the style fields you \
change. Keep strokes dark (#1e1e1e, the default): a label takes the stroke color, unless it has \
a text color of its own ({"label": {"text": "Late", "color": "#e03131"}}). Show meaning \
with at most two or three light solid fills (#a5d8ff, #b2f2bb, #ffec99, #ffc9c9) and use strong \
colors (#e03131, #2f9e44, #1971c2, #f08c00) as strokeColor only where something must stand out. \
Keep the opacity of the style at 1.
7. Arrow labels short. One or two words ("yes", "no"); a label covers the middle of its arrow.
8. Check and fix. Render what you drew (draw_render_png with element_ids or area) and look at \
it: overlapping shapes, labels wider than their shapes, crossing or ambiguous arrows. Fix them \
with draw_update_elements and render again.
9. Name the link. When you have created, copied, or renamed a board, or drawn or changed \
elements, give the person the link to the board: url from the last answer that has one \
(draw_create_board, draw_copy_board, draw_rename_board, draw_move_board, draw_list_boards, \
draw_read_board, draw_create_elements, draw_update_elements, draw_create_mermaid, \
draw_create_tab; draw_render_png and draw_delete_elements return none); no further call is \
needed. Give it once, at the end of a change, not after every call. \
When the person asks where a board is, take its url from draw_list_boards. Only if none of \
these answers had a url, the server has no base_url set: then give the name of the board. \
That url opens the board for members of the workspace only. For people without an account, \
create a read link with draw_create_read_link: only where an owner allowed agents to manage \
read links in the settings of the workspace, and with the editor role.
10. Diagrams from Mermaid. For a flowchart, a process, or any graph of steps and arrows, write \
it as a Mermaid flowchart and draw it with draw_create_mermaid: ManyPens lays it out by these \
rules (grid, gaps, sizes for the labels) and draws ordinary shapes and bound arrows, so you \
compute no positions. It reads the """
    + mermaid.SYNTAX
    + """: flowchart or graph with the \
direction TD, TB, BT, LR, or RL; other diagram types are refused. A text in square brackets or \
parentheses becomes a rectangle, a decision in curly braces a diamond, a text in double \
parentheses an ellipse; other node shapes are drawn as rectangles. Edges become arrows with \
their labels, subgraphs dashed frames with their titles; style, classDef, and click are not \
applied. Use draw_create_elements for anything else, such as notes, free layouts, and images. A \
short example of the text, drawn from left to right:
flowchart LR
  A[Order received] --> B[Check payment]
  B -->|paid| C[Ship]
  B -->|open| D[Send a reminder]
Then render it with draw_render_png and fix what you want different with draw_update_elements.

Example, the elements of one draw_create_elements call: a filled step, a decision, and a bound \
arrow with a label between them.
{"elements": [{"id": "a", "type": "rectangle", "x": 0, "y": 0, "width": 180, "height": 80, \
"label": "Order received", "style": {"fill": {"color": "#a5d8ff", "pattern": "solid"}}}, \
{"id": "b", "type": "diamond", "x": 300, "y": -20, "width": 120, "height": 120, "label": \
"Paid?"}, {"type": "arrow", "startBinding": {"elementId": "a", "anchor": [1, 0.5]}, \
"endBinding": {"elementId": "b", "anchor": [0, 0.5]}, "label": "check"}]}"""
)

SHORT = (
    f"Drawing guide in short ({TOOL} gives the whole guide with an example; read it before you "
    "draw): use multiples of 20 for positions and sizes, at least 60 units between shapes; font "
    "size 20 (never below 16), 28 to 36 for titles; write the text of a shape as its label, not "
    "as a separate text element; connect shapes with arrows bound at both ends (startBinding and "
    "endBinding), with points only where an arrow bends around a corner; few colors: dark "
    "strokes, two or three light solid fills (style.strokeColor, style.fill); afterward render "
    "the result with draw_render_png and fix what overlaps or is cut off. For a flowchart or "
    "another graph of steps, write Mermaid and call draw_create_mermaid, which lays it out."
)


def guide() -> str:
    """The text of the tool draw_get_guide and of the prompt draw_guide."""
    return GUIDE
