# Operations

Day-to-day operation of a ManyPens installation: starting and stopping,
accounts, mail, what to expect of large boards, and moving the data
elsewhere. For the first installation see [Installation](installation.md).

## Starting and stopping

Start the server with `manypens serve`, and only with it (the reasons are in
[Installation](installation.md#running-as-a-service)). It first runs pending
migrations of the database, then listens. `GET /api/health` answers
`{"status":"ok","database":"ok","version":"…"}` once it is ready, and 503 if
the database cannot be reached.

Stop it with SIGTERM or SIGINT (Ctrl+C). A stop takes at most 8 seconds from
the signal to the end of the process:

- The server accepts no new connections.
- Open boards in browsers (WebSockets) and open streams of MCP clients are
  closed at once. They do not hold the stop up.
- Requests that are running may finish for up to 7 seconds. A request that
  still runs then is cancelled and answers 503. In practice only long work is
  affected: the export or import of a large board, a PNG of a large board.
  When that happens uvicorn writes one line at the level ERROR,
  `Cancel N running task(s), timeout graceful shutdown exceeded`. It is
  expected and means that the requests named in the lines after it were cut
  off. An import that was cut off before it was being stored answers 503 and
  stores nothing, so it can simply be repeated. One that was already
  committing is stored completely and still gets its normal answer, unless
  the database takes longer than a fraction of a second to commit; then the
  connection ends without an answer.
- Mail that is still being sent is cut off and not sent again after the
  restart; see [below](#what-a-stop-or-crash-loses).

The 8 seconds are below what service managers wait before they kill a
stopping process: systemd waits 90 seconds by default (no `TimeoutStopSec`
needed), Docker 10 seconds (no `stop_grace_period` needed). If you set a
shorter time yourself, keep it above 8 seconds.

A second stop signal during the stop changes nothing; the stop goes on and
ends within the same 8 seconds.

### Restarting with people and agents connected

A restart is safe at any time. Every change to a board is stored before the
others see it.

- Browsers with an open board notice that the connection ended, reconnect by
  themselves once the server is back, and bring along what was drawn in the
  meantime.
- MCP needs no session on the server: every request of an agent stands on
  its own. A tool call that was running during the stop fails or answers 503,
  and the agent repeats it. An MCP client that keeps a stream open sees it
  end and connects again.
- The counters of all [limits](configuration.md#limits) start again at zero.
- People stay signed in.

### What a stop or crash loses

- **Mail in flight.** An invitation or reset mail that has not left when the
  time of the stop is over is not sent, and not sent again later. The log
  says so (without the address). The administrator sends the invitation
  again; the person asks for a new reset link.
- **Reset links in their first seconds.** After "Forgot your password?", the
  link and its mail are created at a random moment 1 to 5 seconds after the
  request (so that the answer does not reveal whether the address has an
  account). On a stop this pending work starts at once and gets the time of
  the stop. If the process is killed or crashes in that window, the link is
  never created; the person asks again.
- **Long requests**, as described above.
- **Events for slow receivers.** A [receiver of events](extending.md) gets
  the events after the request that reported them, from a queue. What it has
  not got when the time of the stop is over is not delivered; the log says
  how many events that were at most (the event a receiver was still busy
  with counts among them).

## Mail and links without a mail server

Without `smtp_host` ([Configuration](configuration.md#mail)) ManyPens sends
no mail. It says so once at startup and then writes every link it would have
mailed to its log, as one line:

```text
WARNING:  manypens.mail: MAIL (not sent, no SMTP server configured) to=ben@example.org subject="Invitation to ManyPens" link=http://127.0.0.1:8100/register#token=…
```

Whoever can read the log can use these links: an invitation link creates an
account, a reset link sets a new password. **Protect the log like a
password** (with systemd, the journal is readable by root and the group
`systemd-journal`), or configure a mail server.

Besides the log:

- **Invitation links**: administrators always see the link of an invitation
  they just created and can copy it, with or without a mail server (useful
  when the mail ends up in spam).
- **Reset links**: only without a mail server, an administrator can create a
  reset link for an account in the administration area ("Create password
  reset link") and pass it on. With a mail server this is refused; the person
  uses "Forgot your password?" themselves. The page "Forgot your password?"
  looks the same either way and does not tell whether mail is set up.

## Accounts and invitations

### Invitations

New accounts are created only through invitations. An administrator enters an
email address under Administration → Invitations; the person gets a link,
chooses a name and a password, and has an account.

- A link is valid for 14 days and works once.
- A new invitation for the same address replaces the open one; the older link
  stops working. If an administrator invites an address again at the very
  moment the person is registering with the older link, that registration
  fails (the page says the invitation is invalid); the person uses the new
  link.
- An address that already has an account cannot be invited.
- The administration area lists the invitations with their state (open, used,
  expired).

An account is not in any workspace at first. Its owner can create workspaces
or be added to one. The owners of a workspace can rename it (workspace →
Members → Rename workspace); members see the new name at their next load of a
page.

### Adding members to a workspace

The owners of a workspace add members by email address (workspace → Members →
Add member) and give them a role: owner, editor, or viewer.

An owner can add only people who already share some workspace with them.
An administrator can add any account. For every other address the answer is
the same, "No account you can add has this address", whether the address has
no account, the account is disabled, or the two share no workspace; that way
nobody can test which addresses have accounts.

So a new team starts with an administrator:

1. The administrator invites the people.
2. The administrator creates a workspace, adds them, and makes at least one
   of them an owner.
3. The administrator can then remove themselves from the workspace. (The last
   owner of a workspace cannot be removed or lose the role.)

From then on the owners manage the workspace alone, and they can add each
other to further workspaces. Someone who was removed from the only workspace
they shared with the others can come back only through an administrator.

Removing an owner from a workspace, or taking the owner role away, revokes
the access keys that person created there; the web interface asks before it
does that.

### Disabled accounts

An administrator disables an account under Administration → Accounts, after
a question that names what ends with it.

- All its sessions end at once, open boards included.
- All access keys the account created are revoked; agents that use them lose
  access with their next call.
- All apps the account connected with OAuth are disconnected, in the same
  way ([MCP](mcp.md#connected-apps)).
- Signing in fails exactly like a wrong password: the same message ("Email
  or password is wrong.") and the same error code (`invalid_credentials`).
  The person is not told that the account is disabled; they learn it from
  you.
- No reset link is created for it, neither by mail nor by an administrator.
- Administrators cannot disable themselves, so there is always one left.

Enabling the account again lets the person sign in; revoked keys stay
revoked, and disconnected apps have to be connected again. Accounts cannot
be deleted.

### Password resets

- A reset link is valid for 1 hour and works once. A newer link for the same
  account replaces the older ones, with one exception: a link the person
  asks for ("Forgot your password?") does not replace a link from an
  administrator, since anyone who knows the address can ask for one. Setting
  a new password through any of them makes the others stop working.
- Setting a new password ends all sessions of the account. Its access keys
  stay valid; the page says so. If an account may have been taken over,
  disable it instead ([Security](security.md#if-an-account-is-taken-over)).
- Setting a new password also disconnects the apps the account connected
  with OAuth; the page after the reset says how many, if there were any.
- At most 5 requests per email address and hour
  ([Configuration](configuration.md#limits)).

## A demo workspace for visitors

An instance can show itself to visitors without an account: an administrator
marks one workspace as the demo under Administration → Demo workspace. It is
off until then, and there is at most one.

1. Create a workspace and fill it the way visitors should first see it: boards,
   folders, a project with missions and tasks.
2. Under Administration → Demo workspace choose it and the interval of the
   reset (15 minutes to 24 hours, 1 hour by default), and choose **Set up as
   demo**.
3. Choose **Save the current state**. Every reset goes back to this state;
   save again whenever you change the starting content.

From then on the sign-in page has the button **Try the demo without an
account**, and `/demo` leads in directly. Each visitor becomes a guest with an
account of its own, signed in for 24 hours (`MP_GUEST_SESSION_HOURS`), and
lands in the boards of the demo.

What guests may do there: draw, create, rename, copy, and move boards, create
and rename folders, and read Projects. What they may not: delete boards or
folders, create read
links, invite people or see the members, create access keys or agents,
change the settings of the workspace or their own account, open the
administration area, upload images or import files above 1 MB, or reach any
other workspace. The details are in [Security](security.md#guests-of-the-demo-workspace).

The reset runs in the server at its interval and puts the saved state back:
boards come back with their saved content and names (boards added since go,
deleted ones come back), folders as saved, and the projects, missions, and
tasks of Projects as saved. Everything else Projects holds in the workspace
goes with each reset: accesses of agents, releases, runs, reports, questions,
and messages; its quiet hours stay. Save the state again after installing a
further tool: until then each reset leaves the workspace without content of
that tool. Read links of saved boards keep working. Open
boards reload with a note, and guests stay signed in. Other workspaces are not
touched. Each reset writes a line to the server log naming the tools it put
back and those it left as they are (a tool without support for the demo); an
administrator can also reset at once with **Reset now**.

**End the demo** turns the workspace back into an ordinary one as it is at
that moment: the way in disappears, every guest is signed out and deleted,
and the saved state is deleted. Choosing another workspace as the demo does
the same for the former one. These changes, and saving the state, are in the
admin log.

## Cleaning up old data

The server removes data that has ended by itself, at its start and then once
an hour:

- sessions, once they have ended,
- reset links, once they are used or expired, and all of them while
  another sign-in provider than `password` is chosen (`auth`), so that no
  link from before a switch works again after a switch back,
- invitations, 30 days after they were used or expired (until then the
  administration area still shows what became of them),
- sessions as agents ([MCP](mcp.md#agents)), once they have ended or after
  a day without a call,
- guests of the demo workspace, once their session has ended,
- of OAuth: pending requests of the consent page, codes, and tokens once
  they have expired; registered clients that nobody connected within 24
  hours; and clients without a valid connection that were not used for 90
  days.

Images go once no board shows them any more, after their last board was
deleted, unless the saved state of the demo workspace shows them: their rows and their files in `images/`, checked at the same times.
Files in `images/` that belong to no image (an import or upload that was cut
off between saving a file and storing it) and unfinished files (`*.tmp`, from
a save that was cut off) are removed once they are older than an hour.

Nothing else is removed automatically. The action log of the agents and the
admin log grow with use. Boards stay until an owner deletes them.

An entry of the admin log is written with the change it records. If the
database refuses it, it is tried once more; if that fails too, the change
stands, the log has a line at the level ERROR that names the event, and
`GET /api/admin/actions` counts the missing entry in `missedEntries`
(`count` and `lastAt`, since the server started).

## Sign-ins need CPU and memory

Passwords are hashed with Argon2id (time cost 3, 64 MiB of memory, 4 lanes).
Every sign-in attempt computes one hash, for a wrong address too, so that the
answer time reveals nothing: about a tenth of a second of four CPU cores and
64 MiB of memory for its duration.

- Setting passwords (setup, registration, reset) is limited to one hash at a
  time per four CPUs available to the process; more wait in turn.
- Checking passwords at sign-in is not limited that way, on purpose: a queue
  there would make answer times depend on other people's sign-ins. What
  bounds it are the limits on sign-ins: 30 attempts per client address and
  minute, 10 per account and address in 15 minutes.

Many sign-in attempts at the same moment from many addresses therefore use
all CPU cores and 64 MiB each for a moment, and everything else gets slower
meanwhile. A small server (2 cores, 4 GB) handles normal use; if you expect
bursts of sign-ins or run in a container with a tight memory limit, plan for
64 MiB per concurrent sign-in.

## The search index

The search of the web interface and the MCP tool `search` read an index in the database, which
the server keeps up to date as boards, projects, missions, tasks, and questions change. It
rebuilds the index by itself:

- at every start, in the background, for every pen whose index is missing or was built by an
  earlier version (the search finds less until it is done; the log says `Search index of draw
  rebuilt: … entries`);
- with `manypens migrate`, for the same pens, before the server starts;
- for one workspace, after changes came faster than the index could take them, or when it failed
  on one (the log says so).

If hits are missing all the same (the server stopped while changes still waited for the index),
rebuild it while the server runs or stops:

```bash
manypens search rebuild
manypens search rebuild --workspace 4b0e8f9a-2c41-4d7e-9a35-6f1b2c3d4e5f
```

`--workspace` takes the whole ID of a workspace, not the beginning of it: the
ID is in the address of the workspace in the browser
(`/draw/w/<ID>`, also `/projects/w/<ID>`). With Docker, run the command in
the running container (`docker exec manypens manypens search rebuild`) or,
with the container stopped, in a new one on the same volume
(`docker run --rm -v manypens-data:/data ghcr.io/manypens-hq/manypens:latest search rebuild`).

The command takes the data directory (`--data-dir`) and the database like `manypens migrate`,
rebuilds the index of every pen (in every workspace, or in the one named), says how many entries
each has, and needs one connection to the database. A large installation takes a while: the command
reads every board. What changes in the running server while the command runs may be indexed as the
command read it: a board or a task changed meanwhile shows the earlier text until its next change,
and one deleted meanwhile can stay among the hits; running the command again, or with the server
stopped, brings the index up to date. A board whose content cannot be read is found by its name
only, and the log names it. A board whose reading ends the worker process (it runs out of memory)
stops the rebuild with an error; the rebuild at the next start stops there as well until the board
is repaired or deleted.

## Known limits

- **One board** holds at most 50,000 elements. A line or arrow has at most
  10,000 points, a freehand stroke 20,000, a text 10,000 characters.
- **Opening a very large board** delays live updates for everyone on the
  server for a moment. It becomes noticeable around 50,000 elements: up to
  about 0.5 seconds when the board is loaded and four people open it at
  once, while others edit; people who open it later add hardly any delay.
  Someone who opens a board gets the whole board as it was when the server
  last built it for an opening, followed by the changes made since, so the
  board can show an earlier state for a moment before it catches up. A
  change made in that moment is merged like any change made at the same
  time by two people.
- **Importing** a file takes time in proportion to its size: seconds for
  ordinary boards, up to about 11 minutes for a file at the default limit of
  25 MB without its images. The request stays open that long, so the reverse
  proxy has to wait ([Running behind nginx](reverse-proxy.md#nginx)). The
  upload itself has to arrive within 5 minutes, and a stalled upload is ended
  after 30 seconds without data.
- **One import at a time** per server; a second one is refused at once ("Too
  many imports are running") and can be repeated a few seconds later. Two
  exports can run at a time.
- **Exporting a board** reads and checks it in the worker processes that
  also read boards for agents, so it can wait behind their reads. An export
  that takes longer than 180 seconds there is stopped and the browser says
  that the export took too long; try again later.
- **Importing large files without a reverse proxy** is not supported. The
  server refuses a file above the limit before the browser has sent all of
  it, and without a proxy in between some browsers lose the answer: Firefox,
  for example, reports a network error instead of the message that names
  the limit, and the interface can then only say that the connection broke
  off during the upload. Run ManyPens behind nginx with the documented
  configuration ([Running behind nginx](reverse-proxy.md#nginx)); there the
  message arrives.
- **PNG for agents** (`draw_render_png`): only a few renderings run at a
  time on the server, and further ones wait; see [MCP](mcp.md#time-limits).
- **Board previews** (`GET /api/boards/{id}/preview`, a small picture of a
  board for the members of its workspace) are drawn one at a time, in a
  worker process of their own, so they never hold up the PNGs of agents. A
  board is drawn when its preview is asked for, once nobody has changed it
  for 30 seconds; until then the older picture is shown. A board that takes
  longer than 30 seconds to draw (around 20,000 elements on a machine with
  four cores) gets no preview until it changes. The worker process of the
  previews starts with the first preview and stays; within the time limit
  it needs up to about 0.7 GB of memory, beside the workers for agents. The
  previews are stored in the database, so a backup of the database holds
  them, and they are deleted with their board.
- **Fonts in server-side PNGs**: the server draws text with the fonts that
  come with ManyPens (the handwriting font, Noto fonts for other scripts and
  symbols, and Noto Color Emoji) and, for Chinese, Japanese, and Korean
  text, with a font of the system if it has one (see
  [Requirements](installation.md#requirements); the Docker image has none).
  Characters that no font contains appear as empty boxes in a PNG rendered
  for an agent; in the browser they look right. If a font of ManyPens is
  missing (an incomplete installation), the server logs a warning when it
  renders its first image.

## Pages of a board

A board has one or more pages (tabs), like the sheets of a spreadsheet. Each
page has its own elements and its own view; the bar at the bottom of the board
shows them, calm while there is only one. Editors add a page with **+**,
rename one with a double click (or F2), reorder them by dragging, and
duplicate, move, or delete the page shown from its menu (**⋯**). Deleting a
page asks first and deletes everything on it for everyone on the board; Ctrl+Z
brings it back for the person who deleted it. Undo and redo take back the
changes of this person on every page, also on a page not shown. A board has at
most 50 pages.
Boards from before pages have one page, and nothing about them changes.
The first page of a board is named "Page 1" in the language of the interface
until it is renamed; when a second page is added it keeps the name in the
language of whoever added it (an agent: the account its access key belongs
to). A suggestion of an agent that changes several pages marks each of them
in the bar while it is previewed, and the list of suggestions names them.

The address of a board names the page shown (`/draw/b/<id>?tab=<page id>`), so
a link opens the board at that page; a link without it opens the first page.
A read link shows the whole board; an owner can create one that opens at the
page shown ("Open at the page …" in **Read links**). Agents work with pages
over MCP ([MCP](mcp.md#tools)), and the search finds the content of every
page and names the page of a hit.

## Exporting and importing single boards

Every board can be saved as one file in the open format
[`manypens-board`](data-format.md) and loaded again, on the same or any
other ManyPens installation.

- **Export**: open the board and choose File → "Export as JSON" in its menu bar. The file holds
  every element and, embedded, the images they show; a board with several
  pages is written with its pages (`manypens-board/v3`). Everyone who can view
  the board can export it, including guests of a read link.
- **Import as a new board**: on the page of a workspace, "Import board from
  JSON file". The new board gets the name stored in the file. A name longer
  than a board name may be (100 characters) is refused, not shortened: edit
  it in the file. Needs the editor or owner role.
- **Import into an open board**: File → "Import JSON …". The elements
  are added on top of what is there, on the page shown; the pages of a file
  with several are added after the pages of the board (a board with nothing
  on it takes them as its own).
- **A Mermaid flowchart as a new board**: the same button, "Import board from
  JSON or Mermaid file", also takes a `.mmd` or `.mermaid` file. ManyPens
  lays the flowchart out and draws it as ordinary elements on a new board
  named after the file ([Mermaid flowcharts](data-format.md#mermaid-flowcharts)).

An import checks the whole file first. If anything is wrong, nothing is
imported, and the message names the place in the file. Imported elements get
new ids; groups and the bindings of arrows are kept.

What a board file does not hold: members and roles, access keys, read links,
and the action log. Those belong to the workspace and the installation, not
to the board.

## Updating Projects to agents

With ManyPens Projects installed, the update to 0.4.0 moves the accesses of Projects from access
keys to agents (the migration `projects_0015`, see [Projects](projects.md#accesses-move-to-agents-projects_0015)).
Before it, take a backup and look at the labels of the accesses on the page Access of each
project: each label and role becomes an agent, whose handle is made of the label and stays (its
name can be changed afterwards). `manypens migrate`, or the start of the new version, lists under
the line of `projects` how many agents it created and took over, and each access that ended
because its agent had an older one in the project. Then every client of Projects calls
`agent_start` with its agent before its first Projects call, including the main session with the
key of its manager access.

## Going back to an earlier version

A newer version of ManyPens migrates the database when it starts, and an
older version does not open a database that a newer one has migrated. The
safe way back is the [backup](installation.md#backups) from before the
update. Without one, the newer version can take the database back to an
earlier revision of its migrations, one chain at a time (`core` for the
platform, `draw` for the whiteboard, or the name of an extension):

```bash
sudo systemctl stop manypens
sudo -u manypens /opt/manypens/venv/bin/manypens migrate --data-dir /var/lib/manypens --chain core --to core_0002
```

`--to` takes a revision of the chain; a revision that no chain has is
refused with the list of the revisions of every chain, and the changelog
names the migrations of each release. `--chain` is needed only for
`--to base`, which removes every table of the chain (the platform only after
the tools, whose tables refer to its own, also those of a tool that is not
installed any more). A later revision than the current one migrates forward,
like `manypens migrate`; the chain of a tool only once the platform has
tables.

Going back lists the migrations it undoes and what each one deletes, names
the command for a backup of the database, and asks for the name of the
chain; `--yes` goes on without asking, for scripts. Nothing changes when:

- a downgrade would delete data that the earlier revision cannot keep, such
  as the OAuth connections when `core_0002` is undone, or the mark of the
  reset links an administrator created when `core_0003` is undone, or the
  agents when `core_0004` is undone (the entries of the action log stay, as
  entries of their keys), or the accesses of Projects made for agents that no
  key could take over when `projects_0015` is undone. The list
  names them. `--discard` goes back all the same and deletes them; it does
  not replace the confirmation (`--yes --discard` in a script).
- a migration to undo does not say what its downgrade deletes (an extension
  that does not declare it, see [Extending](extending.md#tools)). Restore the
  backup instead.
- the platform would go below a revision that an applied migration of a tool
  needs (`requires_core`); the message names the chain to take back first.

Then start the older version. `manypens serve` and `manypens migrate` of the
newer version would migrate the database forward again.

### From 0.4 back to 0.3

0.3 knows the revisions `core_0003` and `draw_0002` and no Projects. Take
back the chains of 0.4 in this order, with the commands of 0.4 and the
server stopped: Projects first (its tables refer to those of the platform),
then the whiteboard, then the platform.

```bash
sudo systemctl stop manypens
sudo -u manypens /opt/manypens/venv/bin/manypens migrate --data-dir /var/lib/manypens --chain projects --to base
sudo -u manypens /opt/manypens/venv/bin/manypens migrate --data-dir /var/lib/manypens --chain draw --to draw_0002
sudo -u manypens /opt/manypens/venv/bin/manypens migrate --data-dir /var/lib/manypens --chain core --to core_0003
```

Each command lists what it undoes and asks for the name of its chain. Where
the list names data that 0.3 cannot keep (folders of boards or agents, for
example), the command stops and changes nothing until you add
`--discard`. Then install 0.3 into a new virtual environment
([From 0.3 to 0.4](installation.md#from-03-to-04) says why the old one does
not do) and start it.

With Docker, stop the container and run the three commands in a container of
the 0.4 image on the same volume. Start each with `manypens`: the image then
runs it as it is given, without the `manypens init` that would migrate the
database forward again first.

```bash
docker stop manypens
docker run --rm -it -v manypens-data:/data ghcr.io/manypens-hq/manypens:latest manypens migrate --chain projects --to base
docker run --rm -it -v manypens-data:/data ghcr.io/manypens-hq/manypens:latest manypens migrate --chain draw --to draw_0002
docker run --rm -it -v manypens-data:/data ghcr.io/manypens-hq/manypens:latest manypens migrate --chain core --to core_0003
```

Use the tag of the 0.4 version you run, and with Docker Compose the name of
its volume (`docker volume ls`). Then create the container again with the
tag `0.3.0` (with Docker Compose: `MANYPENS_TAG=0.3.0` in `.env`).

## Moving to another installation

There are two ways to move the data of a ManyPens installation to another
one, for example to a new server or from SQLite to PostgreSQL.

### The whole installation

This moves everything: accounts, workspaces, boards, images, keys, logs.

1. Install the same or a newer version of ManyPens on the new machine
   ([Installation](installation.md)).
2. Stop the old server, then copy its data directory:

   ```bash
   sudo systemctl stop manypens
   sudo sh -c 'umask 077; tar -C /var/lib -czf manypens-data.tar.gz manypens'
   ```

3. Unpack it on the new machine and start the server with that directory:

   ```bash
   sudo tar -C /var/lib -xzf manypens-data.tar.gz
   sudo -u manypens /opt/manypens/venv/bin/manypens serve --data-dir /var/lib/manypens
   ```

   The commands use the paths and the user of
   [Running as a service](installation.md#running-as-a-service); with its unit
   installed, `sudo systemctl start manypens` starts the server instead. The
   directory must belong to the user who runs the server. `manypens serve`
   migrates the database if the new version is newer.

With PostgreSQL, the database travels separately: dump it on the old server
and restore it into an empty UTF8 database on the new one, created as in
[PostgreSQL](installation.md#postgresql), then copy the data directory (for
`manypens.toml` and `images/`) as above and correct `database_url` in
`manypens.toml`. Both commands connect as the user of `database_url`
(`manypens` here, on the host `127.0.0.1`) and ask for its password, which
`PGPASSWORD` or a line in `~/.pgpass` gives without asking:

```bash
# on the old server
(umask 077; pg_dump -U manypens -h 127.0.0.1 -Fc -f manypens.dump manypens)
# on the new server
pg_restore -U manypens -h 127.0.0.1 --no-owner --role=manypens -d manypens manypens.dump
```

The tables have to belong to the user of `database_url`. `--no-owner
--role=manypens` makes them its own, also when another role runs the
restore (the superuser `postgres`, for example). Tables restored without it
belong to whoever ran `pg_restore`: `manypens migrate` and `manypens serve`
then stop with a message that the database refuses the user. Drop the
database, create it empty again, and restore it as above.

If the address changes, set `base_url` to the new one. People stay signed in,
and access keys keep working; agents only need the new address.

A copy made this way stays on the same kind of database. To change from
SQLite to PostgreSQL or back, move the boards as described next.

### Single boards

This moves the content, board by board, between two installations, whichever
database each of them uses. The importing installation has to know the format
of the file ([Board format](data-format.md)):

1. On the old installation, export each board
   ([above](#exporting-and-importing-single-boards)).
2. On the new installation, create the accounts and the workspace, and import
   each file as a new board.

The boards arrive complete: every element with its position, style, groups,
and arrow bindings, and every image. Accounts, memberships, access keys, and
read links are not part of a board file; set them up again on the new
installation and give the agents new keys.
