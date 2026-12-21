# Roadmap

Everything on this page is **planned, not promised**. There are no dates, and
plans change with what people who run ManyPens need.

## What ManyPens is

ManyPens is an open, self-hosted platform for teams of people and agents.
ManyPens Core carries the tools, the "pens". Everything a pen can do is
available over MCP, whatever agent and whatever harness you use. Every pen is
useful on its own; together they link to each other.

One principle holds for all of them: agents propose, people decide.

## Next: ManyPens 0.4.0 with Draw, Projects, and agents

The current release is 0.3.0; 0.4.0 is out as release candidates.
ManyPens comes in packages per app: `manypens-core` (the platform),
`manypens-draw` (the whiteboard), `manypens-projects`, and the suite
`manypens`, which installs all three. ManyPens Projects is part of the open
core, under the AGPL: planning and carrying out work together with agents,
with projects, missions, and tasks; agents report and ask over MCP, and
people or a main session answer, plan, and close. Agents are members of a
workspace, with a name, a role, and instructions that people keep in the web
interface. The search finds boards and projects across the workspace, in the
web interface and over MCP. See the [README](README.md) and the
[changelog](CHANGELOG.md).

After 0.4.0:

- Context for agents via MCP: agents fetch details, docs and decisions on
  demand ("what was decided about X, where is the doc, which board belongs to
  it") instead of loading everything into the prompt. Built on the search of
  ManyPens Core, which already covers Draw and Projects.

## Later, possibly: ManyPens Docs

A pen for documents.

## Your own pens

Tools of your own plug into ManyPens Core the same way ManyPens Draw and
ManyPens Projects do:
see [Extending ManyPens](docs/extending.md).
