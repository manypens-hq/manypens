# Installation

ManyPens is one Python package. It brings its web interface with it and, by
default, keeps its data in an SQLite database in one directory. There is
nothing else to install. A [Docker image](#docker) holds the same package.

## Requirements

- Python 3.12, 3.13, 3.14, or 3.15. Debian 13, Ubuntu 24.04 or newer; on older
  systems install a newer Python, e.g. with `uv python install 3.12`, and use
  `python3.12` in place of `python3` below (if the shell does not find it,
  `uv python find 3.12` prints its path).
  Python 3.12.8 or newer, or 3.13.1 or newer, is recommended: on 3.12.0 to
  3.12.7 and on 3.13.0, `manypens serve` can hang when it is stopped after a
  worker process has crashed (CPython issue
  [gh-125451](https://github.com/python/cpython/issues/125451)).
- Linux or macOS. These are the systems ManyPens is tested on; Windows is not
  tested.
- The module `venv` of Python, for the virtual environment. On Debian and
  Ubuntu it is a package of its own: `sudo apt install python3-venv`.
- For anything beyond a trial on your own machine: a reverse proxy that
  provides https. See [Running behind nginx](reverse-proxy.md).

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
The database was migrated from a new database to revision core_0002 (2 migrations).
The tables of the tool draw were created at revision draw_0001 (1 migration).

Next: create the first admin account.
  1. Start the server: manypens serve
  2. Open http://127.0.0.1:8100/setup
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
one and makes the previous one invalid.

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
(0700), and the images (0600).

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

Create the database with the encoding UTF8, exactly as below. ManyPens
does not start with the encoding SQL_ASCII. It does not notice any other
encoding: with LATIN1, for example, it starts, and storing text with a
character outside that encoding fails later, in the middle of use.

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
check that line after the first start.

There is no tool that copies an existing SQLite database into PostgreSQL. To
change the database of an installation that is in use, see
[Moving to another installation](operations.md#moving-to-another-installation).

## One server process

Run exactly one `manypens serve` per installation. With SQLite this is a
requirement: the server coordinates all writes to the database file inside
its one process. With either database, the limits on sign-ins and requests
and the live state of open boards are kept in the memory of that process, so
several processes behind a load balancer would neither share limits nor show
each other's changes live.

## Updating

```bash
source ~/manypens-venv/bin/activate
pip install --upgrade manypens
```

The installation of [Running as a service](#running-as-a-service) is updated
with `sudo /opt/manypens/venv/bin/pip install --upgrade manypens`, one made
with pipx or uv with `pipx upgrade manypens` or `uv tool upgrade manypens`.

Then restart the server. `manypens serve` runs the pending migrations of the
database before it starts and writes one line per step to its log, so an
update needs no further command. `manypens migrate` does the same without
starting the server, if you prefer to migrate first and look at the result:

```text
Database: sqlite:////var/lib/manypens/manypens.sqlite3
The database was migrated from revision core_0001 to revision core_0002 (1 migration).
The tables of the tool draw are up to date (revision draw_0001).
```

Make a [backup](#backups) before an update. A database that a newer version of
ManyPens has migrated is not opened by an older one: the server stops with a
message instead of changing anything.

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
is built from the wheel that the workflow of the tag of its version built and
checked. Its tags:

| Tag | Image |
|---|---|
| `latest` | the newest release |
| `0.2.0` (a version) | that release; it stays the same |

A release gets these tags when its GitHub release is published, after the
package is on the package index; until then its image is only
`0.2.0-candidate`, which is not for use.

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

[docs/examples/docker-compose.yml](examples/docker-compose.yml) is the same
setup for Docker Compose, with the reverse proxy on the same machine as the
one trusted proxy. The variable `MANYPENS_TAG` chooses the tag, `latest`
without it. Set it in the file `.env` next to `docker-compose.yml`, so that
every later `docker compose` command takes the same tag:

```bash
echo MANYPENS_TAG=0.2.0 > .env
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
  `sudo install -d -m 0700 -o 10001 -g 10001 /srv/manypens`.
- **Commands:** the arguments of `docker run` (or `docker compose run`)
  after the image are a command of `manypens` when they start with `serve`,
  `migrate`, `init`, or an option; `serve` and `migrate` run `manypens init`
  first, which a new volume needs. Anything else runs as it is given:

  ```bash
  # with the container of the server stopped
  docker run --rm -v manypens-data:/data ghcr.io/manypens-hq/manypens:latest migrate
  docker run --rm ghcr.io/manypens-hq/manypens:latest --version
  docker run --rm -it ghcr.io/manypens-hq/manypens:latest sh
  ```

  In a running container: `docker exec manypens manypens migrate`. Give the
  port with `MP_PORT`, not with `serve --port`, which the health check does
  not see.
- **Health:** the image checks `/api/health` every 30 seconds; `docker ps`
  shows `healthy` once the server answers and reaches its database.
- **Stopping:** `docker stop` sends the stop signal; the server ends within 8
  seconds, inside the 10 seconds Docker waits.
- **Updating:** make a backup, pull the new image, and create the container
  again (`docker compose pull && docker compose up -d`). The server runs the
  pending migrations when it starts. There is no way back to an older
  version: a database that a newer version has migrated is not opened by an
  older one, so a change of `MANYPENS_TAG` to an older version, or from a
  pre-release back to `latest`, needs the backup from before.
- **Backups:** the volume is the data directory. Copy it while the container
  is stopped:

  ```bash
  docker stop manypens
  (umask 077; docker cp manypens:/data - | gzip > manypens-backup.tar.gz)
  docker start manypens
  ```

  To restore, create the container with an empty volume (`docker create` with
  the options of `docker run` above), copy the archive into it with
  `gunzip -c manypens-backup.tar.gz | docker cp --archive - manypens:/`, which
  keeps the owner 10001, and start it.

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
from before the first start of the pre-release:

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
(umask 077; pg_dump -Fc -f manypens.dump manypens)
```

To restore, stop the server, put the files back into an empty data directory
that belongs to the user of the service, and start the server:

<!-- backup: restore -->
```bash
sudo install -d -m 0700 -o manypens -g manypens /var/lib/manypens
sudo cp -R manypens-backup/. /var/lib/manypens/
sudo chown -R manypens:manypens /var/lib/manypens
```

The archive of the stopped server is restored with
`sudo tar -C /var/lib -xzf manypens-backup.tar.gz`, which keeps the modes and
the owners.
