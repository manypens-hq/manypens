"""Leftovers of interrupted test runs: test databases and test instances whose test process is no longer alive.

When a run is interrupted (Ctrl+C, timeout, crashed worker), the cleanup steps of the fixtures do not run. What
remains are databases `mp_test_...`/`mp_tmpl_...` (on the shared development PostgreSQL, or as SQLite files with
their WAL files in `.dev/test-databases/`) and started instances of the application. So every test database carries
its owner in its name (host and process number of the test process), and every started instance is recorded with
its owner in `.dev/test-instances/`. At the start of a run, `remove_stale_instances()` and `remove_stale_databases()`
remove everything whose owner no longer runs on this host.
Whatever belongs to a running process, including a parallel run from another clone, stays untouched; so do databases
of other hosts and names without an owner (nobody can assign those safely).
"""

from __future__ import annotations

import hashlib
import os
import re
import signal
import socket
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTANCES = ROOT / ".dev" / "test-instances"
# SQLite test databases: <name>.sqlite3 and the files SQLite keeps next to it
DATABASE_FILES = ROOT / ".dev" / "test-databases"
SQLITE_SUFFIX = ".sqlite3"
SQLITE_COMPANIONS = ("", "-wal", "-shm", "-journal")
HOST = hashlib.sha1(socket.gethostname().encode()).hexdigest()[:6]
# mp_test_<host>_<process>_<random>; at most 8 + 7 + 8 + 9 = 32 characters (PostgreSQL allows 63)
NAME = re.compile(r"mp_(?:test|tmpl)_(?P<host>[0-9a-f]{6})_(?P<pid>\d+)_[0-9a-f]{8}")


def database_name(kind: str, token: str) -> str:
    """Name of a test database (kind: test or tmpl) with the current process as its owner."""
    return f"mp_{kind}_{HOST}_{os.getpid()}_{token}"


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # belongs to another user, so it is running
        return True
    return True


def stale_database(name: str) -> bool:
    """True if the database was created by a test process of this host that no longer runs."""
    m = NAME.fullmatch(name)
    return bool(m) and m["host"] == HOST and not alive(int(m["pid"]))


def register_instance(server_pid: int) -> Path:
    """Records a started instance with the current process as its owner; call `unregister_instance()` after
    stopping it."""
    INSTANCES.mkdir(parents=True, exist_ok=True)
    entry = INSTANCES / f"{os.getpid()}-{server_pid}"
    entry.write_text("")
    return entry


def unregister_instance(server_pid: int) -> None:
    (INSTANCES / f"{os.getpid()}-{server_pid}").unlink(missing_ok=True)


INSTANCE_COMMAND = re.compile(r"uvicorn manypens\.main:app|manypens serve|nginx: master process .*manypens-nginx-")


def _command(pid: int) -> str:
    # -ww: the whole command line, however wide. Without it ps cuts the line at $COLUMNS, and a pytest process may
    # have COLUMNS=80 in its environment without os.environ showing it: pytest imports readline early, and GNU
    # readline (Python of Linux distributions, e.g. /usr/bin/python3.14 of Ubuntu 26.04) sets COLUMNS and LINES of
    # the process. The instance's command line then ends before "uvicorn manypens.main:app" or "manypens serve".
    out = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True)
    return out.stdout.strip()


def remove_stale_instances() -> list[str]:
    """Stops recorded instances whose owner no longer runs. Returns the process numbers it stopped."""
    removed = []
    for entry in sorted(INSTANCES.glob("*-*")) if INSTANCES.is_dir() else []:
        owner, _, server = entry.name.partition("-")
        if not (owner.isdigit() and server.isdigit()) or alive(int(owner)):
            continue
        pid = int(server)
        # The process number may have been reused: only stop what really is an instance of the application (or the
        # nginx in front of one, tests/nginx_proxy.py)
        if alive(pid) and INSTANCE_COMMAND.search(_command(pid)):
            os.kill(pid, signal.SIGTERM)
            deadline = time.monotonic() + 5
            while alive(pid) and time.monotonic() < deadline:
                time.sleep(0.1)
            if alive(pid):
                os.kill(pid, signal.SIGKILL)
            removed.append(server)
        entry.unlink(missing_ok=True)
    return removed


def database_file(name: str) -> Path:
    """Path of the SQLite test database with this name."""
    return DATABASE_FILES / f"{name}{SQLITE_SUFFIX}"


def drop_database_file(name: str) -> None:
    """Removes an SQLite test database together with its WAL, shared memory, and journal file."""
    path = database_file(name)
    for companion in SQLITE_COMPANIONS:
        Path(f"{path}{companion}").unlink(missing_ok=True)


def database_files() -> list[str]:
    """Names of the SQLite test databases, also of those of which only a WAL or journal file is left."""
    if not DATABASE_FILES.is_dir():
        return []
    names = set()
    for entry in DATABASE_FILES.iterdir():
        base, sep, companion = entry.name.partition(SQLITE_SUFFIX)
        if sep and companion in SQLITE_COMPANIONS:
            names.add(base)
    return sorted(names)


def remove_stale_databases(drop: Callable[[str], None], names: list[str]) -> list[str]:
    """Drops the test databases among `names` whose owner no longer runs. `drop` removes one database by name."""
    removed = [n for n in names if stale_database(n)]
    for name in removed:
        drop(name)
    return removed
