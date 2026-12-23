# Installation

ManyPens is one Python package. It brings its web interface with it and, by
default, keeps its data in an SQLite database in one directory. There is
nothing else to install. A [Docker image](#docker) holds the same package.

## Requirements

- Python 3.12, 3.13, 3.14, or 3.15, a released version: with a pre-release
  (such as 3.15.0b4) some packages ManyPens needs may not install or run.
  Debian 13, Ubuntu 24.04 or newer; on older systems install a newer Python, e.g. with `uv python install 3.12`, and use
  `python3.12` in place of `python3` below (if the shell does not find it,
  `uv python find 3.12` prints its path).
- Linux or macOS. These are the systems ManyPens is tested on; Windows is not
  tested.
- The module `venv` of Python, for the virtual environment. On Debian and
  Ubuntu it is a package of its own: `sudo apt install python3-venv`.
- For anything beyond a trial on your own machine: a reverse proxy that
  provides https. See [Running behind nginx](reverse-proxy.md).
- Optional: a font with Chinese, Japanese, and Korean characters, for the
  PNG images the server renders for agents (no such font comes with
  ManyPens; without one these characters appear as empty boxes there, the
  browser is not affected). On Debian and Ubuntu:
  `sudo apt install fonts-noto-cjk`. The server looks for it through
  fontconfig (`fc-match`) and in the usual places of the font packages when
  it renders its first image, so a font installed later is used after a
  restart; macOS and Windows have one already. The Docker image comes
  without it.

## Install and start

Install ManyPens into a virtual environment. Current Debian, Ubuntu, and
Homebrew systems refuse `pip install` outside of one (with the error
`externally-managed-environment`).

```bash
python3 -m venv ~/manypens-venv
source ~/manypens-venv/bin/activate
pip install manypens
manypens init
manypens serve
```

`source ~/manypens-venv/bin/activate` puts the command `manypens` on the
`PATH` of that shell. In a new shell, run that line again before any
`manypens` command on this page, or call the command with its path:
`~/manypens-venv/bin/manypens`. The virtual environment can be in any
directory; [Running as a service](#running-as-a-service) uses
`/opt/manypens/venv`.

`pipx install manypens` and `uv tool install manypens` work as well. Both
create the virtual environment themselves and put `manypens` into
`~/.local/bin`.

`manypens init` creates the data directory with the configuration file
`manypens.toml`, which holds a generated secret, and the database:

```text
Created /home/you/.local/share/manypens/manypens.toml with a generated secret (readable only by you).
Data directory: /home/you/.local/share/manypens
Database: sqlite:////home/you/.local/share/manypens/manypens.sqlite3
The database was migrated from a new database to revision core_0006 (6 migrations).
The tables of the tool draw were created at revision draw_0006 (6 migrations).
The tables of the tool projects were created at revision projects_0016 (16 migrations).
Search index of draw rebuilt: 0 entries
Search index of projects rebuilt: 0 entries

Next: create the first admin account.
  1. Start the server: manypens serve
  2. Open http://127.0.0.1:8100/setup
     (if you start the server with --host or --port, at that address instead)
  3. Enter the setup key that the server prints at startup.
```

Running `manypens init` again is safe: an existing `manypens.toml` is never
replaced, and the database is migrated.

`manypens serve` starts the server on `http://127.0.0.1:8100`, reachable from
the same machine only. Stop it with Ctrl+C.

## The first admin account

As long as no account exists, the server prints a setup key each time it
starts:

```text
Setup key (one-time, for the first admin account): ABCD-EFGH-IJKL-MNOP-QRST-UVWX-YZ
```

Open `http://127.0.0.1:8100/setup`, enter the key, your email address, your
name, and a password of at least 10 characters. This account is an
administrator. The key works once; every start before the setup prints a new
one and makes the previous one invalid. The server prints it once it listens:
a start that fails, for example because the port is in use, prints none, and
the previous key stays valid.

All further accounts are created through invitations, which an administrator
sends in the administration area (see
[Operations](operations.md#accounts-and-invitations)). Nobody can register
without one.

## The data directory

Everything ManyPens stores is in the data directory:

| File | Content |
|---|---|
| `manypens.toml` | the configuration, with the secret of the installation |
| `manypens.sqlite3` | the database (with SQLite, the default); next to it `manypens.sqlite3-wal` and `manypens.sqlite3-shm` while the server runs |
| `images/` | the uploaded images; created with the first uploaded image |

Its default location depends on the system:

| System | Data directory |
|---|---|
| Linux | `$XDG_DATA_HOME/manypens`, without that variable `~/.local/share/manypens` |
| macOS | `~/Library/Application Support/manypens` |

Choose another one with the option `--data-dir PATH` of every command, or with
the environment variable `MP_DATA_DIR`:

```bash
manypens init --data-dir /var/lib/manypens
manypens serve --data-dir /var/lib/manypens
```

The option wins over the variable. Use the same directory for every command.

The data directory holds the password hashes, the hashes of sessions and
access keys, and the content of every board. Everything ManyPens creates
there is for its owner only, whatever the umask of the process is: the
directory itself if it does not exist yet (mode 0700), `manypens.toml`, the
database file with the two files next to it (0600), the directory `images/`
(0700), and the images (0600). Parents of the data directory that do not
exist yet are created with mode 0700 as well: for `--data-dir
/srv/new/manypens`, `/srv/new` too. Create a parent yourself first if other
users have to enter it.

The two files next to the database file (`-wal` and `-shm`) are created by
SQLite with the mode of the database file. Next to a database file that
exists already and is more open, they are as open as that file. The warning
at the start names the database file only; run `chmod 600` on all three.

ManyPens never changes the mode of something that exists already. If you
create the data directory yourself, create it with mode 0700. When the
directory, `manypens.toml`, the database file, or `images/` can be accessed
by the group or by other users, `manypens init`, `manypens migrate`, and
`manypens serve` print a warning that names the path and the command that
closes it, for example `chmod 700 /var/lib/manypens`. On Windows, which has
no such modes, nothing is set and nothing is checked.

## PostgreSQL

SQLite is the default and is enough for one team on one server. To use
PostgreSQL instead, install ManyPens with its driver:

```bash
source ~/manypens-venv/bin/activate
pip install "manypens[postgres]"
```

With pipx or uv, name the extra when you install:
`pipx install "manypens[postgres]"` or `uv tool install "manypens[postgres]"`.
pipx leaves an existing installation as it is; add the driver to one with
`pipx install --force "manypens[postgres]"`.

Create the database with the encoding UTF8, exactly as below. `manypens
init`, `migrate`, and `serve` refuse a database with any other encoding
(SQL_ASCII, LATIN1, ...) before they change anything: they say so and end
with exit code 2. With LATIN1, for example, storing a character outside that
encoding would fail later, in the middle of use.

```sql
CREATE USER manypens PASSWORD 'choose-a-password';
CREATE DATABASE manypens OWNER manypens ENCODING 'UTF8' TEMPLATE template0;
```

Then put the URL of the database into `manypens.toml` in the data directory
(`manypens init` creates the file) and create the tables:

```toml
database_url = "postgresql+psycopg://manypens:choose-a-password@127.0.0.1:5432/manypens"
```

```bash
manypens migrate
```

The URL starts with `postgresql+psycopg://`. `manypens migrate` creates the
tables and says what it did, and which database it used. The
`manypens init` that wrote the file ran before the URL was set and created an
SQLite database in the data directory, which is no longer used; you can
delete `manypens.sqlite3`. The images stay in the data directory with
PostgreSQL too.

**The URL has to reach every command.** `manypens init` does not write a
database URL into `manypens.toml`, also not one it got from the environment
variable `MP_DATABASE_URL`. If you use the variable instead of the file, set
it for `manypens init`, `manypens migrate`, and `manypens serve` alike (in the
unit of the service, for example). A `manypens serve` that does not get the
URL uses the SQLite database in the data directory, and creates an empty one
if there is none, without a warning. Each command says which database it uses
(`Database: postgresql+psycopg://manypens:***@127.0.0.1:5432/manypens`);
check that line after the first start. `manypens init` reminds you of this:
when it gets the URL from `MP_DATABASE_URL` or `MP_DATABASE_URL_FILE` and
`manypens.toml` sets no `database_url`, it prints a note that names the
variable (never the URL) on stderr.

There is no tool that copies an existing SQLite database into PostgreSQL. To
change the database of an installation that is in use, see
[Moving to another installation](operations.md#moving-to-another-installation).

### Connections to PostgreSQL

The server keeps a pool of connections to the database: as many as the
setting `database_pool_size` says (40 by default, one for each of the 40
threads that handle requests), and up to 10 more while all of them are in
use. A request that writes keeps its connection while it waits for a lock
that another transaction holds. With a pool smaller than the number of
threads, such waiting writers can take every connection, and the health
check and every read wait behind them until a writer is done.

These are all the connections of one installation at the same time:

| Who | Connections |
|---|---|
| `manypens serve` | `database_pool_size` + 10, 50 by default |
| `manypens migrate`, `manypens init`, or `manypens search rebuild` while the server runs (for example `docker exec manypens manypens migrate`) | 1 |
| a backup of the database (its dump) | 1 |
| together | 52 by default |

`manypens serve` migrates the database before it opens its pool, with one
connection that it closes first. The worker processes of the MCP tools do not
connect to the database. A second server for the same database is not
supported ([One server process](#one-server-process)); a restart or an update
ends the old server before the new one starts.

A PostgreSQL server accepts 100 connections by default (`max_connections`),
3 of them reserved for superusers (`superuser_reserved_connections`). That
is enough for one installation. If the PostgreSQL server serves other
applications as well, or allows fewer connections, add their connections to
those above and raise `max_connections`, or put a connection pooler between
ManyPens and PostgreSQL (ManyPens is not tested with one).

`database_pool_size` takes any value from 1, so that an installation can
stay within a small `max_connections`. Below 40, the server writes a warning
to its log when it starts: writers that wait for a lock can then hold every
connection, and the health check and reads wait behind them again.

## One server process

Run exactly one `manypens serve` per installation. With SQLite this is a
requirement: the server coordinates all writes to the database file inside
its one process. With either database, the limits on sign-ins and requests
and the live state of open boards are kept in the memory of that process, so
several processes behind a load balancer would neither share limits nor show
each other's changes live.

## Updating

An installation of 0.3 or older is updated to 0.4 differently: see
[From 0.3 to 0.4](#from-03-to-04) first;
[Agents after the update](#agents-after-the-update) says what 0.4 changes for
access keys, and [What else the update adds](#what-else-the-update-adds) what
it adds to the database besides. From 0.4 on:

```bash
source ~/manypens-venv/bin/activate
pip install --upgrade manypens
```

`manypens --version` (or `python -m manypens --version`) prints the installed
version, before and after the update.

The installation of [Running as a service](#running-as-a-service) is updated
with `sudo /opt/manypens/venv/bin/pip install --upgrade manypens`, one made
with pipx or uv with `pipx upgrade manypens` or `uv tool upgrade manypens`.

Then restart the server. `manypens serve` runs the pending migrations of the
database before it starts and writes one line per step to its log, so an
update needs no further command. `manypens migrate` does the same without
starting the server, if you prefer to migrate first and look at the result:

```text
Database: sqlite:////var/lib/manypens/manypens.sqlite3
The database was migrated from revision core_0003 to revision core_0006 (3 migrations).
The tables of the tool draw were migrated from revision draw_0002 to revision draw_0006 (4 migrations).
The tables of the tool projects were created at revision projects_0016 (16 migrations).
Search index of draw rebuilt: 0 entries
Search index of projects rebuilt: 0 entries
```

Make a [backup](#backups) before an update. A database that a newer version of
ManyPens has migrated is not opened by an older one: the server stops with a
message instead of changing anything. To go back, restore the backup, or take the database
back with the newer version first
([Going back to an earlier version](operations.md#going-back-to-an-earlier-version)).

### From 0.3 to 0.4

Since 0.4 the package `manypens` holds no files of its own: it installs
ManyPens in parts, `manypens-core` (the platform), `manypens-draw` (the
whiteboard), and `manypens-projects` (projects, missions, and tasks), in its
own version, and the command `manypens`. Up to 0.3 the
package `manypens` held all the files itself. An update of such an
installation with pip's `--upgrade` (the command above, or `pipx upgrade
manypens` in a pipx that installs with pip) breaks it: pip installs the new
parts first and then removes the old `manypens` with every file it had
installed, which the new parts have just put in the same places. Only the
files that 0.3 did not have, such as those of Projects, stay. Afterwards
every `manypens` command ends with
`ModuleNotFoundError: No module named 'manypens.cli'`.

So remove the old version first, then install the new one:

```bash
source ~/manypens-venv/bin/activate
pip uninstall --yes manypens
pip install manypens
```

The installation of [Running as a service](#running-as-a-service):

```bash
sudo /opt/manypens/venv/bin/pip uninstall --yes manypens
sudo /opt/manypens/venv/bin/pip install manypens
```

A new virtual environment works as well; the data directory and
`manypens.toml` are not part of it and stay as they are. The same holds for
the extra `postgres`: install `"manypens[postgres]"` again after the
uninstall.

An installation with [Docker](#docker) is updated as before: the image
installs the parts itself.

With pipx, update with `pipx reinstall manypens`, which builds the
environment anew. uv removes the old files before it puts in the new ones,
so `uv tool upgrade manypens` and an upgrade with `uv pip` need nothing more.

If an installation was already updated with pip's `--upgrade` and fails like
this, put the files of the parts back in the
version of the installed `manypens`:

```bash
source ~/manypens-venv/bin/activate
version="$(python -c 'import importlib.metadata; print(importlib.metadata.version("manypens"))')"
pip install --force-reinstall --no-deps "manypens-core==$version" "manypens-draw==$version"
```

With pipx, `pipx reinstall manypens` repairs it.

Later updates (0.4 to a newer version) work with the commands above again:
from then on the files belong to the parts, which the update replaces in
place. Going back from 0.4 to 0.3 needs a new virtual environment, since
pip would install 0.3 over the parts and leave them installed, and the
database of a [backup](#backups) made before the update or one taken back as
in [From 0.4 back to 0.3](operations.md#from-04-back-to-03).

### Agents after the update

0.4 adds agents as members of a workspace ([Agents](mcp.md#agents)). The
update creates their tables (`core_0004`) and no agent: access keys and
connected apps work as before until an owner lets them act as an agent.

An installation that had Projects before, such as 0.4.0rc1, also gets an agent
for the accesses of Projects (`projects_0015`), and the keys of those accesses
act as these agents from then on: a client calls `agent_start` first and gives
the `agent_token` it returns in every call, also to the tools of Draw.
`manypens migrate` names the agents and every access that ended;
[Accesses move to agents](projects.md#accesses-move-to-agents-projects_0015)
has the rules.

### What else the update adds

The start of 0.4 (or `manypens migrate` before it) also runs these migrations
of the database, each once:

- `core_0005`: the tables of the [search index](operations.md#the-search-index).
  They start empty; the server builds the index in the background at its
  start (or `manypens migrate` builds it before), and until it is done the
  search finds less.
- `draw_0003`: the folders of boards; existing boards are in no folder.
- `draw_0004`: the expiry and the password of read links and the settings of
  Draw per workspace. Existing read links keep working as before, and agents
  may not manage read links until the owners of a workspace allow it.
- `core_0006`, `draw_0005`, and `projects_0016`: the
  [demo workspace](operations.md#a-demo-workspace-for-visitors). No workspace
  is a demo until an administrator sets one up under Administration → Demo
  workspace.
- `draw_0006`: the [suggestion mode](mcp.md#suggestion-mode), off in every
  workspace and on every board.
- `projects_0001` to `projects_0016`, for an installation without Projects
  before: the tables of Projects, created empty.

The pages of a board need no migration: an existing board has one page.

Clients that use MCP should know one change: a call with an argument the tool
does not have is refused and changes nothing, where 0.3 ignored the argument
([Errors](mcp.md#errors)).

0.4 also has limits for what agents and guests do. Beyond a limit the call is
refused, and what exists stays:

| Limit | Built-in value | Changed with |
|---|---|---|
| Open suggestions of a board | 50 | the quota `draw.open_suggestions_per_board` |
| Open suggestions of an access key in its workspace | 200 | the quota `draw.open_suggestions_per_key` |
| Agents that agents create in a workspace | 50 | the quota `core.agents_by_agents` |
| New guests of the demo per client address and hour | 10 | the setting `MP_GUEST_ENTRY_LIMIT` |
| Requests of a guest of the demo per minute | 300 | the setting `MP_GUEST_API_RATE_LIMIT` |

The three quotas have no setting of their own: a
[quota policy](extending.md#providers) in an extension gives other values. A
suggestion that was decided or withdrawn is deleted 30 days later.

### From a release candidate to the release

An installation of a release candidate of 0.4.0 is updated to 0.4.0 or later
like one of a release:

```bash
source ~/manypens-venv/bin/activate
pip install --upgrade manypens
```

With pipx, `pipx upgrade manypens` does it. uv keeps to the candidate when it
was installed by its version: `uv tool install --upgrade manypens` updates it
and lets `uv tool upgrade` work from then on. With Docker, set the tag of the
release in `.env`, or remove the line for `latest`, and run
`docker compose pull && docker compose up -d` ([Docker](#docker)).

To try a newer candidate before its release, name its version: in the command
of pip above `"manypens==X.Y.ZrcN"` in place of `manypens` (or add `--pre` for
the newest one), `pipx install --force "manypens==X.Y.ZrcN"`,
`uv tool install "manypens==X.Y.ZrcN"`, or its tag in `.env`
([Pre-release images](#pre-release-images)).

The start of 0.4.0 runs the migrations the database does not have yet: for
0.4.0rc2 and 0.4.0rc3, all of those [above](#what-else-the-update-adds) but
`projects_0001` to `projects_0015`, and for 0.4.0rc1 also `core_0004` and
`projects_0015` ([Agents after the update](#agents-after-the-update)); from
0.4.0rc4 on, none.

Coming from 0.4.0rc4 or earlier, this is different afterwards:

- The three quotas in the table above are new, and so is the deletion of
  decided and withdrawn suggestions after 30 days.
- A guest of the demo may send 300 requests a minute instead of 60; a value of
  your own in `MP_GUEST_API_RATE_LIMIT` stays.
- An agent that manages agents can still disable an agent over MCP, but no
  longer enable it again: a person does that, in the web interface.
- MCP calls with an argument the tool does not have are refused, and `search`,
  `draw_create_mermaid`, `draw_render_png`, and `draw_create_read_link` no
  longer take a number written as a string. `search` also refuses a `kind`
  that the searched tools do not have, instead of finding nothing.
- The server rebuilds the search index of Projects once, in the background at
  its start (or `manypens migrate` before).

### Removing a part

The command `manypens` belongs to the package `manypens` and to
`manypens-core`, so that pipx and `uv tool` find it in the package they
install. Removing only the suite from an environment (`pip uninstall
manypens` while `manypens-core` and the tools stay) removes the command
as well. It comes back with the files of `manypens-core`, in its installed
version:

```bash
source ~/manypens-venv/bin/activate
version="$(python -c 'import importlib.metadata; print(importlib.metadata.version("manypens-core"))')"
pip install --force-reinstall --no-deps "manypens-core==$version"
```

Removing only `manypens-core` removes the platform itself; while the suite
stays, installing the suite again brings it back, with the command:

```bash
source ~/manypens-venv/bin/activate
pip install manypens
```

## Running as a service

Always start the server with `manypens serve`, not with `uvicorn` directly.
Only `manypens serve` runs the migrations, ends open connections of browsers
and agents when it stops (so that a stop takes at most 8 seconds), and
switches off uvicorn's own handling of forwarding headers, which would believe
`X-Forwarded-For` from the local machine without asking `trusted_proxies`.

An example for systemd: ManyPens in the virtual environment
`/opt/manypens/venv`, running as the user `manypens`, with the data directory
`/var/lib/manypens`. Create the user, the data directory (for that user only),
and the virtual environment, then initialize the installation as that user:

```bash
sudo useradd --system --user-group --home-dir /var/lib/manypens --shell /usr/sbin/nologin manypens
sudo install -d -m 0700 -o manypens -g manypens /var/lib/manypens
sudo python3 -m venv /opt/manypens/venv
sudo /opt/manypens/venv/bin/pip install manypens
sudo -u manypens /opt/manypens/venv/bin/manypens init --data-dir /var/lib/manypens
```

Save the unit as `/etc/systemd/system/manypens.service`:

```ini
[Unit]
Description=ManyPens
After=network-online.target
Wants=network-online.target

[Service]
User=manypens
Environment=MP_DATA_DIR=/var/lib/manypens
ExecStart=/opt/manypens/venv/bin/manypens serve
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

Then start it, now and at every boot:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now manypens
```

The setup key and all other messages are in the journal:
`sudo journalctl -u manypens`.

No `TimeoutStopSec` is needed: the server ends within 8 seconds of the stop
signal, well inside the 90 seconds systemd waits by default. See
[Operations](operations.md#starting-and-stopping).

## Docker

The image `ghcr.io/manypens-hq/manypens` holds ManyPens with its web
interface and the driver for PostgreSQL, for linux/amd64 and linux/arm64. It
is built from the wheels that the workflow of the tag of its version built and
checked. Its tags:

| Tag | Image |
|---|---|
| `latest` | the newest release |
| `0.4.0` (a version) | that release; it stays the same |

A release gets these tags when its GitHub release is published, after the
package is on the package index; until then its image is only
`0.4.0-candidate`, which is not for use.

Start it with a volume for the data, reachable from this machine only:

```bash
docker run -d --name manypens --restart unless-stopped \
  -p 127.0.0.1:8100:8100 -v manypens-data:/data \
  ghcr.io/manypens-hq/manypens:latest
docker logs manypens
```

At every start the container runs `manypens init`, which creates the data
directory `/data` the first time and later only migrates it, and then
`manypens serve`. The log shows the setup key for
[the first admin account](#the-first-admin-account). In the container the
server listens on all its interfaces (`MP_HOST=0.0.0.0`); `-p 127.0.0.1:...`
publishes the port on this machine only, for a reverse proxy that provides
https ([Running behind nginx](reverse-proxy.md)).

Until `MP_BASE_URL` names the https address of that proxy, the log has a
warning at every start that the server listens on every address without
https. With the command above it is expected: the container has to listen
on all its interfaces, and only this machine reaches the published port. It
ends once `-e MP_BASE_URL=https://...` is set, as in the example for Docker
Compose below.

An installation made with pip moves into the image with its data directory:
see [Moving a pip installation to Docker](#moving-a-pip-installation-to-docker).

[docs/examples/docker-compose.yml](examples/docker-compose.yml) is the same
setup for Docker Compose, with the reverse proxy on the same machine as the
one trusted proxy. The variable `MANYPENS_TAG` chooses the tag, `latest`
without it. Set it in the file `.env` next to `docker-compose.yml`, so that
every later `docker compose` command takes the same tag:

```bash
echo MANYPENS_TAG=0.4.0 > .env
docker compose up -d
```

- **Settings** are given as `MP_*` variables (`-e MP_BASE_URL=...`, see
  [Configuration](configuration.md)) or in `manypens.toml` in the volume. The
  image sets `MP_DATA_DIR=/data` and `MP_HOST=0.0.0.0`. Change the port only
  with `MP_PORT`, and the published port with it: the health check of the
  image asks `MP_PORT`.
- **The data** is in the volume, `/data` in the container. The server runs as
  the user 10001 (group 10001), not as root. A directory of the host mounted
  there instead of a volume has to belong to that user:
  `sudo install -d -m 0700 -o 10001 -g 10001 /srv/manypens`. If the database
  in it belongs to another user (copied in as root, for example), the commands
  stop with a message that names the file, its owner and mode, and the
  `chown` that gives it to the user 10001, also when the file can be read but
  not written.
- **Commands:** the arguments of `docker run` (or `docker compose run`)
  after the image are a command of `manypens` when they start with `serve`,
  `migrate`, `init`, `search`, or an option; `serve` and `migrate` run
  `manypens init` first, which a new volume needs. Anything else runs as it
  is given:

  ```bash
  # with the container of the server stopped
  docker run --rm -v manypens-data:/data ghcr.io/manypens-hq/manypens:latest migrate
  docker run --rm -v manypens-data:/data ghcr.io/manypens-hq/manypens:latest search rebuild
  docker run --rm ghcr.io/manypens-hq/manypens:latest --version
  docker run --rm -it ghcr.io/manypens-hq/manypens:latest sh
  ```

  In a running container: `docker exec manypens manypens migrate`, or
  `docker exec manypens manypens search rebuild`. Give the
  port with `MP_PORT`, not with `serve --port`, which the health check does
  not see.
- **Health:** the image checks `/api/health` every 30 seconds; `docker ps`
  shows `healthy` once the server answers and reaches its database.
- **Stopping:** `docker stop` sends the stop signal; the server ends within 8
  seconds, inside the 10 seconds Docker waits.
- **Updating:** make a backup, pull the new image, and create the container
  again (`docker compose pull && docker compose up -d`). The server runs the
  pending migrations when it starts. A database that a newer version has
  migrated is not opened by an older one, so a change of `MANYPENS_TAG` to
  an older version, or from a pre-release back to an older `latest`, needs
  the backup from before, or the newer version takes the database back first
  ([Going back to an earlier version](operations.md#going-back-to-an-earlier-version)).
- **Backups:** the volume is the data directory. Copy it while the container
  is stopped:

  ```bash
  docker stop manypens
  (umask 077; docker cp manypens:/data - | gzip > manypens-backup.tar.gz)
  docker start manypens
  ```

  To restore, remove the container and its volume, create both anew with an
  empty volume, copy the archive into it, which keeps the owner 10001, and
  start it. `docker volume rm` deletes the data of the installation: check
  that the backup is complete first.

  ```bash
  docker rm -f manypens
  docker volume rm manypens-data
  docker create --name manypens --restart unless-stopped \
    -p 127.0.0.1:8100:8100 -v manypens-data:/data \
    ghcr.io/manypens-hq/manypens:latest
  gunzip -c manypens-backup.tar.gz | docker cp --archive - manypens:/
  docker start manypens
  ```

  Use the options and the tag of your own `docker run`. With Docker
  Compose, the container and the volume carry the name of the project (the
  directory of `docker-compose.yml`, for example `compose-manypens-1` and
  `compose_manypens-data`; `docker compose ps` and `docker volume ls` name
  them): stop with `docker compose down`, remove the volume with
  `docker volume rm`, create the container with `docker compose create`,
  copy the archive into it with its name, and start it with
  `docker compose start`. The backup works the same way with those names.

## Moving a pip installation to Docker

An installation made with pip, pipx, or uv moves into the image with its
data directory: `manypens.toml` with the secret of the installation, the
database `manypens.sqlite3`, and the directory `images/`. Nothing else is
needed. Accounts, workspaces, boards, images, and access keys come along,
and people stay signed in. With PostgreSQL, the database stays where it is;
only `manypens.toml` and `images/` move.

The commands use the paths and the user of
[Running as a service](#running-as-a-service) (the data directory
`/var/lib/manypens`) and Docker Compose with
[docs/examples/docker-compose.yml](examples/docker-compose.yml), in a
directory of its own; run the `docker compose` commands there.

1. **Choose the version.** `/opt/manypens/venv/bin/manypens --version` says
   the version of the installation. Choose the same version or a newer one
   in `.env`, for example `echo MANYPENS_TAG=0.4.0 > .env`. A newer version
   migrates the database at its first start, and an older one does not open
   it afterwards ([Updating](#updating)); for 0.4,
   [What else the update adds](#what-else-the-update-adds) lists the
   migrations. The way back is the old data directory, which the steps below
   leave as it is, or a backup from before; from 0.4 to 0.3 the database can
   also be taken back
   ([From 0.4 back to 0.3](operations.md#from-04-back-to-03)).

2. **Check `manypens.toml`.** It moves along and counts in the container as
   well, below the `MP_*` variables of `docker-compose.yml` and of the image
   ([Configuration](configuration.md#where-settings-come-from)):

   - `host` does not matter: the image sets `MP_HOST=0.0.0.0`.
   - `port`: remove the line. The health check of the image asks `MP_PORT`
     (8100 without it); another port is set there and in `ports`.
   - `base_url` and `trusted_proxies`: the example sets `MP_BASE_URL` and
     `MP_TRUSTED_PROXIES`, which win; put your address into `MP_BASE_URL`.
     `trusted_proxies = ["127.0.0.1"]` would no longer be right: nginx on
     this machine reaches the container from the gateway of its network.
     For nginx in a container, see
     [nginx in a container](#nginx-in-a-container).
   - `database_url`: an SQLite database in the data directory needs no line;
     remove one that names `/var/lib/manypens`, which is `/data` in the
     container. With PostgreSQL, `127.0.0.1` in the URL would be the
     container itself: give an address of the database server that the
     container reaches, and let PostgreSQL accept connections from the
     network of the container (`listen_addresses`, `pg_hba.conf`).
   - Settings in the unit of the service (`Environment=MP_...`, other than
     `MP_DATA_DIR`) go into `environment` in `docker-compose.yml`.

3. **Stop the old server**, and keep it from starting at the next boot:

   <!-- docker move: stop -->
   ```bash
   sudo systemctl disable --now manypens
   sudo ls -la /var/lib/manypens
   ```

   When the server has ended, `manypens.sqlite3` holds everything: SQLite
   writes the newest changes from `manypens.sqlite3-wal` into it, and the
   files `-wal` and `-shm` are gone. Never copy the files of a running
   server: the newest changes are in `manypens.sqlite3-wal`, and a copy of
   `manypens.sqlite3` made a moment after a change lacks it.

   If the server has to run while you copy, take the copy with SQLite's
   backup function as in [Backups](#backups). It writes the directory
   `manypens-backup` with `manypens.sqlite3`, `manypens.toml`, and `images/`,
   the names of the data directory. In step 4, copy that directory instead of
   the data directory: `--volume /path/to/manypens-backup:/from:ro`, with its
   full path, in place of `--volume /var/lib/manypens:/from:ro`. What the old
   server writes after the backup (a changed board, a new account) is not in
   the copy. Stop the old server before step 5 all the same: it listens on
   port 8100, which the container needs; otherwise `docker compose up -d`
   ends with `failed to bind host port 127.0.0.1:8100/tcp: address already in
   use`. The container it created is left without its port: a second
   `docker compose up -d` starts it, healthy, but nothing answers on
   127.0.0.1:8100, and `docker compose restart` does not change that. Stop the
   old server and create the container anew with
   `docker compose up -d --force-recreate`. `docker compose port manypens 8100`
   then prints `127.0.0.1:8100`; without the port it says
   `no port 8100/tcp for container …`.

4. **Copy the data directory into the volume**, and give it to the user of
   the image, 10001 (group 10001). A container of an earlier trial has to be
   gone first ([Containers of earlier trials](#containers-of-earlier-trials)):

   <!-- docker move: copy -->
   ```bash
   docker compose run --rm --no-deps --user 0 --volume /var/lib/manypens:/from:ro manypens sh -c 'cp -a /from/. /data/ && chown -R 10001:10001 /data'
   ```

   `cp -a` keeps the modes (0700 for the directories, 0600 for the files),
   `chown` changes only the owner. Without it, the server cannot read its
   own files: the container ends at once with
   `manypens init: /data/manypens.toml cannot be created or read (Permission denied)`,
   and Docker starts it again and again. The volume has to be new: one that
   an earlier trial with the same directory filled still holds that data.
   `docker compose run --rm --no-deps manypens ls -A /data` prints nothing
   for a new one.

5. **Start the container:**

   <!-- docker move: start -->
   ```bash
   docker compose up -d
   docker compose logs manypens
   ```

   The log says
   `ManyPens is already initialized: /data/manypens.toml exists and stays as it is.`
   and `The first admin account exists.`, and shows no setup key. Sign in
   with your account as before. nginx on this machine stays as it is: its
   `proxy_pass http://127.0.0.1:8100` reaches the published port.

Keep `/var/lib/manypens` until the new installation has run for a while: it
is the way back to the version of before.

### Containers of earlier trials

A container of an earlier trial, with the same volume or the same port, has
to be gone before the move: two servers must never use one data directory
([One server process](#one-server-process)). `docker ps -a` lists every
container. Remove it with `docker compose down` in its directory (or
`docker rm -f NAME`); its volume stays until `docker volume rm`.

`docker compose stop` (or `docker stop`) alone is not always enough. The
restart policy decides what happens at the next start of Docker, after a
reboot, for example:

| Policy | Stopped with `docker stop` | Running when Docker ends |
|---|---|---|
| `unless-stopped` (the example) | stays stopped | starts again |
| `always` | starts again | starts again |

A container that ends with an error, such as one that cannot read its data,
is started again by both policies, again and again, with growing pauses in
between (`docker ps` shows it as `Restarting`). To keep a container without
letting it start, take its policy away: `docker update --restart=no NAME`.
Docker then starts it neither after the pause of a loop nor at its own next
start.

### nginx in a container

The example publishes the port on `127.0.0.1` of the machine, for nginx on
the machine itself, and trusts the gateway of its network, from which these
connections arrive. If nginx runs in a container, connect both containers
through a network of their own instead, with a fixed address for nginx:

```bash
docker network create --subnet 172.30.101.0/24 proxy
```

In `docker-compose.yml` of ManyPens:

```yaml
services:
  manypens:
    # ...
    environment:
      MP_BASE_URL: https://board.example.org
      MP_TRUSTED_PROXIES: 172.30.101.10
    networks:
      default:
      proxy:
        aliases: [manypens]

networks:
  proxy:
    external: true
```

and in the one of nginx:

```yaml
services:
  nginx:
    # ...
    networks:
      proxy:
        ipv4_address: 172.30.101.10

networks:
  proxy:
    external: true
```

In the configuration of nginx, `proxy_pass http://manypens:8100;` in every
`location` (see [Running behind nginx](reverse-proxy.md#nginx)). Between two
containers of one network nothing is translated: ManyPens sees the
connections of nginx come from its address in that network, 172.30.101.10,
not from the gateway 172.30.101.1. That address belongs into
`MP_TRUSTED_PROXIES`. With the gateway there, or the gateway of the example,
ManyPens ignores the headers of nginx and shows every client with the
address of nginx; with the whole network, every container in it could claim
to be any client. The port no longer needs to be published (`ports` can go).

Check it with a request through nginx: `docker compose logs manypens` shows
the address of the client at the start of each line of a request. It is the
address nginx saw (`$remote_addr`), not 172.30.101.10. A request from this
machine itself to a port that nginx publishes on `127.0.0.1` reaches nginx
from the gateway of its network, so that one shows 172.30.101.1.

nginx looks up the name `manypens` when it starts. Start ManyPens first: an
nginx started while ManyPens is not running in the network ends at once with
`[emerg] host not found in upstream "manypens"`. Give nginx a restart policy
as well (`restart: unless-stopped`), so that Docker starts it again until
ManyPens is there, also after a start of Docker. If ManyPens gets another
address in the network when its container is created anew, nginx keeps
sending to the old one and answers 502 until it is reloaded:
`docker compose exec nginx nginx -s reload` in the directory of nginx.

### Back from Docker to pip

The same way back, into the data directory of the service, with ManyPens of
the version of the image, which the first line asks the image for:

<!-- docker move: back -->
```bash
version="$(docker compose run --rm --no-deps manypens --version)"
docker compose stop
sudo mv /var/lib/manypens /var/lib/manypens.before-docker
sudo install -d -m 0700 -o manypens -g manypens /var/lib/manypens
docker compose run --rm --no-deps --user 0 --volume /var/lib/manypens:/to manypens sh -c 'cp -a /data/. /to/'
docker compose down
sudo chown -R manypens:manypens /var/lib/manypens
sudo /opt/manypens/venv/bin/pip install "manypens==$version"
sudo systemctl enable --now manypens
```

A newer version than the one of the image opens the data as well; an older
one does not, once the image has migrated the database. An image of `edge`
or of a pull request has a version that is not on the package index
(`X.Y.Z.devN+…`), and a release candidate is there only if it was uploaded:
pip cannot install such a version, and no release may open its database
([Pre-release images](#pre-release-images)). The way back from such an image
is the data directory of before.

A virtual environment of ManyPens 0.3 or older takes a version 0.4 or newer
only after `sudo /opt/manypens/venv/bin/pip uninstall --yes manypens`
([From 0.3 to 0.4](#from-03-to-04)).

`docker compose down` removes the container and its network, not the volume.
The data directory of before the move is kept as
`/var/lib/manypens.before-docker`.

## Pre-release images

Besides the releases, the workflow that builds them makes images for
trials. These images are unfinished and not for production: run them with a
copy of your data or none, never with the data of an installation in use,
since a version that is not released may migrate the database to a state no
release opens.

| Tag | Built from | Version |
|---|---|---|
| `edge` | every push to `main` | `X.Y.Z.devN+gHASH` |
| `pr-P` | the newest push to the pull request P (not from a fork) | `X.Y.Z.devN+prP.gHASH` |
| `pr-P-HASH` | the push of the commit HASH (its first 12 hex digits) to the pull request P | `X.Y.Z.devN+prP.gHASH` |
| `X.Y.ZrcN` | the tag of a release candidate | `X.Y.ZrcN` |

`edge` and `pr-P` move with every push; `pr-P-HASH` stays with its commit.
All images of a pull request are deleted once it is closed. A release
candidate is also a pre-release on GitHub, with its wheel attached, and is
uploaded to the package index, where pip takes it only when it is named with
its version (`manypens==X.Y.ZrcN`) or with the option `--pre`.

To follow a pre-release with Docker Compose, set its tag in `.env` (see
[Docker](#docker)); a change back to a release works only with the backup
from before the first start of the pre-release, except from a release
candidate to its release or a later one
([From a release candidate to the release](#from-a-release-candidate-to-the-release)):

```bash
docker run --rm ghcr.io/manypens-hq/manypens:edge --version
echo MANYPENS_TAG=edge > .env
docker compose pull && docker compose up -d
```

The build of every image is attested by the workflow that built it. Check
an image before you run it:

```bash
gh attestation verify oci://ghcr.io/manypens-hq/manypens:edge --repo manypens-hq/manypens
```

## Backups

A backup of an installation is:

- the database: `manypens.sqlite3`, or a dump of the PostgreSQL database,
- the directory `images/`, which exists once the first image was uploaded,
- `manypens.toml`.

Without the images, the image elements of the boards stay empty. Without
`manypens.toml` your settings are gone, and `manypens init` has to write a
new file.

A backup holds the password hashes, the content of every board, and the
secret. The commands below create it for its owner only (files 0600,
directories 0700), whatever your umask is; keep it that way wherever you move
it.

The simplest backup is a copy of the whole data directory while the server is
stopped:

<!-- backup: stopped -->
```bash
sudo systemctl stop manypens
sudo sh -c 'umask 077; tar -C /var/lib -czf manypens-backup.tar.gz manypens'
sudo systemctl start manypens
```

With the server stopped, `manypens.sqlite3` is complete on its own. While the
server runs, do not copy the SQLite file as it is, because the newest changes
are in the file next to it; take a consistent copy with SQLite's backup
function instead. Run these lines in one shell, as a user who can read the
data directory (`sudo -u manypens sh`, for example):

<!-- backup: running -->
```bash
umask 077
mkdir manypens-backup
python3 -c "import sqlite3, sys; s = sqlite3.connect(sys.argv[1]); d = sqlite3.connect(sys.argv[2]); s.backup(d); d.close()" /var/lib/manypens/manypens.sqlite3 manypens-backup/manypens.sqlite3
cp /var/lib/manypens/manypens.toml manypens-backup/
if [ -d /var/lib/manypens/images ]; then cp -R /var/lib/manypens/images manypens-backup/; fi
```

The images are copied after the database, so that every image the copy of
the database names is in the copy of the directory. With PostgreSQL, take the
dump instead of the copy of the SQLite file:

<!-- backup: postgresql -->
```bash
(umask 077; pg_dump -U manypens -h 127.0.0.1 -Fc -f manypens.dump manypens)
```

The dump connects as the user and to the host of `database_url` and asks for
the password of that user; `PGPASSWORD` or a line in `~/.pgpass` gives it
without asking. Without `-U` and `-h` it would connect as the user of the
system you run it as, which PostgreSQL does not know as a rule.

To restore, stop the server and move the data directory out of the way. Do
not copy a backup over a data directory that exists: after a server that
did not stop in order (a crash, a power cut), `manypens.sqlite3-wal` is still
next to the database, and SQLite would apply its changes, which are newer
than the backup, to the restored file. The result would be neither the
backup nor the state before.

<!-- backup: aside -->
```bash
sudo systemctl stop manypens
sudo mv /var/lib/manypens /var/lib/manypens.before-restore
```

Then put the files into a new, empty data directory that belongs to the
user of the service, and start the server:

<!-- backup: restore -->
```bash
sudo install -d -m 0700 -o manypens -g manypens /var/lib/manypens
sudo cp -R manypens-backup/. /var/lib/manypens/
sudo chown -R manypens:manypens /var/lib/manypens
sudo systemctl start manypens
```

Delete `/var/lib/manypens.before-restore` once the restored installation
works. The archive of the stopped server is restored the same way: move the
data directory out of the way, then
`sudo tar -C /var/lib -xzf manypens-backup.tar.gz`, which keeps the modes and
the owners. A dump of PostgreSQL is restored as described in
[Moving to another installation](operations.md#the-whole-installation).
