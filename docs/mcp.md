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
- Sign-in, two ways, both equally valid:
  - an access key in the header `Authorization: Bearer mp_…`, for agents
    without a browser: scripts, coding agents, services
    ([Creating an access key](#creating-an-access-key));
  - OAuth 2.1 with a sign-in in the browser, for clients that only connect
    with OAuth, such as ChatGPT and Claude on the web
    ([Connecting apps with OAuth](#connecting-apps-with-oauth)).
- One key, or one connected app, gives access to the boards of one
  workspace, with its role.

Behind a reverse proxy the endpoint needs https and a correct `base_url`; see
[Running behind nginx](reverse-proxy.md).

## Creating an access key

Only an owner of a workspace can create keys.

1. Open the workspace in the web interface and choose "Access keys", or go to
   `/w/<workspace id>/keys`.
2. Choose "Create key", and in the dialog give the new key a name (the agent
   appears under this name on the boards), a role, and a lifetime of 1 to 365
   days, and choose "Create key".
3. Copy the key. It starts with `mp_` and is shown only this once.

| Role | The agent can |
|---|---|
| `viewer` | list and read boards, render them as PNG, read the drawing guide, and [search](#search) the workspace |
| `editor` | all of that, and create, change, and delete elements, create, rename, and copy boards, and upload images |

The tools of Projects need an access of Projects in addition
([The tools of Projects](#the-tools-of-projects)).

An owner can also let a key act as one or more [agents](#agents) of the
workspace. Such a key calls `agent_start` with the handle of an agent first
and gives the `agent_token` it returns in every further call; any other call
without it is refused with a message that names `agent_list` and
`agent_start`. A key that may act as no agent calls the tools directly.

The same page lists every key with its state. "Revoke" asks first and then
ends the key at once.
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

With a key that acts as an agent, start the session of the agent first and
give its token in every call:

```python
            started = await client.call_tool("agent_start", {"agent": "writer"})
            token = started.structured_content["agent_token"]
            boards = await client.call_tool("draw_list_boards", {"agent_token": token})
```

## Connecting apps with OAuth

New in 0.2.0, and stable: see
[What is stable](index.md#what-is-stable).

Some MCP clients cannot send an access key: they only connect with OAuth.
For them ManyPens is an OAuth 2.1 authorization server. A person connects
the app in the browser, signs in to ManyPens, and chooses a workspace and a
role on a consent page; the app then works with short-lived tokens instead of
a key. Access keys stay as they are; both ways can be used side by side.

### What the server needs

- **`base_url` with `https://`.** OAuth works only when `base_url` starts with
  `https://`, or points to a loopback address (`http://127.0.0.1:8100`,
  `http://localhost:8100`) for a trial on your own machine. With any other
  `base_url` there is no OAuth: `/mcp` takes access keys only, and the log
  says so once at the start.
- **The setting `oauth`**, on by default (`MP_OAUTH=false` switches OAuth
  off).
- **The redirect URI of the app** in the setting `oauth_redirect_uris`. By
  default it holds those of ChatGPT
  (`https://chatgpt.com/connector_platform_oauth_redirect`) and of
  Claude on the web (`https://claude.ai/api/mcp/auth_callback`); other apps
  need an entry ([Configuration](configuration.md#oauth)).

Behind a reverse proxy, the proxy passes the OAuth addresses and the headers
`Authorization` and `WWW-Authenticate` on unchanged
([Running behind nginx](reverse-proxy.md#what-the-proxy-has-to-do)).

### Connecting an app

1. In the app, add ManyPens as an MCP server with the address
   `<base_url>/mcp`, for example `https://board.example.org/mcp`.
2. The app opens a page of ManyPens in the browser. If you are not signed
   in, sign in first; you come back to the page afterwards.
3. The consent page shows the name the app gave itself (ManyPens does not
   check it), the address your browser returns to with its host highlighted,
   and a note to allow only a connection you just started yourself. Choose
   the workspace and the role:
   - `viewer` always;
   - `editor` only if you are an editor or an owner of that workspace;
   - never `owner`. The app never gets more than your own role.
4. Choose "Allow". The browser returns to the app, and its tools appear
   there. "Deny" returns to the app without a connection.

Editors and viewers can connect apps; creating access keys stays with the
owners.

### What the app gets

One connection is the access of one app to one workspace, with the role
chosen on the consent page. It works like an access key with that role: the
same tools, the same limits per key, the same entries in the action log, and
the app appears on the boards under the name it gave itself.

| What | Lifetime |
|---|---|
| Access token (`mpa_…`) | 1 hour; the app gets a new one with its refresh token |
| Refresh token (`mpr_…`) | 30 days, used once: each use hands out a new one |
| Connection | 90 days from the approval; then connect the app again |

No token lives longer than its connection. An account has at most 20
connected apps at a time, over all its workspaces; the consent page says so
when the limit is reached.

### Connected apps

Under Settings → "Connected apps" every person sees the apps they connected,
in all their workspaces: the app, the host it returns to, the workspace, the
role, when it was connected, when it was last used, and when it ends.
"Disconnect" ends a connection at once, after a confirmation.

Owners of a workspace see the connected apps of all its members among the
access keys of the workspace, marked "Connected app", with the person who
connected it and the host it returns to. "Revoke" ends it like a key.

ManyPens also disconnects apps by itself, with an entry in the action log:

- when the account that connected the app is disabled, or is removed from
  the workspace;
- when its role in the workspace is lowered below the role of the
  connection (an editor app goes when the person becomes a viewer);
- when the password of the account is reset, by mail or with a link from an
  administrator. Its access keys stay valid then;
- when a code or a refresh token of the app is used a second time: someone
  else may have it. An app that repeats a request after an error of the
  network loses its connection this way, too.

An app can also end its connection itself (token revocation, RFC 7009).

A disconnected app loses its access with its next request. To use it again,
connect it anew. If `base_url` changes, every connected app stops working
and has to be connected again.

### Connecting ChatGPT

ChatGPT connects to MCP servers with OAuth. The menus of ChatGPT change from
time to time; at the time of writing:

1. In the settings of ChatGPT, add a connector of your own for a remote MCP
   server (ChatGPT calls connectors apps). At the time of writing this needs
   the developer mode of ChatGPT, which is switched on in the same settings.
2. Enter `<base_url>/mcp` as the address of the server and choose OAuth as
   the authentication.
3. ChatGPT opens the consent page of ManyPens: sign in, choose the workspace
   and the role, and allow.
4. The tools of ManyPens appear in ChatGPT.

### Connecting Claude on the web

Claude on the web (claude.ai) connects to MCP servers with OAuth as well. The
menus change from time to time; at the time of writing:

1. In the settings of Claude on the web, under connectors, add a custom
   connector.
2. Enter `<base_url>/mcp` as its address and connect.
3. The consent page of ManyPens opens: sign in, choose the workspace and the
   role, and allow.
4. The tools of ManyPens appear in Claude on the web.

### What these two apps need from your server

- **Reachable from the internet over https.** Both apps connect from their
  own servers, not from your browser. An instance that only your computer or
  your internal network reaches cannot be connected to them, even if your
  browser opens it.
- **A valid certificate** for the host of `base_url`, from a public
  certificate authority (for example Let's Encrypt, see
  [TLS](reverse-proxy.md#tls)). A self-signed certificate is refused.
- **Their redirect URI** in `oauth_redirect_uris`. Both are in the default;
  if you set the list yourself, keep them in it.
- If a firewall in front of ManyPens admits only some addresses, it has to
  admit those the app connects from; the documentation of the app names
  them.

### Connecting other OAuth clients

Any MCP client that speaks OAuth 2.1 as the MCP specification describes it
can connect:

- **Redirect URI.** Add the redirect URI of the client to
  `oauth_redirect_uris`. The client has to register exactly that address:
  it is compared character for character. An entry on a loopback host
  without a port (`http://127.0.0.1/callback`) allows every port, as native
  apps pick a free port when they start.
- **Registration.** The client registers itself with dynamic client
  registration (RFC 7591) at `<base_url>/oauth/register`, as a public client
  (`token_endpoint_auth_method` `none`) or with a client secret
  (`client_secret_post`, `client_secret_basic`).
- **PKCE** with the method `S256` is required; `plain` is refused.
- **Resource.** The authorization request names the resource
  `<base_url>/mcp` in the parameter `resource` (RFC 8707); without it the
  request is refused with `invalid_target`.
- **Scope.** The one scope is `mcp`; `offline_access` is accepted as well and
  changes nothing, since there is always a refresh token. What the client may
  do decides the role chosen on the consent page, not the scope.

The client finds every address in two metadata documents, which it reads
first. In their addresses `<origin>` is the scheme and host of `base_url`
and `<path>` its path (empty without one): the well-known part comes before
the path (RFC 8414, RFC 9728). With the `base_url`
`https://example.org/pens`, the first address is
`https://example.org/.well-known/oauth-protected-resource/pens/mcp`.

| Address | What it is |
|---|---|
| `<origin>/.well-known/oauth-protected-resource<path>/mcp` | The metadata of the protected resource (RFC 9728): `resource` is `<base_url>/mcp`, `authorization_servers` is `<base_url>`. |
| `<origin>/.well-known/oauth-protected-resource` | The same document, also when `base_url` has a path: an MCP client that finds no address in the answer 401 tries the path of the MCP endpoint first and then the root, as the MCP specification says. |
| `<origin>/.well-known/oauth-authorization-server<path>` | The metadata of the authorization server (RFC 8414): `issuer` is `<base_url>`, with the authorization, token, registration, and revocation endpoints under `<base_url>/oauth/`. |

A request to `/mcp` without a valid token gets 401 with the header
`WWW-Authenticate: Bearer resource_metadata="<origin>/.well-known/oauth-protected-resource<path>/mcp", scope="mcp"`;
a client that supports OAuth starts from there. A client that runs inside a
web page cannot connect: the token endpoint does not answer requests of
other web pages (no CORS).

### Troubleshooting

- **401, and the app never opens a page to sign in.** The 401 of `/mcp` has
  no `resource_metadata` in its `WWW-Authenticate` header, so there is no
  OAuth: `base_url` neither starts with `https://` nor points to a loopback
  address, or `oauth` is off. The log of the server says which at the start
  ("OAuth for /mcp is off: …").
- **The app reports an error when it registers.** Its redirect URI is not in
  `oauth_redirect_uris`; the answer of the server is 400 with
  `invalid_redirect_uri`. Add the exact address the app registers.
- **The app finds no sign-in, or every request with a token gets 401.** A
  proxy in front of ManyPens drops the header `WWW-Authenticate` from the
  answer or `Authorization` from the request. Pass both on unchanged.
- **The app refuses the server, or `/mcp` answers 421.** `base_url` is not
  the address the app uses. The `issuer` of the metadata is `base_url`, and
  an app checks that it matches the address it connected to. Set `base_url`
  to the public https address.
- **The app worked and lost its access after a password reset.** A reset
  disconnects the apps of the account; connect them again. The same happens
  when the account is disabled, removed from the workspace, or its role is
  lowered.

## Agents

An agent is a member of a workspace that is not a person: it has a handle
(`writer`, lower case letters, digits, and hyphens, at most 32), a name, a
color, a role (`editor` or `viewer`), and instructions. People see it under
its own name, in the action log and on a board while it works there. Owners
and editors of a workspace create and change agents in the API of the
workspace; only owners choose which agents an access key or a connected app
may act as, and set the two switches of an agent: whether it may manage
agents itself (`mayManageAgents`), and whether agents may change it over MCP
(`mcpManaged`).

### Agents in the web interface

- **Members** (`/w/<workspace id>/members`) lists the people and the agents of
  the workspace together: each agent with its handle, its color, and its role;
  a disabled agent stays in the list, marked as disabled. Owners and editors
  add an agent there ("Add agent": name, handle, role) and open its page.
  Viewers see the agents but not their pages.
- **The page of an agent** (`/w/<workspace id>/members/<agent id>`, owners and
  editors) changes its name, color, and role, and shows its two switches,
  which only owners change. Its instructions are edited there as Markdown, at
  most 16 KiB; each save is a new version. The list of versions names the
  author and the time of each, and shows what a version changed against the
  one before it, line by line. "Disable agent" asks first and ends every
  session of the agent at once; "Enable agent" undoes it.
- **Access keys** (`/w/<workspace id>/keys`, owners) names for each key and
  each connected app the agents it may act as, and "Choose" changes them:
  every agent a person created, agents by name, or both. An agent it may no
  longer act as ends its sessions with it at once.

### Acting as an agent

A key (or a connected app) that may act as no agent works as before. One that
may act as an agent has to name the agent in every call:

1. `agent_list` lists the agents the key may act as.
2. `agent_start` with the handle of an agent starts a session as it and
   returns an `agent_token`, the role of the session, and the current
   instructions of the agent with their version.
3. Every other tool takes the `agent_token` as an argument; every tool lists
   it in its schema. A call without a valid token is refused, except for
   `agent_list` and `agent_start`.

A call as an agent works with the lower of the two roles, that of the key and
that of the agent; both are checked on every call. The token works only with
the key that started it. It ends when the key is revoked or expires, when the
key may no longer act as the agent, when the agent is disabled, and after a
day without a call; then `agent_start` starts a new session.

The token is a secret of the session: it is stored only as a hash, and it is
in no entry of the action log, the admin log, or an event, also for calls that
were refused.

### Managing agents over MCP

| Tool | What it does |
|---|---|
| `agent_list` | Lists the agents the key may act as, with the role a session as each would have. |
| `agent_start` | Starts a session as an agent: `agent_token`, role, and instructions. |
| `agent_create` | Creates an agent (handle, name, role, color, instructions); the key may act as it. |
| `agent_update` | Changes the name, color, role, or instructions of an agent, or disables it (only a person enables it again). |

`agent_create` and `agent_update` work only for a session as an agent that
may manage agents. Such an agent changes the agents it created and the agents
a person created and allowed (`mcpManaged`), and none of these: itself, an
agent that may manage agents, an agent created by another agent, and an agent
with a role above that of its own session. It never gives a role above that of
its own session. The two switches are set by owners only, in the API.
Disabling an agent ends its sessions; enabling a disabled agent again is for
a person only, in the web interface, so that an agent an owner stopped stays
stopped. Agents create at most 50 agents in a workspace (the quota
`core.agents_by_agents`, disabled agents included); a further `agent_create`
is refused.

Every change of the instructions keeps the earlier versions with their author
and time (at most 16 KiB of text each); `agent_start` returns the newest.

## Tools

Every tool of ManyPens Draw starts with `draw_`. The description each tool
gives the agent over MCP is the reference for its arguments; this is the
overview.

| Tool | Role | What it does |
|---|---|---|
| `draw_get_guide` | viewer | Returns the drawing guide: how to lay out a clear diagram. |
| `draw_list_boards` | viewer | Lists the boards of the workspace, or those of one folder: id, name, time of the last change, folder. |
| `draw_read_board` | viewer | Returns a short description of a tab of a board and the whole tab in the board format (`manypens-board/v1` or `v2`). |
| `draw_list_tabs` | viewer | Lists the tabs (pages) of a board in their order. |
| `draw_render_png` | viewer | Renders a tab, an area, or certain elements as a PNG image. |
| `draw_create_elements` | editor | Creates elements on a board. |
| `draw_update_elements` | editor | Changes existing elements. |
| `draw_delete_elements` | editor | Deletes elements. |
| `draw_create_tab` | editor | Creates an empty tab after the last tab of a board. |
| `draw_rename_tab` | editor | Renames a tab. |
| `draw_delete_tab` | editor | Deletes a tab and the elements on it. |
| `draw_create_mermaid` | editor | Draws a Mermaid flowchart as a diagram of ordinary elements, laid out by ManyPens, on a new or an existing board. |
| `draw_create_board` | editor | Creates an empty board. |
| `draw_rename_board` | editor | Renames a board. |
| `draw_copy_board` | editor | Copies a board into a new one. |
| `draw_move_board` | editor | Moves a board into a folder, and creates the folder if it is missing. |
| `draw_upload_image` | editor | Uploads an image to a board, to be shown by image elements. |
| `draw_create_read_link` | editor | Creates a read link for a board, optionally with an expiry and a password; only where the workspace allows it. |
| `draw_list_read_links` | editor | Lists the valid read links of a board; only where the workspace allows it. |
| `draw_revoke_read_link` | editor | Revokes a read link of a board; only where the workspace allows it. |
| `draw_list_suggestions` | viewer | Lists the suggestions of the key or of the agent it acts as: open ones by default, with the IDs of their elements and whether they are stale. |
| `draw_withdraw_suggestion` | editor | Withdraws an open suggestion of the key or of the agent it acts as. |

A call with a viewer key to a tool that needs the editor role fails with a
clear tool error ("… has the viewer role and cannot make changes. Nothing
changed."); the error names the role of the key and what it cannot do. A
call as an agent names the agent and the role the call works with, the lower
of the roles of the key and the agent, and both of these roles ("… works
with the viewer role (the lower of its own role, editor, and the role of the
connection "Reader", viewer) and cannot make changes. Nothing changed.").
Read links need the editor role also to list them. Boards cannot be
deleted over MCP; an owner does that in the web interface.

Coordinates are in board units: one unit is one pixel at 100 % zoom, x grows
to the right, y grows downward. Elements use the fields of the
[board format](data-format.md).

A board has one or more tabs (pages), like the sheets of a spreadsheet; each
element is on one of them, and every tab has coordinates of its own. The tools
that read or change elements take an optional `tab_id` (an id from
`draw_list_tabs`: `main` for the first tab of a board that never had several,
otherwise a UUID). Without `tab_id` they work on the first tab, so a client
that knows nothing of tabs works as before on a board with one.
`draw_update_elements` and `draw_delete_elements` find an element by its id on
every tab; with `tab_id` only on that one. A tab id the board does not have is
refused with an error that names `draw_list_tabs`.

### `draw_get_guide`

No arguments. Returns the drawing guide as text and changes nothing. An agent
should read it before it draws for the first time; the instructions the
server sends to every client say so.

### `draw_list_boards`

- `folder` (optional): only the boards of this folder, by its name (regardless
  of case) or its id; `""` for the boards in no folder

Returns the boards sorted by name, as text and as structured content
`{boards: [{id, name, updatedAt, folder, url}], folders: [{id, name,
boards}]}`, with `folder` the folder listed when the argument is given. The
`id` is the `board_id` of the other tools; `folder` of a board is `{id, name}`,
or null for a board in no folder; `folders` names every folder of the
workspace with its number of boards; `url` is the
[link to the board](#links-to-boards). A folder the workspace does not have is
not found, and the error names the folders it has.

### `draw_read_board`

- `board_id`
- `tab_id` (optional): the tab to read, by default the first

Returns one line with the tabs of the board (their names and ids, the tab read
named), a description in words (how many elements of which type, the texts
of shapes, text elements, and arrows, which shapes the arrows connect;
shortened for large boards), then the complete board as JSON in the
[board format](data-format.md): `manypens-board/v1`, or `manypens-board/v2`
once a label has a text color of its own; only the elements of the tab read,
without the field `tab`. Structured content: `{board, tab, tabs, images,
summary, url}`; `tab` is `{id, name}` of the tab read, `tabs` lists every tab
of the board in its order, and `url` is the
[link to the board](#links-to-boards) (at the tab, if `tab_id` was given) and
not part of the board format.

Images are not included as data. `images` names, for each image, its type,
its size, and the image elements that show it; to see one, render those
elements with `draw_render_png`.

### `draw_render_png`

- `board_id`
- `tab_id` (optional): the tab to render, by default the first
- `area` (optional): `{x, y, width, height}` in board units
- `element_ids` (optional): render the region of these elements; not together
  with `area`
- `scale` (optional): pixels per board unit, 0.1 to 4, default 1

Without `area` and `element_ids` it renders the whole tab; `element_ids`
name elements of that tab. Returns the
image and one line of text with its size, the region, the scale used, and the
number of elements drawn. An image is at most 8192 pixels on a side and 32
million pixels in all; a larger request is scaled down, and the text says so.
The whole of an empty tab cannot be rendered.

### `draw_create_elements`

- `board_id`
- `elements`: a list of elements, at least one
- `tab_id` (optional): the tab to draw on, by default the first; an arrow
  binds only to shapes on the same tab

Each element needs its `type` and what the type needs: `x`, `y`, `width`,
`height` for `rectangle`, `ellipse`, `diamond`, and `image` (an image also
`imageId`); `x`, `y`, and `text` for `text`; `points` for `line`, `arrow`,
and `freehand`. Everything else gets the defaults of the editor. Useful
optional fields: `label` for the text inside a shape or on an arrow (a
string, or `{"text": …, "fontSize": …, "color": …}` with a text color of its
own; without one the label takes the stroke color), `style` for colors and
stroke, and `startBinding` and `endBinding`
(`{"elementId": …}`) to attach an arrow to shapes; an arrow bound at both
ends needs no points and follows its shapes when they move.

An element may carry an `id` of your choice, such as `"start"`, as a
reference within the same call, so that an arrow can name shapes created
with it. The result maps each reference to the real id.

All elements of a call are created as one change, visible to everyone on the
board at once, or none is: if one element is invalid, the error names the
place (for example `$.elements[0].points[0]`). One call takes at most 4 MiB
of elements as JSON; send more in several calls. The answer ends with the
[link to the board](#links-to-boards) (`url`).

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
- `tab_id` (optional): only elements of this tab; an element stays on its tab

Fields that are not given keep their value; `style` is changed field by
field; the `type` cannot be changed. A `label` is replaced as a whole: give
its `color` again to keep it, or leave it out (or null) for the stroke color.
`label` null or `""` removes a label;
`text` `""` deletes a text element. Arrows bound to a moved shape follow it.
One change for the whole call, or none, as for creating. The answer ends with
the [link to the board](#links-to-boards) (`url`).

### `draw_delete_elements`

- `board_id`
- `ids`: the ids of the elements to delete, at least one
- `tab_id` (optional): only elements of this tab

Arrows bound to a deleted element stay and lose that binding. If one id does
not exist, nothing is deleted.

### `draw_create_mermaid`

- `mermaid`: the text of a Mermaid flowchart, starting with `flowchart` or
  `graph` and a direction (`TD`, `TB`, `BT`, `LR`, `RL`)
- `name`: draw on a new board with this name, or
- `board_id`: draw into this existing board
- `x`, `y` (optional, only with `board_id`): the top left corner of the
  diagram; without them it goes 120 units below what is on the tab, at its
  left edge
- `tab_id` (optional, only with `board_id`): the tab to draw on, by default
  the first

An agent writes the diagram as Mermaid and ManyPens draws it: it lays the
nodes out in ranks along the direction, orders them so that few edges cross,
and puts everything on the grid of the [drawing guide](#the-drawing-guide)
(multiples of 20, at least 60 between shapes, 120 between ranks where an edge
has a label). The result is ordinary elements in one change, which people and
agents edit like any others; the Mermaid text is not kept.

The [supported Mermaid syntax](#supported-mermaid-syntax) below lists what
is drawn, what is drawn approximately, and what is accepted but not applied.
Other diagram types (`sequenceDiagram`, `classDiagram`, …) and text that
cannot be read are refused with the line and the reason, and nothing changes.
A diagram has at most 300 nodes and subgraphs, 600 edges, 500 characters in
one label, and 100,000 characters in all; one edge spans at most 6 ranks, and
the edges together pass at most 25,000 ranks (an edge from the first to the
last node of a long chain passes all ranks between them).

A new board counts against the limit of boards of the workspace like
`draw_create_board`. Returns `{board: {id, name, created}, ids, nodes,
subgraphs, edges, box, hints, url}`: `nodes` maps every Mermaid id to the id
of its shape and `subgraphs` every subgraph to its frame, so that the diagram
can be changed later with `draw_update_elements`; `box` is the area of the
diagram; `url` is the [link to the board](#links-to-boards).

The boards page of the web interface imports a Mermaid file (`.mmd`,
`.mermaid`) the same way, as a new board named after the file
([Data format](data-format.md#mermaid-flowcharts)).

### `draw_list_tabs`

- `board_id`

Returns the tabs of the board in their order, as text and as structured
content `{tabs: [{id, name}]}`. Every board has at least one tab; a board
that never had several has one, `main`, named like the first page of the
editor ("Page 1" in English) in the language of the account the access key
belongs to (English for a key without one) until it is renamed. When a
second tab is added, `main` keeps the name it had then: in the language of the
editor, or of the account of the key that called `draw_create_tab`.

### `draw_create_tab`

- `board_id`
- `name`: 1 to 100 characters after leading and trailing spaces are removed;
  names need not be unique

Creates an empty tab after the last one, as one change that everyone viewing
the board sees at once. A board has at most 50 tabs. Returns `{tab: {id,
name}, url}`; `url` is the [link to the board](#links-to-boards) at the new
tab.

### `draw_rename_tab`

- `board_id`
- `tab_id`
- `name`

Returns `{tab: {id, name}}`.

### `draw_delete_tab`

- `board_id`
- `tab_id`

Deletes the tab and every element on it. Over MCP this cannot be undone; in
the editor, the person who deleted a tab can undo that. The last tab of a
board cannot be deleted. Where the [suggestion mode](#suggestion-mode) is on for
the board, only an empty tab is deleted: its elements would go without a
person deciding. Returns `{tab: {id, name}, elements}`, the number of
elements deleted. Tabs are moved and duplicated in the editor.

### `draw_create_board`

- `name`: 1 to 100 characters, one line

Creates an empty board and returns `{id, name, url}`, with the
[link to the board](#links-to-boards). Names need not be unique; every call
creates a board.

### `draw_rename_board`

- `board_id`
- `name`

Returns `{id, name, changed, url}`; `changed` is false if the board already
had that name, and `url` is the [link to the board](#links-to-boards).

### `draw_copy_board`

- `board_id`: the board to copy
- `name`: the name of the new board

Copies every element (with new ids; groups and arrow bindings kept), the tabs
with their names and order, and the images they show into a new board of the
same workspace and folder. The copy is independent of the original. A copy
counts like an import of the board as a file: a board too large to import
cannot be copied ([Configuration](configuration.md#imports)). Returns `{id,
name, source, elements, images, skipped, url}`: `id`, `name`, and `url` (the
[link](#links-to-boards)) are those of the copy.

### `draw_move_board`

- `board_id`
- `folder`: the name of the folder (1 to 100 characters, one line) or its id;
  `""` takes the board out of its folder

Moves the board into the folder. A folder that does not exist yet is created
with that name; names are compared regardless of case, so `plans` finds the
folder `Plans`. An id that is no folder of the workspace is refused (not
found) rather than taken as a name. Folders have one level, and a board is in
at most one folder; the board itself, its content, and its time of the last
change do not change.
A workspace has at most 200 folders. Returns `{id, name, folder, changed,
url}`: `folder` is `{id, name, created}`, or null for no folder; `changed` is
false if the board was in that folder already; `url` is the
[link to the board](#links-to-boards).

### `draw_upload_image`

- `board_id`
- `data`: the image file as base64 text, or as a `data:` URL
- `mime_type` (optional): `image/png`, `image/jpeg`, or `image/webp`; if
  given, the content has to be of this type

Accepts PNG, JPEG, and WebP up to 10 MB and 40 million pixels. The image is
stored again without its metadata. Returns `{imageId, mimeType, width,
height, size}`; show the image with an element
`{"type": "image", "imageId": …, "x": …, "y": …, "width": …, "height": …}`.

### Read links

An agent manages the [read links](security.md#read-links) of a board only
where an owner allowed it: in Draw, the button **Read links** on the list of
boards of a workspace (for owners) has the switch **Agents may manage read
links**. It is off in every workspace until an owner turns it on. With the
switch on, the three tools need the editor role, the lower of the roles of the
key and of the agent it acts as, so viewers never use them. In the web
interface only owners create read links; the switch is their consent that
agents with the editor role create, list, and revoke read links for every
board of the workspace. With the switch off, every call fails with a tool
error that says so, and nothing changes. Turning the switch off keeps the
links agents created. Owners see every link in the board, with the agent (or
the key) that created it, and revoke it there.

Each call is recorded in the [action log](#the-action-log) with the id of the
link; the token and the password are not.

### `draw_create_read_link`

- `board_id`
- `expires_in_days` (optional): 1 to 365; without it the link is valid until
  it is revoked
- `password` (optional): `true` for a link that needs a password, which the
  server generates (16 characters)
- `tab_id` (optional): the tab the link opens at; the link always shows the
  whole board, with all its tabs

Returns `{id, prefix, createdAt, createdBy, overMcp, expiresAt, password,
token, link, passwordText}`. `link` is the complete address,
`https://board.example.org/draw/r#<token>` (with `&tab=<tab id>` after the
token when `tab_id` is given), or null without a
[`base_url`](configuration.md#server); `passwordText` is there only with a
password. The link and the password are only in this answer: the server
stores the SHA-256 of the token and the Argon2id hash of the password. The
agent gives both to the person who asked for them. `createdBy` is the name of
the agent (or of the key), which the list of links in the web interface shows.

### `draw_list_read_links`

- `board_id`

Returns `{links: [{id, prefix, createdAt, createdBy, overMcp, expiresAt,
password}]}`: the links that are neither revoked nor expired, oldest first,
without tokens or passwords.

### `draw_revoke_read_link`

- `board_id`
- `link_id`: the id from `draw_list_read_links`

Revokes the link at once and ends the views open through it. Returns `{id,
closed}`, the number of connections that ended.

### Suggestion mode

With the suggestion mode on for a board, the changes an agent makes there
over MCP are not applied: they wait as a suggestion until a person accepts or
rejects it in the editor ([Suggestions in the editor](#suggestions-in-the-editor)).
It is off until someone turns it on: owners switch it for every board of a
workspace with the button **Suggestions** on the list of boards, and editors
switch it for one board in its menu **Edit → Agent suggestions…**, which
overrides the workspace in both directions (on, off, or as the workspace).
People who edit in the browser are never affected. With the mode off,
everything works as without it.

The mode covers `draw_create_elements`, `draw_update_elements`,
`draw_delete_elements`, and `draw_create_mermaid` into an existing board.
Each of them takes an optional `note` (up to 200 characters), a short
reason the editor shows with the suggestion. The call is checked as always:
what would be refused is refused, with nothing stored. Then:

- The answer has `applied`: true when the change was applied, false when it
  was stored as a suggestion. `suggestion` is then `{id, status, counts}`
  with the number of elements it would create, change, and delete (null if
  the call would change nothing; then no suggestion is stored). The text
  starts with "Suggestion <id> stored, not applied".
- The IDs in the answer are the ones the elements will have once the
  suggestion is accepted; later calls cannot refer to them before that.
- A board has at most 50 open suggestions, and a key at most 200 in its
  workspace (the quotas `draw.open_suggestions_per_board` and
  `draw.open_suggestions_per_key`); beyond that the call is refused and
  stores nothing, until people decide some or the agent withdraws its own.
  Decided and withdrawn suggestions are deleted 30 days after the decision.
- Creating, copying, renaming, and moving boards, uploading images, and a
  Mermaid diagram on a new board are not suggestions: they change no
  existing content. Neither are creating and renaming tabs; deleting a tab
  with elements on it is refused while the mode is on.

A suggestion holds each element as it was and as it would be. Accepting
applies it in one step, which the person who accepted can undo. A
suggestion whose elements changed in the meantime, or whose tab was deleted,
is stale: it can only be rejected. The elements of a suggestion carry their tab
like every element, so a suggestion made with `tab_id` is shown and applied on
that tab. A change without `tab_id` (`draw_update_elements`,
`draw_delete_elements` by ID) can reach elements on several tabs: the editor
then marks every tab the suggestion changes while it is previewed and names
them in the list. Each suggestion, acceptance, rejection, and withdrawal is reported
as an event (`draw.suggestion.*`), and the [action log](#the-action-log) has
the call with "suggestion <id>" and the decision of the person
(`suggestion_accepted`, `suggestion_rejected`).

### `draw_list_suggestions`

- `board_id` (optional): only the suggestions of this board
- `status` (optional): `open` (default), `accepted`, `rejected`,
  `withdrawn`, or `all`

Lists the suggestions made by the key, or by the agent it acts as, newest
first (up to 100): id, board, status, note, counts, the time it was made
and decided, the IDs of its elements, and for an open one `stale`.

### `draw_withdraw_suggestion`

- `suggestion_id`

Withdraws an open suggestion of the key or of the agent it acts as; it then
no longer shows in the editor. Suggestions of others are not found.

### Suggestions in the editor

Members of the workspace see the open suggestions of a board in the editor:
the button **Suggestions** next to the participants shows their number, and
a notice names the agent when a new one arrives. The panel it opens (also
from **Edit → Agent suggestions…**) lists each suggestion with its agent in
the agent's color, its note, its time, and what it creates, changes, and
deletes, and holds the switch of the board. Choosing a suggestion opens its
page and previews it there: its new and changed elements as faint ghosts outlined in the agent's
color, the elements it deletes outlined in red. Editors and owners accept or
reject it; everyone in the board sees the result at once. **Undo** in the
tab that accepted it takes it back, as long as nothing of that tab came
after it and its elements are unchanged, and **Redo** applies it again. A
stale suggestion says so and can only be rejected.

## Search

The tool `search` belongs to the platform and searches every tool that is searchable, in the
workspace of the key: in ManyPens Draw the names of boards, the labels of shapes and arrows, and
the text elements; in ManyPens Projects the projects, missions, tasks, and the questions of runs
with their answers. Every key of the workspace may call it (the viewer role is enough); the
instructions the server sends to every client tell agents to use it to find where something is
before they read or change it.

| Argument | What it is |
|---|---|
| `query` | 1 to 200 characters. Every word has to begin a word of the title or the text of a hit; case and accents do not matter, and a readable ID such as `T-42` is one word. |
| `app` | Optional: only the hits of one tool (`draw`, `projects`, …). |
| `kind` | Optional: only one kind of hits (Draw: `board`, `label`, `text`; Projects: `project`, `mission`, `task`, `question`). |
| `limit` | Optional: the most hits, 1 to 50, 20 by default. |

The answer lists the hits, the best first, grouped by tool, as text and as structured content
`{query, hits: [{app, kind, title, excerpt, context, ref, url}]}`. `excerpt` is up to 200
characters of the text around the first word that matched, `context` where the hit is (the folder
and the board of an element, the folder of a board, the project of a task). `ref` holds the IDs the
tools of the hit take: for Draw `board {id, name, folder}` (`folder` is `{id, name}`, or null for a
board in no folder), and for a label or a text `element {id, type}`, `x`, and `y`; for Projects
`project {id, name}`, `context` (`M-7`, `T-42`) for a mission, a task, or a question, `mission`
for a task in a mission, and `question` (`Q-3`). `url` opens the hit in the browser (a board at
the element, the page of a mission or a task) and is there only when the server has a `base_url`
set, as with the [links to boards](#links-to-boards).

A key finds only what it may see: every board of its workspace; in Projects nothing without an
agent, and as an agent only what its accesses reach: the whole project with a manager access, the
contexts released to it with a worker access (a mission with its tasks, a task, and the questions
about them). Nothing of another workspace is ever found. A query without a word (only signs), an
unknown tool, and a `kind` that the searched tools do not have (all of them, or the one `app`
names) are refused as `invalid`; the refusal lists the kinds of each tool. Every call is in the action log with the tool `core` and
no target.

## The tools of Projects

ManyPens Projects adds its own tools, each starting with `projects_`. They work
only as an agent (`agent_start` first, then `agent_token` in every call), and
are divided by the access the agent has in a project: a worker agent works in
the missions and tasks released to it, a manager agent (the main session of a
project) plans, releases, answers, and closes.
[Projects](projects.md) describes the accesses, runs, reports, questions, and
answers; the description each tool gives the agent over MCP is the reference
for its arguments.

| Tool | Access | What it does |
|---|---|---|
| `projects_start` | worker | Starts a run in the mission or task its start prompt names; returns the token of the run. |
| `projects_context` | worker | Reads the context of the run: the task, or the mission with its tasks. |
| `projects_report` | worker | Reports the start, progress, a blocker, the resumption, or the result. |
| `projects_ask` | worker | Asks a question, with up to three suggested answers. |
| `projects_focus` | worker | Names the tasks of the mission a mission run works on. |
| `projects_poll` | worker | Returns the answers and messages that wait for the run, and when to ask again. |
| `projects_ack` | worker | Confirms the answers and messages the run picked up. |
| `projects_get` | worker, manager | Reads a question or a message again: of the run (worker, with `run_token`), or of the project (manager, without it). |
| `projects_overview` | manager | The missions and tasks of the project with their status. |
| `projects_read` | manager | The history of a mission or a task. |
| `projects_send` | manager | Sends a message to a mission or a task. |
| `projects_create_mission` | manager | Creates a mission. |
| `projects_create_task` | manager | Creates a task, in a mission or in none. |
| `projects_update_mission` | manager | Changes the title, the goal, the notes, the branch, or the pull request of a mission. |
| `projects_update_task` | manager | Changes the title, the description, the notes, the branch, or the pull request of a task. |
| `projects_move_task` | manager | Moves a task to another project of the workspace. |
| `projects_assign` | manager | Moves tasks into a mission or out of it. |
| `projects_release` | manager | Releases a mission or a task to a worker access. |
| `projects_start_prompt` | manager | The start prompt of a coding session in a mission or a task. |
| `projects_withdraw` | manager | Ends the release of a mission or a task to a worker access. |
| `projects_set_state` | manager | Closes a mission or a task, or opens it again. |
| `projects_inbox` | manager | What is new in the projects of the key. |
| `projects_answer` | manager | Answers a question that waits for the main session. |
| `projects_escalate` | manager | Hands a question on to people. |

## Links to boards

`draw_create_board`, `draw_copy_board`, `draw_rename_board`,
`draw_move_board`, `draw_list_boards`, `draw_read_board`,
`draw_create_elements`, `draw_update_elements`, `draw_create_mermaid`, and
`draw_create_tab` answer with the address of the board in the browser: `url`
in the structured content (per board for `draw_list_boards`), and a sentence
in the text. It is the base URL with the page of the board,
`https://board.example.org/draw/b/<id>`; a link to one tab adds
`?tab=<tab id>` (`draw_read_board` with `tab_id`, `draw_create_tab`, and the
tools that change elements when given a `tab_id`). `draw_delete_elements` and
`draw_render_png` give no link. The instructions of the server and the drawing
guide tell an agent to give the person the link once at the end of a change (a
board created, copied, or renamed, elements drawn or changed), and when the
person asks where a board is.

The link exists only if the server has a [`base_url`](configuration.md#server)
set (`MP_BASE_URL`, or `base_url` in `manypens.toml`). Without it `url` is
missing, and the text of the answer says that there is no link, that
`base_url` gives links, and that the board is found by its name in the list
of boards of the workspace. The address that stands in for a missing
`base_url` (host and port) gives no link: on a server that listens on every
address it is the loopback address, which nobody else can open. The link
comes from the configuration alone, never from the `Host`, `Origin`, or
forwarded headers of a request.

The link opens the board for the members of the workspace after they sign in.
It is not a read link: read links, which show a board without an account,
come from `draw_create_read_link`, only where the workspace allows agents to
manage them ([Read links](#read-links)).

## Supported Mermaid syntax

`draw_create_mermaid` and the Mermaid import of the web interface read the
flowchart syntax as documented for Mermaid 13. The examples of the flowchart
page of that documentation are drawn in the tests of ManyPens.

Supported:

| Mermaid | Drawn as |
|---|---|
| `flowchart` or `graph` with `TD`, `TB`, `BT`, `LR`, `RL` (`TB` without one) | the ranks run in that direction |
| `A`, `A[text]` | rectangle with the text as its label (the id when there is no text) |
| `A{text}` | diamond |
| `A((text))`, `A(((text)))` | ellipse |
| `A@{ shape: diamond, label: "text" }` with the shape names of Mermaid | diamond for `diam`, `decision`, `question`; ellipse for the circles (`circle`, `sm-circ`, `dbl-circ`, `fr-circ`, `f-circ`, `cross-circ`, `start`, `stop`, …); rectangle for every other name |
| `"quoted text"`, `` "`markdown`" `` (also over several lines), `<br>`, `#quot;` and `#35;` | the text of the label, with its line breaks; emphasis and tags removed |
| `-->`, `---` | arrow bound to both shapes, `---` without a head |
| `<-->` | arrow with a head at both ends |
| `-.->`, `-.-` | dashed arrow |
| `==>`, `===` | wide arrow |
| `-->\|text\|`, `-- text -->`, `-. text .->`, `== text ==>` | arrow with a label |
| `--->`, `-..->`, `===>` (longer, up to 6 ranks) | an edge across more ranks |
| `A--text-->B`, `A---oB` (without spaces) | read as in Mermaid: a label, a head |
| `~~~` | no arrow; only the layout follows it |
| `A --> B --> C`, `A & B --> C & D` | one edge for every pair |
| `subgraph id [title] … end`, nested, with its own `direction` | dashed frame with its title, around its nodes |
| an edge to or from a subgraph | arrow bound to its frame |
| front matter `title:` | a title above the diagram |
| `%%` comments, `;` between statements | as in Mermaid |

Drawn approximately: the other shapes of Mermaid have no counterpart on a
board and become rectangles with their label: the rounded `(text)` and the
stadium `([text])`, the subroutine `[[text]]`, the cylinder `[(text)]`, the
hexagon `{{text}}`, the asymmetric `>text]`, the parallelograms and trapezoids
`[/text/]`, `[\text\]`, `[/text\]`, `[\text/]`, and a node with an icon or
an image (`@{ icon: … }`, `@{ img: … }`). The circle and cross heads `--o`,
`--x`, `o--o`, `x--x` become ordinary arrow heads.

Accepted but not applied, each named in the `hints` of the answer: `style`,
`classDef`, `class`, `:::class`, `linkStyle` (the shapes keep the colors of
the drawing guide), `click`, `accTitle`, `accDescr`, directives `%%{ … }%%`,
the configuration in front matter, edge ids (`A e1@--> B`) with their
animation data, other fields of `@{ … }`, and data `@{ … }` of an edge or a
subgraph.

Refused, with the line and the reason: every other diagram type, an unknown
direction, unclosed texts, labels, subgraphs, `accDescr { … }`, and `@{ … }`,
`end` as a node id, a subgraph defined twice, a subgraph id used as a node
with a shape, and diagrams above the limits.

## The drawing guide

The drawing guide tells an agent how to produce a diagram people can read:
look at the board first, use a grid and equal sizes, readable text sizes, few
colors, arrows bound to shapes, labels inside shapes, a look at the result
with `draw_render_png`, and the link to the board for the person at the end.
It contains one complete example call.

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
  and returns a tool error with the time to wait. A request for a prompt
  (`prompts/get`) counts against the same limit; above it, the answer is a
  JSON-RPC error with the time to wait. Prompt requests are not recorded in
  the action log: a prompt changes nothing.

## Errors

Errors of a tool call (a board that does not exist, invalid elements, a
viewer key that tries to change something, a limit) come back as the result
of the call, marked as an error, with a message written for the agent. Almost
always nothing has changed; many messages say so ("nothing changed"), not
all of them. Arguments that do
not fit the schema of the tool are named one by one, with what their value
must be and what kind of value was given, for example "Invalid arguments for
draw_render_png, nothing changed: scale must be at most 4 (got a number)."
The value itself is not repeated, neither in the message nor in the action
log: a value given in the wrong field may be a secret. (A text of a check
that quotes the call keeps only values shorter than four characters.) For the same reason a
key the agent chose in an object with free keys is shown as `[…]`, for
example "area[…] must be a number (got a string of 1 character)". A number
is given as a number, never as a text that holds one. An argument the tool
does not have is refused too, before anything else is checked, with the
arguments the tool takes, for example "Invalid arguments for
projects_create_mission, nothing changed: goal is not an argument of this
tool (the goal of a mission is given as description). The arguments of
projects_create_mission are: description, project, title, and agent_token."
Up to five arguments that look like a name (a letter or `_`, then letters,
digits, and `_`, at most 40 characters) are named; any other is only counted.
The checks of the board tools after that follow the same rule: invalid
elements are named by their place and the rule they break, for example
"$.elements[0].x: must be a number (got a string of 3 characters)". A field
of the format where it does not belong is named ("fontSize is not allowed
here" on a rectangle); any other unknown key is named only by the object it
is in, together with the fields that object takes. An element id that is not
in the board is named by its place, for example "$.ids[2]: unknown element
(no element with this id in the board)".

The endpoint itself answers with these HTTP status codes before any tool
runs:

| Status | Body | Meaning |
|---|---|---|
| 401 | `{"error": "invalid_token", …}` | The key or access token is missing, unknown, expired, or revoked. With OAuth, the header `WWW-Authenticate` names the metadata of the protected resource ([Connecting other OAuth clients](#connecting-other-oauth-clients)). |
| 400 | `{"error": "invalid_request", …}` | The request has more than one `Authorization` header. It counts as a request without a valid key; from an address that is at the limit below, the answer is 429 instead. |
| 429 | `{"error": "rate_limited", "retryAfter": …}` | Too many requests without a valid key from this address (10 in 10 minutes by default). The header `Retry-After` says how long this lasts; requests refused this way are not counted again. A request with a valid key is not affected. |
| 503 | `{"error": "temporarily_unavailable", …}` | The database could not be reached while the key was checked. The header `Retry-After` says when to try again (5 seconds); nothing was counted. The same answer comes while the server is starting or stopping, before the key is checked. |
| 413 | a JSON-RPC error with `data.maxRequestBytes` | The request is larger than the server accepts from this key: 4 MiB, or more for an editor key so that an image of 10 MB fits. |
| 421, 403 | `Invalid Host header`, `Invalid Origin header` | The request did not come under the address in `base_url` ([Configuration](configuration.md#server)). |

Requests without a valid key or access token are counted per client
address, an IPv6 client per /64 network. They never lock out a valid key:
[Security](security.md#access-keys-for-agents).

## The action log

Every tool call is recorded in the action log of the workspace, which its
owners see under "Agent log" of the workspace (the page "Agent activity log" at
`/w/<workspace id>/log`): the time, the key, the
tool, the board, the elements touched, and the result. A call as an agent
names the agent, with the key or connected app it acted through below it
("via Desktop mp_…"); the log can be filtered by board, key, and agent.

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
the account that created it was disabled, removed, or lost the owner role),
and when a connected app was disconnected and why (by the person or an owner,
by the app itself, or by one of the rules in
[Connected apps](#connected-apps)). The calls of a connected app appear under
its name.
While an agent works on a board, people there see it as a participant with
the name of its key, or the name of the agent it acts as with the key beside
it ("Tom (agent via Desktop)") in the color of the agent, and a pointer at the
place of its last change.
