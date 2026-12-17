"""Fixtures of the tests of Projects: an empty database of the kind of the test run, its settings,
the application on it, and people signed in with a role in a workspace.

The tests of Projects run their own applications, in the process of the test (TestClient) or in a
thread of it (live), not against the development instance. Their databases are test databases of
the run (MP_TEST_DATABASE, tests/conftest.py): an empty database of the development PostgreSQL, or
a file in .dev/test-databases/ for SQLite, created and removed by the test.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from conftest import _db_url, create_named_database, drop_named_database
from fastapi.testclient import TestClient
from leftovers import database_name

from manypens.app import create_app
from manypens.core.config import Settings
from manypens.core.migrate import upgrade
from projects.support import SECRET_KEY, LiveClient, Workspace, free_port, new_workspace

# Firefox lets a page read the clipboard (navigator.clipboard.readText) only with these settings:
# the tests read what a button of the pages copied. Chromium takes permissions of the context
# instead (signed_in in test_access_browser.py).
CLIPBOARD_PREFS = {
    "dom.events.asyncClipboard.readText": True,
    "dom.events.testing.asyncClipboard": True,
}


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args: dict[str, Any]) -> dict[str, Any]:
    """The settings of the browser of all tests (tests/conftest.py), with the clipboard of Firefox
    readable by the pages."""
    prefs = {**browser_type_launch_args.get("firefox_user_prefs", {}), **CLIPBOARD_PREFS}
    return {**browser_type_launch_args, "firefox_user_prefs": prefs}


@pytest.fixture
def database_url() -> Iterator[str]:
    """The URL of an empty database of the kind of the test run, removed after the test."""
    name = database_name("test", secrets.token_hex(4))
    create_named_database(name)
    try:
        yield _db_url(name)
    finally:
        drop_named_database(name)


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    """Settings of ManyPens for the empty database, with a data directory of the test."""
    return Settings(database_url=database_url, secret_key=SECRET_KEY, data_dir=tmp_path / "data")


@pytest.fixture
def app(settings: Settings) -> Iterator[TestClient]:
    """The application of ManyPens with every installed tool, on a migrated database, as a client
    without a session (people() signs people in)."""
    upgrade(settings)
    with TestClient(create_app(settings, announce_setup_key=False)) as client:
        yield client


@pytest.fixture
def workspace(app: TestClient) -> Workspace:
    return new_workspace(app)


@pytest.fixture
def live(settings: Settings) -> Iterator[LiveClient]:
    """The application with every installed tool on a migrated database, served over HTTP on a
    loopback address (so that OAuth works) by uvicorn in a thread of the test."""
    upgrade(settings)
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    served = Settings(
        database_url=settings.database_url,
        secret_key=SECRET_KEY,
        data_dir=settings.data_dir,
        base_url=url,
    )
    app = create_app(served, announce_setup_key=False)
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 30
        while not server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("The server does not start")
            time.sleep(0.02)
        with LiveClient(url, app) as client:
            yield client
    finally:
        server.should_exit = True
        thread.join(timeout=15)
