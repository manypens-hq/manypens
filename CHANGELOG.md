# Changelog

All notable changes to ManyPens are documented in this file. The format is
based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
[What is stable](docs/index.md#what-is-stable) says which interfaces a
release may change.

## 0.4.0

ManyPens comes in packages per app: `manypens-core` (the platform),
`manypens-draw` (the whiteboard), `manypens-projects` (projects, missions, and
tasks), and the suite `manypens`, which installs all three, so installing the
suite gives ManyPens as before. ManyPens Projects joins the open core under
the AGPL. Agents become members of a workspace, with a name, a role, and
instructions; access keys and connected apps act as them, and Projects works
with these agents. A search covers the boards and projects of a workspace, in
the web interface and over MCP. Boards get folders and pages, labels wrap
inside their shapes and can have a text color of their own, agents draw
flowcharts from Mermaid and can work in a suggestion mode that people accept
or reject, read links can expire and ask for a password, and an instance can
offer a demo workspace to visitors without an account. The update migrates
the database at the next start and builds the search index by itself; an
installation of 0.3 updated with pip or pipx needs one more step: see
[From 0.3 to 0.4](docs/installation.md#from-03-to-04) and
[What else the update adds](docs/installation.md#what-else-the-update-adds).

### Added

- **ManyPens Projects**, a tool for projects, missions, and tasks of people and
  agents, in the new package `manypens-projects` (AGPL-3.0-or-later). The suite
  `manypens` and the Docker image install it; next to `manypens-core` alone it
  can also be installed on its own. Coding agents start runs in the missions and
  tasks released to them, report, and ask over MCP (the tools `projects_*`);
  people answer in the dashboard under `/projects`, and a main session plans and
  answers with a manager access. Its MCP tools are described in
  [MCP](docs/mcp.md#the-tools-of-projects), its events (`projects.*`) in
  [Extending ManyPens](docs/extending.md#events). See
  [Projects](docs/projects.md).
- **Search across the workspace.** People search the boards and projects of
  the current workspace from the entry Search in the sidebar, with Ctrl+K or
  ⌘K, or with `/`; the hits come grouped by pen, and a hit opens the board at
  the element (`/draw/b/<id>?element=<id>`) or the page of the mission or
  task. Agents search with the new MCP tool `search`
  ([MCP](docs/mcp.md#search)), which finds only what their key and their
  accesses in Projects may see. Draw indexes board names, labels, and texts,
  and names the folder of the board with each hit;
  Projects indexes projects, missions, tasks, and questions with their
  answers. A pen becomes searchable through a search source
  (`Tool.search`, [Extending ManyPens](docs/extending.md#search)). The
  migration `core_0005` adds the tables of the index, which start empty; the
  index is rebuilt at the start and by `manypens migrate` when it is missing or
  out of date, and on demand with `manypens search rebuild`
  ([Operations](docs/operations.md#the-search-index)).
- New events `draw.board.content_changed` (the elements of a board changed,
  at most once per board within 5 seconds) and `projects.project.created`,
  `projects.project.updated`, and `projects.project.deleted`;
  `projects.plan.changed` is now also reported for changes people make in
  the dashboard.
- **Agents as members of a workspace.** An agent has a handle, a name, a
  color, a role (`editor` or `viewer`), and instructions whose earlier
  versions are kept. Owners and editors create and change agents in the API
  of the workspace; owners choose which agents an access key or a connected
  app may act as (named agents, or every agent a person created) and whether
  an agent may manage agents itself. A key that may act as an agent starts a
  session with `agent_start` and names it in every call with the argument
  `agent_token`; such a call works with the lower of the roles of the key and
  the agent. The token ends with the key, when the key may no longer act as
  the agent, when the agent is disabled, and after a day without a call.
  A key that may act as no agent works as before.
  [MCP](docs/mcp.md#agents) describes it.
- The MCP tools `agent_list`, `agent_start`, `agent_create`, and
  `agent_update`, on every server; an agent that may manage agents creates
  agents and changes those it may change over MCP, never itself and never
  above its own role.
- **Agents in the web interface.** The members of a workspace list people
  and agents together; owners and editors add an agent there and change it
  on its own page: name, color, role, and its instructions, with every
  earlier version and what each version changed against the one before it,
  and disable it. Owners set its two switches there and choose on the page
  of the access keys which agents a key or a connected app may act as.
- The action log names the agent a call acted as, with the key it acted
  through, and can be filtered by agent; on a board an agent appears under
  its own name, with that key and in its own color; the admin log names the
  changes of agents.
- The events `core.agent.created`, `core.agent.updated`,
  `core.agent.disabled`, and `core.agent.instructions_changed`, kept in the
  admin log, and the optional field `agent` of `core.mcp.called`.
- The migration `core_0004` adds the tables of the agents; going back
  (`manypens migrate --to core_0003`) deletes them and keeps the entries of
  the action log as entries of their keys.
- **Copy a board from the board list.** Owners and editors find Copy in the
  menu of a board; the dialog offers the name of the original with a note
  and creates the copy in the same workspace, with its elements and images.
  The REST API copies with `POST /api/boards/{id}/copy` and `{name}`, with
  the same rights and limits as the MCP tool `draw_copy_board`: the number
  of boards of the workspace and the limits of an import of the board as a
  file. The event `draw.board.created` names the original in `copied_from`.
- **Export a board from the board list.** The menu of a board exports it as
  a JSON file in the [board format](docs/data-format.md) without opening it,
  with the file name and the messages of the export in the editor. Viewers,
  who could export only in the editor so far, get a menu with Export alone.
- **Import boards by dropping files on the board list.** Owners and editors
  drop JSON files anywhere on the page of a workspace; a hint shows while
  they are dragged over it. One file opens as a new board, as with the
  Import button; several files are imported one after another, and the page
  lists how many were imported and why the others were not. Other files are
  not sent, and at the limit of boards of the workspace the rest stop.
- **Diagrams from Mermaid.** Agents write a flowchart in Mermaid and the new
  MCP tool `draw_create_mermaid` draws it on a new or an existing board:
  nodes become shapes with their labels, edges arrows bound at both ends,
  subgraphs dashed frames. ManyPens lays the diagram out itself, in ranks
  along the direction of the flowchart and on the grid of the drawing guide;
  the result is ordinary elements that people and agents edit like any
  others. Other diagram types and invalid text are refused with the line and
  the reason. The drawing guide has a section on it, and the board list
  imports `.mmd` and `.mermaid` files the same way. See
  [Supported Mermaid syntax](docs/mcp.md#supported-mermaid-syntax).
- **Folders for boards.** Owners and editors sort the boards of a workspace
  into folders, one level deep: a row above the boards shows all boards, the
  boards of one folder, or those in no folder, each with its number of
  boards. Owners and editors create folders there, rename and delete the open
  one, and move a board with Move to folder in its menu or by dragging its
  card onto a folder; viewers see the folders. A board is in at most one
  folder; deleting a folder keeps its boards, in no folder. A new board, a
  board imported with the button or by dropping files, and a copy go into the
  open folder or that of the original. Folder names follow the rule of board
  names and are unique in a workspace regardless of case; a workspace has at
  most 200 folders. The REST API lists, creates, renames, and deletes folders
  (`/api/workspaces/{id}/folders`, `/api/folders/{id}`) and moves a board with
  `PUT /api/boards/{id}/folder` and `{folderId}`; the list of boards keeps its
  fields and adds `folderId`, and the workspace lists its `folders`. The MCP
  tool `draw_list_boards` names the folder of every board and lists the
  boards of one folder (`folder`), and the new tool `draw_move_board` (editor)
  moves a board into a folder and creates the folder if it is missing. The
  new events `draw.board.moved`, `draw.folder.created`, `draw.folder.renamed`,
  and `draw.folder.deleted` report the changes. The file format
  `manypens-board/v1` is unchanged: a folder is not part of an exported board.
  The migration `draw_0003` adds the folders; going back below it deletes
  them and leaves every board in no folder.
- **Rename a workspace.** Owners rename a workspace on its members page;
  the REST API renames with `PATCH /api/workspaces/{id}` and `{name}`, with
  the rule for the name of a new workspace, and reports the new event
  `core.workspace.renamed` (`name_before`).
- `manypens migrate` prints what a migration says about the data, indented
  under the line of its chain: a migration appends such lines to
  `config.attributes[migrate.NOTES]`.
- `manypens.extensions` exports `Agent` and `ACTOR_AGENT`, and
  `allow_body(request, limit)`: a route of a tool that reads its body itself
  sets a larger limit for it than the 64 KiB of every other request.
- Draw: **a text color for labels.** A label of a shape or an arrow can have
  a color of its own, chosen in the style panel under "Text color"; without
  one it is drawn in the stroke color, as before. The server draws it the same
  way in its PNG images, and agents read and set it over MCP as `color` of the
  label (`draw_create_elements`, `draw_update_elements`, `draw_read_board`).
- Draw: **pages (tabs) on a board**, like the sheets of a spreadsheet. The bar
  at the bottom of a board shows its pages; editors add, rename, reorder,
  duplicate, and delete them, and deleting a page can be undone. Each page has
  its own elements and view; the address names the page shown (`?tab=`), and
  a read link can open at a page. Agents get the tools `draw_list_tabs`,
  `draw_create_tab`, `draw_rename_tab`, and `draw_delete_tab`, and an optional
  `tab_id` for `draw_read_board`, `draw_create_elements`,
  `draw_update_elements`, `draw_delete_elements`, `draw_create_mermaid`,
  `draw_render_png`, and `draw_create_read_link`; without it they work on the
  first page, as before. A board with several pages is exported as the new
  format version `manypens-board/v3`, a board with one page as before, and
  every earlier file still imports. Copies keep the pages, and the search finds
  the content of every page. The first page is named in the language of the
  person, or of the account of the agent's access key, that adds the second; a
  suggestion that changes several pages marks them all in the bar while it is
  previewed and names them in the list; a page created while a file with
  several pages is imported into an empty board keeps its place and the pages
  of the file keep their names. Existing boards have one page and do not change;
  no database migration. See [Operations](docs/operations.md#pages-of-a-board)
  and [Board format](docs/data-format.md#tabs).
- Draw: **read links with an expiry and a password.** An owner can give a new
  read link an expiry (1, 7, or 30 days, or a day up to a year ahead) and a
  password. An expired link acts like a revoked one, and views open through it
  end at the expiry. A link with a password asks for it before it opens; the
  password is stored as an Argon2id hash, attempts count like sign-ins, and a
  wrong password gets the same answer as a link that does not exist. The list
  of links shows the expiry, whether a link has a password, and who created
  it. Existing links keep working as before. See
  [Security](docs/security.md#read-links).
- Draw: **read links over MCP**, with the tools `draw_create_read_link`,
  `draw_list_read_links`, and `draw_revoke_read_link`, only in a workspace
  whose owners turned on **Agents may manage read links** (off by default),
  and then with the editor role. A link created this way can expire and need a
  password the server generates; both are only in the answer of the call. Each
  call is in the action log. The database migration `draw_0004` adds the
  columns and the setting. See [MCP](docs/mcp.md#read-links).
- The board format `manypens-board/v2`: `manypens-board/v1` with the text
  color of a label (`label.color`), with its schema
  `schema/manypens-board-v2.json`. Import reads both versions. An export, and
  `draw_read_board`, stay `manypens-board/v1` as long as no label has a color
  of its own; a board with one page and a label color is written as
  `manypens-board/v2`, which needs ManyPens 0.4.0 or later to be imported (a
  board with several pages is `manypens-board/v3`, see the pages above). See
  [Board format](docs/data-format.md#versions).
- **Suggestion mode for agents.** With it on, the changes agents make to a
  board over MCP (`draw_create_elements`, `draw_update_elements`,
  `draw_delete_elements`, `draw_create_mermaid`) wait as suggestions instead
  of being applied. Owners switch it for a workspace (off by default), editors
  for a single board, overriding the workspace; people in the browser are
  never affected. The editor lists the open suggestions with their agent and
  note, previews one as ghost elements, and accepts it in one step that undo
  takes back, or rejects it; a suggestion whose elements changed since is
  stale and can only be rejected. The answers say `applied` and name the
  suggestion; the write tools take an optional `note`; the new MCP tools
  `draw_list_suggestions` and `draw_withdraw_suggestion` list and withdraw an
  agent's own suggestions. Suggesting, accepting, rejecting, and withdrawing
  are events (`draw.suggestion.*`) and in the action log. The database
  migration `draw_0006` adds the tables. See
  [MCP](docs/mcp.md#suggestion-mode) and
  [Security](docs/security.md#suggestions-of-agents).
- **A demo workspace for visitors.** An administrator can mark one workspace as
  the demo (Administration → Demo workspace, off by default). Visitors then
  enter it without an account, from a button on the sign-in page or at `/demo`,
  as guests with the new role `guest`: they draw, create, rename, copy, and
  move boards, create and rename folders, and read Projects, and may do nothing
  else (no deleting, read links, members, keys, agents, settings, other
  workspaces, or MCP; uploads and imports up to 1 MB). New guests per client
  address and the requests of each guest are limited (`MP_GUEST_ENTRY_LIMIT`,
  `MP_GUEST_API_RATE_LIMIT`), and a guest session lasts
  `MP_GUEST_SESSION_HOURS`. The workspace goes back to a saved state at an
  interval (1 hour by default), boards and Projects alike; open boards reload.
  Tools take part through `Parts.demo`; setting up, ending, and saving the demo
  are in the admin log (`core.demo.*`). The database migrations `core_0006`,
  `draw_0005`, and `projects_0016` add the tables. See
  [Operations](docs/operations.md#a-demo-workspace-for-visitors) and
  [Security](docs/security.md#guests-of-the-demo-workspace).

### Changed

- **ManyPens comes in parts.** The package `manypens` holds no files of its
  own any more: it installs `manypens-core` (the platform and the extra
  `postgres`), `manypens-draw` (the whiteboard), and `manypens-projects`
  (Projects), all in its own version, and the command `manypens`, which
  `manypens-core` brings as well.
  `pip install manypens`, `pipx install manypens`, and
  `uv tool install manypens` install the same as before. Each package
  carries its own license files and third-party notices. The Docker image
  installs the wheels of all four. Removing only the suite from an
  environment removes the command `manypens` as well, and removing only
  `manypens-core` removes the platform:
  [Removing a part](docs/installation.md#removing-a-part) says how each comes
  back.
- **Updating from 0.3 needs one more step with pip.** An installation of 0.3
  updated with `pip install --upgrade manypens` loses its files; remove the old
  version first (`pip uninstall --yes manypens`) or use a new virtual
  environment. With pipx, update with `pipx reinstall manypens`; uv
  (`uv tool upgrade manypens`, `uv pip`) needs nothing more, and an installation
  with Docker is updated as before, with the new image. Going back from 0.4 to
  0.3 needs a new virtual environment and a backup made before the update.
  [From 0.3 to 0.4](docs/installation.md#from-03-to-04) has the commands, and
  the repair of an installation already updated. The update adds the tables
  of the agents and no agent: access keys and connected apps work as before
  until an owner lets them act as one.
- **Version 2 of the tool interface.** Tools are built for
  `TOOL_INTERFACE = 2` (also `export const toolInterface = 2` of a web
  interface); a tool for version 1 is refused. What changed for a tool: the
  key of an MCP call has `agent`, `agents_all`, and `key_role`, and `role` is
  that of the call; the platform adds the argument `agent_token` to every MCP
  tool, and a tool may not declare it; `agent_gone` of the events of a tool
  takes the ID of the agent as a second argument (None: every agent of the
  key and the key itself); a migration of a tool can name the revision of
  the platform it needs (`requires_core`). The server instructions start with
  those of the agent tools. Draw and Projects are built for version 2.
  [Extending ManyPens](docs/extending.md) has the details.
- **Projects works with agents.** An owner admits agents of the workspace to
  a project, not keys (the page Access is now Agents, which names the keys
  that act as each agent and warns when none may); an agent has one active
  access per project. Every Projects tool needs an agent: a session calls
  `agent_start` before `projects_start` and gives `agent_token` in every
  call. The start prompt names the agent of the chosen worker access, and a
  `run_token` works only while its key acts as the agent of its run.
  Releases and runs stay with their access; the history names agents. The
  REST API admits an access with `{agentId, role}`; an access has `agent`,
  and `keyId` only when it was made for a key.
- **An earlier installation of Projects** keeps its database: `manypens migrate`
  (or `manypens serve`) migrates it further from its revision. The migration
  `projects_0015` gives its accesses an agent: one agent per label and role
  of a workspace (or an agent made before with that handle or name), every
  key of those accesses may act as it, and of several active accesses of one
  agent to a project the oldest stays. `manypens migrate` names the agents
  and every access that ended. From then on such a key calls `agent_start`
  first and gives `agent_token` in every call, also to the tools of Draw.
  Going back gives each access a key again.
  [Accesses move to agents](docs/projects.md#accesses-move-to-agents-projects_0015)
  describes each rule.
- Projects accepts a long task description (up to 20,000 characters) that an
  earlier installation could refuse with 413 `body_too_large`, when many of
  its characters take several bytes in JSON: the routes with long texts read
  their body themselves, after the session and the CSRF token are checked,
  with a limit of their own that holds the longest texts their fields allow.
  The focus ring of the checkboxes in the backlog is drawn in Firefox as well.
- Draw: **labels wrap inside their shape.** The label of a rectangle, an
  ellipse, or a diamond wraps at spaces to the inside of its shape (in an
  ellipse and a diamond the more lines, the narrower each, so that they stay
  inside the outline), a word wider than that between its characters, in the
  editor, in its SVG and PNG export, and in the PNG images of the server
  alike; its own line breaks stay, and the stored text does not change. Boards
  with long labels look different: their lines no longer run over the edge of
  the shape. When a person finishes editing a label that needs more height
  than its shape has, the shape grows downward and the arrows bound to it
  follow; drawing alone never changes a shape, and shapes of agents keep the
  size given. Arrow labels and text elements do not wrap. The drawing guide
  for agents tells them how to size a shape for its label.

### Fixed

- Draw: the selection box keeps its start on the board while the view
  scrolls during a drag selection, instead of moving with the screen.
- Draw: the name of a pointer is readable in every participant color; its
  text, like the initials of a participant, is black or white, whichever
  contrasts more with the color.
- The drawing of the sign-in pages names its pointers in the language of the
  page.
- A form dialog keeps the focus after a refused submit: on the field with
  the error, otherwise on the submit button, so that Escape still closes it.
- The shell has a "Skip to content" link that leads past the sidebar.
- The pages of access keys, of the action log of an agent, and of connected
  apps, and the lists of the admin area show loading placeholders while
  they load.
- Pages that cannot be shown (no access, a failed load) say so in their
  heading, in the shell, the admin area, Draw, and Projects.
- Projects: the backlog shows the source ID of a task on a phone, below its
  title, where the column of its own does not fit.
- The admin list of workspaces counts the items of every tool ("Draw 3 ·
  Projects 1") instead of boards alone; the old count fields stay. The texts
  Copy and Copied are shared by the shell and Draw.
- The sidebar takes the form for the width of the window also when the
  window is resized or turned while the page loads; before, it could keep the
  form of the old width until the width changed again.
- Draw: a large change (an import) whose request the server cancels while it
  stops, and that then ends with an error, no longer leaves "Task exception
  was never retrieved" in the log.
- Demo: a guest who looks around at a normal pace is no longer held back by
  the rate limit (`MP_GUEST_API_RATE_LIMIT` now defaults to 300 per minute,
  like members), and the message on too many requests no longer speaks of
  attempts.
- Demo: "Set up as demo" and "Reset now" ask first, like "End the demo";
  setting up names that the workspace becomes open to everyone without an
  account.
- Demo: `/demo` without a demo says that the installation offers none
  instead of leading to the sign-in page, and a guest whose demo ended comes
  there too.
- MCP: a call with an argument the tool does not have is refused with the
  arguments the tool takes, and changes nothing; before, the argument was
  ignored (for example `pr` on `projects_report`, or `goal` on
  `projects_create_mission`, whose goal is `description`). Numbers that a
  tool takes as numbers (the `limit` of `search`, the position of a Mermaid
  diagram, the area and scale of `draw_render_png`, the days of a read link)
  no longer take a number written as a string.
- MCP: refusals say why and what to do: a refused role names the agent, its
  role, and the role of the connection; a disabled agent or one the key may
  not act as names who turns it on or allows it; a refused tab change says
  that the tab was not created, renamed, or deleted; a read link names the
  editor role it needs. A call of an ended run says why the run ended (the
  context is done, its release was withdrawn, the access ended, or a person
  ended it), and `projects_start` says so for a context that is done.
- The MCP tool `search` refuses a `kind` that the searched tools do not
  have, with the kinds they have, instead of finding nothing.
- Projects: closing a mission or task with open questions names them in the
  answer of `projects_set_state` (`openQuestions`); they stay answerable,
  and no longer go to people while the context is done. In the dashboard,
  Mark as done asks first when open tasks, active runs, or open questions
  are left, and names them.
- Projects: an answer to a question someone answered first is not lost: the
  page names the first answer and keeps the typed text to copy.
- Projects: long words in suggestions, goals, and descriptions wrap inside
  their cards instead of widening the page.
- Projects: Create task says which task it created and that it is in the
  backlog, with a link; the text fields of descriptions and goals count
  their characters up to their limit, and a text that is too long names its
  field and the limit; Remove from mission is active only where a selected
  task is in a mission.
- Projects: questions show their Markdown rendered, as goals and
  descriptions do, and search hits show texts without the marks of
  Markdown (the index is rebuilt at the next start).
- The search clears the hits of an earlier query when a search fails, and
  names the workspace in German with the word the rest of the interface
  uses.
- The action log names the agent that made a suggestion a person accepted
  or rejected.
- Draw: a label in a small ellipse or diamond keeps an input wide enough to
  type in, and the shape grows only as tall as the wrapped label needs.
- Draw: a page that someone else deletes is named in a notice, and text still
  being typed on it is dropped instead of landing on the first page. Undo and
  redo that change a page not shown name that page.
- Names over the limit (workspaces, boards, folders, pages) say that they are
  too long instead of asking for a name. After renaming a page with Enter or
  Escape the focus is back on its tab; long page names end with an ellipsis.
- Draw: a board opened right after its import shows its content instead of an
  empty spot under the bars.
- Draw: the folder bar wraps, so a new folder and its menu stay in sight; the
  folder buttons fit on a phone.
- Draw: on a phone the toolbar and the page bar fade at an edge where more
  follows.
- Draw: revoking a read link asks first.
- The limit of requests names the wait in minutes when it is a minute or
  longer.
- Draw: the style panel labels its color rows when it shows a text color row.
- Draw: exported PNG files are named after what they hold (transparent,
  selection); guests and viewers see "Live" instead of "Saved".
- Draw: errors in a Mermaid import are shown in the language of the page.
- Draw: the selected card of a suggestion stays readable; the text of a
  suggestion counts its changes without a wrong plural, and viewers are told
  that editors or owners accept or reject it.
- The search dialog on a phone has a close button.
- Text fields show a blue focus ring instead of the red one, so the email
  field on the sign-in page no longer looks like an error.
- Restoring a backup moves the old data directory out of the way first
  (docs): copied over it, a write-ahead log left by a crash was applied to
  the restored database.
- `manypens migrate` and `manypens serve` stop with one line and exit code 2
  instead of a traceback when PostgreSQL refuses the user the tables (tables
  of another role after a restore); the docs restore a dump with
  `--role=manypens` and name the user and host for the dump.
- The Docker image runs `search rebuild` as a command of `manypens`, and
  `manypens init` there names no `manypens serve` to run but the address the
  container is published at.
- The warning about the mode of `manypens.toml` names what the file holds:
  the secret of the installation and maybe passwords.
- The lines of a rebuild of the search index say "1 entry".
- Disabling an account asks first and names what ends with it; a
  confirmation dialog keeps the focus after a failed step, so that Escape
  still closes it; the error of "Add member" leads an administrator to the
  invitations; the setup page names the length of the password up front.
- Docs: `--pre` while 0.4.0 is a release candidate, the first steps after
  the setup, current output of `manypens init` and of an update, the warning
  of the Docker example, a Docker restore with an empty volume, the way back
  from 0.4 to 0.3, where the ID of a workspace is, and the first steps with
  agents over MCP.

### Security

- Mermaid diagrams are parsed in linear time also when a `@{`, a backtick,
  or an `accDescr {` stays open, and a label far over the limit is refused
  before any pattern reads it.
- Demo: a guest no longer holds the import slots of the members; guests
  share slots of their own.
- Suggestions: open suggestions are limited per board (50) and per access
  key (200), set through the quota policy (`draw.open_suggestions_per_board`,
  `draw.open_suggestions_per_key`); decided suggestions are removed after 30
  days.
- Guests of the demo can neither list nor decide suggestions nor switch the
  suggestion mode of a board, also not through the API.
- Signing out ends the realtime connections of that session, and the
  connections of guests that the cleanup removes end with them.
- A managing agent can no longer enable an agent that is disabled; only a
  person enables it again, in the web interface. Agents create at most 50
  agents per workspace (`core.agents_by_agents` in the quota policy).
- An MCP argument that is not an ID where an ID is expected is no longer
  quoted in the message or in the action log.
- Guests of the demo no longer see the names and IDs of the access keys and
  agent sessions of runs in Projects.
- The access log no longer shows the words of a search.

### Internal

- The repository is a uv workspace with the packages under `packages/`
  (`core`, `draw`, `projects`, and the suite). Each package builds with its
  own build hook, and the build of the web client takes the part of the package
  (`build.mjs --part`). `scripts/build_version.py` writes the version and the
  exact pins between the packages into every `pyproject.toml`; the workflow
  Packages builds the wheels and the source distributions of all packages
  with one `SHA256SUMS`.
- A release uploads one package at a time: `uv publish` does not keep the
  order of the files of one call, and the suite could reach the index before
  the packages it requires. After the dry run of all files,
  [Development](docs/development.md#a-release) uploads the wheel and the
  source distribution of one package per call, core first, the suite last,
  each only after the one before succeeded; `scripts/check_upload.py` then
  checks on the index that every file is there in that order.
- The checks run per package: the content of every wheel and source
  distribution (`scripts/check_package.py`), the licenses and the generated
  notices, and a test that each package declares what its code imports.
- The installation test installs the platform alone, the platform with Draw,
  the platform with Projects, and the suite; a new test in every run of CI
  updates an installation of 0.3.0 the ways the guide describes, with pip, uv,
  `uv tool`, and pipx (`scripts/upgrade_test.py`), and the check of the image
  checks the version of every package and that Draw and Projects are loaded.
- The sources of every package are formatted with `ruff format` at 100
  characters per line and held to the strict lint rules and to the security
  rules of ruff; small fixes of style without a change of behaviour.
- The browser tests run in six groups instead of five, and the Python tests
  in seven instead of six, balanced on measured times, so that no job comes
  close to its time limit.

## 0.3.0 - 2026-12-17

A new shell with a sidebar and pages of their own for each workspace, the
sidebar also beside every board, boards as cards with previews, boards that
work with fingers and pens, pages that fit narrow, low, and touch screens, one
kind of choice on every page, PNG images of the server with color emoji and
Chinese, Japanese, and Korean text, a sturdier core, and a test script that
runs every section and names those that fail.
The optional fields of a tool interface, the events for a removed member and
a deleted board, and `manypens migrate --to` are stable from this release on,
like the other interfaces under [What is stable](docs/index.md#what-is-stable).

### Added

- **Fingers and pens on the board.** On a touch screen a board opens with
  the hand, so a finger moves the view; after drawing, the new element stays
  selected until it is let go, and then the hand returns. Two fingers pan
  and zoom the board around the point between them; a second finger drops
  what the first one began. A touch that the system cancels changes nothing,
  and a pinch or a double tap on the bars no longer zooms the page. Handles
  reach further for a finger or a pen than for the mouse, and a finger that
  drifts a little while tapping still taps. While a pen writes, and for a
  moment after, a single finger is taken for the resting hand and draws
  nothing. A line or an arrow drawn point by point with a finger or a pen
  shows itself between the taps and ends with a tap on its last point. On a
  phone the style panel folds into one button, a phone held across gets the
  small layout, buttons and menu entries are at least 44 px for a finger,
  menus stay inside the window, and the text being edited stays visible
  above the on-screen keyboard. With a coarse pointer the grips of the tool
  bar, the view controls, and the participants are 44 px each way, so a
  finger on a tablet takes a bar along at once; the stroke in them keeps its
  size, and with a mouse nothing changes.
- **Events for a removed member and a deleted board.** `core.member.removed`
  (actor, workspace, account, role_before) is reported when an owner
  removes a member or a member leaves a workspace, and the admin log keeps
  it. `draw.board.deleted` (actor, workspace_id, board) is reported when a
  board is deleted. See [docs/extending.md](docs/extending.md).
- **`smtp_timeout_seconds`** (`MP_SMTP_TIMEOUT_SECONDS`, 10 by default, 1
  to 120) is the time one mail may take in all. An invitation whose mail
  server does not answer ends with 502 `mail_failed` after that time; before,
  each step of the mail could wait 20 seconds and held a thread of the
  server that long.
- **`missedEntries` in `GET /api/admin/actions`** (`count`, `lastAt`): the
  admin log tries an entry it cannot write once more, and counts the events
  whose entry is missing since the start. See
  [docs/operations.md](docs/operations.md).
- **Board previews.** `GET /api/boards/{id}/preview` answers members of the
  workspace with a small PNG of the board (at most 480 × 270 pixels), or says
  why there is none: `drawing`, `empty`, or `too_large`. A board is drawn
  again once it has been quiet for 30 seconds; until then the older picture
  is served as outdated. Previews are drawn one at a time in a worker process
  of their own with a limit of 30 seconds, apart from the PNGs of agents.
  Read links get none.
- **Boards as cards.** The page of a workspace shows its boards as cards with
  a preview and the time of the last change, sorted by it, or as a compact
  list; name and newest first are the other orders, and the browser keeps the
  choice. Until a preview is drawn, the card says why there is none. Creating
  and renaming a board happen in a dialog, and deleting one asks first; both
  are in the "···" menu of the board.
- **Shared parts for tools.** `@manypens/shell` exports `Dialog` (the focus
  stays inside, Escape and Cancel close it, the focus returns to its button;
  optionally not dismissible), `ConfirmDialog` (Cancel first, a red button
  for a step that cannot be undone), `Menu` for "···" buttons, `Tabs` for
  views with an address each, `Avatar` (people round, agents square, each
  named with its kind), and `Select` for the choice of one value (a button
  with the chosen value and a chevron, a list in the look of the menus with a
  check mark at the chosen entry, in the light and the dark scheme, usable
  with the keyboard and by finger), with more icons. See
  [docs/extending.md](docs/extending.md).
- **Optional fields of a tool interface.** `Interface.icon` names an icon of
  the shell, and `Interface.count_path` an API path with `{workspace}` that
  answers `{"count": n}`. `GET /api/tools` lists them as `icon` and
  `countPath` only for a tool that names them. `Interface.order` is the place
  of the tool in the navigation: tools with a lower number come first, tools
  without one after them, and tools of the same place by name.
  `GET /api/tools` lists them in this order, and the start page leads to the
  first tool. ManyPens Draw has the place 10, so a tool that names no place
  or a higher one follows it. The tool interface stays at version 1. See
  [docs/extending.md](docs/extending.md).
- **`rail` in the layout of a tool page.** A page with `{full: true, rail:
  true}` fills the window beside the sidebar, in the form it has on every
  page: from 1280 px the column or the rail as chosen, from 720 px the rail,
  which unfolds over the page; below 720 px `context.openSidebar` opens the
  sidebar as a drawer from a button of the page. See
  [docs/extending.md](docs/extending.md).
- **`manypens migrate --to REVISION`** takes one chain of migrations
  (`--chain core`, `draw`, or an extension) to a given revision, also back
  to an earlier one or to `base`. Going back lists what each downgrade
  deletes, asks for the name of the chain (`--yes` for scripts), and is
  refused when data would be lost (`--discard` accepts that) or a migration
  does not say what it deletes. Migrations declare that with
  `downgrade_loses(connection)`. See
  [docs/operations.md](docs/operations.md#going-back-to-an-earlier-version).

### Changed

- **Migration `core_0003`** adds the column `by_admin` to `password_resets`,
  which marks the reset links an administrator created. Existing links
  count as links of a request. An older version does not open the database
  afterward.
- **Placeholders in secrets** are an angle-bracket value (`<secret>`) or a
  form of `change-me`, in any case; two further words no longer count.
- **The paths of the server stay with the server.** A tool that puts a
  route under `/oauth`, `/api/oauth`, or `/.well-known` no longer starts,
  however it adds the route: inside a mount, as files of `frontend()`, or
  directly on the application while it starts.
- **Prompts count against the limit of a key.** A request for an MCP
  prompt counts against the calls per access key like a tool call; above
  the limit it gets an error with the time to wait.
- **Diamonds in the drawing guide.** The guide of `draw_get_guide` and of
  the prompt makes a diamond about 0.8 × the font size per character plus
  40 wide instead of 1.2 ×, closer to what its label needs; the example
  draws "Paid?" in a diamond of 120 × 120.
- **Less work per row and per entry.** The lists of access keys and read
  links load the accounts that created them with one query, however many
  rows they have, and the number of valid keys of an account is counted in
  the database. A new presence entry of a board is counted against its
  limits without going through all entries, and the check of an update with
  many entries of several values no longer grows with their square.
- **Events reach the configured receivers outside the request.** A delivery
  thread hands them on in order, from a queue of 10,000 (above that they are
  dropped with a warning); a slow or failing receiver no longer holds up a
  request. At a stop the thread gets 5 seconds at most for what is left. The
  admin log still writes in the request. See
  [docs/extending.md](docs/extending.md).
- **The lists of members and of accounts** for owners and administrators
  load the members and count the access keys and connections with a fixed
  number of queries, however many rows they have. A connection that leaves a
  board removes its presence entry without going through the others.
- **`scripts/test.sh` runs every section** and names every section that
  failed at the end, instead of stopping at the first failure. The sections
  that open a browser first check that the browsers of the locked Playwright
  version are installed (`scripts/check_browsers.py`). The end of the log
  names the Python version of the run.
- **The installation test ends after 9 minutes in all**
  (`scripts/install_test.py --time-limit`), with a message that names the
  step, and cleans up, before its job in the continuous integration is
  cancelled.
- **Migration `draw_0002`** adds the table `draw_board_previews`, one
  preview per board, deleted with its board. An older version does not open
  the database afterward.
- **Colors and type.** The page is a step darker than the cards, columns a
  step darker still, and muted text reaches 4.5:1 on all of them in both
  schemes. Identifiers, key prefixes, times, and counts use Geist Mono
  (OFL-1.1), which the server sends like the other fonts.
- **Sidebar instead of the top bar.** The tools with their icon and count,
  the workspace switcher with the role, the pages of the workspace by role,
  settings, administration, and the account sit in a sidebar of 240 px that
  folds to a rail of 64 px, unfolds over the page in medium windows, and is
  a drawer below a top bar on phones. The browser remembers the workspace
  and the folded rail; switching the workspace stays in the same tool. The
  names of the folded rail appear beside its icons, and while the drawer is
  open on a phone, its top bar is out of reach like the page. A notice that
  signing out failed can be closed and goes away on another page.
- **The sidebar on a board.** A board lies beside the sidebar like every
  other page: from 1280 px the column or the rail as chosen, with the
  drawing kept in place when the sidebar folds or unfolds; from 720 px the
  rail, which unfolds over the board without moving it and closes with
  Escape, a click next to it, or a link. Below 720 px a button in the head
  of the board opens it as a drawer. Read links still show no sidebar. Head,
  tools, and participants have one height (44 px, 52 px for a finger) and
  one top edge, and the saved state sits in the island of the participants;
  where the row is tight, the head shows only the arrow back and the read
  links only their icon.
- **The head of a board** is the first island in the editor: the way back to
  the workspace, the name, and the menus, at the top left. Saved layouts whose
  panels lay there move below it. On a phone, below 720 px or held across, the
  menus File, Edit, Arrange, and Help fold into one "···" button at the end of
  the head, each under its own name in its list; for a viewer the role moves
  from the head to the top of that list. The name of the board keeps the room
  the buttons leave, at least 6rem on a phone of 320 px, ends in an ellipsis,
  and shows in full on hover or on a tap.
- **For extension authors:** the shell no longer has a top bar. `head` in
  the layout of a tool and `context.head` stay, but the slot is always
  `null`; a tool's entry in the sidebar leads to `<path>/w/<id>` once a
  workspace is known. See [docs/extending.md](docs/extending.md).
- **Workspace pages of their own.** Members, access keys, and the action
  log of the agents are pages of the shell at `/w/<id>/members`, `/keys`,
  and `/log`. Adding a member, creating a key, inviting someone, and
  creating a workspace open as dialogs; removing a member, revoking a key,
  and disabling an account ask first. Sign-in shows the mark and the host,
  and settings and administration use cards and tables. The admin log says
  when entries could not be written (`missedEntries`). A workspace page that
  cannot be loaded offers to try again, as the pages of Draw do, and its
  message is as narrow a card as theirs.
- **Narrow, low, and touch screens.** The action of a page head moves below
  the title instead of lying over it; the pages do not scroll sideways at
  320 px; the menus of the board head and of the file menu stay inside the
  window also on a tablet held upright; the sidebar scrolls in a low window
  instead of pressing its parts together; the list of accounts in the
  administration keeps its columns on a wide screen, with its actions inside
  the card, and shows each account as a block of its own below 1180 px,
  instead of leaving the address a letter per line. On a touch screen every
  control of the shell and its pages is at least 44 px.
  The head of a long dialog stays while its body scrolls, the fields and
  buttons in the body keep their height, scrollbars are thin and follow the
  theme, and "All workspaces" in the workspace switcher has the colors of
  the other entries.
- **One kind of choice on every page.** The order of the boards, the role
  of a member and of a new key, the filters of the action log, the language
  in the settings, and the workspace and role on the consent page of an app
  no longer open the list of the browser but the list of the shell, the
  same as the workspace switcher and the menus of a board. The arrow keys,
  Home, End, typing the first letters, Enter, and Space choose; Escape
  closes only the list, also in a dialog; the list stays inside the window.
- **PNG images of the server** draw emoji in color (Noto Color Emoji instead
  of the one-color Noto Emoji; the package grows by about 3 MB) and Chinese,
  Japanese, and Korean text with a font of the system, if it has one
  (`fonts-noto-cjk` on Debian and Ubuntu). Text is measured with HarfBuzz
  (new dependency `uharfbuzz`).

### Fixed

- **The dialog of the read links of a board** takes the focus when it
  opens, keeps it, closes with Escape or its button at the bottom, and gives
  the focus back to its button; its content scrolls when it is taller than
  the window.
- **The overview of the keyboard shortcuts** fits a phone, names each row by
  its area without empty headers, and its list can be scrolled with the keys.
- **When the session or the tools cannot be loaded**, the shell shows the
  reason as a card with a button that loads the page again, instead of a red
  line on an empty page. The message of a page that is not found or cannot
  be loaded is its heading.
- **The menus in the head of a board** are a group of buttons for screen
  readers, not a menu bar.
- **Adding a member twice at the same time** answers 409 `already_member` to
  the request that comes second, instead of 500. The membership of the first
  request stands, with its role.
- **`/api` itself is a path of the API.** `GET`, `HEAD`, `POST`, `PUT`,
  `PATCH`, and `DELETE` on `/api` and `/api/` answer 404 `not_found` as JSON,
  like any other path the API does not know: `GET` and `HEAD` got the page of
  the web client before, the others 405.
- **HEAD on OAuth and the well-known paths answers like GET, without the
  body.** A HEAD request to a path under `/oauth/` or `/.well-known/` got the
  page of the web client (200), also where GET gets the metadata of OAuth, an
  error of the authorization endpoint, 404, or 405. Now it gets the status and
  the headers of GET, and does what GET does there: a HEAD request with the
  parameters of an authorization starts one, like GET.
- **The page to return to after signing in** is never a path with a control
  character or white space. The web client kept such a path, for example one
  with a tab after the first slash, which the browser's URL parser would have
  read as the address of another host; the browser itself refused to go
  there.
- **An invitation whose mail is stopped when the server stops** puts the
  earlier invitations for the address back reliably. The request is
  cancelled while its mail still waits, and the end of the cancelled request
  could close its database session while the invitations were being put
  back; the address then had no open invitation at all. They are now put back
  in a session of their own.
- **A number that is not finite in a change of an agent** (NaN, infinity, or
  an integer too large for a float) is refused with the place of the number
  and the same message, "numbers must be finite"; NaN and infinity were
  named only by the place of the element before.
- **The sign-in page and the server agree on how people sign in.** Both go
  by the setting `auth`; the page used the name the authentication gave
  itself, so an extension with an empty or another name could get a
  password form that the server refused with 409.
- **A reset link no longer outlives a switch of the authentication.** With
  another authentication than the password every open reset link is removed
  at the start and then regularly, so that a link from before the switch is
  not valid again after a switch back to the password.
- **A request for a reset link no longer takes the link of an
  administrator.** Without an SMTP server, a request "Forgot your password?"
  replaced the link an administrator had created and passed on. Now it
  replaces only the links of requests, and only those created before it: the
  work of a request runs a few seconds later and no longer replaces a link
  created in between, by an administrator or by a later request.
- **A key valid lately no longer waits in the queue of a throttled
  address.** When an address that many agents share was throttled during a
  flood of wrong keys from many addresses, its valid keys waited for the few
  lookups that run at a time (`invalid_key_lookups`), and for the wrong keys
  of the address itself. A key that was valid within the last 10 minutes is
  now looked up at once; it is still looked up, so a revoked key is refused.
- **The package carries the manifest of the build of its web interface**
  (`.vite/manifest.json`), and the check before an upload accepts exactly the
  files it lists, by their whole names. The description on the package index
  also gets absolute links where the README writes the target on the next
  line, in angle brackets, or in an attribute without quotes.
- **Images no board shows any more are removed**, with their files, once
  their last board is deleted, by itself or with its workspace. So are files
  in `images/` without an image and unfinished `*.tmp` files once they are
  an hour old, which an import or upload cut off before its commit, or a
  crash, left behind. Before, they stayed for good. A removal still running
  when the application stops is waited for, up to 0.3 s, before the
  database pool is closed.
- **An import as a new board that fails leaves no board.** The board is
  created in the transaction that stores the elements and images of the
  import, not before it.
- **An import whose request is cut off by a stop of the server** answers
  503 only if it stores nothing. One that was committing already is stored
  and gets its normal answer; before, it answered 503 and was stored, and a
  client that tried again got every element twice.
- **An import as a new board refuses a name longer than 100 characters**
  (422 at `$.name`) instead of shortening it. The format allows 200, a board
  name 100.
- **The stop of the application no longer leaves a connection to the
  database open behind it.** A removal of ended data that was still running
  when the application stopped put its connection back after the pool was
  closed, and it stayed open until the process ended. The stop now waits up
  to 0.3 s for it, and no further removal starts.
- **One cookie for read links instead of one per board.** Every link a
  guest opened set a cookie of its own, so the cookie header grew with every
  link until a server or proxy refused the requests. One cookie now holds the
  links a browser opened last, at most 20, one per board. A view whose link
  dropped out of the cookie (for example after links were opened in other
  tabs at the same time) opens its link again and stays live.
- **Opening a very large board holds up the live updates of others less.**
  The whole board is built once for everyone who opens it, and
  `manypens serve` sends it in parts, so that compressing it no longer holds
  the server: with 50,000 elements and four people opening the board at
  once, the updates of others are delayed by up to about 0.7 s instead of
  1.8 s. A connection that stops reading while such a message goes out is
  ended once 16 MB wait for it, instead of keeping every update in memory.
  Changes made after the whole board was built follow it as updates instead
  of building it anew for every change, which brings the delay down to up to
  about 0.5 s, and the opening right after a board is loaded no longer
  builds it at all.
- **Long freehand strokes and copies of large boards are checked faster.**
  A freehand stroke of 20,000 points is stored in about 0.15 s instead of 7 s,
  and a copy checks each element once: a copy of a board at the element
  limit takes well under half the time it took, far from the 180 s an agent
  call may take.
- **Exporting a large board no longer holds up the server.** The board is
  read and checked in a worker process; one nobody has open is no longer
  loaded for it. An export that takes longer than 180 s there answers 503
  `export_timeout`.
- **Lifespans of one application that overlap** each run a session manager
  of the MCP SDK of their own; two that started at the same time could take
  the same one, and the second failed to start. When the inner of two nested
  lifespans ends, `/mcp` is served by the outer one again.
- **A body that a route does not read** is no longer read after the answer
  has begun: the server answers with `Connection: close` and closes the
  connection, instead of taking in the rest of a large or endless body.
- **Ctrl+C again while the server stops** ends it with exit code 0 also when
  it had no work, instead of -2, and no longer with a traceback when it is
  pressed again and again. The line in the log for a further Ctrl+C was
  written from within the handler of the signal; when the signal came in
  while another line was being written, the two writes ran into each other.
  The event loop writes that line now.
- **A PostgreSQL database whose encoding is not UTF8** is refused by `init`,
  `migrate`, and `serve` with a message and exit code 2. SQL_ASCII ended with
  a traceback, LATIN1 with errors 500 once a text did not fit.
- **The fields of an element in a JSON export** come in a fixed order: two
  exports of an unchanged board are the same, byte for byte.
- **Colors in upper case from other clients.** A board element whose color
  another client stored in upper case (such as `#0B7285`) is no longer left
  out of the export, of `draw_read_board`, and of the PNG images: it keeps
  its color, written in lower case. A value that is no color at all falls
  back to the default color, as in the editor.
- **`manypens init | head -3`** finishes its work and ends without a
  traceback when the reader closes the output. Its hint to the setup names
  the configured port, and that `serve --host` or `--port` changes the
  address.
- **Emoji sequences in PNG images of the server** (families and other
  sequences joined with ZWJ, skin tones, flags, keycaps) are drawn as emoji
  within other text, no longer as empty boxes together with the other
  characters of the line.
- **The width of text in PNG images of the server** no longer depends on
  the system library FriBiDi: the white area behind an arrow label fits the
  label also where Pillow finds no FriBiDi (macOS on Apple silicon, slim
  containers). Lines that mix text from right to left (Hebrew, Arabic) with
  other scripts or emoji are ordered as in the browser.
- **The white area behind the label of an arrow** fits the label in
  Chromium to a fraction of a pixel, as on the server and in Firefox;
  Chromium rounded the width of every character before.
- **Rendering a PNG** checks `scale` before anything else and refuses `true`
  and `false`; a missing font of ManyPens is logged as a warning instead of
  silently drawing boxes.
- **The hand-drawn shapes of a PNG** take their randomness from the element
  alone, never from a source shared by the whole module, so renderings in
  several threads at once draw the same shapes.
- **Presence limits** count each connection once under its own account or
  read link: a client ID that one connection removed and a connection of
  another account took again left a count behind, so the first account
  reached its limit of pointers earlier.
- **Events at the end of the application**: an event reported while the end
  waited for the others was neither delivered nor counted; it is counted
  now, and the warning says at most how many events were not delivered.
- **`/mcp` while no lifespan runs** answers 503 with `Retry-After` instead
  of failing in a session manager that has stopped; the next start takes a
  new one.
- **Images on Windows** are written in binary mode (`os.O_BINARY`), byte for
  byte.
- **The warning about an open data directory** quotes the path in the
  `chmod` command it proposes, so that a path with spaces can be copied.
- **`manypens init` below a directory it may not enter** ends with a message
  and exit code 2 instead of a traceback. The installation guide names the
  mode (0700) of the parents of the data directory that `init` creates.

### Security

- **Invalid arguments of an MCP tool** are no longer quoted in the message to
  the agent or in the action log: the message names each field, what its
  value must be, and only what kind of value was given, for example "scale
  must be at most 4 (got a number)" or "ids must be a list (got a string of
  40 characters)". A value given in the wrong field may be a secret, and
  the owners of the workspace read the action log. A key of an object that
  takes any keys is shown as `[…]` in the path of the field. The text of a
  check of its own, the text of the MCP SDK when the server cannot check the
  arguments itself, and an error of the protocol are passed on without the
  texts and numbers of the call; only values shorter than four characters
  may stay, as they are no secrets and taking them out would break the
  text.
- **The checks of the board tools** no longer quote the values of a call
  either: a point, a value that does not fit the board format, an unknown
  field, an element id that is not in the board, or the type of an image is
  named by its place, the rule, and the kind of value given, in the message
  to the agent and in the action log.
- **An import no longer outlives a permission removed while it is stored.**
  On PostgreSQL a role lowered to viewer, a membership ended, or an account
  disabled between the last check of an import and its commit was not seen,
  and the import was stored. The check now holds what it read until the
  commit, and the change waits for it.
- **Guests of a read link share one limit per address for the whole
  board.** Every new connection got the whole board at once, so a guest
  could have it computed and sent again and again by opening new
  connections. The answers to the guests of one client address now draw on
  one allowance: 64 MB at once, then 512 KB a second on average. Further
  answers wait in turn, and a guest who would wait longer than a minute is
  closed with 1013 "try again later". See
  [docs/security.md](docs/security.md#known-limits).
- **An ended session no longer counts for the API limit of its account.**
  Signing out, disabling an account, and a password reset forget the
  sessions at once; before, requests with the cookie counted for 30 more
  seconds. A full table of sessions pushes out the one used longest ago
  instead of emptying itself.
- **Ended sessions, revoked access keys, and revoked read links are
  forgotten after an hour.** The realtime channel kept each of them until
  the server stopped.

### Internal

- The brand files have one source: the logos, icons, and manifest in
  `web/public` and the colors in `web/src/brand.css`; a test checks that
  they use the same colors. The former copies under `brand/` are gone.
- The bundle of a tool reads from the shell only the names it uses.
- `npm run dev` in `web/` passes requests on to the application on
  `MP_DEV_PORT`, and a browser test opens a board through it.
- The reference image takes the area behind the label of an arrow from the
  server.
- The picture of a board at the top of the README shows the sidebar and the
  head of a board. A browser test makes it, and checks that the picture in
  the repository has its size; see [docs/development.md](docs/development.md).
- The browser tests that share one instance across a module spread their
  pages over more accounts, so each account stays well below the limit of
  300 API requests a minute, also with Chromium and Firefox on the same
  instance. In the tests of narrow and touch screens a page refused for that
  limit fails at once with the reason instead of after a timeout.

## 0.2.0 - 2026-12-11

MCP clients sign in with OAuth, agents get links to the boards they work on,
and ManyPens comes as a Docker image, with a channel for pre-releases.
Signing in to MCP with OAuth is stable from this release on, like the other
interfaces under [What is stable](docs/index.md#what-is-stable).

### Added

- **OAuth 2.1 for MCP.** MCP clients that cannot send an access key, such as
  chat assistants on the web, connect to `/mcp` with OAuth: a person signs in
  to ManyPens in the browser and allows the app on a consent page, with a
  workspace and a role that is at most their own. ManyPens is the
  authorization server itself, with the metadata of RFC 9728 and RFC 8414,
  dynamic client registration, PKCE (S256), resource indicators, refresh
  tokens that rotate, and token revocation. Several consent requests can be
  open in the same browser; if the chosen workspace is no longer available,
  the consent page says so and offers the others. The access log shows the
  consent page without the handle of the request. OAuth needs a `base_url`
  with `https://`. See [docs/mcp.md](docs/mcp.md#connecting-apps-with-oauth).
- **Connected apps.** The settings list the apps a person connected, with
  their workspace and role, and disconnect them. Owners see the connected
  apps of their members among the access keys of the workspace and revoke
  them there. Apps are disconnected when the account is disabled, removed
  from the workspace, or lowered below the role of the app, and when its
  password is reset.
- **Settings** `oauth` and `oauth_redirect_uris`, and the limits
  `oauth_register_max`, `oauth_register_window_seconds`, `oauth_token_max`,
  and `oauth_token_window_seconds`. See
  [docs/configuration.md](docs/configuration.md#oauth).
- **For extensions:** the quota policy is asked for two more limits,
  `core.oauth_registrations` and `core.oauth_token_requests`, and the event
  `core.account.disabled` has the optional field `revoked_connections`. See
  [docs/extending.md](docs/extending.md).
- **Links to boards for agents.** The MCP tools that create, copy, rename,
  list, and read boards, and those that create and change elements, answer
  with the address of the board in the browser (`url`), so that an agent can
  give the person the link; the drawing guide and the instructions of the
  server tell it when. The link exists only where `base_url` is set, and it
  opens the board for signed-in members of the workspace; it is not a read link.
  See [docs/mcp.md](docs/mcp.md#links-to-boards).
- **Docker image.** `ghcr.io/manypens-hq/manypens` for linux/amd64 and
  linux/arm64, each built on its own platform from the checked wheel and
  started and checked before it is published: it runs as its own user, keeps
  its data in the volume `/data`, and has a health check. Tags `latest` and
  one per release, set on the checked image of the release when its GitHub
  release is published. See [Docker](docs/installation.md#docker) and the
  example [docs/examples/docker-compose.yml](docs/examples/docker-compose.yml).
- **Pre-releases on GitHub.** Images `edge` (every push to `main`), `pr-P`
  and `pr-P-HASH` (pull requests, deleted when they are closed), and release
  candidates, with attested build provenance; release candidates also as
  pre-releases on GitHub with their wheel. See
  [Pre-release images](docs/installation.md#pre-release-images).
- **Moving a pip installation to Docker**, and back: the data directory
  into the volume of the image, with its owner, the settings to check, nginx
  in a container, and containers of earlier trials. See
  [the guide](docs/installation.md#moving-a-pip-installation-to-docker).
- **Audit of the dependencies.** The workflow Audit looks up the locked
  Python packages (`uv audit`) and the packages of the web interface
  (`npm audit`) in the databases of known vulnerabilities: when the
  dependencies change, once a week, and by hand. Every finding fails it, and
  its last run on `main` has to be green before a release. See
  [Known vulnerabilities](docs/development.md#known-vulnerabilities).
- A manual run of the workflow CI also checks the move of a pip
  installation into the Docker image (`scripts/check_docker_move.py`), with
  an image built from the same commit. See
  [docs/development.md](docs/development.md#pre-releases-and-releases-on-github).

### Changed

- Access keys work as before: the same header, roles, limits, and
  revocation. When OAuth is on, the header `WWW-Authenticate` of the answer
  401 of `/mcp` names the metadata of OAuth and the scope `mcp`, and has
  `error="invalid_token"` only when a key or token was sent; the status and
  the body of the answer are unchanged.
- The database gets the migration `core_0002` with the tables of OAuth.
  `manypens serve` and `manypens migrate` run it; an older version of
  ManyPens does not open the database afterwards. Going back to `core_0001`
  removes the connected apps; access keys and the action log stay.
- `/oauth` belongs to the server: a tool can no longer use it as the path of
  its web interface, and the routes of OAuth answer before those of the
  tools and of the authentication. A tool whose routers or realtime channels
  have a route under `/oauth`, `/api/oauth`, or `/.well-known` does not
  start; the message names the route. An authentication may still serve its own routes under
  `/oauth`.
- The warnings before an account is disabled, a member is removed, or a role
  is lowered name the connected apps as well; the sign-in page after a
  password reset says how many apps were disconnected.
- **Release candidates on the package index.** A release candidate is
  uploaded by hand like a release, from the checked and attested files of
  its pre-release on GitHub; pip takes it only when it is named with its
  version or with `--pre`. The commands of
  [A release](docs/development.md#a-release) run in bash and in zsh, and the
  text of a release candidate checks its wheel with `shasum`, which macOS has
  as well. Every upload in the documentation names its upload address,
  first removes the variables of the shell that would send the files
  elsewhere or sign in without asking for the token, and uploads only with
  uv 0.13.2 or newer and only after its dry run succeeded.
- **Setting** `database_pool_size` (40 by default): the connections to the
  database the server keeps for its requests, now on PostgreSQL as well; up
  to 10 more when all of them are in use. With PostgreSQL the server needs up
  to 50 connections instead of 15. A smaller value stays allowed, for a
  PostgreSQL server with a small `max_connections`; below 40 the server
  warns at its start. See
  [Connections to PostgreSQL](docs/installation.md#connections-to-postgresql).
- The workflow Docs runs the hygiene check as well, so a change of Markdown
  files alone is checked by it in its own run. The test that reads
  `scripts/dev-env.sh` in zsh runs in the continuous integration, on Linux
  and in the manual run on macOS, and fails there without zsh instead of
  being skipped.
- The trial installation from TestPyPI downloads the wheel into the
  directory of the trial, not into the current directory.
- **Setting** `invalid_key_lookups` (2 by default): the keys of requests to
  `/mcp` from addresses throttled for invalid keys are looked up at most
  that many at a time; the others wait for their turn without taking a
  thread. Requests from other addresses never wait for their turn. During
  a lasting flood of wrong keys from 200 throttled addresses, requests with
  a valid key from elsewhere took about 0.5 to 0.6 s in the median before;
  now about 11 ms (the slowest one in twenty about 20 ms). Just after a
  flood starts, before the waiting builds up, their median is somewhat
  higher than before (about 10 ms instead of 4). The valid keys of a shared
  address that is throttled itself wait at the limit as well: about 0.3 to
  0.5 s during a lasting flood from many addresses, 0.6 to 1 s if it floods
  too, about as long as without the limit. See
  [Access keys for agents](docs/security.md#access-keys-for-agents).
- **Invalid arguments of an MCP tool** get a message of their own instead of
  the text of the argument check of the MCP SDK: each field with what its
  value must be and the value that was given, for example "Invalid
  arguments for draw_render_png, nothing changed: scale must be at most 4
  (got 9)." The action log keeps this message.
- A call of an MCP tool looks up its access key twice instead of three
  times: the endpoint hands the key on to the frame of the call, and the
  tool still checks it again when it runs.

### Removed

- The workflow TestPyPI. The workflow Packages builds, checks, and attests
  the files of a release, and a maintainer uploads them by hand; a trial on
  TestPyPI is by hand as well. See
  [Uploading by hand](docs/development.md#uploading-by-hand).

### Fixed

- **MCP worker processes start in the background.** The first MCP job after
  the start of the server, or after its worker processes were replaced,
  briefly held the whole server while they started.
- **No image tags for a withdrawn release.** When the tagging of a published
  release is run again after the release was turned back into a draft,
  marked as a pre-release, or deleted, it stops and tags nothing.
- `scripts/check_image.sh` refuses a port above 65535.
- **The health check and reads no longer wait behind writers on
  PostgreSQL.** The server had the default pool of 15 connections there; when
  15 writers waited for a lock with their connection, `/api/health` and every
  read waited until one of them was done. The pool now has a connection for
  every thread that handles requests, as with SQLite.
- **The server ends after a worker process died, also on Python 3.12.0 to
  3.12.7 and 3.13.0.** On these versions, `manypens serve` could hang when
  it was stopped after an MCP worker process had died (for example out of
  memory) or had been stopped because its job took too long (CPython issue
  [gh-125451](https://github.com/python/cpython/issues/125451)). ManyPens
  now avoids that deadlock.
- **The stop of the server waits for MCP worker processes it ends while they
  run.** When `manypens serve` stopped during an MCP job, it ended the worker
  process but did not wait until that process was collected. A worker could
  still exist for a moment after the stop, and Python could report a leaked
  semaphore.
- **`manypens init` in a data directory of another user** says that the
  directory has to belong to the user who runs ManyPens, instead of ending
  with a traceback. This happens in a container whose volume holds a copied
  data directory with its old owner.
- **Boards in background tabs stay connected.** The server sent its
  heartbeat only in answer to the presence of the browser. Browsers throttle
  the timers of hidden tabs (Chrome to once a minute), so a board in a
  background tab sent its presence too rarely, went "Offline", and
  reconnected every one or two minutes. The server now sends the heartbeat
  every 10 seconds on its own.
- **Arrows between two shapes moved together land right in the editor.**
  When both shapes of an arrow were moved together and an end was bound to the
  center of its shape, the arrow could end askew, because that end was aligned
  with the old place of the other. It now lands as if it had been drawn anew.
- **`/mcp` answers 503 while the database cannot be reached** for the lookup
  of an access key (no connection, a connection that broke, or no free
  connection in time), with `Retry-After: 5`, and counts nothing. Before,
  each such request got 500 and wrote a traceback to the log; now the log
  says it at most once a minute, with the number of requests answered so.
  Other database errors stay errors of the server with a traceback.
- **A refused MCP call names the role of the key.** A key whose role is too
  low for a tool was always told it had the viewer role; the message now
  names its role and what it cannot do (for example "has the editor role and
  cannot delete content"). The message for a viewer key that tries to change
  something is unchanged.
- **Unknown MCP tools are recognized by the list of tools** of the server,
  not by the wording of the error of the MCP SDK. A call with invalid
  arguments whose error quoted the words "not found" was recorded in the
  action log as `not_found` instead of `invalid`.
- **The lock of an address at `/mcp` stays while requests wait for it.**
  When more than 10,000 addresses had locks, the cleanup could drop the lock
  of an address that a request was waiting for, so that a further request
  of that address could be checked at the same time and get one more
  attempt with a wrong key. A lock is now removed exactly when no request of
  its address holds it or waits for it.
- **Arrows stay in place when both of their shapes move in one call.** When
  `draw_update_elements` moved both shapes of an arrow bound to their
  centers, the start aimed at the old place of the end, so the arrow ran at
  a slant, for example from the bottom of one shape to the side of the
  other. It now lies as a newly bound arrow would.
- **Back to the page after the session ended.** When the server ended the
  session during work (it expired, the account was disabled), signing in again
  led to the start page. The page the person was on is now kept in the tab for
  an hour and opened again when the same account signs in, with the password
  or another authentication, or when the sign-in page is loaded again after
  signing in in another tab. Only pages of the same instance are opened;
  another account comes to its own start page, and signing out forgets the
  page.
- **Try again after a failed load.** When a board, a workspace, the list of
  workspaces, or a read link cannot be loaded (no connection, a limit, an
  error of the server), the message shows as an error with a button to try
  again, which loads the data anew without reloading the page.
- **An import without an answer says so.** If the connection breaks off while
  a file is uploaded, the import says that, and that the file may be above
  the import limit, instead of a general error. An answer of the server that
  cannot be used gets the general error message instead of opening a board
  that does not exist.
- **Importing large files without a reverse proxy is not supported**, as the
  documentation now says: the server refuses a file above the limit before it
  has arrived, and a browser can then report a network error instead of the
  message that names the limit (Firefox, for example). See
  [Known limits](docs/operations.md#known-limits).
- **HEAD on the API answers like GET, without the body.** A HEAD request to a
  path under `/api/` got the page of the web client (200) instead of the
  answer of the API, also from `/api/health` while the database could not be
  reached. Now it gets the status and the headers of GET: 503 from the health
  check then, 404 for a path the API does not know.
- **Renaming a board that was deleted meanwhile** answers 404 `not_found`
  instead of 500.
- **`/mcp` accepts `http://[::1]` with a port as `Origin`**, like
  `http://localhost` and `http://127.0.0.1`, for local tools that run on the
  IPv6 loopback address; `[::1]` was accepted as `Host` already.
- **Try again in a workspace that fails to load again later.** When a
  workspace that is already shown cannot be loaded again, for example after
  a new board, it keeps what it shows and offers "Try again" in its list of
  boards, as on the first load, instead of a red line without a way to try
  again.
- **The page asked for outlasts the sign-in page.** A link to a page of an
  account, opened without a session, leads there after signing in also when
  the sign-in page was loaded again in between, or when another
  authentication than the password signs in and leads to the start page.
  As the way back after the end of a session, it is kept in the tab for an
  hour, used once, only for pages of the same instance, and forgotten on
  signing out.
- **A data directory partly owned by another user is named as such.** When
  SQLite cannot open the database because its directory, the file, or one
  of the files SQLite keeps next to it belongs to another user (for example
  after `chown` without `-R`), `manypens init`, `migrate`, and `serve` name
  these files with their owner, the user of the process, and the `chown`
  command that gives them to it, instead of only "unable to open database
  file".
- The troubleshooting of OAuth in `docs/mcp.md` names the loopback address
  as well, and `docs/reverse-proxy.md` leads to the guide for nginx in a
  container.
- **Image cleanup no longer leaves an index without its platform images.**
  It deletes an index before the images of its platforms. When the registry
  refuses to delete an index, the index stays complete, with every image it
  lists, and the run fails and names it, to be deleted by hand; before, the
  images of its platforms were already gone, and every later run failed on
  the same index.
- **Read jobs of the MCP tools no longer keep their locks.** The lock that
  lets the read jobs of an access key (and of its account) run one after
  another was kept until the server stopped, one for every key that ever
  read a board. It is now removed once nobody holds or waits for it, as the
  lock of PNG jobs already was.

### Security

- **A new SQLite database behind a symbolic link is private.** If the path of
  the database is a symbolic link whose target does not exist yet, the target
  is now created for its owner only (0600), like a database without a link.
- **Cross-Origin-Resource-Policy.** Every response carries
  `Cross-Origin-Resource-Policy: same-origin`: pages of other origins cannot
  embed images or other files of the instance.
- **Images are checked again on every use.** Images of a board are sent with
  `Cache-Control: private, no-cache` and their ID as `ETag` instead of being
  kept by the browser for a year; an unchanged image is answered with 304
  after the permissions are checked, so that removing a member or revoking a
  read link takes effect for images at once.
- **Names without separators and controls of the text direction.** New names
  of accounts, workspaces, boards, and access keys may no longer contain the
  line and paragraph separators or the Unicode controls that embed, override,
  or isolate a direction of the text (`name_control_characters`). Names
  stored before stay valid; a board file with such a name is imported
  without them, and one whose name is made only of them is imported as
  "Imported board". See [docs/security.md](docs/security.md#names).
- **The lock after failed sign-ins counts an IPv6 client by its /64
  network**, like the limits per client address, and an IPv4-mapped address
  as its IPv4 address.
- **The guests of a read link count by their /64 network as well**: at most
  20 guests of a link per client address appear with a pointer, and an IPv6
  client can no longer take more places with more addresses of its network.

## 0.1.0 - 2026-12-07

The first release: ManyPens Core with ManyPens Draw, a self-hosted whiteboard
for people and agents.

### Added

- **ManyPens Draw.** Boards with rectangles, ellipses, diamonds, lines,
  arrows bound to shapes, freehand strokes, text, labels, and images (PNG,
  JPEG, WebP); grouping, ordering, alignment, copy and paste, undo and redo,
  keyboard shortcuts, a dot grid, light and dark appearance.
- **Real-time collaboration.** Everyone on a board sees changes and pointers
  as they happen; a browser that was offline catches up when it is back.
- **Agents over MCP.** An MCP server at `/mcp` (Streamable HTTP) with tools
  to list, create, rename, and copy boards, to read a board, to create,
  change, and delete elements, to upload images, and to render a board as
  PNG, and with a drawing guide for agents as a tool and as a prompt. Agents
  sign in with access keys that have a role and an expiry date, appear on the
  board with their name and pointer, and every tool call is recorded in the
  activity log of the workspace. See [docs/mcp.md](docs/mcp.md).
- **Workspaces and accounts.** Workspaces with owners, editors, and viewers;
  accounts by invitation; password reset by mail, or by a link from an
  administrator where no mail server is set up; an administration area with
  a log of administrative actions; read links that show a board without an
  account.
- **Export and import.** PNG and SVG of a board or a selection, and the open
  format `manypens-board/v1` for whole boards, with a JSON schema. See
  [docs/data-format.md](docs/data-format.md).
- **Installation.** `pip install manypens`, then `manypens init`,
  `manypens serve`, and `manypens migrate`; SQLite by default, PostgreSQL
  with the extra `manypens[postgres]`; Python 3.12 to 3.15 on Linux and
  macOS. Settings come from `manypens.toml`, environment variables, and
  options. See [docs/installation.md](docs/installation.md) and
  [docs/configuration.md](docs/configuration.md).
- **Interface languages.** English and German.
- **Extension points.** Tools, sign-in, image storage, quotas, and event
  receivers as installed Python packages, through the module
  `manypens.extensions` and version 1 of the tool interface. See
  [docs/extending.md](docs/extending.md).

### Notes for authors of extensions

- The body of every HTTP request is limited to 64 KiB before any route runs;
  a larger body is refused with status 413 and the code `body_too_large`. A
  route of a tool that takes a larger body reads the body itself and, after
  its own checks, sets its limit with `bodylimit.allow(request, limit)`. See
  [docs/extending.md](docs/extending.md).
- Import nothing of ManyPens but `manypens.extensions`; everything else can
  change without notice.

### Known limits

- The HTTP API behind the web interface is internal in 0.1.0 and can change
  in any release. The stable interfaces are listed under
  [What is stable](docs/index.md#what-is-stable).
- With SQLite, an installation runs as exactly one server process.
- Opening a very large board (around 50,000 elements) pauses the live
  updates of the server for a moment.
- Boards cannot be deleted over MCP.
- The pages before sign-in are in English only.

[Known limits](docs/operations.md#known-limits) and
[docs/security.md](docs/security.md) describe these and further limits.
