"""The command `manypens`: set up a data directory (init), migrate its database (migrate), start the
server (serve), rebuild the search index (search rebuild).

Settings come from the options, the environment (MP_*), manypens.toml in the data directory, and the
defaults, in this order (manypens.core.config).
"""

import argparse
import contextlib
import getpass
import json
import logging
import logging.config
import os
import secrets
import shlex
import signal
import sqlite3
import stat
import sys
import time
from pathlib import Path
from typing import Any

from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError

from . import __version__
from .core import images, private, registry, wsframes
from .core.config import (
    CONFIG_FILE,
    EMPTY_DATA_DIR,
    REQUEST_THREADS,
    ConfigError,
    Settings,
    config_file,
    default_data_dir,
    listens_everywhere,
    load_settings,
    read_config_file,
)

log = logging.getLogger("manypens")

LOG_CONFIG = Path(__file__).with_name("log_config.json")

CONFIG_TEMPLATE = """\
# Configuration of ManyPens, written by `manypens init`.
# Options of `manypens serve` and environment variables (MP_<NAME>, for example MP_PORT) take
# precedence over the settings in this file.

# Secret of this installation. Keep it private.
secret_key = "{secret_key}"

# Where the server listens; 127.0.0.1 is reachable from this machine only.
# host = "127.0.0.1"
# port = 8100

# The address people open, when it is not http://<host>:<port> (for example behind a proxy with
# https).
# base_url = "https://board.example.org"

# Addresses or networks of reverse proxies whose X-Forwarded-For and X-Forwarded-Proto headers
# count; none by default. nginx on this machine connects from 127.0.0.1. See
# https://github.com/manypens-hq/manypens/blob/main/docs/reverse-proxy.md
# trusted_proxies = ["127.0.0.1"]

# The mail server for invitations and password reset links. Without smtp_host no mail is sent: the
# links are written to the log of the server instead. smtp_tls is "starttls", "tls", or "none".
# smtp_host = "smtp.example.org"
# smtp_tls = "starttls"
# smtp_user = "manypens@example.org"
# smtp_password = ""
# smtp_from = "manypens@example.org"

# Every setting: https://github.com/manypens-hq/manypens/blob/main/docs/configuration.md
"""


def data_dir_of(option: str | None) -> Path:
    """The data directory: the option, else MP_DATA_DIR, else the default of the platform. An empty
    option or an empty MP_DATA_DIR is an error: it would put the data in the current directory, away
    from manypens.toml."""
    if option is not None and not option.strip():
        raise ConfigError(
            "--data-dir is empty (leave it out for MP_DATA_DIR or the default data directory)"
        )
    env = os.environ.get("MP_DATA_DIR")
    if option is None and env is not None and not env.strip():
        raise ConfigError(EMPTY_DATA_DIR)
    given = option or env
    return (Path(given) if given else default_data_dir()).expanduser().absolute()


def data_dir_option(option: str | None) -> Path | None:
    """The data directory of the option for load_settings; None leaves it to MP_DATA_DIR or the
    default. Checks for empty values like data_dir_of."""
    path = data_dir_of(option)
    return path if option is not None else None


def database_text(settings: Settings) -> str:
    return make_url(settings.database_url).render_as_string(hide_password=True)


def migrate_database(settings: Settings, say) -> None:
    from .core.migrate import migrate

    say(f"Database: {database_text(settings)}")
    try:
        result = migrate(settings)
        check_writable(settings)
    except OperationalError as exc:
        raise ConfigError(unreachable(settings, exc)) from None
    except ProgrammingError as exc:
        raise refused(settings, exc) from None
    for line in result.lines():  # the platform, then every tool
        say(line)


def check_writable(settings: Settings) -> None:
    """Raises an OperationalError if the SQLite database can be read but not written: a file of
    another user with the mode 0644, for example. Migrations that have nothing to do only read, so
    such a database would pass them and fail at the first write of the server instead. The probe
    updates the version row of the platform in a transaction that is rolled back: it changes
    nothing. It does not wait: a database another process is writing to at the moment is writable,
    and passes. A database given as a URI (sqlite:///file:...?uri=true, which may open it read-only
    on purpose) is left as it is. PostgreSQL refuses a connection without the rights up front."""
    url = make_url(settings.database_url)
    if (
        url.get_backend_name() != "sqlite"
        or not url.database
        or url.database == ":memory:"
        or url.database.startswith("file:")
    ):
        return
    connection = sqlite3.connect(url.database, timeout=0, isolation_level=None)
    try:
        try:
            connection.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                return
            raise OperationalError("BEGIN IMMEDIATE", None, exc) from None
        try:
            connection.execute("UPDATE alembic_version SET version_num = version_num")
        except sqlite3.OperationalError as exc:
            raise OperationalError("UPDATE alembic_version", None, exc) from None
        finally:
            # SQLite may have ended the transaction itself on the error (a full disk, an I/O error)
            if connection.in_transaction:
                connection.execute("ROLLBACK")
    finally:
        connection.close()


def database_place(settings: Settings) -> str:
    """Where the database of the settings is, without the URL and its password."""
    url = make_url(settings.database_url)
    if url.get_backend_name() == "sqlite":
        return f"sqlite, file {url.database}"
    return (
        f"{url.get_backend_name()} at {url.host or 'localhost'}:{url.port or 'default port'}, "
        f"database {url.database}"
    )


def database_reason(settings: Settings, exc: Exception) -> str:
    """The first line of what the database said, without the URL and its password."""
    url = make_url(settings.database_url)
    orig = getattr(exc, "orig", None)
    lines = str(orig if orig is not None else exc).strip().splitlines()
    reason = lines[0] if lines else type(exc).__name__
    for secret in (settings.database_url, url.password):
        if secret:
            reason = reason.replace(str(secret), "***")
    return reason


def unreachable(settings: Settings, exc: OperationalError) -> str:
    """Message for a database that cannot be reached: where it is and the first line of the reason,
    without the URL and its password."""
    url = make_url(settings.database_url)
    where, reason = database_place(settings), database_reason(settings, exc)
    message = f"The database cannot be reached ({where}): {reason}"
    if url.get_backend_name() == "sqlite" and url.database and url.database != ":memory:":
        message += sqlite_owner_hint(settings, Path(url.database))
    return message


# The SQLSTATE of PostgreSQL for a statement on an object the connecting user has no rights on
INSUFFICIENT_PRIVILEGE = "42501"


def refused(settings: Settings, exc: ProgrammingError) -> Exception:
    """The error to raise for a statement the database refused: for a lack of rights on its tables
    (mostly tables that belong to another role, such as the superuser who restored a dump with
    pg_restore --no-owner), a ConfigError that says so in one line and how to restore the dump as
    the user of ManyPens; any other error as it is."""
    if getattr(exc.orig, "sqlstate", None) != INSUFFICIENT_PRIVILEGE:
        return exc
    # Without a user in the URL, libpq connects as the user of the operating system
    user = make_url(settings.database_url).username or getpass.getuser()
    return ConfigError(
        f"The database refuses the user {user} ({database_place(settings)}): "
        f"{database_reason(settings, exc)}. The tables of ManyPens have to belong to this user. "
        "After a restore of a dump by another role, restore it again into an empty database as "
        f"this user: pg_restore --no-owner --role={user}."
    )


def sqlite_owner_hint(settings: Settings, database: Path) -> str:
    """Why SQLite may not open the database: its directory, the file, or one of the files SQLite
    keeps next to it (the write-ahead log, its index, the rollback journal) belongs to another user,
    so that this process cannot read and write it. SQLite itself says only "unable to open database
    file" or "attempt to write a readonly database". Empty if everything that exists is in reach."""
    directory = database.parent
    files = [
        database.with_name(database.name + suffix) for suffix in ("", "-wal", "-shm", "-journal")
    ]
    blocked = private.out_of_reach([directory, *files])
    if not blocked:
        return ""
    uid, gid = os.getuid(), os.getgid()
    named = ", ".join(
        f"{path} (owner: user {owner}, mode {mode:04o})" for path, owner, mode in blocked
    )
    hint = f". This process runs as the user {uid} and cannot read and write {named}. "
    if directory.resolve() == settings.data_dir.resolve():
        return hint + (
            f"The data directory and everything in it have to belong to that user: "
            f"chown -R {uid}:{gid} {directory}"
        )
    return (
        hint + f"They have to belong to that user: chown {uid}:{gid} "
        f"{' '.join(str(path) for path, _, _ in blocked)}"
    )


def cmd_init(args: argparse.Namespace) -> int:
    data_dir = data_dir_of(args.data_dir)
    # An installed tool that cannot be used stops init before it creates anything, so that its
    # message is not preceded by the lines of a setup that seems to have worked.
    registry.installed()
    try:
        # os.stat and not Path.exists, which says False for a path it may not look at from Python
        # 3.14 on
        in_the_way = not stat.S_ISDIR(os.stat(data_dir).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        in_the_way = False  # missing, or a file on the way to it, which make_dir names
    except OSError as exc:
        # A directory on the way to it that this process may not enter: it can neither see nor
        # create the directory
        user = f" (this process runs as the user {os.getuid()})" if hasattr(os, "getuid") else ""
        raise ConfigError(
            f"The data directory {data_dir} cannot be reached ({exc.strerror}). Every directory on "
            f"the way to it has to let the user who runs ManyPens enter it{user}."
        ) from None
    if in_the_way:
        raise ConfigError(f"The data directory {data_dir} cannot be created: a file is in the way")
    try:
        private.make_dir(
            data_dir
        )  # for the owner only; a directory that exists keeps its mode (see below)
    except OSError as exc:
        reason = (
            "a file is in the way"
            if isinstance(exc, (FileExistsError, NotADirectoryError))
            else exc.strerror
        )
        raise ConfigError(f"The data directory {data_dir} cannot be created ({reason})") from None
    path = config_file(data_dir)
    try:
        created = write_config_file(path)
    except OSError as exc:
        # Mostly a data directory of another user, such as one copied into the volume of a container
        # without changing its owner: this process may not look into it.
        user = f" (this process runs as the user {os.getuid()})" if hasattr(os, "getuid") else ""
        raise ConfigError(
            f"{path} cannot be created or read ({exc.strerror}). The data directory and everything "
            f"in it have to belong to the user who runs ManyPens{user}."
        ) from None
    if created:
        print(f"Created {path} with a generated secret (readable only by you).")
    else:
        print(f"ManyPens is already initialized: {path} exists and stays as it is.")
    settings = load_settings(data_dir=data_dir)
    print(f"Data directory: {settings.data_dir}")
    warn_about_access(settings, lambda text: print(f"WARNING: {text}", file=sys.stderr))
    if note := database_url_note(path):
        print(f"NOTE: {note}", file=sys.stderr)
    migrate_database(settings, print)
    # The search index as well, so that a following `manypens migrate` finds nothing to do
    rebuild_search(settings, print, only_outdated=True)
    if os.environ.get(SERVER_FOLLOWS) == "1":
        say_next_in_the_image(settings)
        return 0
    serve = "manypens serve" + (
        f" --data-dir {shlex.quote(str(data_dir))}" if args.data_dir else ""
    )
    if setup_done(settings):
        # The setup key is gone once the first admin account exists; the server prints none any
        # more.
        print(
            "\nThe first admin account exists.\n"
            f"  Start the server ({serve}) and sign in at {settings.base_url.rstrip('/')}/"
        )
        return 0
    # Without a base_url, the address comes from host and port as configured now; `serve
    # --host/--port` may name another one, which init cannot know.
    elsewhere = (
        ""
        if settings.base_url_given
        else "\n     (if you start the server with --host or --port, at that address instead)"
    )
    print(
        "\nNext: create the first admin account.\n"
        f"  1. Start the server: {serve}\n"
        f"  2. Open {settings.base_url.rstrip('/')}/setup{elsewhere}\n"
        "  3. Enter the setup key that the server prints at startup."
    )
    return 0


# Set by the entrypoint of the container image (docker/entrypoint.sh) for the `manypens init` that
# runs right before the server starts there
SERVER_FOLLOWS = "MANYPENS_SERVER_FOLLOWS"


def say_next_in_the_image(settings: Settings) -> None:
    """What to do after `manypens init` in the container image, where the server starts right after
    it: there is no command to run, and the address is the one the container is published at (the
    port of the host may differ from the one in the container), unless base_url names it."""
    base = settings.base_url.rstrip("/")
    if setup_done(settings):
        where = (
            f"at {base}/"
            if settings.base_url_given
            else "at the address the container is published at"
        )
        print(f"\nThe first admin account exists. The server starts now: sign in {where}")
        return
    setup = (
        f"{base}/setup"
        if settings.base_url_given
        else "/setup at the address the container is published at (for example "
        "http://127.0.0.1:8100/setup)"
    )
    print(
        "\nNext: create the first admin account.\n"
        "  1. The server starts now and prints the setup key (docker logs shows it).\n"
        f"  2. Open {setup} and enter the setup key."
    )


def database_url_note(path: Path) -> str | None:
    """The note for a database that comes from the environment (MP_DATABASE_URL or
    MP_DATABASE_URL_FILE) while manypens.toml names none, or None. init does not write the URL into
    the file (it may hold a password); a later command without the variable would use a new SQLite
    database in the data directory without a word."""
    # The settings read MP_DATABASE_URL without regard to case (mp_database_url counts as well), and
    # MP_DATABASE_URL_FILE only as it is written (manypens.core.config)
    direct = any(name.upper() == "MP_DATABASE_URL" and value for name, value in os.environ.items())
    variable = (
        "MP_DATABASE_URL"
        if direct
        else "MP_DATABASE_URL_FILE"
        if os.environ.get("MP_DATABASE_URL_FILE")
        else None
    )
    if variable is None or "database_url" in read_config_file(path):
        return None
    return (
        f"The database comes from {variable}, and {path} names none: every later command (manypens "
        f"migrate, manypens serve) needs {variable} as well, or set database_url in {path}. "
        "Without it, they use a new SQLite database in the data directory."
    )


def setup_done(settings: Settings) -> bool:
    """Whether the first admin account exists (the setup at /setup is closed), in a migrated
    database."""
    from sqlalchemy.orm import Session

    from .core.auth import setup_required
    from .core.db import make_engine

    engine = make_engine(settings.database_url)
    try:
        with Session(engine) as db:
            return not setup_required(db)
    finally:
        engine.dispose()


def write_config_file(path: Path) -> bool:
    """Writes manypens.toml with a new secret, readable only by its owner where the system supports
    that. Never replaces an existing file; returns False if there is one."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(CONFIG_TEMPLATE.format(secret_key=secrets.token_urlsafe(48)))
    return True


def warn_about_access(settings: Settings, warn) -> None:
    """Warns, once per start, about what exists in the data directory and is open to other users of
    the machine: the directory, manypens.toml, the SQLite database, the directory of the images.
    ManyPens creates all of them for their owner only and never changes the mode of one that is
    there already."""
    paths = [settings.data_dir, config_file(settings.data_dir), settings.data_dir / images.FOLDER]
    url = make_url(settings.database_url)
    if url.get_backend_name() == "sqlite" and url.database and url.database != ":memory:":
        paths.append(Path(url.database))
    holds = {config_file(settings.data_dir): private.HOLDS_SECRETS}
    for text in private.open_to_others(paths, holds):
        warn(text)


def cmd_migrate(args: argparse.Namespace) -> int:
    if args.to is None and (args.chain is not None or args.yes or args.discard):
        raise ConfigError("--chain, --yes, and --discard go with --to")
    settings = load_settings(data_dir=data_dir_option(args.data_dir))
    warn_about_access(settings, lambda text: print(f"WARNING: {text}", file=sys.stderr))
    if args.to is not None:
        return migrate_to(settings, args)
    migrate_database(settings, print)
    rebuild_search(settings, print, only_outdated=True)
    return 0


def rebuild_search(
    settings: Settings,
    say,
    *,
    only_outdated: bool = False,
    workspace: str | None = None,
) -> dict[str, int]:
    """Rebuild the shared search index (manypens.core.search) of the tools with a search source:
    of every tool, or only of those whose index was built with another version of their source
    (or not at all); in one workspace (its ID) or in every workspace. Says what it rebuilt."""
    import uuid

    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import NullPool

    from .core import search
    from .core.db import make_engine
    from .core.models import Workspace

    sources = search.sources_of(registry.installed())
    engine = make_engine(settings.database_url, poolclass=NullPool)
    try:
        with sessionmaker(engine)() as db:
            workspace_id = None
            if workspace is not None:
                try:
                    workspace_id = uuid.UUID(workspace)
                except ValueError:
                    raise ConfigError(f"{workspace} is not the ID of a workspace") from None
                if db.get(Workspace, workspace_id) is None:
                    raise ConfigError(f"There is no workspace {workspace}")
            return search.rebuild_all(
                db, sources, only_outdated=only_outdated, workspace_id=workspace_id, say=say
            )
    except (IntegrityError, OperationalError) as exc:
        if isinstance(exc, IntegrityError) or _conflict(exc):
            # The running server changed the same entries meanwhile
            raise ConfigError(
                "The search index changed while it was rebuilt (by the running server): run the "
                "command again"
            ) from None
        raise ConfigError(unreachable(settings, exc)) from None
    except ProgrammingError as exc:
        raise refused(settings, exc) from None
    finally:
        engine.dispose()


def _conflict(exc: OperationalError) -> bool:
    """Whether the database refused a statement because another connection held what it needed
    (a deadlock on PostgreSQL, a lock that did not end in time on SQLite), not because it could not
    be reached."""
    sqlstate = getattr(exc.orig, "sqlstate", None)
    return sqlstate in ("40P01", "40001", "55P03") or "database is locked" in str(exc.orig)


def cmd_search(args: argparse.Namespace) -> int:
    settings = load_settings(data_dir=data_dir_option(args.data_dir))
    rebuilt = rebuild_search(settings, print, workspace=args.workspace)
    if not rebuilt:
        print("No tool can be searched: nothing to rebuild")
    return 0


def migrate_to(settings: Settings, args: argparse.Namespace) -> int:
    """`manypens migrate --to REVISION`: one chain to a given revision. Forward like a migration;
    back only after the operator confirmed it, and only if every migration to undo says what its
    downgrade deletes and nothing would be deleted, or --discard accepts what would."""
    from .core import migrate

    print(f"Database: {database_text(settings)}")
    try:
        chosen = migrate.plan(settings, args.to, args.chain)
    except OperationalError as exc:
        raise ConfigError(unreachable(settings, exc)) from None
    except ProgrammingError as exc:
        raise refused(settings, exc) from None
    chain = chosen.chain.name
    if not chosen.up and not chosen.down:
        at = f"at revision {chosen.current}" if chosen.current else "without tables"
        print(f"The chain {chain} is {at} already. Nothing changed.")
        return 0
    if chosen.down:
        start = chosen.current
        end = chosen.target or f"{migrate.BASE} (none of its tables)"
        print(f"Going back with the chain {chain} from revision {start} to {end} undoes:")
        for undo in chosen.down:
            if undo.loses is None:
                said = "does not say what its downgrade deletes"
            elif undo.loses:
                said = f"deletes {', '.join(undo.loses)}"
            else:
                said = "deletes nothing the earlier revision cannot keep"
            print(f"  {undo.revision}: {said}")
        if chosen.unchecked:
            raise ConfigError(
                f"Going back over {', '.join(chosen.unchecked)} is refused: what it would delete "
                "cannot be checked. Nothing changed. Restore a backup from before the update "
                "instead."
            )
        if chosen.losses and not args.discard:
            raise ConfigError(
                "Going back would delete data that the earlier revision cannot keep (listed "
                "above). Nothing changed. Restore a backup from before the update instead, or add "
                "--discard to delete it."
            )
        print(
            f"Stop the server first and make a backup of the database: {backup_command(settings)}"
        )
        print(
            "Afterwards, start the version of ManyPens that belongs to the revision: manypens "
            "serve and manypens migrate of this version would migrate the database forward again."
        )
        if not confirmed(chain, args.yes):
            print("Nothing changed.")
            return 1
    try:
        notes = migrate.go(settings, chosen)
    except OperationalError as exc:
        raise ConfigError(unreachable(settings, exc)) from None
    except ProgrammingError as exc:
        raise refused(settings, exc) from None
    print(chosen.summary())
    for note in notes:
        print(f"  {note}")
    return 0


def backup_command(settings: Settings) -> str:
    """The command that makes a backup of the database of the settings, to be run by the
    operator."""
    url = make_url(settings.database_url)
    if url.get_backend_name() == "sqlite":
        database = str(url.database)
        return f"cp -p {shlex.quote(database)} {shlex.quote(database + '.backup')}"
    # The connection without its password, which pg_dump asks for or takes from ~/.pgpass
    options = [
        f"{flag} {shlex.quote(str(value))}"
        for flag, value in (("-h", url.host), ("-p", url.port), ("-U", url.username))
        if value
    ]
    return (
        "(umask 077; pg_dump -Fc -f manypens.dump "
        f"{' '.join([*options, shlex.quote(str(url.database))])})"
    )


def confirmed(chain: str, yes: bool) -> bool:
    """Whether the operator confirmed going back: --yes, or the name of the chain typed in a
    terminal."""
    if yes:
        return True
    if not sys.stdin.isatty():
        raise ConfigError(
            "Going back needs a confirmation: run the command in a terminal, or add --yes. Nothing "
            "changed."
        )
    try:
        answer = input(f"Type the name of the chain ({chain}) to go back: ")
    except EOFError:
        return False
    return answer.strip() == chain


def configure_logging() -> dict[str, Any]:
    """The logging of the server (log_config.json); Alembic only with warnings, the migrations are
    summed up in one line per chain instead."""
    config = json.loads(LOG_CONFIG.read_text(encoding="utf-8"))
    config["loggers"]["alembic"] = {"level": "WARNING"}
    logging.config.dictConfig(config)
    return config


def proxy_warning(settings: Settings) -> str | None:
    """The warning for trusted proxies without an https base URL, or None. Behind a proxy people
    open ManyPens under a host name, and there browsers run the editor only on pages that came over
    https; agents that send an Origin header are checked against the base URL."""
    if not settings.trusted_proxies or settings.base_url.startswith("https://"):
        return None
    return (
        f"trusted_proxies is set, but the base URL is not https ({settings.base_url}): behind a "
        "reverse proxy, ManyPens needs https and an https base_url. Browsers run the editor only "
        "on pages that came over https (or from this machine), and agents that send an Origin "
        "header are checked against base_url. Set base_url to the https address of the proxy."
    )


def pool_warning(settings: Settings) -> str | None:
    """The warning for a pool of database connections smaller than the thread pool, or None. A
    request that writes keeps its connection while it waits for a lock; with fewer connections than
    threads, such writers can take all of them, and the health check and every read wait behind them
    (manypens.core.db, POOL_SIZE)."""
    size = settings.database_pool_size
    if size >= REQUEST_THREADS:
        return None
    text = (
        f"database_pool_size is {size}, less than the {REQUEST_THREADS} threads that handle "
        "requests: when writers that wait for a lock hold every connection, the health check and "
        "reads wait behind them until a writer is done."
    )
    if make_url(settings.database_url).get_backend_name() == "sqlite":
        return (
            f"{text} Set database_pool_size to {REQUEST_THREADS} or more; SQLite does not limit "
            "its connections."
        )
    return (
        f"{text} Give the PostgreSQL server more connections (max_connections), or put a "
        "connection pooler between ManyPens and PostgreSQL, and set database_pool_size to "
        f"{REQUEST_THREADS} or more."
    )


# The longest a stop (SIGINT, SIGTERM) takes, from the signal to the end of the process. Open
# WebSockets and streams of MCP clients do not hold it up, they are ended at once
# (manypens.core.shutdown); most requests take well under a second. 8 s is below the time a service
# manager waits before it kills a stopping process (Docker: 10 s unless stop_grace_period is set;
# systemd: 90 s), so the server ends in order with their defaults. The last SHUTDOWN_END_S of it are
# kept for the end of the application (the worker processes of the MCP tools end, about half a
# second, also on one CPU; the cancelled requests answer, at most core.shutdown.ANSWER_CANCELLED_S)
# and of the process: requests that still run SHUTDOWN_GRACE_S - SHUTDOWN_END_S (7 s) after the
# signal are cancelled (uvicorn's timeout_graceful_shutdown, shortened by the time the stop took
# until then). A longer request (an export or import of a large file, a PNG of a large board) is
# cancelled then; that is intended: it answers 503. The work such a request does in a thread of the
# thread pool (writing the file of an export, parsing and checking an import) cannot be cancelled in
# Python and would run on; the process does not wait for it after the application has ended
# (_end_threads). The same time holds for mails still being sent (pending reset mails, which start
# at the signal, and an invitation): what still runs then is stopped and logged, not sent, and not
# sent again after the restart (manypens.core.mail, core.passwords).
SHUTDOWN_GRACE_S = 8
SHUTDOWN_END_S = 1
# Before the end of SHUTDOWN_GRACE_S: the time the process takes to end once it no longer waits for
# threads
_EXIT_S = 0.5
# uvicorn's pause between asking the connections to close and waiting for them
# (uvicorn.Server.shutdown)
_UVICORN_PAUSE_S = 0.1


def _server(config):
    """The uvicorn server of `manypens serve`: once it stops accepting connections, it ends the open
    WebSockets and streams of the application (manypens.core.shutdown) before it waits for the
    requests that are still running, and it waits for them only until SHUTDOWN_GRACE_S -
    SHUTDOWN_END_S after the signal."""
    import asyncio
    import threading

    import uvicorn
    from uvicorn.server import HANDLED_SIGNALS

    class Server(uvicorn.Server):
        stop_began: float | None = None  # time.monotonic() of the first signal
        ended = False  # the stop of the server (and so of the application) is over
        # the work of on_started failed: the server stops at once and the start counts as failed
        failed = False

        async def startup(self, sockets=None) -> None:
            """As uvicorn's; once the server listens, the work of the application that is only for a
            server that runs (on_started: the setup key) is done. A port that is in use ends the
            start before that. If that work fails (the database went away since the migration), the
            reason is logged in one line and the server stops in order, the application with it, as
            after a start that failed."""
            await super().startup(sockets)
            if not self.started:
                return
            state = getattr(self.config.app, "state", None)
            try:
                for started in getattr(state, "on_started", ()):
                    started()
            except Exception as exc:
                settings = getattr(state, "settings", None)
                reason = (
                    unreachable(settings, exc)
                    if isinstance(exc, OperationalError) and settings is not None
                    else f"{type(exc).__name__}: {exc}"
                )
                log.error("The server did not start: %s", reason)
                self.failed = True
                self.should_exit = True

        def handle_exit(self, sig, frame) -> None:
            if self.stop_began is None:
                self.stop_began = time.monotonic()
                super().handle_exit(sig, frame)
                return
            if self.ended and sig == signal.SIGINT:
                # The application has ended, the handler of capture_signals is not yet replaced: a
                # further SIGINT counts as one while the process waits for working threads
                # (_end_threads), it is not lost
                _note(sig, frame)
                return
            # A further signal while the server stops (a second Ctrl+C, which uvicorn offers to
            # "force quit"): the stop goes on as it is. Forcing it would skip the end of the
            # application (the answers of the cancelled requests, the end of its worker processes,
            # the database) and leave its tasks to be cancelled with a traceback; the stop ends
            # within SHUTDOWN_GRACE_S of the first signal anyway. The line in the log is written by
            # the event loop, not here: a signal handler runs in the main thread between two steps
            # of whatever runs there, also in the middle of a log line being written to stderr. A
            # write of its own would re-enter that stream, which raises RuntimeError ("reentrant
            # call"); raised out of the handler, it ended the process with a traceback. Without an
            # event loop (any more) to write it, the line is left out and the stop goes on as it is.
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().call_soon_threadsafe(
                    log.info,
                    "Stop signal %s again: the server is stopping already and ends within %d s of "
                    "the first one",
                    signal.Signals(sig).name,
                    SHUTDOWN_GRACE_S,
                )

        @contextlib.contextmanager
        def capture_signals(self):
            """As uvicorn's, with two differences once a stop signal has come. SIGINT is not raised
            again when the server has ended (uvicorn does that to end asyncio.run with
            KeyboardInterrupt, whose end a further SIGINT then broke with a traceback); the server
            returns. And from then on a further SIGINT is only noted (_noted): the process then no
            longer waits for working threads (_end_threads). SIGTERM is raised again as uvicorn
            does: the process ends with it."""
            if threading.current_thread() is not threading.main_thread():
                yield
                return
            original = {sig: signal.signal(sig, self.handle_exit) for sig in HANDLED_SIGNALS}
            try:
                yield
            finally:
                for sig, handler in original.items():
                    stopping = sig == signal.SIGINT and self.stop_began is not None
                    signal.signal(sig, _note if stopping else handler)
            for captured in reversed(self._captured_signals):
                if captured != signal.SIGINT:
                    signal.raise_signal(captured)

        async def shutdown(self, sockets=None) -> None:
            began = time.monotonic() if self.stop_began is None else self.stop_began
            # Background work of the application (pending reset mails) starts now and gets the time
            # running requests get
            state = getattr(self.config.app, "state", None)
            for stopping in getattr(state, "on_stop", ()):
                stopping(began + SHUTDOWN_GRACE_S - SHUTDOWN_END_S)
            # Work that may go on until the end of the process (the delivery of events) learns when
            # that is
            for limit in getattr(state, "on_stop_limit", ()):
                limit(_end_deadline(began))
            # As uvicorn does first: no new connections (a client that connects again after the end
            # of its stream reaches the next server). Closing them twice does no harm.
            for server in self.servers:
                server.close()
            for sock in sockets or []:
                sock.close()
            connections = getattr(getattr(self.config.app, "state", None), "connections", None)
            if connections is not None:
                ended = await connections.end()
                if ended:
                    log.info(
                        "Closed %d open connection(s) of browsers and agents (WebSockets, MCP "
                        "streams)",
                        ended,
                    )
            # The time for running requests ends SHUTDOWN_GRACE_S - SHUTDOWN_END_S after the signal,
            # whatever the stop took until now (the next tick of uvicorn's loop, the closing of the
            # WebSockets, its pause)
            left = began + SHUTDOWN_GRACE_S - SHUTDOWN_END_S - _UVICORN_PAUSE_S - time.monotonic()
            self.config.timeout_graceful_shutdown = max(0.0, left)
            await super().shutdown(sockets)
            self.ended = True

    return Server(config)


def _working_threads() -> list:
    import threading

    return [
        t
        for t in threading.enumerate()
        if t is not threading.main_thread() and not t.daemon and t.is_alive()
    ]


def _end_threads(began: float | None, ignore_after: bool = False) -> None:
    """After the server and the application have ended: if threads of cancelled requests still work
    (the file of an export, the check of an import: Python cannot stop a thread), the interpreter
    would wait for them when it exits, as long as they take (minutes for a large board). They get
    the rest of SHUTDOWN_GRACE_S after the signal; what still works then is left: one warning, and
    the process ends at once, with the exit code of the stop (0).

    Nothing is lost or half written by that. When the application has ended, its lifespan is over:
    the database engine is disposed, the worker processes of the MCP tools and the mails have ended,
    the cancelled requests have answered, and every change of a board is stored before it is applied
    (manypens.draw.realtime). What such a thread could still write goes into the database in one
    transaction (the parts of an import, a compaction; an unfinished one is rolled back by the
    database), an image file under a name of its own first (manypens.core. images); an export and
    the check of an import write nothing. The log is flushed before the end.

    A further SIGINT while it waits (another Ctrl+C) ends the wait at once, the same way: a log
    line, no traceback. The signal is only noted (_note), never raised into the wait: an exception
    in Thread.join() makes Python 3.12 mark the thread as ended while it still works (bpo-45274),
    and the process would then wait for it at its end. The wait goes in steps of _WAIT_STEP_S, after
    each of which the note is looked at.

    Only after a stop signal (`began`): a server that ended without one (in a test that runs `serve`
    in its own process) leaves the process as it is.

    With `ignore_after`, SIGINT is ignored from the end of the wait on instead of going back to its
    earlier handler: the process ends right after, with the exit code of the stop. When the
    interpreter exits, it puts the default handler of SIGINT back, which would end the process with
    the signal (exit code -2) on a further Ctrl+C in the last moments, after a stop that took only a
    fraction of a second; an ignored signal stays ignored. Setting it here, without going through
    the earlier handler, leaves no moment in which such a Ctrl+C raises KeyboardInterrupt."""
    if began is None:
        return
    deadline = _end_deadline(began)
    previous = signal.getsignal(signal.SIGINT)
    try:
        signal.signal(signal.SIGINT, _note)
        for thread in _working_threads():
            # Not a further SIGINT since the server ended (_noted), and time left
            while not _noted and thread.is_alive() and (rest := deadline - time.monotonic()) > 0:
                thread.join(min(_WAIT_STEP_S, rest))
        left = _working_threads()
        if not left:
            return
        if _noted:
            log.warning("Stop signal SIGINT again: the process ends now")
        log.warning(
            "The process ends without waiting for %d thread(s) that still work after the "
            "application has ended (%s): the work of cancelled requests, which is not done",
            len(left),
            ", ".join(sorted(t.name for t in left)),
        )
        _exit_now()
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN if ignore_after else previous)


# Further SIGINTs after the server has ended (noted by _note, also while _end_threads waits)
_noted: list[int] = []
# The longest step of the wait in _end_threads: the time a further SIGINT takes to end it
_WAIT_STEP_S = 0.05


def _note(signum, frame) -> None:
    _noted.append(signum)


def _end_deadline(began: float) -> float:
    """The latest time.monotonic() at which the process ends after the first stop signal at `began`:
    SHUTDOWN_GRACE_S after it, less the time the end itself takes (_EXIT_S)."""
    return began + SHUTDOWN_GRACE_S - _EXIT_S


def _exit_now() -> None:
    """The end of the process without waiting for its threads: the log written, the exit code of the
    stop (0)."""
    logging.shutdown()
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(Exception):
            stream.flush()
    os._exit(0)


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn
    from uvicorn.main import STARTUP_FAILURE

    from .app import create_app
    from .core import auth

    settings = load_settings(
        data_dir=data_dir_option(args.data_dir), host=args.host, port=args.port
    )
    log_config = configure_logging()
    log.info("Data directory: %s", settings.data_dir)
    warn_about_access(settings, lambda text: log.warning("%s", text))
    # The application is built before the database is migrated: the installed tools, the providers
    # the settings choose, and the answers of the quota policy are checked on the way, so that a
    # wrong name or a broken extension stops serve with the database as it was. Building it migrates
    # nothing (the engine of an SQLite database only creates the file, empty, if it is missing). The
    # setup key is created and printed once the server listens, not in the startup of the
    # application, which runs before the port is bound: a port in use would otherwise replace the
    # valid key with one no server accepts.
    app = create_app(settings, announce_setup_key=False)
    app.state.on_started = [lambda: auth.ensure_setup_key(app.state.engine)]
    migrate_database(settings, log.info)
    if listens_everywhere(settings.host) and not settings.base_url.startswith("https://"):
        log.warning(
            "The server listens on every address of this machine (host %r), and the base URL is "
            "not https (%s): passwords and sessions would cross the network unencrypted. Put a "
            "proxy with https in front and set base_url to its https address, or listen on "
            "127.0.0.1 only.",
            settings.host,
            settings.base_url,
        )
    if settings.trusted_proxies:
        log.info(
            "Trusted proxies (their X-Forwarded-For and X-Forwarded-Proto count): %s",
            ", ".join(settings.trusted_proxies),
        )
    if warning := proxy_warning(settings):
        log.warning("%s", warning)
    if warning := pool_warning(settings):
        log.warning("%s", warning)
    # The application reads the forwarding headers itself, only from trusted_proxies
    # (manypens.core.proxy). uvicorn's own handling stays off: it would believe them from this
    # machine, or from the addresses in FORWARDED_ALLOW_IPS. Large messages of the realtime channel
    # go out in fragments, with the event loop free in between (manypens.core.wsframes); uvicorn's
    # own protocol if that is not possible with this version of uvicorn.
    config = uvicorn.Config(
        app,
        host=settings.host,
        port=settings.port,
        log_config=log_config,
        proxy_headers=False,
        timeout_graceful_shutdown=SHUTDOWN_GRACE_S - SHUTDOWN_END_S,
        ws=wsframes.protocol_class() or "auto",
    )
    server = _server(config)
    _noted.clear()
    # As uvicorn.run: Ctrl+C ends with 0, and a server that did not start with 3
    with contextlib.suppress(KeyboardInterrupt):
        server.run()
    if not server.started or server.failed:
        sys.exit(STARTUP_FAILURE)
    # After SIGTERM uvicorn ends the process itself, with the signal (unless it runs as PID 1 in a
    # container, where it gets here as after SIGINT)
    _end_threads(server.stop_began, ignore_after=True)
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="manypens",
        description="ManyPens: a self-hosted platform on which people and agents work together.",
        epilog="Settings come from the options, then MP_* environment variables, then "
        "manypens.toml in the data directory, then the defaults.",
    )
    p.add_argument("--version", action="version", version=__version__)
    commands = p.add_subparsers(dest="command", metavar="COMMAND")
    data_dir = argparse.ArgumentParser(add_help=False)
    data_dir.add_argument(
        "--data-dir",
        metavar="PATH",
        help=f"data directory (default: MP_DATA_DIR, else {default_data_dir()})",
    )

    init = commands.add_parser(
        "init",
        parents=[data_dir],
        help="create the data directory, its configuration, and the database",
        description=f"Creates the data directory with {CONFIG_FILE} (with a generated secret) and "
        f"the database, and shows how to create the first admin account. An existing {CONFIG_FILE} "
        "is kept; the database is migrated.",
    )
    init.set_defaults(func=cmd_init)

    serve = commands.add_parser(
        "serve",
        parents=[data_dir],
        help="start the server",
        description="Runs pending migrations of the database and starts the server.",
    )
    serve.add_argument(
        "--host",
        help="address to listen on (default: MP_HOST, else host in manypens.toml, else "
        "127.0.0.1; 0.0.0.0 or :: listen on every address)",
    )
    serve.add_argument(
        "--port", type=int, help="port (default: MP_PORT, else port in manypens.toml, else 8100)"
    )
    serve.set_defaults(func=cmd_serve)

    migrate = commands.add_parser(
        "migrate",
        parents=[data_dir],
        help="migrate the database to the newest version",
        description="Runs pending migrations of the database and says what it did. With --to, "
        "takes one chain of migrations (core, draw, or the name of an extension) to the given "
        "revision instead, also back to an earlier one.",
    )
    migrate.add_argument(
        "--to",
        metavar="REVISION",
        help="the revision to go to, also an earlier one; base removes the tables of the chain",
    )
    migrate.add_argument(
        "--chain",
        metavar="NAME",
        help="the chain of the revision (needed only for base, or if several chains have it)",
    )
    migrate.add_argument("--yes", action="store_true", help="go back without asking")
    migrate.add_argument(
        "--discard",
        action="store_true",
        help="go back even if that deletes data that the earlier revision cannot keep",
    )
    migrate.set_defaults(func=cmd_migrate)

    search = commands.add_parser(
        "search",
        help="rebuild the search index",
        description="Rebuilds the search index of the workspaces from what the tools hold "
        "(`manypens search rebuild`), for example after the server lost changes. The server keeps "
        "the index current by itself; a running server may stay up meanwhile.",
    )
    search_commands = search.add_subparsers(dest="action", required=True)
    rebuild = search_commands.add_parser(
        "rebuild",
        parents=[data_dir],
        help="rebuild the search index of every workspace, or of one",
        description="Rebuilds the search index of every tool that can be searched, in every "
        "workspace or in the one given.",
    )
    rebuild.add_argument("--workspace", metavar="ID", help="only this workspace (its ID)")
    rebuild.set_defaults(func=cmd_search)
    return p


class ReaderMayLeave:
    """Standard output whose reader may go away before the command is done (`manypens init | head
    -3`). The first write or flush that finds the pipe closed sends the output to devnull from then
    on, so that the command still finishes its work (a migration is not cut off in the middle) and
    ends without a traceback."""

    def __init__(self, stream) -> None:
        self.stream = stream

    def __getattr__(self, name: str):
        return getattr(self.stream, name)

    def _gone(self) -> None:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, self.stream.fileno())
        os.close(devnull)

    def write(self, text: str) -> int:
        try:
            return self.stream.write(text)
        except BrokenPipeError:
            self._gone()
            return len(text)

    def flush(self) -> None:
        try:
            self.stream.flush()
        except BrokenPipeError:
            self._gone()
            self.stream.flush()  # what was left in the buffer goes to devnull


def main(argv: list[str] | None = None) -> int:
    p = parser()
    args = p.parse_args(argv)
    if args.command is None:
        p.print_help(sys.stderr)
        return 2
    stdout = sys.stdout
    # Not for the server: its access log goes to stdout, and a closed one should show as an error of
    # the log
    if args.command != "serve":
        sys.stdout = ReaderMayLeave(stdout)
    try:
        code = args.func(args)
        # here, so that an output closed by its reader is handled before the exit
        sys.stdout.flush()
        return code
    except ConfigError as exc:
        print(f"manypens {args.command}: {exc}", file=sys.stderr)
        return 2
    finally:
        sys.stdout = stdout


if __name__ == "__main__":
    sys.exit(main())
