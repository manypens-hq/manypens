"""An instance set up with `manypens init` and started with `manypens serve`: the web interface loads, and the setup
key that the server prints creates the first admin account."""

import re
import sqlite3
import subprocess

import pytest
from playwright.sync_api import Page, expect

from conftest import (
    MANYPENS_COMMAND,
    Instance,
    _free_port,
    browser_setup_admin,
    cli_environment,
    start_serve,
    stop_serve,
)

pytestmark = pytest.mark.e2e


def test_the_first_admin_account_of_an_instance_from_manypens_init(page: Page, tmp_path):
    env = cli_environment(tmp_path / "home")
    data = tmp_path / "data"
    init = subprocess.run(
        [str(MANYPENS_COMMAND), "init", "--data-dir", str(data)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert init.returncode == 0, init.stderr
    port = _free_port()
    log = tmp_path / "serve.log"
    proc, url = start_serve(["--data-dir", str(data), "--port", str(port)], env, log, port)
    try:
        text = log.read_text()
        assert proc.poll() is None, text[-3000:]
        match = re.search(r"Setup key \(one-time, for the first admin account\): (\S+)", text)
        assert match, text[-3000:]
        instance = Instance(
            url=url, database_url=f"sqlite:///{data / 'manypens.sqlite3'}", setup_key=match.group(1), log=log
        )

        page.goto(url)
        expect(page).to_have_url(f"{url}/setup")
        browser_setup_admin(page, instance)
        expect(page).to_have_url(f"{url}/admin")
        expect(page.get_by_test_id("admin-area")).to_contain_text("admin@example.test")
    finally:
        stop_serve(proc)
    with sqlite3.connect(data / "manypens.sqlite3") as conn:  # the account is in the database of the data directory
        assert conn.execute("SELECT email, is_admin FROM accounts").fetchall() == [("admin@example.test", 1)]
