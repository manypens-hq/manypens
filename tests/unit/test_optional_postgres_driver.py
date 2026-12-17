"""The PostgreSQL driver (psycopg) is an extra of the package: `pip install manypens` installs no psycopg, and the
application imports, migrates, and starts on SQLite without it. With a PostgreSQL URL and without the driver it
does not start and names the extra."""

import email.parser
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import httpx

from conftest import _free_port
from leftovers import register_instance, unregister_instance

ROOT = Path(__file__).resolve().parents[2]
SECRET_KEY = "k" * 10 + "Random-1234567890-abcdefghijklmnop"
# Makes every import of psycopg fail and importlib.util.find_spec("psycopg") return None, as if it were not
# installed; sys.modules is consulted before any finder.
WITHOUT_PSYCOPG = "import sys; sys.modules['psycopg'] = None; "


def environment(data_dir: Path, **extra: str) -> dict:
    clean = {k: v for k, v in os.environ.items() if not k.startswith("MP_DATABASE_URL")}
    return {**clean, "MP_SECRET_KEY": SECRET_KEY, "MP_DATA_DIR": str(data_dir), **extra}


def python(code: str, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True,
                          timeout=120)


def test_the_package_requires_psycopg_only_with_the_postgres_extra(tmp_path):
    uv = shutil.which("uv")
    assert uv, "uv is needed to build the wheel"
    # The platform carries the driver as its extra; the suite passes its extra postgres on to it
    build = subprocess.run([uv, "build", "--package", "manypens-core", "--wheel", "--out-dir", str(tmp_path)],
                           cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert build.returncode == 0, build.stderr[-2000:]
    (wheel,) = tmp_path.glob("manypens_core-*.whl")
    with zipfile.ZipFile(wheel) as archive:
        (name,) = [n for n in archive.namelist() if n.endswith(".dist-info/METADATA")]
        metadata = email.parser.Parser().parsestr(archive.read(name).decode())
    requirements = metadata.get_all("Requires-Dist") or []
    assert "sqlalchemy>=2.0" in requirements  # the list is read correctly
    psycopg = [r for r in requirements if re.match(r"psycopg\b", r)]
    assert psycopg, requirements
    for requirement in psycopg:
        _, _, marker = requirement.partition(";")
        assert re.fullmatch(r"\s*extra\s*==\s*['\"]postgres['\"]\s*", marker), requirement
    assert "postgres" in (metadata.get_all("Provides-Extra") or [])


def test_without_psycopg_the_application_migrates_and_starts_on_sqlite(tmp_path):
    data_dir = tmp_path / "data"
    env = environment(data_dir)
    migrate = python(WITHOUT_PSYCOPG + "from alembic.config import main; main(['-n', 'core', 'upgrade', 'head']); "
                     "main(['-n', 'draw', 'upgrade', 'head'])", env)
    assert migrate.returncode == 0, migrate.stderr[-2000:]
    with sqlite3.connect(data_dir / "manypens.sqlite3") as conn:
        assert conn.execute("SELECT count(*) FROM sqlite_master WHERE name = 'draw_boards'").fetchone() == (1,)

    port = _free_port()
    log = tmp_path / "app.log"
    code = WITHOUT_PSYCOPG + f"import uvicorn; uvicorn.run('manypens.main:app', host='127.0.0.1', port={port})"
    with log.open("w") as out:
        proc = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, stdout=out, stderr=subprocess.STDOUT,
                                env={**env, "MP_BASE_URL": f"http://127.0.0.1:{port}"})
    register_instance(proc.pid)
    try:
        health = None
        for _ in range(150):
            if proc.poll() is not None:
                break
            try:
                health = httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=1).json()
                break
            except httpx.HTTPError:
                time.sleep(0.1)
        assert health is not None and health["database"] == "ok", log.read_text()[-2000:]
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        unregister_instance(proc.pid)
    assert "Traceback" not in log.read_text()


def test_on_sqlite_the_application_does_not_import_psycopg(tmp_path):
    r = python("import sys, manypens.main; print('psycopg' in sys.modules)", environment(tmp_path / "data"))
    assert r.returncode == 0, r.stderr[-2000:]
    assert r.stdout.strip() == "False"


def test_a_postgresql_url_without_psycopg_names_the_extra(tmp_path):
    url = "postgresql+psycopg://manypens:really-secret@127.0.0.1:1/manypens"
    # With the driver named and without it (plain postgresql://, which SQLAlchemy reads as psycopg2).
    for given in (url, "postgresql://manypens:really-secret@127.0.0.1:1/manypens"):
        r = python(WITHOUT_PSYCOPG + "import manypens.main", environment(tmp_path / "data", MP_DATABASE_URL=given))
        assert r.returncode == 2, (given, r.stderr[-2000:])
        assert 'install ManyPens with the extra "manypens[postgres]"' in r.stderr, given
        # The installation documentation shows the command for pip, pipx, and uv; a command for one
        # of them alone would be wrong for the others
        assert "see PostgreSQL in the installation documentation" in r.stderr, given
        assert "pip install" not in r.stderr, given
        assert "Traceback" not in r.stderr and "really-secret" not in r.stderr
    # With the driver the same URL passes the configuration (the engine is created; nothing connects yet).
    r = python("import manypens.main", environment(tmp_path / "data", MP_DATABASE_URL=url))
    assert r.returncode == 0, r.stderr[-2000:]
