# The board format `manypens-board/v3`

A board is exported as, and imported from, one JSON file in the format
`manypens-board/v3`, or its earlier versions `manypens-board/v2` and
`manypens-board/v1`. The format is
open and stable: use it to back up single boards, to move them between
installations, or to read and produce boards with your own programs.
`draw_read_board` returns boards in this format to agents
([MCP](mcp.md#draw_read_board)).

The JSON Schema of the format is
[schema/manypens-board-v3.json](../schema/manypens-board-v3.json) (JSON Schema
2020-12), those of the earlier versions
[schema/manypens-board-v2.json](../schema/manypens-board-v2.json) and
[schema/manypens-board-v1.json](../schema/manypens-board-v1.json). They are
the reference; this page explains them. The versions differ in the text
color of a label (v2) and in the tabs of a board (v3) ([Versions](#versions)).
How to export and import in the web interface is in
[Operations](operations.md#exporting-and-importing-single-boards).

## An example

A rectangle and an ellipse, an arrow bound to both, a text, and a diamond
that is turned by 30° (0.5236 radians) and half transparent
([docs/examples/minimal-board.json](examples/minimal-board.json)):

<!-- example: examples/minimal-board.json -->
```json
{
  "format": "manypens-board/v1",
  "name": "Minimal example",
  "elements": [
    {
      "id": "11111111-1111-4111-8111-111111111111",
      "type": "rectangle",
      "x": 40,
      "y": 40,
      "width": 180,
      "height": 80,
      "angle": 0,
      "z": 1,
      "groupIds": [],
      "style": {
        "strokeColor": "#1971c2",
        "fill": { "color": "#a5d8ff", "pattern": "solid" },
        "strokeWidth": 2,
        "strokeStyle": "solid",
        "opacity": 1
      },
      "seed": 1,
      "label": { "text": "Draft", "fontSize": 20 }
    },
    {
      "id": "22222222-2222-4222-8222-222222222222",
      "type": "ellipse",
      "x": 400,
      "y": 40,
      "width": 180,
      "height": 80,
      "angle": 0,
      "z": 2,
      "groupIds": [],
      "style": {
        "strokeColor": "#2f9e44",
        "fill": { "color": null, "pattern": "hachure" },
        "strokeWidth": 2,
        "strokeStyle": "solid",
        "opacity": 1
      },
      "seed": 2,
      "label": { "text": "Review", "fontSize": 20 }
    },
    {
      "id": "33333333-3333-4333-8333-333333333333",
      "type": "arrow",
      "x": 220,
      "y": 80,
      "width": 180,
      "height": 0,
      "angle": 0,
      "z": 3,
      "groupIds": [],
      "style": {
        "strokeColor": "#1e1e1e",
        "fill": { "color": null, "pattern": "hachure" },
        "strokeWidth": 2,
        "strokeStyle": "solid",
        "opacity": 1
      },
      "seed": 3,
      "points": [[0, 0], [180, 0]],
      "startBinding": { "elementId": "11111111-1111-4111-8111-111111111111", "anchor": [1, 0.5] },
      "endBinding": { "elementId": "22222222-2222-4222-8222-222222222222", "anchor": [0, 0.5] },
      "startArrowhead": "none",
      "endArrowhead": "arrow",
      "label": { "text": "send", "fontSize": 16 }
    },
    {
      "id": "44444444-4444-4444-8444-444444444444",
      "type": "text",
      "x": 40,
      "y": 160,
      "width": 300,
      "height": 25,
      "angle": 0,
      "z": 4,
      "groupIds": [],
      "style": {
        "strokeColor": "#1e1e1e",
        "fill": { "color": null, "pattern": "hachure" },
        "strokeWidth": 2,
        "strokeStyle": "solid",
        "opacity": 1
      },
      "seed": 4,
      "text": "Two shapes and a bound arrow",
      "fontSize": 20,
      "textAlign": "left"
    },
    {
      "id": "55555555-5555-4555-8555-555555555555",
      "type": "diamond",
      "x": 400,
      "y": 150,
      "width": 140,
      "height": 90,
      "angle": 0.5236,
      "z": 5,
      "groupIds": [],
      "style": {
        "strokeColor": "#e03131",
        "fill": { "color": "#ffc9c9", "pattern": "solid" },
        "strokeWidth": 2,
        "strokeStyle": "dashed",
        "opacity": 0.5
      },
      "seed": 5,
      "label": { "text": "Open", "fontSize": 20 }
    }
  ]
}
```

## The file

| Field | Required | Content |
|---|---|---|
| `format` | yes | The version: the text `manypens-board/v3`, `manypens-board/v2`, or `manypens-board/v1`. |
| `name` | yes | The name of the board, 1 to 200 characters. |
| `tabs` | no (v3 only) | The tabs (pages) of the board in their order, at most 50 ([Tabs](#tabs)). |
| `elements` | yes | The elements, at most 50,000. |
| `images` | if there are image elements | The embedded images, by their `imageId`. |

No other fields are allowed, anywhere in the file: a file with an unknown
field is refused. That is deliberate. Nothing a program does not understand,
and no script or event attribute, gets into a board through an import.

Coordinates and sizes are in board units: one unit is one pixel at 100 %
zoom, x grows to the right, y grows downward. Angles are in radians,
clockwise around the center of the element.

## Tabs

A board has one or more tabs (pages), like the sheets of a spreadsheet, each
with its own elements and coordinates. A `manypens-board/v3` file lists them
in `tabs`, in their order, each as `{"id": …, "name": …}`: the id is `main` or
a UUID, unique in the file, the name 1 to 100 characters (names need not be
unique, and not only white space). Each element names its tab in its field
`tab`, one of the ids in `tabs`; an element without it is on the first tab. A
file without `tabs` has one tab, and its elements have no `tab` field.

```json
{
  "format": "manypens-board/v3",
  "name": "Plans",
  "tabs": [
    {"id": "main", "name": "Overview"},
    {"id": "0f4c3c5e-7f51-4f3d-9f0e-2a3b4c5d6e7f", "name": "Details"}
  ],
  "elements": [
    {"id": "a", "tab": "main", "type": "text", "…": "…"}
  ]
}
```

## Elements

Every element has these fields, all required:

| Field | Content |
|---|---|
| `id` | A UUID in lower case, unique within the file. |
| `type` | `rectangle`, `ellipse`, `diamond`, `line`, `arrow`, `freehand`, `text`, or `image`. |
| `x`, `y` | The top left corner of the element, each from -1,000,000,000 to 1,000,000,000. |
| `width`, `height` | Its size, each from 0 to 1,000,000,000. |
| `angle` | Its rotation, from 0 up to but not including 2π. |
| `z` | The stacking order: higher values are on top; elements with equal values are ordered by `id`. |
| `groupIds` | The groups the element belongs to, innermost first: at most 32 UUIDs. Elements that share a group id are grouped. |
| `style` | See [Style](#style). |
| `seed` | An integer from 1 to 2,147,483,647 that fixes the hand-drawn look, so that the element looks the same every time it is drawn. |

The fields of each type, in addition:

| Type | Fields |
|---|---|
| `rectangle`, `ellipse`, `diamond` | `label` (optional) |
| `line` | `points` (required): 2 to 10,000 points `[x, y]` |
| `arrow` | `points` (required, as for a line), `startArrowhead` and `endArrowhead` (required: `none`, `arrow`, or `triangle`), `startBinding` and `endBinding` (optional, a binding or null), `label` (optional) |
| `freehand` | `points` (required): 1 to 20,000 points `[x, y, pressure]`, with the pressure from 0 to 1 |
| `text` | `text` (required, at most 10,000 characters), `fontSize` (required, 8 to 200), `textAlign` (required: `left`, `center`, or `right`) |
| `image` | `imageId` (required): the key of an entry in `images` |

Points are relative to `x`, `y` of their element.

A `label` is `{"text": …, "fontSize": …, "color": …}`: the text inside a
shape or on an arrow, at most 10,000 characters; `fontSize` is optional, 8 to
200, and 20 if it is left out. `color` is optional as well, a color like
`strokeColor` (`#rrggbb`, lowercase): the text color of the label. Without it
the label is drawn in the stroke color of its element. Only
`manypens-board/v2` has `color`.

The label of a rectangle, ellipse, or diamond wraps at spaces to the inside
of its shape, 8 units from its edge, and never narrower than the font size.
In a rectangle every line has its full width less 16 units. In an ellipse and
a diamond the lines (each 1.25 font sizes high, centered together) are as wide
as the shape at the top and the bottom of all of them, less 16 units: the more
lines, the narrower each of them. A word wider than that breaks between its
characters (a letter with its accents, a flag, or an emoji stays whole). The
line breaks of the text stay. Wrapping is how the
label is drawn, not part of the file: `text` keeps the line breaks it was
written with. Drawing never changes the size of a shape: text that needs
more height than the shape has reaches over its top and bottom. The editor
makes a shape taller when a person finishes editing a label that needs more
room. The label of an arrow and a `text` element do not wrap.

A binding attaches one end of an arrow to a shape:
`{"elementId": …, "anchor": [ax, ay]}`. `elementId` is the id of a rectangle,
ellipse, or diamond; `anchor` is a point relative to the bounding box of that
shape, with `[0, 0]` its top left and `[1, 1]` its bottom right corner. The
arrow ends at the outline of the shape in the direction of that point, and
the editor moves the arrow along when the shape moves.

### Style

`style` has exactly these five fields, all required:

| Field | Content |
|---|---|
| `strokeColor` | A color as `#rrggbb` in lower case. |
| `fill` | `{"color": …, "pattern": …}`: the color as `#rrggbb` or null for no fill; the pattern `solid`, `hachure`, `cross-hatch`, or `dots`. |
| `strokeWidth` | 1, 2, or 4. |
| `strokeStyle` | `solid`, `dashed`, or `dotted`. |
| `opacity` | From 0.1 to 1. |

## Images

Images are embedded in the file. `images` maps each `imageId` to:

| Field | Content |
|---|---|
| `mimeType` | `image/png`, `image/jpeg`, or `image/webp`. |
| `width`, `height` | The size in pixels, each from 1 to 20,000. |
| `data` | The image file in Base64, without a `data:` prefix; at most 10 MB before encoding. |

An `imageId` is 64 hexadecimal digits in lower case. In an export it is the
SHA-256 of the stored image. An import does not rely on that: every embedded
image is checked and stored again without its metadata, gets a new id from
its content, and the image elements are rewritten to it. Every `imageId` an
image element names has to be in `images`.

## What an export contains

- Every element of the board, sorted by `z`, each valid against the schema.
  A board with one tab is written without tabs, as `manypens-board/v1` or
  `v2`; a board with several tabs as `manypens-board/v3`, with its tabs and
  the tab of each element.
  An element that is not (written by another client, or stored before a limit
  existed) is left out; the web interface says how many were.
- Every image that an image element shows. An image element whose image is
  missing or larger than the format allows is left out as well, and counted
  with the others.

## What an import does

- The whole file is checked before anything is stored: against the schema,
  for unique ids, for every image, and for the limits below. If anything is
  wrong, nothing is imported, and the error names the place as a JSON path
  (`$.elements[3].x`) and the kind of mistake.
- Every element gets a new id. Groups and bindings are rewritten to the new
  ids; a binding to an element that is not in the file becomes null.
- A file without tabs, or with one, goes onto one tab: the first tab of a
  new board, or, imported into an existing board, the tab open in the editor
  (`?tab=<tab id>` of the request; without it the first tab).
- A file with several tabs imported as a new board, or into a board with
  nothing on it and only its first, unnamed page, gives the board its tabs,
  with their names and order; the first becomes `main`. Imported into any
  other board, its tabs are added after the tabs of the board, with new ids
  (the first page of the board, if it had no name of its own yet, is named in
  the language of the person who imports). A page added to an empty board
  while the import works makes it a board with pages of its own: the tabs of
  the file then go after its pages.
  Either way a board has at most 50 tabs: a file that would give it more is
  refused at `$.tabs` (`too_many_tabs`).
- Imported as a new board, the elements keep their `z`, and the board gets
  the `name` of the file. A board name has at most 100 characters, fewer than
  the format allows (200): a longer name is refused at `$.name`, and nothing
  is imported. Imported into an existing board, they are placed on top of
  what is there, in their order, and the name of the file is ignored.

So an export followed by an import gives a board with the same content: the
same elements with the same fields, apart from the ids.

## Mermaid flowcharts

The board list of the web interface also imports a Mermaid flowchart, a text
file ending in `.mmd` or `.mermaid` (UTF-8), as a new board. Such a file is
not a board file: ManyPens reads the flowchart, lays it out, and stores the
result as ordinary elements in this format: shapes with labels, arrows bound
at both ends, a dashed frame with a title for every subgraph. The board is
named after the file without its ending; the Mermaid text is not kept.

The request is `POST /api/workspaces/{id}/boards/mermaid` with the text as
its body and the optional query parameters `name` and `folder`. A diagram
that cannot be drawn is refused with status 422 and
`{"code": "mermaid_invalid", "line": n, "reason": "…", "kind": "…", "params": {…}}`
(line 0: the whole text; `reason` in English, `kind` names it with the values
in `params`, from which the editor words it in the language of the person),
and no board is created. Agents draw the same diagrams with the MCP
tool `draw_create_mermaid`; [Supported Mermaid
syntax](mcp.md#supported-mermaid-syntax) lists what is read.

## Limits

| Limit | Value |
|---|---|
| Elements in a board, also after an import into an existing board | 50,000 |
| Tabs in a board, also after an import into an existing board | 50 |
| Size of a file | 100 MB by default (`import_max_bytes`) |
| Size of a file without the data of its images | 25 MB by default (`import_document_max_bytes`) |
| Size of one image | 10 MB |
| Nesting of the JSON | 16 levels |
| Numbers | finite: no `NaN`, no `Infinity` |

The two size limits are settings of the installation
([Configuration](configuration.md#imports)).

## Versions

The name of the format carries its version. A file names it in `format`, and
an import refuses every other value. Because unknown fields are refused, the
format cannot grow by adding fields under the same name: a change to it needs
a new name. The board format is one of the stable parts of ManyPens
([What is stable](index.md#what-is-stable)).

| Version | Since | Difference |
|---|---|---|
| `manypens-board/v1` | 0.1.0 | The first version. |
| `manypens-board/v2` | 0.4.0 | A `label` may have a `color` of its own. |
| `manypens-board/v3` | 0.4.0 | A board may have several tabs: `tabs`, and the `tab` of an element. |

An import reads all three versions, each against the schema of its version: a
`manypens-board/v1` file with a label `color` is refused as a file with an
unknown field. An export, and `draw_read_board`, write `manypens-board/v1` as
long as no label of the board has a color of its own, so that such a file can
still be imported by versions of ManyPens before 0.4.0; a board with a label
color is written as `manypens-board/v2`, which needs ManyPens 0.4.0 or later.
A board with several tabs is written as `manypens-board/v3`; a board with one
tab never is, so its files stay readable as before.
