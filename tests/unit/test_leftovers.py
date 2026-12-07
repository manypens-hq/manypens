"""At its start a test run removes the leftovers of interrupted runs, and only those (tests/leftovers.py).

Without this, interrupted runs leave test databases behind (on the shared database server, or as SQLite files with
their WAL files), and started instances keep running. Every test database carries its owner in its name; the next
run removes whatever belongs to a finished test process of this host. Whatever belongs to a running process
(including a parallel run), to another host, or to a name without an owner stays.
"""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import leftovers
from conftest import (
    MANYPENS_COMMAND,
    ROOT,
    SQLITE,
    _db_name,
    _free_port,
    cli_environment,
    create_database,
    create_named_database,
    database_names,
    drop_database,
    drop_named_database,
)


def dead_pid() -> int:
    """Process number of a process that has just ended."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def databases() -> set[str]:
    return set(database_names())


def test_new_test_databases_carry_their_owner():
    url = create_database()
    try:
        name = _db_name(url)
        m = leftovers.NAME.fullmatch(name)
        assert m, name
        assert m["host"] == leftovers.HOST and int(m["pid"]) == os.getpid()
        assert not leftovers.stale_database(name)
    finally:
        drop_database(url)


def test_only_databases_of_finished_test_processes_on_this_host_are_removed():
    dead = dead_pid()
    names = {
        "stale": f"mp_test_{leftovers.HOST}_{dead}_0badc0de",
        "stale_template": f"mp_tmpl_{leftovers.HOST}_{dead}_0badc0df",
        "running": f"mp_test_{leftovers.HOST}_{os.getpid()}_0badc0e0",
        "other_host": f"mp_test_{'0' * 6 if leftovers.HOST != '0' * 6 else '1' * 6}_{dead}_0badc0e1",
        "old_format": "mp_test_0badc0e2",
    }
    for name in names.values():
        drop_named_database(name)
        create_named_database(name)
    if SQLITE:
        # An interrupted run can leave the WAL and shared memory files of SQLite behind, also without the database
        # file itself: they belong to the database and go with it.
        companions = [Path(f"{leftovers.database_file(names['stale'])}{c}") for c in ("-wal", "-shm")]
        for path in companions:
            path.write_bytes(b"")
        names["stale_wal_only"] = f"mp_test_{leftovers.HOST}_{dead}_0badc0e3"
        orphan = Path(f"{leftovers.database_file(names['stale_wal_only'])}-wal")
        orphan.write_bytes(b"")
    try:
        found = sorted(n for n in databases() if n.startswith(("mp_test_", "mp_tmpl_")))
        removed = leftovers.remove_stale_databases(drop_named_database, found)
        stale = [names["stale"], names["stale_template"]] + ([names["stale_wal_only"]] if SQLITE else [])
        assert sorted(removed) == sorted(stale)
        left = databases()
        assert not set(stale) & left
        assert {names["running"], names["other_host"], names["old_format"]} <= left
        if SQLITE:
            assert not any(p.exists() for p in [*companions, orphan])
            assert leftovers.database_file(names["running"]).is_file()
    finally:
        for name in names.values():
            drop_named_database(name)


@pytest.fixture
def own_instance_list(tmp_path, monkeypatch) -> Path:
    """A list of instances of the test's own: remove_stale_instances() stops every orphan in the list, so with the
    shared list a test running in parallel would stop the orphan of another one before that one is checked (seen
    with parallel workers: "the instances do not start")."""
    path = tmp_path / "instances"
    monkeypatch.setattr(leftovers, "INSTANCES", path)
    return path


def test_instance_of_a_finished_test_process_is_stopped(tmp_path, own_instance_list):
    """An instance whose owner no longer runs is stopped, also one started with the command `manypens serve`; the
    instance of a running owner is not."""
    db_urls = [create_database(), create_database()]  # one database per instance, as with fresh_instance

    def server(db_url: str) -> subprocess.Popen:
        port = _free_port()
        return subprocess.Popen([sys.executable, "-m", "uvicorn", "manypens.main:app", "--host", "127.0.0.1",
                                 "--port", str(port)], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                env={**os.environ, "MP_DATABASE_URL": db_url, "MP_BASE_URL": f"http://127.0.0.1:{port}"})

    def serve() -> subprocess.Popen:
        env = {**cli_environment(tmp_path / "home"), "MP_SECRET_KEY": "k" * 10 + "Random-1234567890-abcdefghijklmnop"}
        return subprocess.Popen([str(MANYPENS_COMMAND), "serve", "--data-dir", str(tmp_path / "data"), "--port",
                                 str(_free_port())], cwd=tmp_path, env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
    orphan, ours, cli_orphan = server(db_urls[0]), server(db_urls[1]), serve()
    leftovers.INSTANCES.mkdir(parents=True, exist_ok=True)
    orphan_entries = [leftovers.INSTANCES / f"{dead_pid()}-{proc.pid}" for proc in (orphan, cli_orphan)]
    for entry in orphan_entries:
        entry.write_text("")
    ours_entry = leftovers.register_instance(ours.pid)
    try:
        time.sleep(2)
        assert all(p.poll() is None for p in (orphan, ours, cli_orphan)), "the instances do not start"
        removed = leftovers.remove_stale_instances()
        assert str(orphan.pid) in removed and str(cli_orphan.pid) in removed
        assert orphan.wait(timeout=10) is not None and cli_orphan.wait(timeout=10) is not None
        assert not any(entry.exists() for entry in orphan_entries)
        assert ours.poll() is None and ours_entry.exists()
    finally:
        for proc in (orphan, ours, cli_orphan):
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
        leftovers.unregister_instance(ours.pid)
        for entry in orphan_entries:
            entry.unlink(missing_ok=True)
        for db_url in db_urls:
            drop_database(db_url)


def test_an_instance_whose_command_line_is_wider_than_the_terminal_is_stopped(own_instance_list, monkeypatch):
    """The command line of an instance is read in full, also where COLUMNS limits the width of ps (pytest with GNU
    readline sets COLUMNS=80 for the process). The stand-in has the command of an instance only after column 80, as
    the instances of the test above have it in CI (/home/runner/work/manypens/manypens/.venv/bin/python -m uvicorn
    manypens.main:app ...)."""
    monkeypatch.setenv("COLUMNS", "80")
    padding = "--padding-" + "x" * 80
    stand_in = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", padding, "uvicorn",
                                 "manypens.main:app"])
    leftovers.INSTANCES.mkdir(parents=True, exist_ok=True)
    entry = leftovers.INSTANCES / f"{dead_pid()}-{stand_in.pid}"
    entry.write_text("")
    try:
        assert str(stand_in.pid) in leftovers.remove_stale_instances()
        assert stand_in.wait(timeout=10) is not None
        assert not entry.exists()
    finally:
        if stand_in.poll() is None:
            stand_in.terminate()
            stand_in.wait(timeout=10)
        entry.unlink(missing_ok=True)


def test_an_entry_whose_process_number_now_belongs_to_another_program_is_only_forgotten(own_instance_list):
    """Process numbers are reused: if no instance of the application runs under the number, nothing is stopped."""
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    leftovers.INSTANCES.mkdir(parents=True, exist_ok=True)
    entry = leftovers.INSTANCES / f"{dead_pid()}-{other.pid}"
    entry.write_text("")
    try:
        assert str(other.pid) not in leftovers.remove_stale_instances()
        assert other.poll() is None
        assert not entry.exists()
    finally:
        other.terminate()
        other.wait(timeout=10)
        entry.unlink(missing_ok=True)
