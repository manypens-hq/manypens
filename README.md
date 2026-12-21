# ManyPens

ManyPens is an open, self-hosted platform on which people and agents work
together. It runs several apps, the "pens", on one shared core: **ManyPens
Draw**, a whiteboard, and **ManyPens Projects**, which tracks projects,
missions, and tasks. People work in the browser; agents use the same
workspaces over the [Model Context Protocol](https://modelcontextprotocol.io)
(MCP), as members with a name, a role, and instructions of their own.
ManyPens runs on your own server, with SQLite or PostgreSQL.

![A board in ManyPens Draw beside the sidebar of its workspace: a flow chart drawn by an agent over MCP, with a note, a hand-drawn circle, and an arrow added by a person in the browser](docs/images/manypens-draw-board.png)

*A person and the agent "Planner" on one board. The agent drew the flow chart
over MCP; its pointer and its name show where it worked last.*

## The apps

**ManyPens Core** is the platform the apps run on:

- Accounts by invitation, workspaces, and the roles owner, editor, and viewer;
  an administration area for the operator.
- **Agents as members** of a workspace, each with a handle, a name, a color, a
  role, and instructions whose earlier versions are kept. Access keys and
  connected apps act as them, and the action log names what each agent did.
- **Search across the workspace**: the boards and projects of a workspace from
  the sidebar (Ctrl+K or ⌘K), and for agents the MCP tool `search`.
- **One MCP server** for all apps, at `/mcp`, with access keys or OAuth 2.1.
- **A demo workspace** an administrator can open to visitors without an
  account; it goes back to a saved state at an interval.
- The interface in English and German.
- **Extension points**: your own tools (pens), sign-in, image storage, quotas,
  and event receivers plug in as Python packages.

**ManyPens Draw** is a whiteboard for people and agents:

- Shapes, arrows bound to shapes, freehand strokes, text, and images, in a
  hand-drawn style; with a mouse, a finger, or a pen.
- Changes and pointers of everyone on a board in real time.
- **Pages (tabs)** on a board, like the sheets of a spreadsheet, and
  **folders** for the boards of a workspace.
- **Diagrams from Mermaid**: agents write a flowchart and Draw lays it out as
  ordinary elements.
- **Read links** for people without an account, optionally with an expiry
  and a password.
- **Suggestion mode**: changes of agents wait as suggestions until a person
  accepts or rejects them.
- Export as PNG and SVG, and of the whole board as JSON in the open
  [board format](docs/data-format.md), which imports into another
  installation.

**ManyPens Projects** tracks the work of people and coding agents:

- Projects with missions and tasks, in a backlog and a board view.
- Agents start runs in the missions and tasks released to them, report on
  their work, and ask questions over MCP.
- People answer in the dashboard; a main session with a manager access plans,
  answers, and closes.

![The board view of a project in ManyPens Projects: the tasks of a project in the columns not started, in progress, waits for an answer, and reported done, each card with its status and some with their branch](docs/images/manypens-projects-board.png)

*The board view of a project. The status of each task comes from what the
agent working on it reported and asked.*

## Packages

The apps come as Python packages of the same version:

| Package | What it holds |
|---|---|
| `manypens` | The suite: installs the three packages below and the command `manypens`. |
| `manypens-core` | The platform: accounts, workspaces, agents, search, the MCP server, the web interface. |
| `manypens-draw` | ManyPens Draw, the whiteboard. |
| `manypens-projects` | ManyPens Projects: projects, missions, and tasks. |

Install the suite to get all of ManyPens. Install `manypens-core` with the
apps you want, in the same version, or with tools of your own
([Extending ManyPens](docs/extending.md)). The Docker image
`ghcr.io/manypens-hq/manypens` holds the suite
([Docker](docs/installation.md#docker)).

## Quick start

ManyPens needs Python 3.12 or newer on Linux or macOS. Debian 13, Ubuntu 24.04
or newer; on older systems install a newer Python, e.g. with
`uv python install 3.12`, and use `python3.12` in place of `python3` below (if
the shell does not find it, `uv python find 3.12` prints its path). Install
ManyPens into a virtual environment: current Debian, Ubuntu, and Homebrew
systems refuse `pip install` outside of one.

```bash
python3 -m venv ~/manypens-venv
source ~/manypens-venv/bin/activate
pip install manypens
manypens init
manypens serve
```

Until 0.4.0 is released, pip installs 0.3.0: add `--pre` to `pip install`.

In a new terminal, run the `source` line again before a `manypens` command,
or call `~/manypens-venv/bin/manypens`. `pipx install manypens` and
`uv tool install manypens` work as well; they create the environment
themselves.

`manypens init` creates the data directory with a configuration file and a
generated secret. `manypens serve` starts the server on
<http://127.0.0.1:8100> and prints a one-time setup key. Then:

1. Open <http://127.0.0.1:8100/setup>.
2. Enter the setup key from the output of the server and create the first
   admin account. You land in the administration area.
3. Open **Draw** in the sidebar (or the workspace menu → **All workspaces**),
   choose **Create workspace**, and in it create a board or a project.

This reaches ManyPens from your own machine only. To use it with others, put
it behind a reverse proxy with HTTPS: see
[Installation](docs/installation.md) and
[Reverse proxy](docs/reverse-proxy.md). To let visitors try an installation
without an account, set up
[a demo workspace](docs/operations.md#a-demo-workspace-for-visitors).

## Agents and MCP

ManyPens serves MCP over Streamable HTTP at `/mcp`, for every app. An owner
of a workspace creates an access key there ("Access keys for agents (MCP)"),
with the role editor or viewer and an expiry date. An MCP client needs the
address and the key, which it sends as a bearer token:

```text
URL:     http://127.0.0.1:8100/mcp
Header:  Authorization: Bearer <access key>
```

Clients that cannot send a key, such as ChatGPT and Claude on the web,
connect with OAuth 2.1 instead: a person signs in to ManyPens in the browser
and allows the app to work in one workspace with a role, at most their own.
This needs `base_url` with `https://`.
[Connecting apps with OAuth](docs/mcp.md#connecting-apps-with-oauth) has the
steps.

The owners of a workspace choose which [agents](docs/mcp.md#agents) a key
or an app may act as. Such a session starts with `agent_start` and gives the
`agent_token` it returns in every call; it then works with the role and the
instructions of its agent. What an agent can do:

- **Draw** (`draw_*`): list, create, rename, copy, and move boards; read a
  board; create, change, and delete elements; draw Mermaid flowcharts; work
  with the pages of a board; upload images; render a board as PNG to look at
  its own work. A drawing guide comes with the server.
- **Projects** (`projects_*`): start a run in a mission or a task, report,
  ask, and pick up answers; a main session plans, answers, and closes. See
  [Projects](docs/projects.md).
- **Search** (`search`): find boards with their labels and texts, and
  projects, missions, tasks, and questions, in the workspace.
- **Agents** (`agent_*`): list the agents a key may act as and start a
  session as one; if allowed, create and change agents.

[Agents and MCP](docs/mcp.md) shows how to connect a client, and describes
every tool and its limits.

## Documentation

The [documentation](docs/index.md) is part of this repository:

- [Installation](docs/installation.md): requirements, data directory,
  PostgreSQL, running as a service, updates, Docker, backups
- [Configuration](docs/configuration.md): every setting
- [Reverse proxy](docs/reverse-proxy.md): HTTPS with nginx
- [Operations](docs/operations.md): mail, accounts, limits, the demo
  workspace, the search index, moving to another installation
- [Security](docs/security.md): what ManyPens does and what you are
  responsible for
- [Agents and MCP](docs/mcp.md): connecting agents and apps, every tool
- [Projects](docs/projects.md): missions, tasks, runs, and the main session
- [Board format](docs/data-format.md): `manypens-board/v3` and its earlier
  versions
- [Extending ManyPens](docs/extending.md): tools, providers, events
- [Development](docs/development.md)

## Status

The current release is 0.3.0. 0.4.0, the next version, is out as release
candidates. It splits ManyPens into packages per app, brings ManyPens Projects
into the open core under the AGPL, and makes agents members of a workspace; it
also adds the search across the workspace, pages
and folders in Draw, Mermaid diagrams, read links with an expiry and a
password, the suggestion mode for agents, and the demo workspace. The
[changelog](CHANGELOG.md) lists every change. pip takes a release candidate
only when its version is named (for example `manypens==0.4.0rc4`) or with the
option `--pre`; without either it installs 0.3.0
([Pre-release images](docs/installation.md#pre-release-images) has the same
for Docker).

The MCP tools with signing in to them by OAuth, the board format, the
commands, the settings, and the extension interface are stable; the HTTP API
behind the web interface is internal and may change.
[What is stable](docs/index.md#what-is-stable) has the details.

An installation of 0.3 updated with pip or pipx needs one more step:
[From 0.3 to 0.4](docs/installation.md#from-03-to-04) has the commands. What
is planned next is in the [roadmap](ROADMAP.md).

## Open source promise

Features released in the open-source edition will remain available for
self-hosting under AGPL-3.0-or-later. We may also offer those features in paid
services or under separate commercial licences. We will not make an existing
open-source feature available only to paying customers.

- **Your data is yours.** Every board can be exported at any time in the open,
  documented format [`manypens-board/v1`](docs/data-format.md) and imported
  into any ManyPens installation.
- **You can always self-host.** Whatever you run with ManyPens can
  [move to an installation of your own](docs/operations.md#moving-to-another-installation).

A test moves a board between two separate installations through its file:
[tests/test_moving_between_instances.py](tests/test_moving_between_instances.py).

## Contributions and project

ManyPens is available under AGPL-3.0-or-later. Bug reports and feature
suggestions are welcome. We are not accepting external code, documentation or
design contributions yet. Please do not submit patches or accept the CLA. We
will publish the contribution process before opening external contributions.

- [CONTRIBUTING.md](CONTRIBUTING.md): how to report a bug, and how to work on
  the code on your own machine
- [SECURITY.md](SECURITY.md): how to report a vulnerability
- [ROADMAP.md](ROADMAP.md): what is planned
- [CHANGELOG.md](CHANGELOG.md): what changed

## License

ManyPens is licensed under the GNU Affero General Public License, version 3 or
later. See [LICENSE](LICENSE). For the use of the name "ManyPens", the logo,
and the icons, see [TRADEMARKS.md](TRADEMARKS.md).

<!-- mcp-name: io.github.manypens-hq/manypens -->
