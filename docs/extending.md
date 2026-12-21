# Extending ManyPens

ManyPens Core can be extended by installed Python packages, without changing ManyPens itself.
There are five extension points:

| Kind | What it does | Built in | Interface |
|---|---|---|---|
| `tool` | A tool of the platform (ManyPens Draw is one): tables, API routes, MCP tools, web interface, events | `draw` | `Tool` |
| `auth` | How people sign in | `password` | `AuthProvider` |
| `images` | Where uploaded images are kept | `files` | `ImageStore` |
| `quota` | How much people may store or do | `config` | `QuotaPolicy` |
| `events` | Receivers of the events of the platform and its tools | none | `EventSink` |

Everything an extension needs is in the module `manypens.extensions`. Import nothing else of
ManyPens: the modules behind it can change without notice. The tool of the tests
([tests/tools/notes](../tests/tools/notes)) and the stand-ins for every provider
([tests/providers/standin](../tests/providers/standin)) are complete examples that use nothing but
`manypens.extensions`.

## Entry points

A package announces its extensions as entry points of the group `manypens.extensions`. The name of
an entry point is the kind and the name of the extension, separated by a dot:

```toml
[project.entry-points."manypens.extensions"]
"tool.notes" = "notes.tool:tool"
"auth.sso" = "example.sso:SingleSignOn"
"images.s3" = "example.storage:S3Images"
"quota.plans" = "example.plans:Plans"
"events.webhooks" = "example.hooks:Webhooks"
```

Every installed tool is used. A provider (`auth`, `images`, `quota`, `events`) is only loaded when
the configuration chooses it; its entry point names a class or function that is called with the
settings and returns an instance of the interface of its kind. An entry point of a kind this
version does not know is left out with a warning in the log.

## Choosing providers

| Setting | Variable | Default | Value |
|---|---|---|---|
| `auth` | `MP_AUTH` | `password` | the name of one authentication |
| `images` | `MP_IMAGES` | `files` | the name of one image store |
| `quota` | `MP_QUOTA` | `config` | the name of one quota policy |
| `events` | `MP_EVENTS` | empty | names of receivers: a list in `manypens.toml`, separated by commas in the variable |

The settings come from the same places as every other setting: an environment variable before
`manypens.toml` in the data directory before the default. A name that is not installed, an entry
point that cannot be loaded, a provider of the wrong kind, a provider that fails when it is made,
and an entry point that takes a built-in name stop `manypens serve` with a message (exit code 2),
before it migrates the database. A tool that cannot be loaded stops every command the same way;
`manypens init` then creates nothing. [Configuration](configuration.md) lists every setting.

## Tools

A tool is a `Tool` with the name of the tool, the version of the tool interface it is built for
(`tool_interface=TOOL_INTERFACE`, today 2; a tool for another version is refused), the directory of
its package, and a `start(app)` function that returns its `Parts`: API routes, realtime channels,
its part of the answers of the platform (`Content`), MCP instructions, and `mcp(server)`, which adds
its MCP tools with `server.tool(...)` (and MCP prompts with `server.prompt(...)`, if it has any)
and returns the frame of its MCP tools. Optional: `models` (its tables on
`Base`), `migrations` (a directory with its own chain of Alembic revisions), `interface` (its web
interface), `exempt` (paths whose GET requests do not count toward the rate limit),
`event_types` (its events), `search` (its search source, described under Search below), and
`demo` (its part of the demo workspace, described under Demo workspace below).

Each revision of `migrations` has an `upgrade()` and a `downgrade()`. So that `manypens migrate
--to` can take the chain back ([Operations](operations.md)), a
revision also says what its downgrade would delete: a function `downgrade_loses(connection)` in its
module returns a list of what the database holds that the earlier revision cannot keep, such as
`["3 notes"]`, and an empty list if nothing (or only what the tool rebuilds by itself). It gets a
SQLAlchemy connection to the database as it is, before any downgrade runs (so with the tables
of the newest revision of the chain), and changes nothing. Going back over a revision without it is
refused, and so is going back when it fails.

A revision whose tables refer to tables or columns that the platform got in a certain revision
names it in its module: `requires_core = "core_0004"`. Such a revision is not applied while the
platform is below it (`manypens migrate` migrates the platform first anyway), and the platform
cannot go back below it while the revision is applied: the message names the chain to take back
first and to which revision.

A revision that changes data in a way an operator should know of can say so: each line it
appends to `op.get_context().config.attributes[migrate.NOTES]` (`from manypens.core import
migrate`; create the list if it is missing) is printed by `manypens migrate`, indented under the
line of its chain.

```python
def downgrade_loses(connection):
    count = connection.execute(sa.text("SELECT COUNT(*) FROM notes_notes")).scalar_one()
    return [f"{count} notes"] if count else []
```

```python
from pathlib import Path
from manypens.extensions import TOOL_INTERFACE, Interface, Parts, Tool


def start(app):
    from . import api, mcp

    return Parts(routers=(api.router,), mcp=lambda server: mcp.register(app, server))


tool = Tool(
    name="notes",
    tool_interface=TOOL_INTERFACE,
    files=Path(__file__).parent,
    start=start,
    interface=Interface(path="/notes", title={"en": "Notes"}, entry="web/index.js"),
)
```

Routes use `Db` (the session of the database), `CurrentAccount` or `require_account` (the
signed-in account), `require_csrf` (the CSRF token of every changing request), `error(status,
code)`, and `check_workspace(db, account_id, workspace_id, Action.VIEW)`, which raises `NotFound`
or `Forbidden`. The actions are `VIEW`, `EDIT_CONTENT`, `DELETE_CONTENT`, and `MANAGE`; the roles
`owner`, `editor`, and `viewer`. Paths under `/oauth`, `/api/oauth`, and `/.well-known` belong to
the server: a tool that has a route there, at the path itself or below it, does not start, and the
message names the route. This holds for every way a route gets there: in the routers or channels
(`Parts`), also inside a mount of one of them and among the files that `frontend()` of FastAPI
serves, and on the application itself, if `start` adds a route, a mount, or `frontend()` files to
it.

The body of every HTTP request is at most 64 KiB (`manypens.core.bodylimit.BODY_BYTES`), counted
before any route runs; a larger one is refused with 413 `body_too_large` and the limit, unread. A
route that takes a larger body (a file, an import) reads it itself (`await request.body()`,
`request.stream()`, or `request.form()`) and, after its checks and before it reads, sets its limit
with `allow_body(request, limit)`; a body parameter of the route would be read before its checks
and stays at 64 KiB.

MCP tools run in a frame derived from `Tools`. The frame checks the access key of every call and
its permission, finds the target of the call with `find_target(key, ref)` from the argument named
by `target_argument`, runs the work with `run(ctx, name, action, ref, work)`, and records every
call in the action log of the agents; `Denied(result, message)` refuses a call. The work returns
the result and the IDs of the items it touched, and a call that creates or renames its target
returns that target as a third value (`(id, name)`), which the action log records. The key of a
call is a dict with `id`, `workspace_id`, `name`, `prefix`, `role`, `parties`, `agents_all`, and
`agent`: None, or the agent the key acts as in this call (`{id, handle, name, color, role,
may_manage_agents}`); `role` is then the lower of the roles of the key and the agent, and
`key_role` the role of the key itself. The platform adds the optional argument `agent_token` to
the schema of every MCP tool and takes it out of the call before the tool runs; an MCP tool that
declares an argument of that name is refused. A tool that shows agents to people (a participant
in a realtime channel) names the agent, not the key, when `agent` is set: `Hub.agent_active`
takes the agent with `via` (the name of the key, shown beside the agent) and `color` (its own
color). `manypens.extensions` exports the model `Agent` (the table `agents`, for reading) and
`ACTOR_AGENT`, the kind of an actor that is an agent, for tools that keep their own history.
A call to a name that no tool has registered is recorded with the tool `core` and the result
`not_found`. What the owners of a workspace see of the log is described in [MCP](mcp.md).

A request to `/mcp` is at most 4 MiB, unless a tool needs more for the key: `request_bytes(key)`
of its frame names the size of its largest request (ManyPens Draw derives it from the image quota
for a key that may change content, so that `draw_upload_image` takes an image up to it as
base64; a viewer key keeps 4 MiB); it is asked only for a request above 4 MiB, once per request.
The endpoint accepts the largest of every tool and answers a larger request with HTTP 413 and a
JSON-RPC error that names the limit, before a tool sees it; a tool keeps its own limits for each
of its arguments.

The web interface of a tool is an ES module with `mount(element, context)` (returning `update` and
`unmount`; `unmount` closes everything the page opened) and, optionally, `layout(path)`, and
`export const toolInterface = 2`. The shell serves its bundle under `/assets/tools/<name>/` and
hands it React, ReactDOM, Yjs, y-protocols, lib0, and its own parts (`@manypens/shell`) through
`globalThis.ManyPens.modules`; [web/vite.tools.mjs](../web/vite.tools.mjs) builds a bundle that
way. The workspace in the context (`workspace`, `setWorkspace`) is provisional.

Among the parts of the shell, `Select` is the choice of one value that every page of the platform
uses instead of the select element of the browser: a button with the chosen value and a chevron,
and a list in the look of the menus of the shell with a check mark at the chosen entry, in the
light and the dark scheme. It takes `value`, `options` (`{value, label, lang?, disabled?}`), and
`onChange(value)`, which is called only when another entry is chosen; `id` lets a `<label for>`
name it, `label` names it where no label does, `describedBy` names a hint, and `name` adds a
hidden input that carries the value in a form. It is a combobox with a listbox as WAI-ARIA
describes it: the arrow keys, Home, End, Page Up, Page Down, typing the first letters, Enter, and
Space choose; Escape closes the list without a change and only the list, so a dialog around it
stays open; the focus stays on the button. With a finger the button and the entries are at least
44 px high, and the list stays inside the window, also in a dialog that scrolls.

```tsx
import { Select } from "@manypens/shell";

<label htmlFor="note-order">Order</label>
<Select id="note-order" value={order} onChange={setOrder}
  options={[{ value: "new", label: "Newest first" }, { value: "name", label: "Name" }]} />
```

Two fields of `Interface` are optional and need no new version of the tool interface. `icon` names
an icon of the shell for the entry of the tool in the navigation (`"pen"`, `"kanban"`); without one,
or with a name the shell does not know, the entry gets a neutral icon. `count_path` is an API path
of this server with `{workspace}` in it (`/api/notes/workspaces/{workspace}/open`) that answers
`{"count": n}` for the signed-in person: how many things wait for them in that workspace. The shell
asks on every change of page and once a minute and shows the number next to the tool; an error, or
an answer without a count, shows none. GET /api/tools lists them as `icon` and `countPath`, only
for a tool that names them.

A third optional field, `order`, is the place of the tool in the navigation of the shell: tools
with a lower number come first, tools without one after all that name one, and tools of the same
place by name. GET /api/tools lists the tools in this order, and the start page `/` leads to the
first of them. ManyPens Draw has the place 10, so it stays the start page unless a tool names a
lower one; a tool that should follow it names a higher number, such as 20.

The shell lists every tool in its sidebar. Once a workspace is known (the one a page names with
`setWorkspace`, or the one this browser remembers), the entry of a tool leads to `<path>/w/<id>`
of the tool, and the workspace switcher keeps the tool of the page: a tool that serves that path
opens in the chosen workspace. `layout(path)` returning `{full: true}` gives the page the whole
window without the sidebar, for a canvas that brings its own way back. With `rail: true` as well,
the page keeps the sidebar on its left in the form every page has: from 1280 px the column of
240 px or the rail of 64 px, as the person chose, and the page gets the room to its right; from
720 px the rail, which unfolds over the page without moving it. Below 720 px there is no rail:
`context.openSidebar` is then a function that opens the sidebar as a drawer, for a button of the
page (it is `null` everywhere else). The shell has no top bar any more: `head` in the layout is still accepted and `context.head` is still there, but it is
always `null`, so a tool that put its controls into that slot shows them on its own page instead.

The shell routes by the path of the address alone. A page that takes a value from the query of
the address reads it with `useQueryParam(name)` of `@manypens/shell`: it returns `{value, at}`,
the value (null without it) and the number of navigations since the page opened, and follows every
navigation of the shell (also one to the same path with another query) and the way back and
forward of the browser. ManyPens Draw opens a board at an element this way
(`/draw/b/<id>?element=<id>`, a hit of the search).

## Providers

**Authentication** (`AuthProvider`): `name` and `routers()`. Its routes are added after those of
OAuth, the session, and the setup, so for single sign-on one route can send people to the identity
provider and another take its answer. It may serve routes under `/oauth`, but where OAuth has a
route with the same method and path, the route of OAuth answers. It finds or creates the `Account`
of a person and signs it in with `sign_in(request, response, db, account, method)`, which starts a
session (also on a redirect) and reports `core.account.signed_in`. Only the routes of the chosen
authentication exist: with another one, `POST /api/auth/login` answers 404. The session
(`GET /api/session`) names the chosen authentication as `signIn`, by the setting `auth` (not by
`name`, which may differ), and the server decides by the same name; with another one than
`password`, the sign-in page of the web interface,
its page for a forgotten password, and the reset link show a message instead of their forms. Setup
and invitations stay with the platform. With another authentication than `password` the platform
keeps no passwords: the setup and the page of an invitation ask for no password, and the account is
created without one; the endpoints that set or check a password (the password reset and the reset
link of an administrator) answer 409 `password_sign_in_disabled` without doing anything, and so do
the setup and the registration when a password is given. Such an account has no password after a
switch back to `password` either: it signs in once a password is set through a reset link.

```python
from manypens.extensions import AuthProvider


class SingleSignOn(AuthProvider):
    name = "sso"

    def __init__(self, settings): ...
    def routers(self):
        return (router,)  # /api/auth/sso/start, /api/auth/sso/callback
```

**Image store** (`ImageStore`): `save(name, content)`, `load(name)` (None if missing), and
optionally `file(name)`, a local file the server sends as it is. Names are made of letters,
digits, dots, underscores, and hyphens; Draw names an image `<sha256>.<extension>`, so equal names
mean equal content. The built-in store keeps the files in `<data_dir>/images`.

**Quota policy** (`QuotaPolicy`): `limit(quota)` gets a `Quota` (its name, the built-in value, the
workspace and the account as text or None) and returns a `Limit(value, message=None)`. With a
message, the refusal carries it as `message` next to its code, and the web interface shows it in
place of its own text, untranslated and in full: for a limit of requests it replaces the text with
the waiting time too, so a message there should say how long to wait (the waiting time stays in the
header `Retry-After`). The platform asks for its limits
once at the start: `core.login_failures`, `core.api_requests`, `core.guest_api_requests`,
`core.guest_entries`, `core.mcp_calls`,
`core.invalid_keys`, `core.reset_requests`, `core.oauth_registrations`,
`core.oauth_token_requests` (the rate limits of the configuration; the limit of sign-ins
and reset requests per client address, `signin_ip_rate_limit`, is the setting alone). It asks per
call for `core.agents_by_agents` (the agents that agents create in a workspace with `agent_create`,
50). Draw asks per request: `draw.open_suggestions_per_board` (open suggestions of a board, 50) and
`draw.open_suggestions_per_key` (open suggestions of an access key in its workspace, 200) when an
agent's change becomes a suggestion, and `draw.image_bytes` (an uploaded image, 10 MB), `draw.import_bytes` (an imported file, the
setting `import_max_bytes`, 100 MB), `draw.import_document_bytes` (an imported file without the
data of its embedded images, the setting `import_document_max_bytes`, 25 MB), and `draw.boards`
(the number of boards in a workspace, without a limit built in: the built-in value is 2^53 − 1).
The MCP tools ask for the same quotas: `draw_upload_image` for `draw.image_bytes`,
`draw_copy_board` for both import quotas, measured on the board as a file, and `draw_create_board`,
`draw_copy_board`, and `draw_create_mermaid` for `draw.boards`; for an access key there is no account (`account_id` is
None). Copying a board in the web interface (`POST /api/boards/{id}/copy`) asks for the
same quotas as `draw_copy_board`, with the account of the person. `draw.boards` applies wherever
a board is created (a new board, the import of a file as a new board, a copy) and is checked under
a lock of the workspace, so boards created at the same time cannot go past it; the refusal is 409
`too_many_boards` with the limit. A tool asks with
`quota(app, name, limit, workspace_id=..., account_id=...)` and refuses with
`exceeded(status, detail, limit)`.

**Receivers of events** (`EventSink`): `receive(event)`, called after the change is stored, apart
from the request that reported it: one thread of the server hands the events to the receivers one
after the other, in the order they were reported, so a slow receiver delays no request but every
later event. A receiver that fails is logged; the other receivers go on. At most 10,000 events wait
for the receivers; a further one is dropped, and the log says so with the number dropped. When the
server stops, the receivers get what still waits for up to 5 seconds, within the time of the stop
([Operations](operations.md)); the log names the number of events left over.
The admin log is always a receiver; it gets its events within the request.

```python
from manypens.extensions import EventSink


class Webhooks(EventSink):
    def __init__(self, settings): ...
    def receive(self, event):
        queue.put(event.as_json())  # {"id", "name", "version", "at", "data"}
```

## Search

The platform has one search for every tool: people search the current workspace in the web
interface (the entry Search in the sidebar, Ctrl+K or ⌘K, and `/` where nothing is typed; GET
`/api/workspaces/<id>/search?q=…&app=…&kind=…&limit=…`), agents with the MCP tool `search`
([MCP](mcp.md)). The index lives in the database of the platform (the tables `core_search_documents`,
`core_search_scopes`, and `core_search_sources`; full text with FTS5 on SQLite and a GIN index over a
`tsvector` on PostgreSQL); a tool feeds it through a search source and its own events, and needs
no change of the platform for it.

A tool becomes searchable with `Tool.search`, an instance of `SearchSource`
(`manypens.extensions`):

- `version`: a whole number. When a source changes what it puts into its documents, it raises the
  number; the platform then rebuilds the index of the tool at the next start and at `manypens
  migrate`.
- `kinds`: the kinds of its documents with their titles per language, English at least
  (`{"note": {"en": "Note"}}`), in the order the web interface shows them; a language without a
  title shows the English one.
- `documents(db, workspace_id)`: every document of the tool in a workspace, for a rebuild.
- `changed(db, event)`: what changes in the index after an event of the tool, read from the
  database as it is now: `Changes(workspace_id, documents=[…], removed=[keys], groups=[groups])`
  drops every document of the groups given (a board with its elements, a project with its missions
  and tasks) and the documents with the keys in `removed`, then stores the documents given, each
  in place of the one with its key. None if nothing changes.
- `visible(db, viewer)`: the scopes of documents the `Viewer` may find, or None for every document
  of the tool in the workspace (the default). A `Viewer` has `workspace_id`, `role`, and either
  `account_id` (a member in the web interface) or `key_id` and `agent_id` (an access key, with the
  agent it acts as, or None).

A `Document` has a `key` unique in the tool, a `kind`, a `title`, the `text` to search (optional), a
`context` shown under the title, not searched (such as the folder and the board of an element), a
`group`, the `scopes` it is in (`("project:<id>",)`; none: every viewer of the workspace finds it),
a `ref` for agents (JSON: the IDs an MCP tool of the tool takes), and the `path` of its page in the
web interface (with the path of the tool, such as `/draw/b/<id>?element=<id>`). Titles and texts are
searched without case and accents; every word of a query must begin a word of the title or the text.

Events carry no text, so the index reads what changed from the database in `changed`. The index
gets every event of the tool in a thread of its own, apart from the requests; an event that does
not fit into its queue, or whose `changed` fails, leaves the workspace to be rebuilt once the
queue is empty, and is logged. `manypens search rebuild [--workspace ID]` rebuilds everything at
any time ([Operations](operations.md)).

The two tools of the suite are the examples. ManyPens Draw (`manypens.draw.search`) indexes the
names of the boards, the labels of shapes and arrows, and the text elements, one document per
element, grouped by board, without scopes: every member and every key of the workspace finds every
board. It reports `draw.board.content_changed` when the elements of a board change, at most once per
board within 5 seconds and outside the request that changed them, and reads the board again on that
event and on `draw.board.created`, `renamed`, `moved`, and `deleted`; a hit names the folder of its
board, so a folder that gets another name or is deleted has the boards that were in it read again
(`draw.folder.renamed`, `draw.folder.deleted`). In a rebuild, a board whose texts cannot be read is
found by its name only. ManyPens Projects (`manypens.projects.search`) indexes projects, missions,
tasks, and questions with their answers, grouped by project, each in the scopes of its project, its
mission, and its task: members find everything, an agent with a manager access its whole project, an
agent with a worker access the contexts released to it, and a key that acts as no agent nothing of
Projects.

## Demo workspace

An administrator can mark one workspace as the demo ([Operations](operations.md)):
visitors enter it as guests, and it goes back to a saved state at an interval. Each tool keeps and
restores its own content through `Parts.demo`, an object with four methods:

- `save(db, workspace_id)`: keep the current content of the workspace as the state to go back to,
  replacing the one kept before, in the given session (the platform commits).
- `restore(db, workspace_id)`: put the kept state back, in the given session; content added since
  goes, content changed since gets its saved form again. A tool that kept nothing (installed after
  the state was saved) puts back an empty state: the workspace has none of its content afterward.
- `forget(db, workspace_id)`: delete the kept state (the demo ended or moved to another workspace).
- `holding(workspace_id)`: an async context manager the platform enters around `restore`, so the
  tool can hold its realtime rooms of the workspace while their content is put back and then let
  their clients load it afresh (ManyPens Draw closes them with the code 4412).

A tool without `demo` is left as it is by every reset; the server log and the administration area
name such tools. Guests of the demo have the role `guest` in that workspace only: `Action.VIEW`
and `Action.EDIT_CONTENT` are allowed to it, everything else is refused (`permissions.allowed`).
A tool that wants guests to only read checks `Role.GUEST` itself, as Projects does.

## Events

Every event has a fixed name that starts with the name of its tool (`core.` for the platform), a
version, an ID, the time (ISO-8601 in UTC), and data that JSON represents without loss: IDs are
text, there are no other objects. A new required field or a new meaning makes a new version; an
optional field may be added to a version, so a receiver ignores fields it does not know. Events
hold no secrets: no password, token, link with a token, or key. A value that does not apply is
shown in one of two ways: a required field that is null (`target` of `core.mcp.called`), or an
optional field that is missing, never null (`copied_from` of `draw.board.created`). A tool
declares its events in `Tool.event_types` as
`EventType(name, version, fields, description, optional=())` and reports them with
`emitter(app, name).emit(event_type, **data)` (or `await ... .publish(...)` from the event loop);
it can only report the events it declared, each with its own name in front.

`actor` is `{kind, id, name}`, with the kind `account`, `key`, `agent`, or `system` and the name at
that time; `account`, `workspace`, and `agent` are `{id, name}`.

| Event | Version | Fields |
|---|---|---|
| `core.account.signed_in` | 1 | actor, method |
| `core.member.added` | 1 | actor, workspace, account, role |
| `core.member.role_changed` | 1 | actor, workspace, account, role_before, role |
| `core.member.removed` | 1 | actor, workspace, account, role_before |
| `core.workspace.renamed` | 1 | actor, workspace, name_before |
| `core.mcp.called` | 1 | actor, workspace_id, tool, action, target, result; optional: agent |
| `core.account.reset_link_created` | 1 | actor, account |
| `core.account.disabled` | 1 | actor, account, revoked_keys; optional: revoked_connections |
| `core.account.enabled` | 1 | actor, account |
| `core.agent.created` | 1 | actor, workspace, agent, role |
| `core.agent.updated` | 1 | actor, workspace, agent, changed |
| `core.agent.disabled` | 1 | actor, workspace, agent |
| `core.agent.instructions_changed` | 1 | actor, workspace, agent, version |
| `core.demo.set` | 1 | actor, workspace, reset_minutes, new |
| `core.demo.ended` | 1 | actor, workspace, removed_guests |
| `core.demo.seed_saved` | 1 | actor, workspace, tools |
| `core.demo.reset` | 1 | actor, workspace, tools |
| `draw.board.created` | 1 | actor, workspace_id, board; optional: copied_from |
| `draw.board.renamed` | 1 | actor, workspace_id, board, name_before |
| `draw.board.deleted` | 1 | actor, workspace_id, board |
| `draw.board.content_changed` | 1 | workspace_id, board |
| `draw.board.moved` | 1 | actor, workspace_id, board, folder, folder_before |
| `draw.folder.created` | 1 | actor, workspace_id, folder |
| `draw.folder.renamed` | 1 | actor, workspace_id, folder, name_before |
| `draw.folder.deleted` | 1 | actor, workspace_id, folder, boards |
| `draw.image.uploaded` | 1 | actor, workspace_id, board_id, image |
| `draw.suggestion.created` | 1 | actor, workspace_id, board, suggestion |
| `draw.suggestion.accepted` | 1 | actor, workspace_id, board, suggestion |
| `draw.suggestion.rejected` | 1 | actor, workspace_id, board, suggestion |
| `draw.suggestion.withdrawn` | 1 | actor, workspace_id, board, suggestion |
| `projects.project.created` | 1 | actor, workspace_id, project |
| `projects.project.updated` | 1 | actor, workspace_id, project, changed |
| `projects.project.deleted` | 1 | actor, workspace_id, project |
| `projects.report.created` | 1 | actor, workspace_id, project, context, run_id, report_id, kind |
| `projects.question.asked` | 1 | actor, workspace_id, project, context, run_id, question, options |
| `projects.question.answered` | 1 | actor, workspace_id, project, context, question |
| `projects.question.escalated` | 1 | actor, workspace_id, project, context, question |
| `projects.message.sent` | 1 | actor, workspace_id, project, context, message |
| `projects.plan.changed` | 1 | actor, workspace_id, project, change, context, tasks |
| `projects.task.moved` | 1 | actor, workspace_id, project, from_project, context |

- `method`: the name of the authentication (`password`, or that of a provider).
  `core.account.signed_in` is reported for a sign-in through the authentication only, not for the
  setup of the first account or a registration with an invitation, which start a session as well.
- `role`, `role_before`: `owner`, `editor`, or `viewer`.
- `reset_minutes` of `core.demo.set`: the interval of the reset; `new` is true when the workspace
  became the demo, false when only the interval changed. `tools` of `core.demo.seed_saved` and
  `core.demo.reset`: the names of the tools that saved or restored their part.
- `tool`, `action`, `target`, `result` of `core.mcp.called`: the tool, the MCP tool, the target as
  `{id, name}` or null, and the result as in the action log (`ok`, `denied`, `invalid`,
  `not_found`, `error`, `rate_limited`). `actor` is the access key; `agent` is there only when the
  key acted as an agent.
- `changed` of `core.agent.updated`: the names of what changed (`name`, `color`, `role`,
  `may_manage_agents`, `mcp_managed`, `enabled`); `version` of `core.agent.instructions_changed`:
  the number of the new version of the instructions, whose text is not part of the event. An agent
  that manages agents over MCP is the `actor` (kind `agent`) of these events.
- `revoked_keys`: the number of access keys revoked with the account; `revoked_connections`: the
  number of its OAuth connections revoked with it, only if there were any.
- `board`: `{id, name}`; `image`: `{id, mime_type, size, width, height}`.
  `draw.board.created` is reported for an empty board, an imported file, and a copy of a board;
  only for a copy it has `copied_from`, the ID of the board it was copied from (other boards do not
  have the field, it is not null); `draw.board.renamed` names the board with its new name and
  `name_before`, and is reported only when the name changed; `draw.board.deleted` names the board
  with the name it had. `draw.board.content_changed` says that the elements of a board changed (in
  the editor, over MCP, or by an import into it); it is reported at most once per board within 5
  seconds, after the first change, for every change in that time, so it names no actor.
- `folder`: a folder of boards, `{id, name}`. `draw.board.moved` is reported when a board goes into
  another folder; `folder` is the folder it is in now and `folder_before` the one it was in, each
  null for no folder. `draw.folder.renamed` is reported only when the name changed.
  `draw.folder.deleted` names the folder with the name it had and `boards`, the number of boards
  that were in it; they stay, in no folder.
- `suggestion` of `draw.suggestion.*`: `{id, author, counts}`, with `author` the agent or the key
  that made it (`{id, name}`) and `counts` the number of elements it creates, changes, and deletes
  (`{create, update, delete}`). `actor` is the key (or agent) for `created` and `withdrawn`, and
  the person who decided for `accepted` and `rejected`.
- `core.member.removed` is reported when an owner removes a member and when a member leaves the
  workspace; `role_before` is the role the member had.
- `core.workspace.renamed` names the workspace with its new name and `name_before`, and is reported
  only when the name changed.
- Projects: `project`, `context`, `question`, and `message` are `{id, name}` (a context is a
  mission or a task, named by its readable ID and its title); `kind` of a report is `start`, `progress`,
  `blocker`, `resume`, or `done`; `options` is the number of answers a question suggests;
  `change` names what the main session or a person changed in the plan, and `tasks` how many
  tasks moved; `changed` of `projects.project.updated` names what changed (`name`,
  `description`), and the project has its new name; `projects.project.deleted` names the project
  with the name it had.
  No event holds the text of a report, a question, an answer, or a message.

The admin log keeps `core.account.reset_link_created`, `core.account.disabled`,
`core.account.enabled`, `core.member.role_changed`, `core.member.removed`, `core.agent.created`,
`core.agent.updated`, `core.agent.disabled`, `core.agent.instructions_changed`, `core.demo.set`,
`core.demo.ended`, and `core.demo.seed_saved`.
A reset of the demo (`core.demo.reset`) goes to the server log instead: it happens every hour by
default.

## Names

- A tool has a name of lower case letters and digits, at most 40, starting with a letter, without
  an underscore, so that the prefix of one tool never begins that of another.
- Reserved, never the name of a tool: `admin`, `agent`, `alembic`, `api`, `assets`, `core`,
  `manypens`, `mcp`, `password`, `setup`, `shell`, `system`, `ws`.
- The tables of a tool start with `<name>_`, its version table is `<name>_alembic_version`, and the
  revisions of its chain follow `<name>_0001`.
- MCP tools are named `<name>_...`, with lower case letters, digits, and underscores, at most 64
  characters. Every tool with MCP tools has a frame (`Tools`); a tool whose `mcp` returns none is
  refused. MCP prompts (`server.prompt(...)`) follow the same rule for their names.
- Events are named `<name>.<words>`, with lower case letters, digits, and underscores, at most 64
  characters.
- The actors of the action log of the agents and of the admin log are `key`, `account`, and
  `system`.
