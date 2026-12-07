# Changelog

All notable changes to ManyPens are documented in this file. The format is
based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
[What is stable](docs/index.md#what-is-stable) says which interfaces a
release may change.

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
