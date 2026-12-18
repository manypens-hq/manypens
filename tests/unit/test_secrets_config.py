"""Secrets come from environment variables, secret files, or manypens.toml; without a secret or with a placeholder
the application does not start and names the variable. Without a database URL the application uses the SQLite
database in the data directory and creates the directory if it is missing. A database URL or a data directory that
cannot work stops the start with a message, not a traceback."""

import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import httpx

from conftest import _free_port, create_database, drop_database, platform_data_dir
from leftovers import register_instance, unregister_instance

ROOT = Path(__file__).resolve().parents[2]
SECRET_VARS = ("MP_DATABASE_URL", "MP_SECRET_KEY", "MP_SMTP_PASSWORD")


def start_app(env: dict) -> subprocess.CompletedProcess:
    clean = {k: v for k, v in os.environ.items() if k not in SECRET_VARS and not k.endswith("_FILE")}
    return subprocess.run([sys.executable, "-c", "import manypens.main"], cwd=ROOT, env={**clean, **env},
                          capture_output=True, text=True, timeout=60)


GOOD_KEY = "k" * 10 + "Random-1234567890-abcdefghijklmnop"


def test_the_placeholders_that_count():
    """A placeholder is an angle-bracket value or a form of "change me", in any case; nothing else is one, so a
    random secret that contains another word is not rejected for it."""
    from manypens.core.config import PLACEHOLDER, secret_key_problem

    assert PLACEHOLDER.pattern == r"<[^>]*>|change.?me"
    for value in ("<secret>", "<random value>", "changeme", "change-me", "CHANGE_ME", "Change me", "x<y>z"):
        assert PLACEHOLDER.search(value), value
        assert secret_key_problem("MP_SECRET_KEY", value + GOOD_KEY) == "MP_SECRET_KEY is still a placeholder"
    for value in (GOOD_KEY, "placeholder-" + GOOD_KEY, "random-value-" + GOOD_KEY, "a>b<c" + GOOD_KEY):
        assert PLACEHOLDER.search(value) is None, value
        assert secret_key_problem("MP_SECRET_KEY", value) is None


def test_missing_or_placeholder_secrets_stop_the_start(tmp_path):
    db = "postgresql+psycopg://manypens:really-secret@127.0.0.1:1/manypens"
    good_key = GOOD_KEY
    (tmp_path / "empty").write_text("\n")
    (tmp_path / "a-file").write_text("not a directory\n")
    cases = [
        ({"MP_DATABASE_URL": db}, "MP_SECRET_KEY is missing"),
        ({}, "MP_SECRET_KEY is missing"),
        ({"MP_DATABASE_URL": "", "MP_SECRET_KEY": good_key}, "MP_DATABASE_URL is empty"),
        ({"MP_DATABASE_URL_FILE": str(tmp_path / "empty"), "MP_SECRET_KEY": good_key}, "MP_DATABASE_URL is empty"),
        ({"MP_DATABASE_URL_FILE": str(tmp_path / "missing"), "MP_SECRET_KEY": good_key}, "MP_DATABASE_URL_FILE"),
        ({"MP_DATABASE_URL": db, "MP_SECRET_KEY": "<random value>"}, "MP_SECRET_KEY is still a placeholder"),
        ({"MP_DATABASE_URL": "postgresql+psycopg://manypens:<password>@db:5432/manypens", "MP_SECRET_KEY": good_key},
         "MP_DATABASE_URL still contains a placeholder"),
        ({"MP_DATABASE_URL": db, "MP_SECRET_KEY": "too-short"}, "MP_SECRET_KEY is too short"),
        ({"MP_DATABASE_URL": db, "MP_SECRET_KEY": good_key, "MP_SMTP_USER": "board",
          "MP_SMTP_PASSWORD": "<password>"}, "MP_SMTP_PASSWORD is still a placeholder"),
        ({"MP_DATABASE_URL": db, "MP_SECRET_KEY_FILE": str(tmp_path / "missing")}, "MP_SECRET_KEY_FILE"),
        ({"MP_DATABASE_URL": "postgres://manypens:really-secret@127.0.0.1:1/manypens", "MP_SECRET_KEY": good_key},
         "MP_DATABASE_URL starts with postgres://, which is not a database type SQLAlchemy knows; for PostgreSQL "
         "the URL starts with postgresql+psycopg://"),
        ({"MP_DATABASE_URL": "   ", "MP_SECRET_KEY": good_key}, "MP_DATABASE_URL is empty"),
        ({"MP_DATABASE_URL": "really-secret", "MP_SECRET_KEY": good_key}, "MP_DATABASE_URL is not a database URL"),
        ({"MP_DATA_DIR": str(tmp_path / "a-file" / "data"), "MP_SECRET_KEY": good_key},
         f"The directory of the SQLite database, {tmp_path / 'a-file' / 'data'}, cannot be created (a file is in "
         "the way)"),
        ({"MP_DATA_DIR": str(tmp_path / "a-file"), "MP_SECRET_KEY": good_key},
         f"The directory of the SQLite database, {tmp_path / 'a-file'}, cannot be created (a file is in the way)"),
    ]
    for env, expected in cases:
        r = start_app(env)
        assert r.returncode != 0, env
        assert expected in r.stderr, (expected, r.stderr[-500:])
        assert "Traceback" not in r.stderr, r.stderr[-2000:]
        assert "really-secret" not in r.stderr and good_key not in r.stderr  # secrets never appear in the log
    # Without a database URL only the other problems are named.
    assert "MP_DATABASE_URL" not in start_app({}).stderr


def settings_value(env: dict, expression: str) -> str:
    clean = {k: v for k, v in os.environ.items() if k not in SECRET_VARS and not k.endswith("_FILE")
             and k != "MP_DATA_DIR"}
    r = subprocess.run([sys.executable, "-c", f"from manypens.core.config import get_settings; print({expression})"],
                       cwd=ROOT, env={**clean, **env}, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-500:]
    return r.stdout.strip()


def test_without_a_database_url_the_sqlite_file_in_the_data_directory_is_used(tmp_path):
    # Without MP_DATA_DIR: the default data directory of the platform, here under the home directory of the test.
    home = {"HOME": str(tmp_path / "home"), "XDG_DATA_HOME": ""}
    assert settings_value({"MP_SECRET_KEY": GOOD_KEY, **home}, "get_settings().database_url") == (
        f"sqlite:///{platform_data_dir(tmp_path / 'home') / 'manypens.sqlite3'}")
    assert not (tmp_path / "home").exists()  # reading the settings creates nothing
    data_dir = tmp_path / "elsewhere"
    assert settings_value({"MP_SECRET_KEY": GOOD_KEY, "MP_DATA_DIR": str(data_dir)},
                          "get_settings().database_url") == f"sqlite:///{data_dir / 'manypens.sqlite3'}"
    # A given URL is used as it is, also from a file.
    given = "postgresql+psycopg://manypens:pw@db.example:5432/manypens"
    (tmp_path / "db").write_text(given + "\n")
    assert settings_value({"MP_SECRET_KEY": GOOD_KEY, "MP_DATABASE_URL": given, "MP_DATA_DIR": str(data_dir)},
                          "get_settings().database_url") == given
    assert settings_value({"MP_SECRET_KEY": GOOD_KEY, "MP_DATABASE_URL_FILE": str(tmp_path / "db")},
                          "get_settings().database_url") == given


def test_the_default_database_works_without_the_data_directory(tmp_path):
    """A new installation has no data directory yet: the import of the application, the migrations, and the start
    create it, and the application then runs on the SQLite file in it."""
    data_dir = tmp_path / "new" / "data"
    r = start_app({"MP_SECRET_KEY": GOOD_KEY, "MP_DATA_DIR": str(data_dir)})
    assert r.returncode == 0, r.stderr[-500:]
    assert data_dir.is_dir()

    data_dir = tmp_path / "fresh" / "data"
    clean = {k: v for k, v in os.environ.items() if k not in SECRET_VARS and not k.endswith("_FILE")}
    env = {**clean, "MP_SECRET_KEY": GOOD_KEY, "MP_DATA_DIR": str(data_dir)}
    for chain in ("core", "draw", "projects"):  # every chain of migrations, the platform first
        migration = subprocess.run([sys.executable, "-m", "alembic", "-n", chain, "upgrade", "head"], cwd=ROOT,
                                   env=env, capture_output=True, text=True, timeout=120)
        assert migration.returncode == 0, migration.stderr[-1000:]
    database = data_dir / "manypens.sqlite3"
    with sqlite3.connect(database) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"accounts", "draw_boards", "projects_projects", "setup_state"} <= tables

    port = _free_port()
    log = tmp_path / "app.log"
    with log.open("w") as out:
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "manypens.main:app", "--host", "127.0.0.1", "--port",
                                 str(port)], cwd=ROOT, env={**env, "MP_BASE_URL": f"http://127.0.0.1:{port}"},
                                stdout=out, stderr=subprocess.STDOUT)
    register_instance(proc.pid)
    try:
        health = None
        for _ in range(150):
            try:
                health = httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=1).json()
                break
            except httpx.HTTPError:
                time.sleep(0.1)
        assert health is not None and health["database"] == "ok", log.read_text()[-2000:]
        assert "Setup key" in log.read_text()
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        unregister_instance(proc.pid)
    with sqlite3.connect(database) as conn:  # the application wrote its setup key into the file in data_dir
        assert conn.execute("SELECT key_hash IS NOT NULL FROM setup_state WHERE id = 1").fetchone() == (1,)


def test_secrets_from_files(tmp_path):
    db_url = create_database()
    try:
        (tmp_path / "db").write_text(db_url + "\n")
        (tmp_path / "key").write_text("secret-from-file-" + "z" * 40 + "\n")
        port = _free_port()
        clean = {k: v for k, v in os.environ.items() if k not in SECRET_VARS}
        env = {**clean, "MP_DATABASE_URL_FILE": str(tmp_path / "db"), "MP_SECRET_KEY_FILE": str(tmp_path / "key"),
               "MP_BASE_URL": f"http://127.0.0.1:{port}"}
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "manypens.main:app", "--host", "127.0.0.1", "--port",
                                 str(port)], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        register_instance(proc.pid)
        try:
            ok = False
            for _ in range(100):
                try:
                    ok = httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=1).json()["database"] == "ok"
                    break
                except httpx.HTTPError:
                    time.sleep(0.1)
            assert ok
        finally:
            proc.terminate()
            proc.wait(timeout=10)
            unregister_instance(proc.pid)
    finally:
        drop_database(db_url)
