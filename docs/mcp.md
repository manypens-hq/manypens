# MCP: connecting agents

Agents work in ManyPens through the
[Model Context Protocol](https://modelcontextprotocol.io/) (MCP). The server
has one MCP endpoint for all its tools. With ManyPens Draw an agent can list,
read, create, rename, and copy boards, draw and change elements, upload
images, and look at the result as a picture, while people watch its pointer
move on the board.

## The endpoint

- Address: `<base_url>/mcp`, for example `https://board.example.org/mcp`.
- Transport: Streamable HTTP. The server keeps no session: every request
  stands on its own, and answers come as JSON.
- Sign-in: an access key in the header `Authorization: Bearer <key>`. There
  is no OAuth.
- One key gives access to the boards of one workspace, with the role of the
  key.

Behind a reverse proxy the endpoint needs https and a correct `base_url`; see
[Running behind nginx](reverse-proxy.md).

## Creating an access key

Only an owner of a workspace can create keys.

1. Open the workspace in the web interface.
2. Under "Access keys for agents (MCP)", give the new key a name (the agent
   appears under this name on the boards), a role, and a lifetime of 1 to 365
   days, and choose "Create key".
3. Copy the key. It starts with `mp_` and is shown only this once.

| Role | The agent can |
|---|---|
| `viewer` | list and read boards, render them as PNG, read the drawing guide |
| `editor` | all of that, and create, change, and delete elements, create, rename, and copy boards, and upload images |

The same list shows every key with its state, and "Revoke" ends one at once.
A key also ends when it expires, and when the account that created it is
disabled, leaves the workspace, or is no longer an owner there.

## Connecting Claude Code

```bash
claude mcp add --transport http manypens https://board.example.org/mcp \
  --header "Authorization: Bearer mp_your_key"
```

`claude mcp list` then shows the server `manypens` as connected. Inside
Claude Code, `/mcp` lists the server and its tools.

For a trial on your own machine the address is `http://127.0.0.1:8100/mcp`.

## Connecting other clients

Most MCP clients take a server as an entry in a JSON configuration. The entry
for ManyPens has the address and the header:

```json
{
  "mcpServers": {
    "manypens": {
      "type": "http",
      "url": "https://board.example.org/mcp",
      "headers": {
        "Authorization": "Bearer mp_your_key"
      }
    }
  }
}
```

The names of the fields differ a little between clients (`type` may be
`streamable-http`, or left out); look for "Streamable HTTP" or "remote
server" in the documentation of yours. A client that only speaks the older
SSE transport or only starts local commands cannot connect directly.

With the MCP Python SDK (version 2):

```python
import asyncio

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


async def main() -> None:
    headers = {"Authorization": "Bearer mp_your_key"}
    async with httpx2.AsyncClient(headers=headers, timeout=200) as http:
        transport = streamable_http_client("https://board.example.org/mcp", http_client=http)
        async with Client(transport) as client:
            boards = await client.call_tool("draw_list_boards", {})
            print(boards.content[0].text)


asyncio.run(main())
```

## Tools

Every tool of ManyPens Draw starts with `draw_`. The description each tool
gives the agent over MCP is the reference for its arguments; this is the
overview.

| Tool | Role | What it does |
|---|---|---|
| `draw_get_guide` | viewer | Returns the drawing guide: how to lay out a clear diagram. |
| `draw_list_boards` | viewer | Lists the boards of the workspace: id, name, time of the last change. |
| `draw_read_board` | viewer | Returns a short description of a board and the whole board as `manypens-board/v1`. |
| `draw_render_png` | viewer | Renders a board, an area, or certain elements as a PNG image. |
| `draw_create_elements` | editor | Creates elements on a board. |
| `draw_update_elements` | editor | Changes existing elements. |
| `draw_delete_elements` | editor | Deletes elements. |
| `draw_create_board` | editor | Creates an empty board. |
| `draw_rename_board` | editor | Renames a board. |
| `draw_copy_board` | editor | Copies a board into a new one. |
| `draw_upload_image` | editor | Uploads an image to a board, to be shown by image elements. |

A call with a viewer key to a tool that needs the editor role fails with a
clear tool error ("… has the viewer role and cannot make changes"). Boards
cannot be deleted over MCP; an owner does that in the web interface.

Coordinates are in board units: one unit is one pixel at 100 % zoom, x grows
to the right, y grows downward. Elements use the fields of the
[board format](data-format.md).

### `draw_get_guide`

No arguments. Returns the drawing guide as text and changes nothing. An agent
should read it before it draws for the first time; the instructions the
server sends to every client say so.

### `draw_list_boards`

No arguments. Returns the boards sorted by name, as text and as structured
content `{boards: [{id, name, updatedAt}]}`. The `id` is the `board_id` of
the other tools.

### `draw_read_board`

- `board_id`

Returns a description in words (how many elements of which type, the texts
of shapes, text elements, and arrows, which shapes the arrows connect;
shortened for large boards), then the complete board as `manypens-board/v1`
JSON. Structured content: `{board, images, summary}`.

Images are not included as data. `images` names, for each image, its type,
its size, and the image elements that show it; to see one, render those
elements with `draw_render_png`.

### `draw_render_png`

- `board_id`
- `area` (optional): `{x, y, width, height}` in board units
- `element_ids` (optional): render the region of these elements; not together
  with `area`
- `scale` (optional): pixels per board unit, 0.1 to 4, default 1

Without `area` and `element_ids` it renders the whole board. Returns the
image and one line of text with its size, the region, the scale used, and the
number of elements drawn. An image is at most 8192 pixels on a side and 32
million pixels in all; a larger request is scaled down, and the text says so.
The whole of an empty board cannot be rendered.

### `draw_create_elements`

- `board_id`
- `elements`: a list of elements, at least one

Each element needs its `type` and what the type needs: `x`, `y`, `width`,
`height` for `rectangle`, `ellipse`, `diamond`, and `image` (an image also
`imageId`); `x`, `y`, and `text` for `text`; `points` for `line`, `arrow`,
and `freehand`. Everything else gets the defaults of the editor. Useful
optional fields: `label` for the text inside a shape or on an arrow, `style`
for colors and stroke, and `startBinding` and `endBinding`
(`{"elementId": …}`) to attach an arrow to shapes; an arrow bound at both
ends needs no points and follows its shapes when they move.

An element may carry an `id` of your choice, such as `"start"`, as a
reference within the same call, so that an arrow can name shapes created
with it. The result maps each reference to the real id.

All elements of a call are created as one change, visible to everyone on the
board at once, or none is: if one element is invalid, the error names the
place (for example `$.elements[0].points[0]`). One call takes at most 4 MiB
of elements as JSON; send more in several calls.

```json
{
  "board_id": "8419f505-a120-4125-92ba-7ae4a2ed9948",
  "elements": [
    {"id": "a", "type": "rectangle", "x": 0, "y": 0, "width": 160, "height": 80, "label": "Hello"},
    {"id": "b", "type": "ellipse", "x": 320, "y": 0, "width": 160, "height": 80, "label": "World"},
    {"type": "arrow", "startBinding": {"elementId": "a"}, "endBinding": {"elementId": "b"}}
  ]
}
```

### `draw_update_elements`

- `board_id`
- `elements`: per element its `id` and the fields to change

Fields that are not given keep their value; `style` is changed field by
field; the `type` cannot be changed. `label` null or `""` removes a label;
`text` `""` deletes a text element. Arrows bound to a moved shape follow it.
One change for the whole call, or none, as for creating.

### `draw_delete_elements`

- `board_id`
- `ids`: the ids of the elements to delete, at least one

Arrows bound to a deleted element stay and lose that binding. If one id does
not exist, nothing is deleted.

### `draw_create_board`

- `name`: 1 to 100 characters, one line

Creates an empty board and returns `{id, name}`. Names need not be unique;
every call creates a board.

### `draw_rename_board`

- `board_id`
- `name`

Returns `{id, name, changed}`; `changed` is false if the board already had
that name.

### `draw_copy_board`

- `board_id`: the board to copy
- `name`: the name of the new board

Copies every element (with new ids; groups and arrow bindings kept) and the
images they show into a new board of the same workspace. The copy is
independent of the original. A copy counts like an import of the board as a
file: a board too large to import cannot be copied
([Configuration](configuration.md#imports)).

### `draw_upload_image`

- `board_id`
- `data`: the image file as base64 text, or as a `data:` URL
- `mime_type` (optional): `image/png`, `image/jpeg`, or `image/webp`; if
  given, the content has to be of this type

Accepts PNG, JPEG, and WebP up to 10 MB and 40 million pixels. The image is
stored again without its metadata. Returns `{imageId, mimeType, width,
height, size}`; show the image with an element
`{"type": "image", "imageId": …, "x": …, "y": …, "width": …, "height": …}`.

## The drawing guide

The drawing guide tells an agent how to produce a diagram people can read:
look at the board first, use a grid and equal sizes, readable text sizes, few
colors, arrows bound to shapes, labels inside shapes, and a look at the
result with `draw_render_png`. It contains one complete example call.

The same text is available in two ways:

- as the tool `draw_get_guide`, for agents, which call tools by themselves;
- as the MCP prompt `draw_guide`, for people: an MCP client offers the
  prompts of a server to its user, who can put the guide into a conversation.

## Time limits

- **A tool call computes for at most 180 seconds.** Reading, copying, and
  rendering a board run in worker processes; one that takes longer is
  stopped, and the tool answers with an error that says so. Nothing has
  changed then. Only boards far beyond ordinary sizes come near this.
- **Set the request timeout of your MCP client above 180 seconds** if your
  agents work with very large boards. A client with a shorter timeout (60
  seconds is a common default) gives up first and reports its own timeout,
  not the message of the server.
- **Rendering**: calls of one key run one after another, with at most four
  per key at a time (one rendering, three waiting; a fifth is refused). A
  call that gets no free renderer within 60 seconds is refused; try again a
  little later.
- **Reading and copying**: at most eight calls per key at a time (one
  running, the others waiting); a further one is refused at once.
- **Calls per key**: 120 tool calls per minute by default (`mcp_rate_limit`,
  [Configuration](configuration.md#limits)). Above that a call is not run
  and returns a tool error with the time to wait.

## Errors

Errors of a tool call (a board that does not exist, invalid elements, a
viewer key that tries to change something, a limit) come back as the result
of the call, marked as an error, with a message written for the agent. They
say whether anything changed; almost always nothing has.

The endpoint itself answers with these HTTP status codes before any tool
runs:

| Status | Body | Meaning |
|---|---|---|
| 401 | `{"error": "invalid_token", …}` | The key is missing, unknown, expired, or revoked. |
| 400 | `{"error": "invalid_request", …}` | The request has more than one `Authorization` header. It counts as a request without a valid key; from an address that is at the limit below, the answer is 429 instead. |
| 429 | `{"error": "rate_limited", "retryAfter": …}` | Too many requests without a valid key from this address (10 in 10 minutes by default). The header `Retry-After` says how long this lasts; requests refused this way are not counted again. A request with a valid key is not affected. |
| 413 | a JSON-RPC error with `data.maxRequestBytes` | The request is larger than the server accepts from this key: 4 MiB, or more for an editor key so that an image of 10 MB fits. |
| 421, 403 | `Invalid Host header`, `Invalid Origin header` | The request did not come under the address in `base_url` ([Configuration](configuration.md#server)). |

Requests without a valid key are counted per client address, an IPv6 client
per /64 network. They never lock out a valid key:
[Security](security.md#access-keys-for-agents).

## The action log

Every tool call is recorded in the action log of the workspace, which its
owners see under "Agent activity log" in the web interface: the time, the key, the
tool, the board, the elements touched, and the result.

| Result | Shown as | Meaning |
|---|---|---|
| `ok` | done | The call did what it was asked. |
| `denied` | rejected (no permission) | The key may not do this (a viewer key that tries to change something). |
| `invalid` | rejected (invalid) | The arguments were invalid; nothing changed. |
| `not_found` | rejected (not found) | The board or the tool does not exist. |
| `rate_limited` | rejected (too many requests) | The call was above a limit and did not run. Many refusals in a row are recorded as one entry with their number. |
| `error` | error | An internal error or a time limit. |

"Result" is the value that is stored; "Shown as" is what the web interface
shows for it in English.

The log also records when a key was revoked and why (by an owner, or because
the account that created it was disabled, removed, or lost the owner role).
While an agent works on a board, people there see it as a participant with
the name of its key and a pointer at the place of its last change.
