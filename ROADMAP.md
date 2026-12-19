# Roadmap

Everything on this page is **planned, not promised**. There are no dates, and
plans change with what people who run ManyPens need.

## What ManyPens is

ManyPens is an open, self-hosted platform for teams of people and agents.
ManyPens Core carries the tools, the "pens". Everything a pen can do is
available over MCP, whatever agent and whatever harness you use. Every pen is
useful on its own; together they link to each other.

One principle holds for all of them: agents propose, people decide.

## Now: ManyPens Draw 0.3.0

A whiteboard for people and agents: see the [README](README.md) and the
[changelog](CHANGELOG.md). 0.3.0 brings a sidebar with the tools, also beside
every board, pages of their own for each workspace, boards as cards with
previews, boards that work with fingers and pens, pages that fit narrow, low,
and touch screens, one kind of choice on every page, and PNG images of the
server with color emoji and Chinese, Japanese, and Korean text.

After 0.3.0:

- Search across boards via MCP (find text in labels, texts and board names of
  a workspace; results with board, element and position)

## Next: ManyPens 0.4.0 with Projects and agents

0.4.0 comes in packages per app: `manypens-core` (the platform),
`manypens-draw` (the whiteboard), `manypens-projects`, and the suite
`manypens`, which installs all three, so installing the suite gives ManyPens
as before. It brings ManyPens Projects into the open core, under the AGPL:
planning and carrying out work together with agents, with projects, missions,
and tasks; agents report and ask over MCP, and people or a main session
answer, plan, and close. See [Projects](docs/projects.md). Agents become
members of a workspace, with a name, a role, and instructions that people
keep in the web interface; access keys and connected apps act as them, and
the action log and the boards name them.

After 0.4.0:

- Context for agents via MCP: agents fetch details, docs and decisions on
  demand ("what was decided about X, where is the doc, which board belongs to
  it") instead of loading everything into the prompt. Built on the same search
  as Draw, later shared across all pens in the Core.

## Later, possibly: ManyPens Docs

A pen for documents.

## Your own pens

Tools of your own plug into ManyPens Core the same way ManyPens Draw does:
see [Extending ManyPens](docs/extending.md).
