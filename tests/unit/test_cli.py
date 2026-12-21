"""The command `manypens`: --version, init (data directory, manypens.toml with a generated secret readable only by
its owner, migrated SQLite database, never overwritten), migrate, and serve (migrates and says so, listens on
127.0.0.1 unless told otherwise, warns when it listens on every address without an https base URL, stops with a
message that names `manypens init` when there is no secret)."""

import hashlib
import os
import re
import secrets
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
from importlib.metadata import version
from pathlib import Path

import httpx
import pytest
from alembic.script import ScriptDirectory
from sqlalchemy.engine import make_url

from conftest import (
    MANYPENS_COMMAND,
    SQLITE,
    _admin_execute,
    _db_url,
    _free_port,
    _migrate,
    api_client,
    cli_environment,
    create_named_database,
    drop_named_database,
    platform_data_dir,
    start_serve,
    stop_serve,
)
from leftovers import database_name
from manypens.core.db import make_engine
from manypens.core.migrate import alembic_config
from manypens.core.security import setup_key_hash

ROOT = Path(__file__).resolve().parents[2]
HEAD = ScriptDirectory.from_config(alembic_config()).get_current_head()
SECRET_KEY = "k" * 10 + "Random-1234567890-abcdefghijklmnop"
WARNING = "The server listens on every address of this machine"


@pytest.fixture
def env(tmp_path) -> dict:
    return cli_environment(tmp_path / "home")


def manypens(*args: str, env: dict, cwd: Path) -> subprocess.CompletedProcess:
    assert MANYPENS_COMMAND.is_file(), "the command manypens is not installed (uv sync)"
    return subprocess.run([str(MANYPENS_COMMAND), *args], cwd=cwd, env=env, capture_output=True, text=True,
                          timeout=120)


def sqlite_revision(database: Path) -> list:
    with sqlite3.connect(database) as conn:
        return conn.execute("SELECT version_num FROM alembic_version").fetchall()


def listening(port: int) -> set[str]:
    """Addresses on which a socket listens on this TCP port (Linux: /proc/net/tcp and tcp6; macOS: lsof)."""
    if sys.platform == "darwin":
        return listening_from_lsof(port)
    assert Path("/proc/net/tcp").is_file(), "needs /proc/net/tcp (Linux)"
    found = set()
    for name, family in (("tcp", socket.AF_INET), ("tcp6", socket.AF_INET6)):
        path = Path("/proc/net") / name
        if not path.is_file():
            continue
        for line in path.read_text().splitlines()[1:]:
            fields = line.split()
            address, _, hex_port = fields[1].partition(":")
            if fields[3] == "0A" and int(hex_port, 16) == port:  # 0A: LISTEN
                raw = bytes.fromhex(address)
                raw = b"".join(raw[i:i + 4][::-1] for i in range(0, len(raw), 4))  # 32-bit words, little endian
                found.add(socket.inet_ntop(family, raw))
    return found


def listening_from_lsof(port: int) -> set[str]:
    """The same on macOS, which has no /proc: lsof prints the fields of every listening socket on lines of their own,
    "t" with the address family and "n" with address:port, where "*" stands for every address of that family."""
    r = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Ftn"], capture_output=True, text=True,
                       timeout=30)
    # Without a listening socket lsof prints nothing and ends with 1; anything else it says is an error.
    assert r.returncode == 0 or (r.returncode == 1 and not r.stdout and not r.stderr), (r.returncode, r.stderr)
    every_address = {"IPv4": "0.0.0.0", "IPv6": "::"}
    found, family = set(), ""
    for field in r.stdout.splitlines():
        if field.startswith("t"):
            family = field[1:]
        elif field.startswith("n"):
            address, _, found_port = field[1:].rpartition(":")
            assert family in every_address and int(found_port) == port, r.stdout
            found.add(every_address[family] if address == "*" else address.strip("[]"))
    return found


# --- --version ---------------------------------------------------------------------------------------------------


def test_version_comes_from_the_package_metadata(env, tmp_path):
    expected = tomllib.loads((ROOT / "packages" / "core" / "pyproject.toml").read_text())["project"]["version"]
    assert expected == "0.4.0" == version("manypens-core") == version("manypens")
    r = manypens("--version", env=env, cwd=tmp_path)
    assert (r.returncode, r.stdout, r.stderr) == (0, "0.4.0\n", "")
    r = subprocess.run([sys.executable, "-m", "manypens", "--version"], cwd=tmp_path, env=env, capture_output=True,
                       text=True, timeout=60)
    assert (r.returncode, r.stdout) == (0, "0.4.0\n")
    from manypens import __version__
    assert __version__ == "0.4.0"


def test_without_a_command_the_help_is_shown(env, tmp_path):
    r = manypens(env=env, cwd=tmp_path)
    assert r.returncode == 2
    for command in ("init", "serve", "migrate"):
        assert command in r.stderr
    for command in ("init", "serve", "migrate"):
        r = manypens(command, "--help", env=env, cwd=tmp_path)
        assert r.returncode == 0 and "--data-dir" in r.stdout, r.stdout


# --- init ----------------------------------------------------------------------------------------------------------


def test_init_writes_a_private_configuration_with_a_secret_and_migrates_the_database(env, tmp_path):
    data = tmp_path / "data"
    r = manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    config = data / "manypens.toml"
    assert stat.S_IMODE(config.stat().st_mode) == 0o600
    assert stat.S_IMODE(data.stat().st_mode) == 0o700
    values = tomllib.loads(config.read_text())
    assert set(values) == {"secret_key"}, values
    key = values["secret_key"]
    assert len(key) >= 64 and len(set(key)) > 20, "the secret is long and random"
    assert sqlite_revision(data / "manypens.sqlite3") == [(HEAD,)]
    with sqlite3.connect(data / "manypens.sqlite3") as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"accounts", "draw_boards", "setup_state"} <= tables
    # The way to the first admin account
    assert f"manypens serve --data-dir {data}" in r.stdout
    assert "http://127.0.0.1:8100/setup" in r.stdout
    assert "setup key" in r.stdout
    assert f"The database was migrated from a new database to revision {HEAD}" in r.stdout
    assert key not in r.stdout + r.stderr

    # A second init keeps the configuration and the secret, and migrates
    before = hashlib.sha256(config.read_bytes()).hexdigest()
    r = manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert f"ManyPens is already initialized: {config} exists and stays as it is." in r.stdout
    assert f"The database is up to date (revision {HEAD})." in r.stdout
    assert hashlib.sha256(config.read_bytes()).hexdigest() == before
    assert stat.S_IMODE(config.stat().st_mode) == 0o600

    # Another data directory gets another secret
    other = tmp_path / "other"
    assert manypens("init", "--data-dir", str(other), env=env, cwd=tmp_path).returncode == 0
    assert tomllib.loads((other / "manypens.toml").read_text())["secret_key"] != key


def test_the_configuration_file_of_init_names_settings_that_exist_and_the_documentation(env, tmp_path):
    """The file `manypens init` writes sets only the secret. Its commented lines are examples a person can switch
    on: each names a setting that exists with a value the server accepts, the mail server among them. It refers to
    the documentation in the repository by address, since the package holds no documentation, and to files that
    exist there."""
    from manypens.core.config import Settings

    data = tmp_path / "data"
    assert manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path).returncode == 0
    text = (data / "manypens.toml").read_text()
    assert set(tomllib.loads(text)) == {"secret_key"}
    examples = re.findall(r"^# ([a-z_]+ = .+)$", text, re.M)
    switched_on = tomllib.loads("\n".join(examples))
    assert set(switched_on) <= set(Settings.model_fields), set(switched_on) - set(Settings.model_fields)
    assert {"host", "port", "base_url", "trusted_proxies", "smtp_host", "smtp_tls", "smtp_user", "smtp_password",
            "smtp_from"} == set(switched_on)
    settings = Settings(secret_key=tomllib.loads(text)["secret_key"], **switched_on)
    assert settings.smtp_host == "smtp.example.org" and settings.smtp_tls == "starttls"
    # No path of a file the package does not contain; the addresses lead to files of the repository
    assert not re.search(r"(?<!/)docs/", text), text
    pages = re.findall(r"https://github\.com/manypens-hq/manypens/blob/main/(docs/[a-z-]+\.md)", text)
    assert set(pages) == {"docs/reverse-proxy.md", "docs/configuration.md"}
    assert all((ROOT / page).is_file() for page in pages)
    assert re.findall(r"https://github\.com/\S+", text) == [
        f"https://github.com/manypens-hq/manypens/blob/main/{page}" for page in pages]


def test_init_after_the_setup_names_no_setup_key(env, tmp_path):
    """Once the first admin account exists, the server prints no setup key any more: a further init says how to
    sign in instead of leading to the setup."""
    data = tmp_path / "data"
    first = manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path)
    assert first.returncode == 0 and "setup key" in first.stdout, first.stdout
    port = _free_port()
    log = tmp_path / "serve.log"
    proc, url = start_serve(["--data-dir", str(data), "--port", str(port)], env, log, port)
    try:
        assert proc.poll() is None, log.read_text()[-3000:]
        key = re.search(r"Setup key[^:]*: (\S+)", log.read_text()).group(1)
        client = api_client(url)
        try:
            client.post("/api/setup", json={"setupKey": key, "email": "admin@example.test", "name": "Ada Admin",
                                            "password": "a-really-long-password"}).raise_for_status()
        finally:
            client.close()
    finally:
        stop_serve(proc)
    again = manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path)
    assert again.returncode == 0, again.stderr
    assert "setup key" not in again.stdout.lower() and "/setup" not in again.stdout, again.stdout
    assert "The first admin account exists." in again.stdout
    assert f"Start the server (manypens serve --data-dir {data}) and sign in at http://127.0.0.1:8100/" in again.stdout


def test_the_setup_address_of_init_has_the_configured_port_and_says_that_serve_may_use_another(env, tmp_path):
    r = manypens("init", "--data-dir", str(tmp_path / "data"), env={**env, "MP_PORT": "8200"}, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert "2. Open http://127.0.0.1:8200/setup" in r.stdout
    assert "if you start the server with --host or --port, at that address instead" in r.stdout
    # A base_url that is set is the address, whatever port the server listens on
    given = {**env, "MP_BASE_URL": "https://board.example.org"}
    r = manypens("init", "--data-dir", str(tmp_path / "other"), env=given, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert "2. Open https://board.example.org/setup" in r.stdout
    assert "--port" not in r.stdout


def test_init_before_the_server_of_the_container_image_asks_to_run_no_command(env, tmp_path, monkeypatch, capsys):
    """The entrypoint of the image starts the server right after init: init names no command to run, and as the
    address the one the container is published at, unless base_url names it."""
    image = {**env, "MANYPENS_SERVER_FOLLOWS": "1", "MP_HOST": "0.0.0.0"}
    r = manypens("init", "--data-dir", str(tmp_path / "data"), env=image, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert r.stdout.endswith(
        "\nNext: create the first admin account.\n"
        "  1. The server starts now and prints the setup key (docker logs shows it).\n"
        "  2. Open /setup at the address the container is published at (for example http://127.0.0.1:8100/setup) "
        "and enter the setup key.\n"), r.stdout
    assert "manypens serve" not in r.stdout and "--port" not in r.stdout
    given = {**image, "MP_BASE_URL": "https://board.example.org"}
    r = manypens("init", "--data-dir", str(tmp_path / "other"), env=given, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert "  2. Open https://board.example.org/setup and enter the setup key.\n" in r.stdout

    from manypens import cli
    from manypens.core.config import Settings

    monkeypatch.setattr(cli, "setup_done", lambda settings: True)
    cli.say_next_in_the_image(Settings(secret_key=SECRET_KEY, base_url="https://board.example.org"))
    assert capsys.readouterr().out == (
        "\nThe first admin account exists. The server starts now: sign in at https://board.example.org/\n")


def test_serve_writes_its_access_log_to_standard_output_as_it_is(monkeypatch):
    """The output that turns a closed pipe into devnull is for the commands that print and end: the
    access log of the server goes to standard output as it is, so that a closed one shows as an
    error of the log."""
    from manypens import cli

    seen = {}

    def record(name):
        def command(args):
            seen[name] = sys.stdout
            return 0

        return command

    for name in ("serve", "migrate", "init"):
        monkeypatch.setattr(cli, f"cmd_{name}", record(name))
    stdout = sys.stdout
    for name in ("serve", "migrate", "init"):
        assert cli.main([name]) == 0
    assert seen["serve"] is stdout
    assert isinstance(seen["migrate"], cli.ReaderMayLeave)
    assert isinstance(seen["init"], cli.ReaderMayLeave)
    assert sys.stdout is stdout


@pytest.mark.parametrize("unbuffered", ["", "1"])
def test_init_whose_output_is_closed_by_its_reader_does_its_work_and_ends_without_a_traceback(
        env, tmp_path, unbuffered):
    """`manypens init | head -3`: the reader closes the pipe before init has written everything. With
    PYTHONUNBUFFERED (as in many containers) already the first line finds it closed."""
    data = tmp_path / "data"
    env = {**env, "PYTHONUNBUFFERED": unbuffered}
    with subprocess.Popen([str(MANYPENS_COMMAND), "init", "--data-dir", str(data)], cwd=tmp_path, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        proc.stdout.close()
        errors = proc.stderr.read().decode()
        code = proc.wait(120)
    assert "Traceback" not in errors and "BrokenPipeError" not in errors, errors
    assert code == 0, errors
    assert sqlite_revision(data / "manypens.sqlite3") == [(HEAD,)]


def test_init_keeps_an_existing_configuration_as_it_is(env, tmp_path):
    data = tmp_path / "data"
    data.mkdir(mode=0o700)  # for its owner only, as `manypens init` creates both
    own = f'secret_key = "{SECRET_KEY}"\nport = 8299\n'
    (data / "manypens.toml").write_text(own)
    (data / "manypens.toml").chmod(0o600)
    r = manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert (data / "manypens.toml").read_text() == own
    assert "http://127.0.0.1:8299/setup" in r.stdout  # the existing configuration is used
    assert sqlite_revision(data / "manypens.sqlite3") == [(HEAD,)]


def test_init_without_options_uses_the_default_data_directory(env, tmp_path):
    r = manypens("init", env=env, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    default = platform_data_dir(Path(env["HOME"]))
    assert (default / "manypens.toml").is_file()
    assert sqlite_revision(default / "manypens.sqlite3") == [(HEAD,)]
    assert "Start the server: manypens serve\n" in r.stdout

    xdg = tmp_path / "xdg"
    r = manypens("init", env={**env, "XDG_DATA_HOME": str(xdg)}, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    if sys.platform == "darwin":
        # macOS does not read XDG_DATA_HOME: nothing is created there, and the default data directory is used again
        assert not xdg.exists()
        assert f"ManyPens is already initialized: {default / 'manypens.toml'} exists and stays as it is." in r.stdout
    else:
        assert (xdg / "manypens" / "manypens.toml").is_file()

    chosen = tmp_path / "chosen"
    r = manypens("init", env={**env, "MP_DATA_DIR": str(chosen)}, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert (chosen / "manypens.toml").is_file()
    r = manypens("init", "--data-dir", str(tmp_path / "flag"), env={**env, "MP_DATA_DIR": str(chosen)},
                 cwd=tmp_path)
    assert r.returncode == 0 and (tmp_path / "flag" / "manypens.toml").is_file()


def test_init_where_a_file_is_in_the_way(env, tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file\n")
    for data in (blocker, blocker / "data"):
        r = manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path)
        assert r.returncode != 0
        assert f"manypens init: The data directory {data} cannot be created" in r.stderr, r.stderr
        assert "a file is in the way" in r.stderr and "Traceback" not in r.stderr, r.stderr


def test_init_in_a_data_directory_of_another_user_says_who_has_to_own_it(tmp_path, monkeypatch, capsys):
    """A data directory that this process may not look into (one copied into the volume of a container without
    changing its owner): a message instead of a traceback. Simulated, since the tests may run as root, who may look
    into every directory."""
    from manypens import cli

    def refused(path):
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(cli, "write_config_file", refused)
    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    assert cli.main(["init", "--data-dir", str(data)]) == 2
    err = capsys.readouterr().err
    assert err == (f"manypens init: {data / 'manypens.toml'} cannot be created or read (Permission denied). The data "
                   f"directory and everything in it have to belong to the user who runs ManyPens (this process runs "
                   f"as the user {os.getuid()}).\n")


def test_init_below_a_directory_this_user_may_not_enter_says_so(env, tmp_path):
    """A data directory below a directory that the user of the process may not enter: init can neither see nor
    create it and ends with a message and exit code 2, not with a traceback. As root, who may enter every directory,
    the command runs as another user."""
    as_root = os.geteuid() == 0
    work = Path(tempfile.mkdtemp(prefix="manypens-closed-", dir="/tmp")) if as_root else tmp_path / "work"
    work.mkdir(exist_ok=True)
    work.chmod(0o755)
    closed = work / "closed"
    closed.mkdir(mode=0o700)
    closed.chmod(0o700 if as_root else 0o000)
    uid, gid = (10001, 10001) if as_root else (os.getuid(), os.getgid())
    home = work / "home"
    home.mkdir()
    if as_root:
        os.chown(home, uid, gid)
    data = closed / "data"
    try:
        r = subprocess.run([str(MANYPENS_COMMAND), "init", "--data-dir", str(data)], cwd=work,
                           env={**env, "HOME": str(home)}, capture_output=True, text=True, timeout=120,
                           **({"user": uid, "group": gid, "extra_groups": []} if as_root else {}))
    finally:
        closed.chmod(0o700)
        if as_root:
            shutil.rmtree(work, ignore_errors=True)
    assert r.returncode == 2, (r.stdout, r.stderr)
    assert r.stderr == (f"manypens init: The data directory {data} cannot be reached (Permission denied). Every "
                        f"directory on the way to it has to let the user who runs ManyPens enter it (this process "
                        f"runs as the user {uid}).\n"), r.stderr


def test_init_below_a_closed_directory_says_so_where_exists_answers_false(tmp_path, monkeypatch, capsys):
    """From Python 3.14 on, Path.exists answers False for a path it may not look at instead of raising; the message
    stays the same. Simulated in this process: the path cannot be looked at, and Path.exists says False."""
    from manypens import cli

    data = tmp_path / "closed" / "data"
    real_stat = os.stat

    def refused(path, *args, **kwargs):
        if Path(path) == data:
            raise PermissionError(13, "Permission denied", str(path))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", refused)
    monkeypatch.setattr(Path, "exists", lambda self, **kwargs: False)
    assert cli.main(["init", "--data-dir", str(data)]) == 2
    err = capsys.readouterr().err
    assert err.startswith(f"manypens init: The data directory {data} cannot be reached (Permission denied). Every "
                          "directory on the way to it has to let the user who runs ManyPens enter it"), err


def sqlite_refuses(monkeypatch, *refused: Path) -> None:
    """Makes the database of the next command fail as SQLite fails on a file of another user, and tells this process
    that it may not access the paths `refused`. Simulated, since the tests may run as root, who may open every file."""
    import sqlite3

    from sqlalchemy.exc import OperationalError

    from manypens.core import migrate

    def unable(settings):
        raise OperationalError("PRAGMA journal_mode", {}, sqlite3.OperationalError("unable to open database file"))

    access = os.access
    monkeypatch.setattr(migrate, "migrate", unable)
    monkeypatch.setattr(os, "access", lambda path, mode, **kw: Path(path) not in refused and access(path, mode, **kw))


@pytest.fixture
def no_settings_of_the_environment(tmp_path, monkeypatch):
    """The commands in this process without the MP_* settings of the development environment, with a home of their
    own (as cli_environment for a command in a process of its own)."""
    for name in [k for k in os.environ if k.startswith("MP_")] + ["XDG_DATA_HOME", "LOCALAPPDATA"]:
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


@pytest.mark.parametrize(
    "files", [("manypens.sqlite3",), ("manypens.sqlite3-wal",), ("manypens.sqlite3", "manypens.sqlite3-shm")]
)
def test_a_database_file_of_another_user_is_named_with_its_owner(
    tmp_path, monkeypatch, capsys, no_settings_of_the_environment, files
):
    """The data directory was handed to the user of the service, but not everything in it (chown without -R): the
    database or one of the files SQLite keeps next to it belongs to another user. The message names them with their
    owner, the user of this process, and the command that gives them to it."""
    from manypens import cli

    data = tmp_path / "data"
    assert cli.main(["init", "--data-dir", str(data)]) == 0
    for name in files:
        (data / name).touch(mode=0o600)
    refused = [data / name for name in files]
    sqlite_refuses(monkeypatch, *refused)
    capsys.readouterr()
    for command in ("migrate", "init"):
        assert cli.main([command, "--data-dir", str(data)]) == 2
        err = capsys.readouterr().err
        named = ", ".join(f"{path} (owner: user {os.getuid()}, mode 0600)" for path in refused)
        database = data / "manypens.sqlite3"
        assert err == (f"manypens {command}: The database cannot be reached (sqlite, file {database}): "
                       f"unable to open database file. This process runs as the user {os.getuid()} and cannot read "
                       f"and write {named}. The data directory and everything in it have to belong to that user: "
                       f"chown -R {os.getuid()}:{os.getgid()} {data}\n"), err


def test_a_data_directory_of_another_user_is_named_with_its_owner(
    tmp_path, monkeypatch, capsys, no_settings_of_the_environment
):
    from manypens import cli

    data = tmp_path / "data"
    assert cli.main(["init", "--data-dir", str(data)]) == 0
    sqlite_refuses(monkeypatch, data)
    capsys.readouterr()
    assert cli.main(["migrate", "--data-dir", str(data)]) == 2
    err = capsys.readouterr().err
    assert f"cannot read and write {data} (owner: user {os.getuid()}, mode 0700). " in err, err
    assert err.endswith(f"chown -R {os.getuid()}:{os.getgid()} {data}\n"), err


def test_a_database_outside_the_data_directory_names_only_its_own_files(
    tmp_path, monkeypatch, capsys, no_settings_of_the_environment
):
    """A database elsewhere (database_url): only its files are to be given to the user, not their whole directory."""
    from manypens import cli

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    database = elsewhere / "boards.sqlite3"
    monkeypatch.setenv("MP_DATABASE_URL", f"sqlite:///{database}")
    data = tmp_path / "data"
    assert cli.main(["init", "--data-dir", str(data)]) == 0
    assert database.is_file()
    sqlite_refuses(monkeypatch, database)
    capsys.readouterr()
    assert cli.main(["migrate", "--data-dir", str(data)]) == 2
    err = capsys.readouterr().err
    assert err.endswith(f"and write {database} (owner: user {os.getuid()}, mode 0600). They have to belong to that "
                        f"user: chown {os.getuid()}:{os.getgid()} {database}\n"), err


def test_a_database_that_can_be_read_but_not_written_stops_every_command_with_its_owner(env, tmp_path):
    """A migrated database that this process can read but not write: as root's file with the mode 0644 for the user
    of the service, or, where the tests do not run as root, a file of this user with the mode 0400. Migrations with
    nothing to do only read; the commands still stop with the owner and the mode of the file instead of a traceback
    at the first write of the server, and the database stays as it is."""
    as_root = os.geteuid() == 0
    if as_root:
        # A directory of its own under /tmp, which the other user can reach; the user of the service in the image
        work = Path(tempfile.mkdtemp(prefix="manypens-readonly-", dir="/tmp"))
        uid = gid = 10001
    else:
        work = tmp_path / "work"
        work.mkdir()
        uid, gid = os.getuid(), os.getgid()
    try:
        data = work / "data"
        home = work / "home"
        assert manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path).returncode == 0
        database = data / "manypens.sqlite3"
        before = hashlib.sha256(database.read_bytes()).hexdigest()
        env = {**cli_environment(home), "MP_SECRET_KEY": SECRET_KEY}
        if as_root:
            for path in (work, data, home, data / "manypens.toml"):
                os.chown(path, uid, gid)
        mode = 0o644 if as_root else 0o400
        database.chmod(mode)
        for command in ("migrate", "init", "serve"):
            extra = ["--port", str(_free_port())] if command == "serve" else []
            r = subprocess.run([str(MANYPENS_COMMAND), command, "--data-dir", str(data), *extra], cwd=work, env=env,
                               capture_output=True, text=True, timeout=120,
                               **({"user": uid, "group": gid, "extra_groups": []} if as_root else {}))
            assert r.returncode == 2, (command, r.stdout, r.stderr)
            output = r.stdout + r.stderr
            assert "Traceback" not in output, output
            # The files SQLite keeps next to the database get its mode when they are created: as a file of this
            # user they cannot be written either and are named after it
            assert (f"manypens {command}: The database cannot be reached (sqlite, file {database}): attempt to write "
                    f"a readonly database. This process runs as the user {uid} and cannot read and write {database} "
                    f"(owner: user {os.getuid()}, mode {mode:04o})") in r.stderr, r.stderr
            assert r.stderr.endswith(f"The data directory and everything in it have to belong to that user: "
                                     f"chown -R {uid}:{gid} {data}\n"), r.stderr
            assert "Setup key" not in output
        assert hashlib.sha256(database.read_bytes()).hexdigest() == before
    finally:
        if as_root:
            shutil.rmtree(work, ignore_errors=True)


def test_the_check_for_writing_changes_nothing_in_a_database_that_can_be_written(env, tmp_path):
    data = tmp_path / "data"
    assert manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path).returncode == 0
    database = data / "manypens.sqlite3"
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    r = manypens("migrate", "--data-dir", str(data), env=env, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
    assert sqlite_revision(database) == [(HEAD,)]


def test_the_check_for_writing_does_not_wait_for_a_database_another_process_writes_to(env, tmp_path):
    """Another process holds the write lock of the database (a second command, a backup): the database is writable,
    and migrate goes on at once instead of waiting for the lock."""
    data = tmp_path / "data"
    assert manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path).returncode == 0
    writer = sqlite3.connect(data / "manypens.sqlite3", isolation_level=None)
    try:
        writer.execute("BEGIN IMMEDIATE")
        began = time.monotonic()
        r = manypens("migrate", "--data-dir", str(data), env=env, cwd=tmp_path)
        took = time.monotonic() - began
    finally:
        writer.execute("ROLLBACK")
        writer.close()
    assert r.returncode == 0, r.stderr
    assert f"The database is up to date (revision {HEAD})." in r.stdout
    assert took < 5, took


def test_a_database_given_as_a_uri_is_not_probed(env, tmp_path):
    """sqlite:///file:...?uri=true is opened by SQLite as a URI; the check for writing leaves it alone and creates no
    file of the name of the URI."""
    work = tmp_path / "work"
    work.mkdir()
    env = {**env, "MP_SECRET_KEY": SECRET_KEY, "MP_DATABASE_URL": "sqlite:///file:boards.sqlite3?uri=true"}
    for _ in range(2):  # a new and a migrated database
        r = manypens("migrate", "--data-dir", str(tmp_path / "data"), env=env, cwd=work)
        assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in work.iterdir() if not p.name.startswith("boards.sqlite3-")) == ["boards.sqlite3"]


def test_a_database_that_cannot_be_opened_for_another_reason_gets_no_word_on_owners(env, tmp_path):
    """Everything that exists is in reach (here a directory stands where the database belongs): SQLite's reason
    alone, as before, without a hint at owners that would mislead."""
    database = tmp_path / "manypens.sqlite3"
    database.mkdir(mode=0o700)
    env = {**env, "MP_SECRET_KEY": SECRET_KEY, "MP_DATABASE_URL": f"sqlite:///{database}"}
    r = manypens("migrate", "--data-dir", str(tmp_path / "data"), env=env, cwd=tmp_path)
    assert r.returncode == 2, r.stderr
    assert r.stderr == (f"manypens migrate: The database cannot be reached (sqlite, file {database}): unable to open "
                        "database file\n"), r.stderr


NOTE = "NOTE: The database comes from "


@pytest.mark.parametrize("given", ["MP_DATABASE_URL", "mp_database_url", "MP_DATABASE_URL_FILE"])
def test_init_with_a_database_from_the_environment_notes_that_manypens_toml_does_not_name_it(
        env, tmp_path, given):
    """init does not write the URL into manypens.toml (it may hold a password). Since a later command without the
    variable would use a new SQLite database in the data directory, init says so: once per run, on stderr, without
    the URL. The settings take the variable in lower case as well."""
    database = tmp_path / "elsewhere.sqlite3"
    url = f"sqlite:///{database}"
    variable = given.upper()
    if variable == "MP_DATABASE_URL_FILE":
        (tmp_path / "url").write_text(url)
        env = {**env, given: str(tmp_path / "url")}
    else:
        env = {**env, given: url}
    data = tmp_path / "data"
    for _ in range(2):  # a new and an existing manypens.toml
        r = manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        config = data / "manypens.toml"
        assert r.stderr == (f"{NOTE}{variable}, and {config} names none: every later command (manypens migrate, "
                            f"manypens serve) needs {variable} as well, or set database_url in {config}. Without "
                            "it, they use a new SQLite database in the data directory.\n"), r.stderr
        assert str(database) not in r.stderr
        assert "database_url" not in tomllib.loads(config.read_text())
    assert sqlite_revision(database) == [(HEAD,)]
    assert not (data / "manypens.sqlite3").exists()


def test_init_names_no_database_variable_when_manypens_toml_names_the_database_or_none_is_set(env, tmp_path):
    data = tmp_path / "data"
    assert manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path).returncode == 0
    r = manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path)
    assert r.returncode == 0 and NOTE not in r.stdout + r.stderr, r.stderr
    config = data / "manypens.toml"
    config.write_text(config.read_text() + f'database_url = "sqlite:///{tmp_path / "named.sqlite3"}"\n')
    env = {**env, "MP_DATABASE_URL": f"sqlite:///{tmp_path / 'elsewhere.sqlite3'}"}
    r = manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert NOTE not in r.stdout + r.stderr, r.stderr


def test_init_with_a_bad_configuration_file_names_it(env, tmp_path):
    data = tmp_path / "data"
    data.mkdir(mode=0o700)  # for its owner only, as `manypens init` creates both
    (data / "manypens.toml").write_text(f'secret_key = "{SECRET_KEY}"\nprot = 8100\n')
    (data / "manypens.toml").chmod(0o600)
    r = manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path)
    assert r.returncode != 0
    assert f"{data / 'manypens.toml'}: unknown setting prot" in r.stderr and "Traceback" not in r.stderr, r.stderr
    assert not (data / "manypens.sqlite3").exists()


# --- migrate -------------------------------------------------------------------------------------------------------


@pytest.fixture
def empty_database():
    """An empty database of the kind of this test run (MP_TEST_DATABASE)."""
    name = database_name("test", secrets.token_hex(4))
    create_named_database(name)
    try:
        yield _db_url(name)
    finally:
        drop_named_database(name)


def database_revision(url: str) -> list:
    engine = make_engine(url)
    try:
        with engine.connect() as conn:
            return [tuple(r) for r in conn.exec_driver_sql("SELECT version_num FROM alembic_version").fetchall()]
    finally:
        engine.dispose()


def test_migrate_migrates_and_says_what_it_did(env, tmp_path, empty_database):
    env = {**env, "MP_SECRET_KEY": SECRET_KEY, "MP_DATABASE_URL": empty_database}
    r = manypens("migrate", "--data-dir", str(tmp_path / "data"), env=env, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert f"The database was migrated from a new database to revision {HEAD} (6 migrations)." in r.stdout
    assert database_revision(empty_database) == [(HEAD,)]
    if not SQLITE:
        assert "manypens-dev" not in r.stdout  # the password of the URL is hidden
    r = manypens("migrate", env=env, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert f"The database is up to date (revision {HEAD})." in r.stdout


def test_migrate_uses_the_data_directory_of_init(env, tmp_path):
    data = tmp_path / "data"
    assert manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path).returncode == 0
    r = manypens("migrate", "--data-dir", str(data), env=env, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert f"Database: sqlite:///{data / 'manypens.sqlite3'}" in r.stdout
    assert f"The database is up to date (revision {HEAD})." in r.stdout


# --- serve ---------------------------------------------------------------------------------------------------------


def test_serve_an_initialized_data_directory(env, tmp_path):
    """After init: serve finds the configuration and the database, listens on 127.0.0.1 only, serves the API and
    the web interface, and prints a setup key."""
    data = tmp_path / "data"
    assert manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path).returncode == 0
    port = _free_port()
    proc, url = start_serve(["--data-dir", str(data), "--port", str(port)], env, tmp_path / "serve.log", port)
    try:
        log = (tmp_path / "serve.log").read_text()
        assert proc.poll() is None, log[-3000:]
        health = httpx.get(f"{url}/api/health", timeout=5)
        assert health.json() == {"status": "ok", "database": "ok", "version": "0.4.0"}
        page = httpx.get(f"{url}/", timeout=5)
        assert page.status_code == 200 and "<title>ManyPens</title>" in page.text
        assert httpx.get(f"{url}/api/session", timeout=5).json()["setupRequired"] is True
        assert listening(port) == {"127.0.0.1"}
        assert f"Uvicorn running on http://127.0.0.1:{port}" in log
        assert f"manypens: Data directory: {data}" in log
        assert f"manypens: The database is up to date (revision {HEAD})." in log
        assert "Setup key (one-time, for the first admin account): " in log
        # The chosen providers, here the built-in ones
        assert ("manypens: Providers: auth password (built in), images files (built in), quota config (built in), "
                "events none") in log
        assert WARNING not in log and "WARNING" not in log, log
        assert "Traceback" not in log
    finally:
        stop_serve(proc)


def test_serve_on_a_port_in_use_keeps_the_setup_key(env, tmp_path):
    """The setup key is created once the server listens. A start that fails because the port is in use prints none
    and keeps the key of the last start valid."""
    data = tmp_path / "data"
    assert manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path).returncode == 0
    port = _free_port()
    log = tmp_path / "serve.log"
    proc, _ = start_serve(["--data-dir", str(data), "--port", str(port)], env, log, port)
    try:
        assert proc.poll() is None, log.read_text()[-3000:]
        text = log.read_text()
        key = re.search(r"Setup key[^:]*: (\S+)", text).group(1)
        # Printed after the server listens
        assert text.index("Uvicorn running on") < text.index("Setup key")
    finally:
        stop_serve(proc)
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        busy = taken.getsockname()[1]
        r = manypens("serve", "--data-dir", str(data), "--port", str(busy), env=env, cwd=tmp_path)
    output = r.stdout + r.stderr
    assert r.returncode == 3, output
    assert "address already in use" in output, output
    assert "Setup key" not in output, output
    with sqlite3.connect(data / "manypens.sqlite3") as conn:
        stored = conn.execute("SELECT key_hash FROM setup_state WHERE id = 1").fetchone()[0]
    assert stored == setup_key_hash(key)


FAILING_SETUP_KEY = """
import sys
from manypens import cli
from manypens.core import auth

def fail(engine):
    raise RuntimeError("the database went away")

auth.ensure_setup_key = fail
sys.exit(cli.main(sys.argv[1:]))
"""


def test_serve_that_cannot_create_the_setup_key_stops_in_order(env, tmp_path):
    """The setup key is created after the server listens. If that fails, the server says why in one line, stops the
    application in order, and ends with the exit code of a start that failed, without a traceback."""
    data = tmp_path / "data"
    assert manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path).returncode == 0
    port = _free_port()
    r = subprocess.run([sys.executable, "-c", FAILING_SETUP_KEY, "serve", "--data-dir", str(data), "--port",
                        str(port)], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    output = r.stdout + r.stderr
    assert r.returncode == 3, output
    assert "manypens: The server did not start: RuntimeError: the database went away" in output, output
    assert "Application shutdown complete." in output, output
    assert "Traceback" not in output, output


def test_serve_migrates_a_new_database_and_says_so(env, tmp_path, empty_database):
    env = {**env, "MP_SECRET_KEY": SECRET_KEY, "MP_DATABASE_URL": empty_database}
    port = _free_port()
    for attempt, expected in enumerate((
            f"manypens: The database was migrated from a new database to revision {HEAD} (6 migrations).",
            f"manypens: The database is up to date (revision {HEAD}).")):
        log = tmp_path / f"serve-{attempt}.log"
        proc, url = start_serve(["--port", str(port)], env, log, port)
        try:
            text = log.read_text()
            assert proc.poll() is None, text[-3000:]
            assert expected in text, text[-3000:]
            assert httpx.get(f"{url}/api/health", timeout=5).json()["database"] == "ok"
        finally:
            stop_serve(proc)
    assert database_revision(empty_database) == [(HEAD,)]


@pytest.mark.parametrize(("host", "base_url", "warns"), [
    ("0.0.0.0", None, True),
    ("", None, True),
    ("0.0.0.0", "https://board.example.test", False),
    ("127.0.0.1", None, False),
])
def test_listening_on_every_address_without_https_is_a_warning(env, tmp_path, host, base_url, warns):
    env = {**env, "MP_SECRET_KEY": SECRET_KEY}
    if base_url:
        env["MP_BASE_URL"] = base_url
    port = _free_port()
    proc, _ = start_serve(["--data-dir", str(tmp_path / "data"), "--host", host, "--port", str(port)], env,
                          tmp_path / "serve.log", port)
    try:
        log = (tmp_path / "serve.log").read_text()
        assert proc.poll() is None, log[-3000:]
        if host:
            assert listening(port) == {host}
        else:  # every address: IPv4, and IPv6 where the machine has it
            assert "0.0.0.0" in listening(port) <= {"0.0.0.0", "::"}, listening(port)
        warnings = [line for line in log.splitlines() if WARNING in line]
        if warns:
            (line,) = warnings
            assert "WARNING" in line and f"(host '{host}')" in line
            assert f"the base URL is not https (http://127.0.0.1:{port})" in line
        else:
            assert warnings == [], warnings
    finally:
        stop_serve(proc)


def test_a_small_pool_of_database_connections_starts_with_a_warning(env, tmp_path):
    """A database_pool_size below the threads of the server does not stop the start (a PostgreSQL server with few
    connections); the server warns once. The default gives no warning (test_serve_an_initialized_data_directory)."""
    env = {**env, "MP_SECRET_KEY": SECRET_KEY, "MP_DATABASE_POOL_SIZE": "5"}
    port = _free_port()
    proc, url = start_serve(["--data-dir", str(tmp_path / "data"), "--port", str(port)], env, tmp_path / "serve.log",
                            port)
    try:
        log = (tmp_path / "serve.log").read_text()
        assert proc.poll() is None, log[-3000:]
        assert httpx.get(f"{url}/api/health", timeout=5).json()["database"] == "ok"
        (line,) = [line for line in log.splitlines() if "database_pool_size" in line]
        assert "WARNING" in line and "database_pool_size is 5, less than the 40 threads" in line, line
    finally:
        stop_serve(proc)


def test_the_options_of_serve_beat_the_environment_and_manypens_toml(env, tmp_path):
    data = tmp_path / "data"
    assert manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path).returncode == 0
    toml_port, env_port, flag_port = _free_port(), _free_port(), _free_port()
    with (data / "manypens.toml").open("a") as f:
        f.write(f"port = {toml_port}\n")
    for args, port_env, expected in (([], None, toml_port), ([], env_port, env_port),
                                     (["--port", str(flag_port)], env_port, flag_port)):
        run_env = {**env, "MP_DATA_DIR": str(data)} | ({"MP_PORT": str(port_env)} if port_env else {})
        proc, url = start_serve(args, run_env, tmp_path / "serve.log", expected)
        try:
            assert proc.poll() is None, (tmp_path / "serve.log").read_text()[-3000:]
            assert listening(expected) == {"127.0.0.1"}
            assert {p for p in (toml_port, env_port, flag_port) if listening(p)} == {expected}
            assert httpx.get(f"{url}/api/health", timeout=5).status_code == 200
        finally:
            stop_serve(proc)


def test_serve_without_a_secret_names_manypens_init(env, tmp_path):
    data = tmp_path / "data"
    r = manypens("serve", "--data-dir", str(data), "--port", str(_free_port()), env=env, cwd=tmp_path)
    assert r.returncode != 0
    assert r.stderr.startswith("manypens serve: Configuration incomplete: MP_SECRET_KEY is missing"), r.stderr
    assert f"secret_key in {data / 'manypens.toml'}" in r.stderr
    assert "`manypens init`" in r.stderr
    assert "Traceback" not in r.stderr
    assert not data.exists()  # nothing was created


def test_serve_with_a_bad_database_url_names_it(env, tmp_path):
    env = {**env, "MP_SECRET_KEY": SECRET_KEY, "MP_DATABASE_URL": "postgres://manypens:really-secret@db/manypens"}
    r = manypens("serve", "--data-dir", str(tmp_path / "data"), "--port", str(_free_port()), env=env, cwd=tmp_path)
    assert r.returncode != 0
    assert "MP_DATABASE_URL starts with postgres://" in r.stderr and "postgresql+psycopg://" in r.stderr, r.stderr
    assert "really-secret" not in r.stderr and "Traceback" not in r.stderr


@pytest.mark.parametrize("given", ["environment", "option"])
def test_an_empty_data_directory_stops_every_command(env, tmp_path, given):
    """An empty MP_DATA_DIR or --data-dir would split the data (current directory) from manypens.toml (default data
    directory)."""
    work = tmp_path / "work"
    work.mkdir()
    env = {**env, "MP_SECRET_KEY": SECRET_KEY} | ({"MP_DATA_DIR": ""} if given == "environment" else {})
    option = ["--data-dir", ""] if given == "option" else []
    expected = ("MP_DATA_DIR is empty (leave it out for the default data directory)" if given == "environment" else
                "--data-dir is empty (leave it out for MP_DATA_DIR or the default data directory)")
    for command in ("init", "migrate", "serve"):
        extra = ["--port", str(_free_port())] if command == "serve" else []
        r = manypens(command, *option, *extra, env=env, cwd=work)
        assert r.returncode == 2, (command, r.stdout, r.stderr)
        assert r.stderr == f"manypens {command}: {expected}\n", r.stderr
    assert list(work.iterdir()) == []
    assert not (Path(env["HOME"]) / ".local").exists()


def test_an_unreachable_database_is_named_without_its_url(env, tmp_path):
    port = _free_port()  # nothing listens there
    url = f"postgresql+psycopg://manypens:hunter2-pw@127.0.0.1:{port}/manypens"
    env = {**env, "MP_SECRET_KEY": SECRET_KEY, "MP_DATABASE_URL": url}
    for command in ("init", "migrate", "serve"):
        extra = ["--port", str(_free_port())] if command == "serve" else []
        r = manypens(command, "--data-dir", str(tmp_path / "data"), *extra, env=env, cwd=tmp_path)
        assert r.returncode == 2, (command, r.stdout, r.stderr)
        assert (f"manypens {command}: The database cannot be reached (postgresql at 127.0.0.1:{port}, database "
                "manypens): ") in r.stderr, r.stderr
        assert "Connection refused" in r.stderr or "connection failed" in r.stderr, r.stderr
        output = r.stdout + r.stderr
        assert "Traceback" not in output and "hunter2-pw" not in output and url not in output, output


@pytest.mark.skipif(SQLITE, reason="the owners of tables and the rights on them are those of PostgreSQL")
def test_tables_of_another_role_stop_every_command_with_one_line_that_names_the_restore(env, tmp_path):
    """A dump restored by a superuser with pg_restore --no-owner leaves the tables to the superuser: the user of
    ManyPens may connect but not use them. Every command stops with exit 2 and one line that says so and how to
    restore the dump as that user, not with a traceback."""
    name = database_name("test", secrets.token_hex(4))
    role, password = f"{name}_user", "restore-pw-" + secrets.token_hex(4)
    create_named_database(name)
    _admin_execute(f"CREATE ROLE \"{role}\" LOGIN PASSWORD '{password}'")
    try:
        _migrate(_db_url(name))  # the tables belong to the user of the development database
        _admin_execute(f'GRANT CONNECT ON DATABASE "{name}" TO "{role}"')
        url = make_url(_db_url(name)).set(username=role, password=password).render_as_string(hide_password=False)
        env = {**env, "MP_SECRET_KEY": SECRET_KEY, "MP_DATABASE_URL": url}
        for command in ("migrate", "serve"):
            extra = ["--port", str(_free_port())] if command == "serve" else []
            r = manypens(command, "--data-dir", str(tmp_path / "data"), *extra, env=env, cwd=tmp_path)
            assert r.returncode == 2, (command, r.stdout, r.stderr)
            line = r.stderr.splitlines()[-1]
            assert line.startswith(f"manypens {command}: The database refuses the user {role} (postgresql at "), line
            assert "permission denied for table alembic_version" in line, line
            assert f"pg_restore --no-owner --role={role}" in line, line
            output = r.stdout + r.stderr
            assert "Traceback" not in output and password not in output, output
    finally:
        drop_named_database(name)
        _admin_execute(f'DROP ROLE IF EXISTS "{role}"')


def test_a_refused_statement_for_another_reason_stays_as_it_is():
    from sqlalchemy.exc import ProgrammingError

    from manypens.cli import refused
    from manypens.core.config import ConfigError, Settings

    class Refusal(Exception):
        sqlstate = "42P01"  # a table that does not exist

    exc = ProgrammingError("SELECT 1", None, Refusal("relation does not exist"))
    settings = Settings(secret_key=SECRET_KEY, database_url="postgresql+psycopg://manypens@db/manypens")
    assert refused(settings, exc) is exc
    Refusal.sqlstate = "42501"
    error = refused(settings, exc)
    assert isinstance(error, ConfigError)
    assert str(error).startswith("The database refuses the user manypens (postgresql at db:default port, database "
                                 "manypens): relation does not exist. ")


def test_serve_with_an_unreadable_manypens_toml_names_it(env, tmp_path):
    data = tmp_path / "data"
    (data / "manypens.toml").mkdir(parents=True)
    env = {**env, "MP_SECRET_KEY": SECRET_KEY}
    r = manypens("serve", "--data-dir", str(data), "--port", str(_free_port()), env=env, cwd=tmp_path)
    assert r.returncode == 2
    assert f"{data / 'manypens.toml'}: cannot read the configuration file (Is a directory)" in r.stderr, r.stderr
    assert "Traceback" not in r.stderr


def test_serve_with_a_wrong_smtp_tls_stops(env, tmp_path):
    """A typo in MP_SMTP_TLS must not lead to unencrypted mail without notice."""
    env = {**env, "MP_SECRET_KEY": SECRET_KEY, "MP_SMTP_HOST": "mail.example.test", "MP_SMTP_TLS": "startls"}
    r = manypens("serve", "--data-dir", str(tmp_path / "data"), "--port", str(_free_port()), env=env, cwd=tmp_path)
    assert r.returncode == 2, r.stderr
    assert ("manypens serve: smtp_tls (MP_SMTP_TLS or in manypens.toml): Input should be 'none', 'starttls' or "
            "'tls'") in r.stderr, r.stderr
    assert "Traceback" not in r.stderr


def test_serve_without_a_mail_server_writes_the_links_to_its_log(env, tmp_path):
    """By default there is no mail server: serve says so at the start, and the links of invitations and password
    resets appear in its log, each in one line with recipient and subject."""
    data = tmp_path / "data"
    assert manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path).returncode == 0
    port = _free_port()
    log = tmp_path / "serve.log"
    proc, url = start_serve(["--data-dir", str(data), "--port", str(port)], env, log, port)
    try:
        assert proc.poll() is None, log.read_text()[-3000:]
        assert "No SMTP server is configured (MP_SMTP_HOST, or smtp_host in manypens.toml)" in log.read_text()
        key = re.search(r"Setup key[^:]*: (\S+)", log.read_text()).group(1)
        client = api_client(url)
        try:
            client.post("/api/setup", json={"setupKey": key, "email": "admin@example.test", "name": "Ada Admin",
                                            "password": "a-really-long-password"}).raise_for_status()
            r = client.post("/api/admin/invitations", json={"email": "anna@example.test"})
            assert r.status_code == 201, r.text
            link = r.json()["link"]
            assert link.startswith(f"{url}/register#token=")
        finally:
            client.close()
        guest = api_client(url)
        try:
            assert guest.post("/api/auth/password-reset/request",
                              json={"email": "admin@example.test"}).status_code == 200
        finally:
            guest.close()
        deadline = time.monotonic() + 10
        while "/reset#token=" not in log.read_text() and time.monotonic() < deadline:
            time.sleep(0.1)
        lines = [line for line in log.read_text().splitlines() if "MAIL (not sent" in line]
        assert len(lines) == 2, lines
        assert all("WARNING" in line for line in lines), lines
        assert lines[0].endswith("manypens.mail: MAIL (not sent, no SMTP server configured) to=anna@example.test "
                                 f'subject="Invitation to ManyPens" link={link}'), lines[0]
        assert re.search(r"manypens\.mail: MAIL \(not sent, no SMTP server configured\) "
                         r'to=admin@example\.test subject="Reset your ManyPens password" '
                         rf"link={re.escape(url)}/reset#token=[\w-]+$", lines[1]), lines[1]
    finally:
        stop_serve(proc)
