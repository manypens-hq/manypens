# ManyPens

ManyPens is an open, self-hosted platform for teams of people and agents. Its
first tool is **ManyPens Draw**, a collaborative whiteboard: people draw in the
browser, agents draw on the same boards over the
[Model Context Protocol](https://modelcontextprotocol.io) (MCP), and everyone
sees every change as it happens. **ManyPens Projects** tracks projects,
missions, and tasks: coding agents report on their work and ask questions,
and people or a main session answer, plan, and close.

**ManyPens Core** carries the tools: accounts, workspaces, roles, access keys
for agents, the MCP server, and the points where your own tools and providers
plug in. The Python package `manypens` installs all of them (they come as the
packages `manypens-core`, `manypens-draw`, and `manypens-projects`); it runs on
your own server with SQLite, or with PostgreSQL if you prefer.

![A board in ManyPens Draw beside the sidebar of its workspace: a flow chart drawn by an agent over MCP, with a note, a hand-drawn circle, and an arrow added by a person in the browser](docs/images/manypens-draw-board.png)

*A person and the agent "Planner" on one board. The agent drew the flow chart
over MCP; its pointer and its name show where it worked last.*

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
3. Go to **Home**, create a workspace, create a board in it, and draw.

This reaches ManyPens from your own machine only. To use it with others, put
it behind a reverse proxy with HTTPS: see
[Installation](docs/installation.md) and
[Reverse proxy](docs/reverse-proxy.md).

## Features

- **Drawing:** rectangles, ellipses, diamonds, lines, arrows that stay bound
  to shapes, freehand strokes, text, labels, and images (PNG, JPEG, WebP), in
  a hand-drawn style; several pages per board, like the sheets of a
  spreadsheet; grouping, ordering, alignment, undo and redo, keyboard
  shortcuts, light and dark appearance. Works with a mouse, a finger, or a
  pen, on a desktop, a tablet, or a phone; on a touch screen a board opens
  with the hand, so a finger moves the view.
- **Working together:** changes and pointers of everyone on a board in real
  time, and a board that catches up after the connection was lost.
- **Agents as participants:** agents create, change, and delete the same
  elements over MCP; an agent appears on the board with its name and pointer,
  and the owners of a workspace see a log of what its agents did.
- **Projects:** missions and tasks on a board and in a backlog; agents
  report and ask over MCP, people answer in the dashboard, and a main session
  plans and answers with a key of its own. See [Projects](docs/projects.md).
- **Workspaces and roles:** owners, editors, and viewers; accounts by
  invitation; read links to show a board to people without an account,
  optionally with an expiry and a password.
- **Export and import:** PNG and SVG for pictures, and the open JSON format
  `manypens-board/v3` for the whole board.
- **Self-hosted:** one package to install, one command to start, SQLite by
  default, PostgreSQL with the extra `manypens[postgres]`. The interface
  comes in English and German.
- **Extensible:** your own tools, sign-in, image storage, quotas, and event
  receivers plug in as Python packages.

## Agents (MCP)

ManyPens serves MCP over Streamable HTTP at `/mcp`. An owner of a workspace
creates an access key there ("Access keys for agents (MCP)"), with the role
editor or viewer and an expiry date. An MCP client needs the address and the
key, which it sends as a bearer token:

```text
URL:     http://127.0.0.1:8100/mcp
Header:  Authorization: Bearer <access key>
```

The agent can then list, create, rename, and copy boards, read a board, create,
change, and delete elements, upload images, and render a board as PNG to look
at its own work. A drawing guide for agents comes with the server.
[Agents and MCP](docs/mcp.md) shows how to connect a client, and describes
every tool and its limits.

Clients that cannot send a key connect with OAuth 2.1 instead: a person
signs in to ManyPens in the browser and allows the app to work in one
workspace with a role, at most their own. This needs `base_url` with
`https://`; access keys keep working alongside it.

### Connecting ChatGPT or Claude on the web

Both connect with OAuth. Add `https://<your server>/mcp` as a custom
connector (an MCP server) in their settings, sign in on the page of
ManyPens that opens, and choose the workspace and the role. The server has
to be reachable from the internet over https with a valid certificate,
since both connect from their own servers.
[Connecting apps with OAuth](docs/mcp.md#connecting-apps-with-oauth) has the
steps and what to do when it fails.

## Documentation

The [documentation](docs/index.md) is part of this repository:

- [Installation](docs/installation.md): requirements, data directory,
  PostgreSQL, running as a service, updates, backups
- [Docker](docs/installation.md#docker): the image and its pre-releases
- [Configuration](docs/configuration.md): every setting
- [Reverse proxy](docs/reverse-proxy.md): HTTPS with nginx
- [Operations](docs/operations.md): mail, accounts, limits, moving to another
  installation
- [Security](docs/security.md): what ManyPens does and what you are
  responsible for
- [Agents and MCP](docs/mcp.md)
- [Board format](docs/data-format.md): `manypens-board/v2`
- [Extending ManyPens](docs/extending.md)
- [Development](docs/development.md)

The current release is 0.3.0. It brings a sidebar with the tools, also
beside every board, pages of their own for each workspace, boards as cards
with previews, boards that work with fingers and pens, pages that fit narrow,
low, and touch screens, one kind of choice on every page, and PNG images of
the server with color emoji and Chinese, Japanese, and Korean text. The MCP
tools with signing in to them by OAuth, the board format, the commands, and
the settings are stable; the HTTP API behind the web interface is internal
and may change.
[What is stable](docs/index.md#what-is-stable) has the details.

0.4.0, the next version, comes in packages per app: `manypens-core`,
`manypens-draw`, `manypens-projects`, and the suite `manypens`, which installs
all three, so installing the suite gives ManyPens as before. It brings
ManyPens Projects into the open core, under the AGPL, and agents as members of
a workspace, each with a name, a color, a role, and instructions; access keys
and connected apps act as them ([Agents](docs/mcp.md#agents)), and Projects
works with these agents. An installation of 0.3 updated with pip or pipx
needs one more step: [From 0.3 to 0.4](docs/installation.md#from-03-to-04) has
the commands.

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
