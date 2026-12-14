"""What ManyPens creates in the data directory is created for its owner only, whatever the umask
says: the directory, manypens.toml, the SQLite database with its write-ahead log and shared memory
file, the directory of the images, and the images. What exists already keeps its mode, and
`manypens init`, `manypens migrate`, and `manypens serve` warn once per start about a data
directory, a configuration file, a database, or a directory of images that other users of the
machine can access, with the command that closes it."""

from __future__ import annotations

import os
import stat
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import MANYPENS_COMMAND, _free_port, cli_environment, start_serve, stop_serve
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from manypens import cli
from manypens.core import private
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.images import FileImages

pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="modes of files exist on POSIX systems only"
)

SECRET = "k" * 48
REASON = "It holds password hashes and the content of the boards, or leads to them."
OPEN_UMASK = 0o022  # the usual one: new files 0644, new directories 0755


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture
def open_umask() -> Iterator[None]:
    before = os.umask(OPEN_UMASK)
    try:
        yield
    finally:
        os.umask(before)


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return cli_environment(tmp_path / "home")


def manypens(*args: str, env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess[str]:
    """The command, started with the usual umask (its files would be readable by everyone)."""
    return subprocess.run(
        [str(MANYPENS_COMMAND), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        umask=OPEN_UMASK,
        check=False,
    )


def warnings(output: str) -> list[str]:
    return [line for line in output.splitlines() if "can be accessed by other users" in line]


def test_a_new_data_directory_and_everything_in_it_is_for_the_owner_only(
    env: dict[str, str], tmp_path: Path
) -> None:
    data = tmp_path / "parent" / "data"
    r = manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert mode(data) == 0o700
    assert mode(data.parent) == 0o700  # a missing parent is created the same way
    assert mode(data / "manypens.toml") == 0o600
    assert mode(data / "manypens.sqlite3") == 0o600
    assert {p.name: mode(p) for p in data.iterdir()} == {
        "manypens.toml": 0o600,
        "manypens.sqlite3": 0o600,
    }
    assert warnings(r.stdout + r.stderr) == []
    assert "WARNING" not in r.stdout + r.stderr


def test_in_an_existing_open_directory_the_new_files_are_private_and_the_commands_warn(
    env: dict[str, str], tmp_path: Path
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    data.chmod(0o755)
    r = manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert mode(data) == 0o755, "a directory the operator created is not changed"
    assert mode(data / "manypens.toml") == 0o600
    assert mode(data / "manypens.sqlite3") == 0o600
    expected = (
        f"WARNING: The directory {data} can be accessed by other users of this machine "
        f"(mode 0755). {REASON} Close it: chmod 700 {data}"
    )
    assert warnings(r.stderr) == [expected]
    assert warnings(r.stdout) == []
    secret = (data / "manypens.toml").read_text().split('secret_key = "')[1].split('"')[0]
    assert secret not in r.stdout + r.stderr

    again = manypens("migrate", "--data-dir", str(data), env=env, cwd=tmp_path)
    assert again.returncode == 0, again.stderr
    assert warnings(again.stderr) == [expected]

    data.chmod(0o700)
    for command in ("init", "migrate"):
        closed = manypens(command, "--data-dir", str(data), env=env, cwd=tmp_path)
        assert closed.returncode == 0, closed.stderr
        assert warnings(closed.stdout + closed.stderr) == []


def test_an_existing_open_database_configuration_and_image_directory_are_named_and_stay(
    env: dict[str, str], tmp_path: Path
) -> None:
    data = tmp_path / "data"
    assert manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path).returncode == 0
    (data / "images").mkdir()
    for name, opened in (("manypens.sqlite3", 0o644), ("manypens.toml", 0o640), ("images", 0o755)):
        (data / name).chmod(opened)
    r = manypens("migrate", "--data-dir", str(data), env=env, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    found = warnings(r.stderr)
    assert len(found) == 3, r.stderr
    assert f"The file {data / 'manypens.toml'} " in found[0]
    assert found[0].endswith(f"(mode 0640). {REASON} Close it: chmod 600 {data / 'manypens.toml'}")
    assert f"The directory {data / 'images'} " in found[1]
    assert found[1].endswith(f"chmod 700 {data / 'images'}")
    assert f"The file {data / 'manypens.sqlite3'} " in found[2]
    assert found[2].endswith(
        f"(mode 0644). {REASON} Close it: chmod 600 {data / 'manypens.sqlite3'}"
    )
    assert mode(data / "manypens.sqlite3") == 0o644
    assert mode(data / "manypens.toml") == 0o640
    assert mode(data / "images") == 0o755
    assert mode(data) == 0o700


def test_the_database_that_serve_creates_is_private_and_serve_warns_once(
    env: dict[str, str], tmp_path: Path
) -> None:
    """Without `manypens init`: the secret comes from the environment, the data directory exists
    and is open, and the first `manypens serve` creates the database."""
    data = tmp_path / "data"
    data.mkdir()
    data.chmod(0o755)
    port = _free_port()
    log = tmp_path / "serve.log"
    before = os.umask(OPEN_UMASK)
    try:
        proc, _ = start_serve(
            ["--data-dir", str(data), "--port", str(port)],
            {**env, "MP_SECRET_KEY": SECRET},
            log,
            port,
        )
    finally:
        os.umask(before)
    try:
        assert proc.poll() is None, log.read_text()
        files = {p.name: mode(p) for p in data.iterdir()}
        assert files["manypens.sqlite3"] == 0o600
        # The write-ahead log and the shared memory file exist while the server runs
        assert files.get("manypens.sqlite3-wal") == 0o600, files
        assert files.get("manypens.sqlite3-shm") == 0o600, files
        assert set(files.values()) == {0o600}, files
    finally:
        stop_serve(proc)
    found = warnings(log.read_text())
    assert len(found) == 1, log.read_text()
    assert " WARNING:  manypens: The directory " in found[0]
    assert found[0].endswith(f"chmod 700 {data}")
    assert SECRET not in log.read_text()
    assert mode(data) == 0o755


def test_the_write_ahead_log_of_a_new_database_is_private(open_umask: None, tmp_path: Path) -> None:
    database = tmp_path / "new" / "board.sqlite3"
    engine = make_engine(f"sqlite:///{database}")
    try:
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE t (x INTEGER)"))
            connection.execute(text("INSERT INTO t VALUES (1)"))
            modes = {p.name: mode(p) for p in database.parent.iterdir()}
    finally:
        engine.dispose()
    assert modes == {"board.sqlite3": 0o600, "board.sqlite3-wal": 0o600, "board.sqlite3-shm": 0o600}
    assert mode(database.parent) == 0o700


def test_an_existing_database_keeps_its_mode_and_its_content(
    open_umask: None, tmp_path: Path
) -> None:
    database = tmp_path / "board.sqlite3"
    engine = make_engine(f"sqlite:///{database}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE t (x INTEGER)"))
        connection.execute(text("INSERT INTO t VALUES (7)"))
    engine.dispose()
    database.chmod(0o644)
    engine = make_engine(f"sqlite:///{database}")
    try:
        with engine.connect() as connection:
            assert connection.execute(text("SELECT x FROM t")).scalar_one() == 7
    finally:
        engine.dispose()
    assert mode(database) == 0o644


def test_the_missing_target_of_a_symbolic_link_is_created_for_the_owner_only(
    open_umask: None, tmp_path: Path
) -> None:
    """The path of the database is a symbolic link whose target does not exist yet (a link the
    operator set up, also over a second link): the target, its write-ahead log, and its shared
    memory file are created for the owner only, and the links stay links."""
    target = tmp_path / "store" / "board.sqlite3"
    target.parent.mkdir()
    middle = tmp_path / "middle.sqlite3"
    middle.symlink_to(target)
    database = tmp_path / "data" / "board.sqlite3"
    database.parent.mkdir()
    database.symlink_to(middle)
    engine = make_engine(f"sqlite:///{database}")
    try:
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE t (x INTEGER)"))
            connection.execute(text("INSERT INTO t VALUES (1)"))
            modes = {p.name: mode(p) for p in target.parent.iterdir()}
    finally:
        engine.dispose()
    assert modes == {"board.sqlite3": 0o600, "board.sqlite3-wal": 0o600, "board.sqlite3-shm": 0o600}
    assert database.is_symlink()
    assert middle.is_symlink()
    assert database.resolve() == target.resolve()


def test_the_existing_target_of_a_symbolic_link_keeps_its_mode(
    open_umask: None, tmp_path: Path
) -> None:
    target = tmp_path / "board.sqlite3"
    engine = make_engine(f"sqlite:///{target}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE t (x INTEGER)"))
        connection.execute(text("INSERT INTO t VALUES (7)"))
    engine.dispose()
    target.chmod(0o644)
    database = tmp_path / "link.sqlite3"
    database.symlink_to(target)
    engine = make_engine(f"sqlite:///{database}")
    try:
        with engine.connect() as connection:
            assert connection.execute(text("SELECT x FROM t")).scalar_one() == 7
    finally:
        engine.dispose()
    assert mode(target) == 0o644
    assert database.is_symlink()


def test_a_symbolic_link_into_a_missing_directory_fails_at_the_first_connection(
    open_umask: None, tmp_path: Path
) -> None:
    """As before: the engine is made, the first connection reports that the database cannot be
    opened, and nothing is created."""
    database = tmp_path / "board.sqlite3"
    database.symlink_to(tmp_path / "missing" / "board.sqlite3")
    engine = make_engine(f"sqlite:///{database}")
    try:
        with pytest.raises(OperationalError, match="unable to open database file"):
            engine.connect().close()
    finally:
        engine.dispose()
    assert not (tmp_path / "missing").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["board.sqlite3"]


def settings_with_postgresql(data: Path) -> Settings:
    return Settings(
        secret_key=SECRET,
        data_dir=data,
        database_url="postgresql+psycopg://manypens:secret-of-the-db@127.0.0.1:1/x",
    )


def test_with_postgresql_the_images_and_the_configuration_are_private_and_no_database_file_is_named(
    open_umask: None, env: dict[str, str], tmp_path: Path
) -> None:
    """With a PostgreSQL database the data directory holds manypens.toml and the images only."""
    data = tmp_path / "data"
    cli.private.make_dir(data)
    assert cli.write_config_file(data / "manypens.toml")
    settings = settings_with_postgresql(data)
    store = FileImages(settings)
    store.save("a" * 64 + ".png", b"image")
    assert {p.name: mode(p) for p in data.iterdir()} == {"manypens.toml": 0o600, "images": 0o700}
    assert {mode(p) for p in (data / "images").iterdir()} == {0o600}
    assert store.load("a" * 64 + ".png") == b"image"
    found: list[str] = []
    cli.warn_about_access(settings, found.append)
    assert found == []
    data.chmod(0o750)
    cli.warn_about_access(settings, found.append)
    assert len(found) == 1
    assert found[0].endswith(f"chmod 700 {data}")
    assert "sqlite" not in found[0]
    assert "secret-of-the-db" not in found[0]


def test_an_image_in_an_existing_open_directory_is_private(
    open_umask: None, tmp_path: Path
) -> None:
    data = tmp_path / "data"
    (data / "images").mkdir(parents=True)
    assert mode(data / "images") == 0o755
    store = FileImages(Settings(secret_key=SECRET, data_dir=data))
    store.save("b" * 64 + ".png", b"image")
    assert [(p.name, mode(p)) for p in (data / "images").iterdir()] == [("b" * 64 + ".png", 0o600)]
    assert mode(data / "images") == 0o755


@pytest.mark.parametrize("tight", [0o077, 0o277])
def test_the_modes_do_not_depend_on_the_umask(tight: int, tmp_path: Path) -> None:
    before = os.umask(tight)
    try:
        private.make_dir(tmp_path / "a" / "b")
        private.write_file(tmp_path / "a" / "b" / "f", b"x")
        assert private.make_file(tmp_path / "a" / "b" / "g")
        assert not private.make_file(tmp_path / "a" / "b" / "g")
    finally:
        os.umask(before)
    assert [mode(tmp_path / "a"), mode(tmp_path / "a" / "b")] == [0o700, 0o700]
    assert [mode(tmp_path / "a" / "b" / "f"), mode(tmp_path / "a" / "b" / "g")] == [0o600, 0o600]


@pytest.mark.parametrize(
    "create",
    [private.make_file, lambda path: private.write_file(path, b"x")],
    ids=["make_file", "write_file"],
)
def test_a_new_file_is_private_from_the_moment_it_is_created(
    create: Callable[[Path], object], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file is created with mode 0600, not created more open and closed afterward: in between,
    another user could open it and keep reading what is written to it. With umask 0 the mode the
    file is created with is the one asked for; it is read right after the file is opened."""
    real_open = os.open
    created: list[int] = []

    def watched_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        fd = real_open(path, flags, *args, **kwargs)
        if flags & os.O_CREAT:
            created.append(stat.S_IMODE(os.fstat(fd).st_mode))
        return fd

    before = os.umask(0)
    try:
        monkeypatch.setattr(os, "open", watched_open)
        create(tmp_path / "file")
    finally:
        monkeypatch.undo()
        os.umask(before)
    assert [oct(m) for m in created] == ["0o600"]
    assert mode(tmp_path / "file") == 0o600


def test_a_file_in_the_way_of_a_directory_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("x")
    with pytest.raises(OSError, match="file"):
        private.make_dir(tmp_path / "file")
    with pytest.raises(OSError, match="file"):
        private.make_dir(tmp_path / "file" / "below")


def test_what_is_closed_or_missing_is_not_named(tmp_path: Path) -> None:
    closed = tmp_path / "closed"
    closed.mkdir(mode=0o700)
    closed.chmod(0o700)
    for opened in (0o710, 0o701, 0o704, 0o720, 0o777):
        directory = tmp_path / f"d{opened:o}"
        directory.mkdir()
        directory.chmod(opened)
        assert len(private.open_to_others([closed, tmp_path / "missing", directory])) == 1, oct(
            opened
        )
    assert private.open_to_others([closed, tmp_path / "missing"]) == []


def test_without_posix_modes_nothing_is_set_and_nothing_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Windows: the directory and the files are created, with whatever modes the system gives
    them, and no command warns."""
    monkeypatch.setattr(private, "POSIX", False)

    def not_there(*args: object, **kwargs: object) -> None:
        raise AssertionError("no change of a mode without POSIX modes")

    monkeypatch.setattr(os, "fchmod", not_there)
    monkeypatch.setattr(Path, "chmod", not_there)
    data = tmp_path / "data"
    private.make_dir(data)
    private.write_file(data / "f", b"x")
    assert private.make_file(data / "g")
    assert (data / "f").read_bytes() == b"x"
    monkeypatch.undo()
    data.chmod(0o777)
    monkeypatch.setattr(private, "POSIX", False)
    assert private.open_to_others([data]) == []
    found: list[str] = []
    cli.warn_about_access(Settings(secret_key=SECRET, data_dir=data), found.append)
    assert found == []


@pytest.mark.parametrize(
    "create",
    [private.make_file, lambda path: private.write_file(path, b"x")],
    ids=["make_file", "write_file"],
)
def test_a_new_file_is_opened_in_binary_mode_where_the_system_has_one(
    create: Callable[[Path], object], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows opens a descriptor in text mode unless os.O_BINARY is given, and would change the
    line ends of an image as it is written. The flag is simulated here, where it does not exist."""
    real_open = os.open
    fake_binary = 1 << 30
    flags_seen: list[int] = []

    def watched_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        flags_seen.append(flags)
        return real_open(path, flags & ~fake_binary, *args, **kwargs)

    monkeypatch.setattr(os, "O_BINARY", fake_binary, raising=False)
    monkeypatch.setattr(os, "open", watched_open)
    create(tmp_path / "file")
    monkeypatch.undo()
    assert len(flags_seen) == 1
    assert flags_seen[0] & fake_binary


def test_the_bytes_of_an_image_are_written_as_they_are(tmp_path: Path) -> None:
    content = bytes(range(256)) + b"\r\n\n\r\x1a"
    private.write_file(tmp_path / "image", content)
    assert (tmp_path / "image").read_bytes() == content


def test_the_command_that_closes_a_path_with_spaces_can_be_copied(
    env: dict[str, str], tmp_path: Path
) -> None:
    data = tmp_path / "my data; 'here'"
    data.mkdir()
    data.chmod(0o755)
    r = manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    [found] = warnings(r.stderr)
    command = found.split("Close it: ", 1)[1]
    assert command == f"chmod 700 '{tmp_path}/my data; '\"'\"'here'\"'\"''"
    subprocess.run(["sh", "-c", command], check=True)
    assert mode(data) == 0o700
    again = manypens("migrate", "--data-dir", str(data), env=env, cwd=tmp_path)
    assert warnings(again.stdout + again.stderr) == []


def test_the_guide_names_the_mode_of_missing_parents_as_init_creates_them(
    env: dict[str, str], tmp_path: Path
) -> None:
    page = " ".join(
        (Path(__file__).resolve().parents[1] / "docs" / "installation.md").read_text().split()
    )
    assert "Parents of the data directory that do not exist yet are created with mode 0700" in page
    existing = tmp_path / "existing"
    existing.mkdir()
    existing.chmod(0o755)
    data = existing / "new" / "deeper" / "manypens"
    r = manypens("init", "--data-dir", str(data), env=env, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert [mode(data), mode(data.parent), mode(data.parent.parent)] == [0o700] * 3
    assert mode(existing) == 0o755
