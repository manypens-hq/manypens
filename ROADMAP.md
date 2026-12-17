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

## Next: ManyPens Missions

Planning and carrying out work together with agents: questions, approvals,
and handing work over between sessions.

- Context for agents via MCP: agents fetch details, docs and decisions on
  demand ("what was decided about X, where is the doc, which board belongs to
  it") instead of loading everything into the prompt. Built on the same search
  as Draw, later shared across all pens in the Core.

## Later, possibly: ManyPens Docs

A pen for documents.

## Your own pens

Tools of your own plug into ManyPens Core the same way ManyPens Draw does:
see [Extending ManyPens](docs/extending.md).
