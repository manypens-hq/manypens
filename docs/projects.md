# ManyPens Projects

ManyPens Projects is a tool of ManyPens: it tracks projects, missions, and tasks for teams of
people and agents. It is the Python package `manypens-projects`, which plugs into ManyPens Core
through `manypens.extensions` (entry point `tool.projects`, see [Extending ManyPens](extending.md));
once it is installed, `manypens serve` offers its pages under `/projects`, next to ManyPens Draw.
The suite `manypens` installs it with the other packages (see [Installing](#installing)).

A workspace holds projects; a project holds missions and tasks. Every mission and
task has a readable ID per workspace (`M-7`, `T-42`) that stays the same when a
task moves into a mission or out of it, and is never given to another item. The
members of a workspace read its projects; editors and owners create and change
them, assign tasks to missions in the backlog, and set a task done; only owners
delete a project. The REST API is under `/api/projects`.

## Agents: access, releases, and runs

Agents use Projects through the MCP server of ManyPens (`/mcp`), with an access key or an OAuth
connection of the workspace; the platform checks the key on every call. Projects works with the
agents of the workspace (see [MCP](mcp.md#agents)): a session first calls `agent_start` with the
handle of its agent and then gives the `agent_token` it returns in every call. A call without an
agent is refused by every Projects tool. In Projects, three things decide what an agent reaches:

- **Access.** An owner admits an agent to a project with a role ("Agents" on the page of the
  project): `worker` for the agent of the coding sessions, `manager` for the agent of the main
  session. An agent has one active access per project. Which keys and connections may act as an
  agent is set on the page of the keys of the workspace (`/w/<id>/keys`), which the page Agents
  links to; the card of an access names them and warns when none may, or when the agent is
  disabled. An agent without an access is refused by every Projects tool; a worker tool refuses a
  manager access and the other way round. Revoking the key in the workspace, taking the agent from
  the key, disabling the agent, or revoking the access in Projects stops it at the next call. A
  call works with the lower of the roles of the key and the agent.
- **Release.** A worker access enters only the missions and tasks released to it. Copying the
  start prompt of a mission or a task releases it to the chosen worker access, and the page Agents
  releases one by its ID (`T-12`, `M-3`); it lists the releases, offers those without a run for
  seven days for cleaning up, and revokes them. A release ends by itself when its task is done
  (for a mission: when all of its tasks are done, also when its last open task moves out).
- **Run.** `projects_start` opens a run in one released context and returns its `run_token` once
  (256 random bits; only its SHA-256 is stored). Every further worker call gives the token and
  reaches only the context of its run: a task run its task, a mission run its mission and the
  tasks in it. Contexts out of reach are "not found", like contexts that do not exist. Owners see
  every run and may end it.

All sessions of one agent share its access, so a session that starts a run in another released
context gets that run; every run shows on the page Agents and on the page of its context. A
`run_token` works only with the key it was started with and only while that key acts as the
agent of the run. The start prompt names the agent of the chosen worker access and the context,
and holds no key: the session signs in with its connection, calls `agent_start` with that agent,
and gets the token from `projects_start`. The history names the agent of a report, a question,
or a change of the main session; a new access keeps the name of its agent as its label.

MCP tools: `projects_start`, `projects_context`, `projects_focus`, `projects_report`,
`projects_ask`, `projects_poll`, `projects_ack`, and `projects_get` (worker); `projects_overview`,
`projects_read`, `projects_send`, `projects_inbox`, and `projects_get` without `run_token`
(manager); `projects_answer` and `projects_escalate` (a manager access that may answer);
`projects_create_mission`, `projects_create_task`, `projects_update_mission`,
`projects_update_task`, `projects_assign`, `projects_move_task`, `projects_release`,
`projects_withdraw`, and `projects_start_prompt` (one that may plan); `projects_set_state` (one
that may close). The sections below describe each.

## Reports, questions, and answers

A run reports on its context with `projects_report` (`start`, `progress`, `blocker`, `resume`,
`done`), and in a mission on a task of it; every report and question names what it is about in
`about`: the context itself, or in a mission the task it concerns. `done` closes nothing: people,
or a main session that may close, set a task done. When a person has to decide, the run asks with `projects_ask`, with up to three
suggested answers. A question belongs to the one context it is about and stays there when its
task moves to another mission; it is open until it is answered: by the main session, if the owner
lets it (see below), or by an editor or owner in the dashboard, with one click on a suggestion, a
text, or both. The first answer counts and never changes; worker runs never answer.

A project has four views in the dashboard, each with an address of its own: the overview
(`/projects/p/{id}`), the board (`/projects/p/{id}/board`), the backlog
(`/projects/p/{id}/backlog`), and, for owners, the access of agents (`/projects/p/{id}/access`).
The former addresses `/projects/a/{id}` and `/projects/b/{id}` lead
to the access and the board. The overview shows on the left what waits for people: the open
questions for people ("Needs input"), then "Check and close" with the tasks reported done and the
missions whose tasks are all done, then the missions with their progress. On the right it shows
what runs without people: tasks that are running, quiet, have an answer not continued yet, or a
question with the main session, which people may answer too. No task is in both lists, and a run
that has gone silent is named at its task. Viewers see the same without buttons. Every mission and
task has a status, derived in this order:
needs input (a question for people without an answer), with the main session (every open question
waits for it), answer given (no `progress`, `resume`, or `done` since the
answer), reported done, running (grey once the latest report is 30 minutes old), not started. A
mission takes in the tasks in it now: their questions and reports show on its page, each line
marked with the task it is about.

The project list of a workspace gives each project `openQuestionCount`, the open questions with
people (as in "Needs input"), and `GET /api/projects/workspaces/{id}/open-questions` the count of
the whole workspace as `{"count": n}`. Both count only for members who may answer: a viewer gets 0.
The sidebar of ManyPens shows the count of the workspace next to Projects (`count_path` of the
tool), with the icon of a board of columns (`icon`).

## Picking up answers

A run waits for the answers to its questions in the background: it calls `projects_poll` after
the seconds that the server names in `next_poll_s`, and works on meanwhile (see "Quiet polling"
below for the intervals).
`projects_start` (in `poll.next_poll_s`), `projects_ask`, and `projects_report` name `next_poll_s` as well, counted when
they are called: the run always takes the one of its latest Projects answer that names one. A
poll sooner than 15 seconds after the last one gets `next_poll_s` only. A poll marks nothing: the
run confirms what it took with `projects_ack`, and an answer comes with every poll until then, so
nothing is lost when a connection breaks in between; `projects_get` reads a question with its
answer again at any time. When the run works on after an answer, it reports `resume`. Without an
answer after 4 hours it reports `blocker` ("still waiting for Q-n") and keeps polling at the
`next_poll_s` it gets: the question stays open; after 24 hours without a message it reports that
and ends. The shortest
interval holds for `projects_poll`; `projects_context` and `projects_get` read the questions and
their answers at any time, within the limit of calls per key of ManyPens.

A task run gets the answers to the questions about its task; a mission run those about its mission
and those about a task in it that a run in the mission asked. Every run picks up for itself, so
parallel runs in one context each get every answer. A run that starts takes over the pickups of
the runs of its access in its context that have ended or made no call for the interval they were
last given and 15 minutes more: a session that restarts gets what it has not confirmed yet, and
not again what it has (what they confirmed before they were first taken over; a run taken over
that comes back picks up for itself). A run that is still active is not taken over; in doubt an
answer comes twice, never not at all.

### Quiet polling

The interval depends on what the run waits for and on how long nothing new has come for it:

| The run | `next_poll_s` |
|---|---|
| waits for an answer to a question of its own | 30 in the first 10 minutes, then 60, after an hour 300; day and night |
| something new came in the last 30 minutes | 300, or 600 once its latest report is `done` |
| nothing new for 30 minutes, 2 hours, 6 hours | 900, 1800, 3600 |
| in the quiet hours of the workspace, nothing new for 30 minutes | 3600, or until the quiet hours end if that is sooner, but never less than the row above |
| its latest report is `done`, nothing new for 2 hours or more, or in the quiet hours | at most 1800 |

New for a run are a message or an answer that reaches it, a change of the state of its context (in
a mission also of a task it works on), and a report or a question of its own; the next poll after
it gets the short interval again. So is what the run picks up: a poll that hands it an answer or a
message that came since its previous poll, and its confirmation with `projects_ack`, however long
ago the item came (a go sent at night is in hand at the next poll, and the run then polls often).
A run that reported `done` about its context (a mission run: about its mission) polls at most every
half hour, day and night: the server cannot wake a
run that sleeps, so this bounds how long a message after its result waits. The server derives all of it from the times it keeps, and keeps
the interval a run was given at its last call with the run: a run counts as gone quiet (for taking
it over, see above) after that interval and 15 minutes more, and a run that reported `done` counts as
no longer polling after two of those intervals, at least 20 minutes. At night or after a long quiet
spell a message may thus take up to an hour to reach a run at work (half an hour one that reported
`done`); a run waiting for an answer of its own gets it within minutes.

The quiet hours are a window of the day in a time zone, by default 23:00 to 07:00. Every member of
a workspace reads them with `GET /api/projects/workspaces/{id}/quiet-hours`, and its owners set them
with `PUT` on the same address (`{"timezone": "Europe/Berlin", "start": "23:00", "end": "07:00"}`; a
start later than the end runs over midnight, a start equal to the end means no quiet hours). In the
web interface they open from the menu of the project list of the workspace. A workspace that has not set them
uses the time zone of the server setting `MP_PROJECTS_TIMEZONE` (an IANA name such as
`Europe/Berlin`), or UTC without it; a value that names no time zone is logged once at the start,
and UTC is used. The window follows daylight saving time.

The dashboard shows at every answer which run picked it up when ("not picked up" until one
confirms it), and the status "answer given" says whether the answers are picked up and the work on
them is not reported yet. Picked up does not mean done.

## The main session and messages

The main session works with the key of its manager access and starts no runs. It reads the
project with `projects_overview` (missions and tasks with their status and latest report, the
open questions with their age, the messages no run has picked up yet, and the active runs with the
tasks a mission run works on), the history of a mission or a task with `projects_read` (reports,
questions, answers, and messages, oldest first, with who picked each answer and message up when;
`limit` reads it in parts: an answer with `more` gives `next`, and `cursor` with it goes on
right after the last entry, without skipping or repeating entries of the same time; `since` reads
only the entries after a time), and a question or a message with `projects_get` (without
`run_token`). It sets no state. It answers questions and plans only when the owner lets it (see
below). Workers cannot send messages or read the project.

`projects_send` sends a message (`N-<n>`) to a mission or a task of the project; editors and
owners write one on the page of the mission or the task. A message has exactly one addressee and
is never passed on: one to a task reaches the task runs of the task and the mission runs that work
on it; one to a mission reaches the runs in the mission only, not the runs of its tasks. A mission
run names the tasks it works on with `projects_focus` (a report about a task names it too), and a
run that takes over a quiet or ended run takes over its tasks as well. Runs pick up messages like
answers: `projects_poll` returns them until the run confirms them with `projects_ack`, every run
for itself, and `projects_get` reads one again. A message answers no question and closes nothing;
a text that holds the token of a run is refused. The pages show at every message its sender and
which run picked it up when.

## The main session plans

On the page Agents the owner switches on "May plan" for a manager access (it is off for a new one).
With it, and with the editor role, the main session plans the project:
`projects_create_mission` and `projects_create_task` create a mission (`M-<n>`) or an open task
(`T-<n>`, in a mission or in none), `projects_update_mission` and `projects_update_task` change the
title or the description of one (also of a task that is done; its state, mission, and number stay),
`projects_assign` moves tasks into a mission or, with `remove`, out of it (a task keeps its number,
reports, and questions; all of the tasks move or none), and `projects_release` and
`projects_withdraw` release a mission or a task to a worker access of the project or end that
release with the runs in it. With one worker access in the project it is the one; with several,
`access` names it by its ID (`projects_overview` lists them under `workerAccesses`, and under
`planning` whether the access may plan). `projects_start_prompt` does what the button "Copy start
prompt" does: it releases the context like `projects_release` and returns the addition to the start
prompt of a worker session in it, in English or German, the very text of the dashboard (the build
of the web interface writes it next to the bundle). It holds no key and no token.

Planning deletes nothing, sets no state, releases nothing to a manager access, and releases no
context that is done; nothing outside the project of its manager access is found.
Worker accesses and their runs never plan. Every change is in the action log and, with the main
session as its author, in the history of the missions and tasks it touched; the pages of a mission
and a task say who created it, and the page Agents says who released a context and who withdrew the
release. A release a person made is in the history as well, with that person as its author (an
account deleted since is named by no one); who revoked a release by hand is not stored.

## The main session closes

On the page Agents the owner switches on "May close" for a manager access (it is off for a new one,
and apart from "May plan" and "May answer"). With it, and with the editor role, the main
session closes a mission or a task with `projects_set_state` (`context`, `state` done) and opens it
again (`state` open), as people do in the dashboard. Closing a task ends its releases with the runs
in it, and those of its mission once every task there is done; closing a mission ends its releases
with their runs for good. The main session closes a mission only once it has tasks and all of them
are done (people may close any mission). Opening a mission again opens none of its tasks, and a
task in a closed mission is opened only after its mission. A state the context has already changes
nothing. Closing answers no question: the answer of `projects_set_state` names the open questions
of the context and its tasks (`openQuestions`), and those stay with the main session and do not go
to people while the context is done; they can still be answered, though no run picks the answer
up. In the dashboard, "Mark as done" asks first when the mission or task has open tasks, active
runs, or open questions. A run of a closed context, or of one whose release was withdrawn, is told
so with the reason when it calls, and `projects_start` names the reason too to an access that had
a run there. Every change is in the action log, with the main session as its author in the history
(and in `projects_inbox` and `projects_read`), and the pages of the mission and the task name the
main session as the one who set the state. `projects_overview` says under `closing` whether the
access may close. Worker runs, viewer keys, and manager accesses without "May close" are refused
with the reason; nothing outside the project of the manager access is found.

Closing is a tool of its own rather than a `state` of `projects_update_mission` and
`projects_update_task`: those change texts and need "May plan", while closing has a switch of its
own, rules of its own (a mission only with all of its tasks done, no task opened inside a closed
mission), and ends releases and runs. An owner can let the main session plan without letting it
close, and the other way round, and each refusal names the switch it lacks.

## The main session answers

On the page Agents the owner switches on "May answer" for a manager access (it is off for a new
one). With it, and with the editor role, the main session answers the questions of runs
first. It listens with `projects_inbox`: the open questions with their deadline, the new entries,
and `next_poll_s` (2 minutes while a question waits for it, 5 minutes while questions for people
are open, 10 otherwise); every call of a manager tool counts as the main session being active.
`projects_answer` answers with an option, a text, or both, and the worker run picks the answer up
with `projects_poll` as it would the one of a person; `projects_escalate` hands a question on to
people with a short reason.

A new question goes to the main session for 20 minutes when a manager access that may answer was
active in the last 20 minutes; otherwise it goes to people at once. One the main session leaves
for 20 minutes goes to people as well, and so does every question it has when no manager access
that may answer is left. People may answer a question at any time; the first answer counts, and a
later one of the main session is refused. The pages name the sender of every answer (a person or
the main session) and show in the history why a question went to people. Worker runs and viewer
keys never answer, and nothing outside the project of the manager access is found.

## The inbox of the main session

One call of `projects_inbox` reads every project the key is the manager access of, each entry and
question with its project; `project` narrows it to one. The server keeps the place of each manager
access in each project: a call without `cursor` gives what came after the entries the access was
last given and moves its place on to the last entry it gives, so nothing comes twice, a full page
(`more`) goes on with the next call, and a main session that restarts goes on where it left off.
The first call of an access starts at the oldest open question of the project, or 20 minutes back
if that is earlier. A call with `cursor` (from an earlier answer) reads after it, to read again or
to page, and leaves the place as it is.

With `wait_s` (up to 50 seconds) a call that finds nothing new waits on the server and answers as
soon as an entry comes in one of its projects (a question, an answer, an escalation, a report, a
message, a change to the plan), or with nothing once the time is up; questions it gave already do
not end the wait. A main session with nothing else to do calls it again and again instead of
sleeping between calls; one with other work calls it without `wait_s` after `next_poll_s`. While a
call waits it holds no connection to the database and keeps no other call waiting: a change wakes
it in the process that stored it, and it looks again every 10 seconds by itself (for a question
whose time with the main session is up, or a change stored by another process).

A call without `cursor` moves the place on before its answer travels back: should the answer be
lost on the way (a client that gives up sooner than `wait_s`), the entries in it do not come again
without a cursor. Give the client more time than `wait_s`, and keep the `cursor` of the last answer
to read again after it if one is lost.

## Moving tasks, branches, and the board

A task moves to another project of its workspace: an editor or owner with the button on the page
of the task, the main session with `projects_move_task` (`task`, `project`: the ID of a project the
key is the manager access of, with "May plan" in both projects). It keeps its number, its reports,
questions, answers, and messages; it leaves its mission, its releases end, and the mission runs that
worked on it no longer do. The history of the task, of the mission it left, and the inbox of both
projects name the move with who made it. A move is refused while a run works in the task, while one
of its questions is open, and into a project with a task of the same source ID (the ID a task
brought from an earlier import of a backlog file, shown in the backlog). Its history stays
with it when the project it left is deleted: runs and releases do not go with their access, so the
runs of the deleted project end and stay with what they reported, asked, and picked up about the
task (under the label their access had), its releases stay in its history, and the changes to the
plan about it keep the numbers of the missions they name. Runs left with nothing go with the
project. A run whose access is gone is never used again.

A mission and a task have a git branch and the link to their pull request. A run sets the branch
of its context with `projects_report` (`branch`, with any kind of report), the main session sets
both with `projects_update_mission` and `projects_update_task` (`branch`, `pr`; an empty text clears
it), and people on the page of the mission or the task. A branch follows the rules of git for the
names of branches (at most 200 characters), a pull request is an https link (at most 2048
characters, no user or password in it); neither may hold a key or a token, and a value that breaks
a rule is refused without being repeated. The server never looks either up. Each change is in the
history with who made it and the value before and after; the same value again is no change.

The board view of a project shows its open tasks in four columns, read from left to right as the
way of a task: not started; in progress (running, quiet, or with an answer not continued yet);
waits for an answer (a question with people or with the main session); and reported done. Showing
all tasks adds a column of the tasks set done. Each card keeps its exact status, its mission, its
area, and its branch and pull request. A line above the columns names a mission with a question
about the mission itself, or at work while none of its tasks is. The status comes from reports and
questions, so cards are not dragged. The board and the backlog share their filters (state, mission,
and a search in titles and source IDs); on a phone the board shows one column at a time.

## Installing

The suite `manypens` brings Projects along, and so does the image of ManyPens
(`ghcr.io/manypens-hq/manypens`). Next to ManyPens Core alone it is installed on its own, in the
version of the core:

```bash
pip install "manypens-core==0.4.0" "manypens-projects==0.4.0"
```

The next `manypens migrate` (or `manypens init`, which runs at every start of the image) creates
the tables of Projects; the log names their revision. A database of an earlier installation of
Projects keeps its data: its chain of migrations has the same revisions (`projects_0001` …) and
is migrated further from where it stands. See [Installation](installation.md) for updates and
backups.

Projects needs the Python package `tzdata` for the time zones of the quiet hours where the system
has none; `manypens-projects` requires it. In a container, the time zone of the quiet hours comes
from the setting `MP_PROJECTS_TIMEZONE` in the environment of the container, for example in a file
`docker-compose.override.yml` next to [the Docker Compose file of
ManyPens](examples/docker-compose.yml):

```yaml
services:
  manypens:
    environment:
      MP_PROJECTS_TIMEZONE: ${MP_PROJECTS_TIMEZONE}
```

with `MP_PROJECTS_TIMEZONE=Europe/Berlin` in `.env`. A line in `.env` only fills the `${...}`
placeholders of the Compose files; without the entry under `environment` the container does not
see it, and the quiet hours of workspaces that have not set their own run in UTC.
`docker compose exec manypens printenv MP_PROJECTS_TIMEZONE` shows what the container has.

## Accesses move to agents (projects_0015)

The migration `projects_0015` gives every active access an agent of the workspace; before it, an
access belonged to an access key and had a free label. It needs the agents of the platform
(`core_0004`), and `manypens migrate` runs it after them:

1. Each label and role of a workspace becomes one agent (labels are compared without case and
   extra spaces): its name is the label, its handle is made of the label (umlauts written out,
   `-2`, `-3` … when the handle is taken), its role is `editor`, its instructions are empty. An
   access without a label gets an agent per key and role, with the handle `agent-<n>`, named like
   the key ("Agent <n>" when the key is gone). An agent that a
   person made before with that handle, or with the label as its name, takes the group instead
   of a new one; a disabled agent never does.
2. The same label as worker and as manager makes two agents (the manager one gets `-manager` in
   its handle).
3. Every key of an access of the group may act as its agent from then on (`agent_keys`); a key
   that is gone is left out. The switches of a manager access stay as they were.
4. When one agent has several active accesses to one project, the oldest stays with its switches
   (may plan, may answer, may close). The others end with their open runs and their switches;
   their active releases end, and the oldest access gets a release for each context it lacked.
5. An access that ended before keeps its label and gets no agent.

`manypens migrate` names the agents it created and took over and every access that ended, under
the line of the chain. After it, a key works with Projects only as an agent: a client calls
`agent_start` with the handle of its agent (the page Agents of the project and `agent_list` name
it) and gives `agent_token` in every call. The handle of an agent comes from the label of its
accesses and stays; its name can be changed afterwards on the pages of the agents.

## Going back

The tables of Projects are a chain of migrations of their own (`projects_0001` …). `manypens
migrate --chain projects --to REVISION` takes them back to an earlier revision, or to `base`, and
up again; plain `manypens migrate` brings them to the newest. Every migration says what its
downgrade deletes (`downgrade_loses`): going back lists it, asks for the name of the chain (`--yes`
in scripts), and is refused while something would be lost, unless `--discard` accepts it. What
counts is what the earlier schema cannot keep, such as projects, runs and what they picked up,
answers, the switches of an access, notes for the worker, or the quiet hours of a workspace; what
Projects works out again by itself (the interval given to a run, how far the main session read its
inbox) or takes from other rows (the label of an access, the number of a mission) does not.
Going back below `projects_0015` gives each access the key it had, and an access made for an agent
the oldest key that may act as the agent; one with no such key, or whose key has another active
access to the project, ends with its releases and runs, which the list names. The agents stay
with the platform.

Without Projects: take its tables back to `base` first (`manypens migrate --chain projects --to
base`), then uninstall `manypens-projects`.
