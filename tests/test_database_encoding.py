"""A PostgreSQL database needs the encoding UTF8 (manypens.core.db).

With SQL_ASCII, `manypens init` and `manypens migrate` ended with a traceback (a TypeError while
SQLAlchemy asked for the version of the server); with LATIN1 the server started, and storing a
character outside that encoding failed with 500 in the middle of use. Now `init`, `migrate`, and
`serve` refuse such a database before they change anything: exit code 2, a message that names the
encoding and how to create a database with UTF8, no traceback.
"""

from __future__ import annotations

import secrets
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from conftest import MANYPENS_COMMAND, SQLITE, _admin_execute, _db_url, cli_environment

from manypens.core.config import ConfigError
from manypens.core.db import make_engine

pytestmark = pytest.mark.skipif(SQLITE, reason="the encoding is one of a PostgreSQL database")


@pytest.fixture(params=["SQL_ASCII", "LATIN1"])
def database(request: pytest.FixtureRequest) -> Iterator[tuple[str, str]]:
    """An empty database with the encoding of the parameter: its URL and the encoding."""
    name = f"encoding_{uuid.uuid4().hex[:8]}"
    encoding = request.param
    _admin_execute(
        f"CREATE DATABASE \"{name}\" ENCODING '{encoding}' LC_COLLATE 'C' LC_CTYPE 'C' "
        "TEMPLATE template0"
    )
    try:
        yield _db_url(name), encoding
    finally:
        _admin_execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.mark.parametrize("command", ["init", "migrate", "serve"])
def test_a_database_without_utf8_is_refused_with_a_message(
    database: tuple[str, str], command: str, tmp_path: Path
) -> None:
    url, encoding = database
    env = {
        **cli_environment(tmp_path / "home"),
        "MP_DATABASE_URL": url,
        "MP_SECRET_KEY": secrets.token_urlsafe(32),  # what init would write
        "MP_SMTP_HOST": "",
    }
    data = tmp_path / "data"
    args = [str(MANYPENS_COMMAND), command, "--data-dir", str(data)]
    if command == "serve":
        args += ["--port", "1"]  # never reached: serve ends before it listens
    run = subprocess.run(args, env=env, capture_output=True, text=True, timeout=120)
    out = run.stdout + run.stderr
    assert run.returncode == 2, out
    name = url.rsplit("/", 1)[1]
    assert (
        f"manypens {command}: The PostgreSQL database {name} has the encoding {encoding}; "
        "ManyPens needs UTF8"
    ) in out, out
    assert "createdb -E UTF8 -T template0" in out, out
    assert "Traceback" not in out, out
    assert url.rsplit("@", 1)[0] not in out  # neither the user nor the password of the URL


def test_every_connection_checks_the_encoding_first(database: tuple[str, str]) -> None:
    url, encoding = database
    engine = make_engine(url)
    try:
        for _ in range(2):  # not only the first one
            with pytest.raises(
                ConfigError, match=f"has the encoding {encoding}; ManyPens needs UTF8"
            ):
                engine.connect()
    finally:
        engine.dispose()
