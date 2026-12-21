# manypens-core

The platform of [ManyPens](../../README.md), an open, self-hosted platform for
teams of people and agents: accounts, workspaces, roles, agents as members of
a workspace, the search across all tools, the MCP server, the web interface,
the command `manypens`, and the points where tools and providers plug in.

This package holds the platform alone. Its tools come in packages of their
own: ManyPens Draw, the whiteboard, is `manypens-draw`, and ManyPens Projects,
for projects, missions, and tasks, is `manypens-projects`. To install ManyPens
with all its tools, install the suite:

```bash
pip install manypens
```

Install `manypens-core` by itself to run the platform with tools of your own
([Extending ManyPens](../../docs/extending.md)), and add the tools you want
next to it, in the same version. The [installation guide](../../docs/installation.md)
describes both.

Licensed under the [GNU Affero General Public License v3.0 or later](LICENSE).
