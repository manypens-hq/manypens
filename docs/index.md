# ManyPens documentation

ManyPens is a self-hosted platform on which people and agents work together.
ManyPens Core is the platform: accounts, workspaces, access keys, the MCP
server, and the extension points. Its tools are ManyPens Draw, a
collaborative whiteboard, and ManyPens Projects, which tracks projects,
missions, and tasks of people and agents. The suite `manypens` installs all
three packages, and they run as one server.

## For operators

- [Installation](installation.md): requirements, install, first admin
  account, PostgreSQL, updates, running as a service, Docker, moving a pip
  installation to Docker, backups.
- [Configuration](configuration.md): every setting, where settings come from,
  mail, limits.
- [Running behind nginx](reverse-proxy.md): https, the proxy configuration,
  `trusted_proxies`.
- [Operations](operations.md): starting and stopping, accounts and
  invitations, links without a mail server, known limits, moving to another
  installation.
- [Security](security.md): what the operator is responsible for and what
  ManyPens does.

## For agents and their developers

- [MCP](mcp.md): connecting an agent with an access key or an app with
  OAuth, every tool, limits, errors.
- [Board format](data-format.md): `manypens-board/v3` (and its earlier
  versions `v2` and `v1`), the format of exported and imported boards.
- [Projects](projects.md): projects, missions, and tasks; the accesses and
  runs of agents, reports, questions, answers, and the main session.

## For developers

- [Extending ManyPens](extending.md): tools, sign-in providers, image stores,
  quota policies, receivers of events.
- [Development](development.md): the development environment, the tests, the
  layout of the repository.
- [Dependencies](dependencies.md): the packages ManyPens uses and their
  licenses.

## What is stable

Releases 0.3.x bring fixes, and so will releases 0.4.x once 0.4.0 is out.
The parts under "Stable" are meant to be built
on; if a later version changes one of them, the
[changelog](../CHANGELOG.md) names the change. The parts under "Not stable"
change without notice.

Stable:

- **The MCP tools**: their names (each starts with the name of its tool, for
  example `draw_read_board`), their arguments, and the meaning of their
  results. See [MCP](mcp.md).
- **The board format** `manypens-board/v3` and its earlier versions
  `manypens-board/v2` and `manypens-board/v1`: their fields and their meaning.
  See [Board format](data-format.md).
- **The commands** `manypens init`, `manypens serve`, and `manypens migrate`
  with their options (`manypens migrate --to` is new in 0.3.0). See
  [Installation](installation.md).
- **The settings**: their names in `manypens.toml`, the `MP_*` variables, and
  their meaning. See [Configuration](configuration.md).
- **The extension interface**: what `manypens.extensions` exports, with the
  version number of the tool interface (`TOOL_INTERFACE`, today 2), the names
  of the entry points, and the events with their versions. Since 0.3.0 also
  the optional fields `icon`, `count_path`, and `order` of a tool interface
  and the events `core.member.removed` and `draw.board.deleted`. See
  [Extending ManyPens](extending.md).
- **Signing in to MCP with OAuth**, since 0.2.0: the addresses of the
  metadata and of the endpoints, dynamic client registration, the scope
  `mcp`, the flow with PKCE (S256) and resource indicators, refresh tokens
  that rotate, and revocation. Access keys stay as they are. See
  [Connecting apps with OAuth](mcp.md#connecting-apps-with-oauth).

Not stable:

- **The HTTP API** under `/api/` and the realtime channel under `/ws/`. In
  0.4.0 they are internal: the web interface uses them, and they change
  together with it, without notice. Agents and scripts use MCP.
- **The database schema.** Read and write the data through ManyPens, not
  through the database: tables and columns change with migrations.
- Everything in the Python package that `manypens.extensions` does not export.
