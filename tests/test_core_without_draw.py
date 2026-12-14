"""The platform runs without the whiteboard: an installation of the wheel in which the whiteboard is
really missing (the package manypens/draw and its entry point `tool.draw` removed after the
installation, as if the platform had been installed on its own).

There `manypens init`, `migrate`, and `serve` work: the database gets only the tables of the
platform; health, the setup of the first admin account, sign-in, and a workspace work over the API;
the MCP server has no tools; the paths of the whiteboard answer 404; and the web interface is served
without a crash. On the kind of database of the test run (MP_TEST_DATABASE): SQLite in the data
directory, or an empty PostgreSQL database.
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from conftest import (
    ADMIN_PASSWORD,
    SQLITE,
    Instance,
    _db_url,
    _free_port,
    api_client,
    api_set_language,
    browser_setup_admin,
    create_named_database,
    drop_named_database,
    interface_texts,
)
from leftovers import database_name, register_instance, unregister_instance
from mcp_client import Agent
from playwright.sync_api import expect
from sqlalchemy import inspect, text

from manypens.core.db import make_engine

ROOT = Path(__file__).resolve().parents[1]
SECRET_KEY = "k" * 10 + "Random-1234567890-abcdefghijklmnop"
CORE_TABLES = {
    "accounts",
    "sessions",
    "setup_state",
    "invitations",
    "workspaces",
    "memberships",
    "password_resets",
    "api_keys",
    "agent_actions",
    "admin_actions",
    "api_oauth_clients",
    "api_oauth_requests",
    "api_oauth_codes",
    "api_oauth_tokens",
}


def uv() -> str:
    found = shutil.which("uv")
    assert found, "uv is needed to build and install the package"
    return found


def run(
    args: list[str], cwd: Path | None = None, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args, cwd=cwd, env=env, capture_output=True, text=True, timeout=540, check=False
    )


def clean_env(**extra: str) -> dict[str, str]:
    """Outside `uv run`, so that building and installing do not see the development environment."""
    hidden = ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT")
    return {k: v for k, v in os.environ.items() if k not in hidden} | extra


@pytest.fixture(scope="module")
def platform_only(tmp_path_factory) -> Path:
    """A virtual environment with the wheel installed and the whiteboard removed from it; returns
    the directory of its commands."""
    out = tmp_path_factory.mktemp("dist")
    built = run(
        [uv(), "build", "--wheel", "--python", sys.executable, "--out-dir", str(out), str(ROOT)],
        cwd=ROOT,
        env=clean_env(),
    )
    assert built.returncode == 0, built.stderr[-3000:]
    (wheel,) = out.glob("manypens-*.whl")
    venv = tmp_path_factory.mktemp("venv") / "venv"
    made = run([sys.executable, "-m", "venv", "--without-pip", str(venv)])
    assert made.returncode == 0, made.stderr
    constraints = out / "constraints.txt"
    exported = run(
        [
            uv(),
            "export",
            "--locked",
            "--no-dev",
            "--no-emit-project",
            "--no-hashes",
            "--extra",
            "postgres",
            "--output-file",
            str(constraints),
        ],
        cwd=ROOT,
        env=clean_env(),
    )
    assert exported.returncode == 0, exported.stderr[-2000:]
    python = venv / "bin" / "python"
    installed = run(
        [
            uv(),
            "pip",
            "install",
            # copies, not links into the cache of uv: the files are changed below
            "--link-mode",
            "copy",
            "--python",
            str(python),
            "--constraint",
            str(constraints),
            f"{wheel}[postgres]",
        ],
        cwd=out,
        env=clean_env(PATH=str(venv / "bin")),
    )
    assert installed.returncode == 0, installed.stderr[-3000:]

    site = Path(
        run(
            [str(python), "-c", "import manypens, os; print(os.path.dirname(manypens.__file__))"],
            cwd=out,
        ).stdout.strip()
    )
    assert site.is_relative_to(venv), site
    (info,) = site.parent.glob("manypens-*.dist-info")
    # Nothing of what is changed or removed here shares its file with another place (a hard link
    # into the cache of uv would change the cached package for every later installation).
    shared = [
        p for p in (*site.rglob("*"), *info.rglob("*")) if p.is_file() and p.stat().st_nlink > 1
    ]
    assert shared == [], shared[:5]
    shutil.rmtree(site / "draw")
    entry_points = info / "entry_points.txt"
    kept = [
        line
        for line in entry_points.read_text().splitlines()
        if line.strip() not in ("[manypens.extensions]", "tool.draw = manypens.draw.tool:tool")
    ]
    assert len(kept) < len(entry_points.read_text().splitlines())
    entry_points.unlink()  # a new file, never written through to another one
    entry_points.write_text("\n".join(kept) + "\n")
    missing = run([str(python), "-c", "import manypens.draw"], cwd=out)
    assert missing.returncode != 0
    assert "No module named 'manypens.draw'" in missing.stderr
    return venv / "bin"


@pytest.fixture
def database() -> Iterator[str | None]:
    """MP_DATABASE_URL: none on SQLite (the database in the data directory), an empty database on
    PostgreSQL."""
    if SQLITE:
        yield None
        return
    name = database_name("test", secrets.token_hex(4))
    create_named_database(name)
    try:
        yield _db_url(name)
    finally:
        drop_named_database(name)


def tables(url: str) -> set[str]:
    engine = make_engine(url)
    try:
        with engine.connect() as conn:
            return set(inspect(conn).get_table_names()) - {"sqlite_sequence"}
    finally:
        engine.dispose()


def test_the_platform_runs_without_the_whiteboard(platform_only, database, tmp_path):
    data = tmp_path / "data"
    env = {
        "PATH": f"{platform_only}{os.pathsep}/usr/bin:/bin",
        "HOME": str(tmp_path / "home"),
        "LANG": "C.UTF-8",
        "MP_SMTP_HOST": "",
    }
    if database is not None:
        env["MP_DATABASE_URL"] = database
    url = database or f"sqlite:///{data / 'manypens.sqlite3'}"
    manypens = str(platform_only / "manypens")

    init = run([manypens, "init", "--data-dir", str(data)], cwd=tmp_path, env=env)
    assert init.returncode == 0, init.stdout + init.stderr
    assert (
        "The database was migrated from a new database to revision core_0003 (3 migrations)."
        in init.stdout
    )
    assert "tool" not in init.stdout  # no chain of a tool
    migrated = run([manypens, "migrate", "--data-dir", str(data)], cwd=tmp_path, env=env)
    assert migrated.returncode == 0, migrated.stderr
    assert migrated.stdout.splitlines()[-1] == "The database is up to date (revision core_0003)."
    assert tables(url) == CORE_TABLES | {"alembic_version"}
    engine = make_engine(url)
    try:
        with engine.connect() as conn:
            assert conn.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalars().all() == ["core_0003"]
    finally:
        engine.dispose()

    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    log = tmp_path / "serve.log"
    with log.open("w") as out:
        proc = subprocess.Popen(
            [manypens, "serve", "--data-dir", str(data), "--port", str(port)],
            cwd=tmp_path,
            env=env,
            stdout=out,
            stderr=subprocess.STDOUT,
        )
    register_instance(proc.pid)
    try:
        health = None
        for _ in range(300):
            if proc.poll() is not None:
                break
            try:
                health = httpx.get(f"{base}/api/health", timeout=1).json()
                break
            except httpx.HTTPError:
                time.sleep(0.1)
        assert health == {"status": "ok", "database": "ok", "version": "0.2.0"}, log.read_text()[
            -3000:
        ]
        key = re.search(r"Setup key[^:]*: (\S+)", log.read_text()).group(1)

        admin = api_client(base)
        assert admin.get("/api/session").json()["setupRequired"] is True
        r = admin.post(
            "/api/setup",
            json={
                "setupKey": key,
                "email": "admin@example.test",
                "name": "Ada",
                "password": ADMIN_PASSWORD,
            },
        )
        assert r.status_code == 200, r.text
        admin.post("/api/auth/logout").raise_for_status()
        signed = api_client(base)
        r = signed.post(
            "/api/auth/login", json={"email": "admin@example.test", "password": ADMIN_PASSWORD}
        )
        assert r.status_code == 200, r.text
        ws = signed.post("/api/workspaces", json={"name": "Team"})
        assert ws.status_code == 201, ws.text
        ws_id = ws.json()["id"]
        workspace = signed.get(f"/api/workspaces/{ws_id}").json()
        assert list(workspace) == [
            "id",
            "name",
            "role",
            "members",
        ]  # no boards without the whiteboard
        listed = signed.get("/api/admin/workspaces").json()["workspaces"]
        assert list(listed[0]) == ["id", "name", "createdAt", "members"]
        created = signed.post(
            f"/api/workspaces/{ws_id}/keys",
            json={"name": "Bot", "role": "editor", "expiresInDays": 1},
        )
        assert created.status_code == 201, created.text
        assert Agent(base, created.json()["key"]).tools() == []
        assert signed.get(f"/api/workspaces/{ws_id}/agent-log").json()["targets"] == []

        board = uuid.uuid4()
        for method, path in (
            ("POST", f"/api/workspaces/{ws_id}/boards"),
            ("GET", f"/api/boards/{board}"),
            ("GET", f"/api/boards/{board}/export"),
            ("GET", f"/api/boards/{board}/images/{'a' * 64}"),
            ("GET", f"/api/boards/{board}/read-links"),
            ("POST", "/api/read-links/open"),
        ):
            r = signed.request(method, path, json={"name": "Plan"} if method == "POST" else None)
            assert r.status_code == 404, (method, path, r.status_code, r.text)
            assert r.json() == {"detail": {"code": "not_found"}}, (method, path)
        page = httpx.get(f"{base}/", timeout=5)
        assert page.status_code == 200
        assert "<title>ManyPens</title>" in page.text
        assert httpx.get(f"{base}/some/page", timeout=5).status_code == 200  # a page of the client
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        unregister_instance(proc.pid)
    served = log.read_text()
    assert "manypens: The database is up to date (revision core_0003)." in served
    assert "of the tool" not in served
    assert "Traceback" not in served
    assert " ERROR" not in served


@contextmanager
def serving(bin_dir: Path, database: str | None, tmp_path: Path) -> Iterator[Instance]:
    """`manypens serve` of the installation without the whiteboard, on a new data directory."""
    data = tmp_path / "data"
    env = {
        "PATH": f"{bin_dir}{os.pathsep}/usr/bin:/bin",
        "HOME": str(tmp_path / "home"),
        "LANG": "C.UTF-8",
        "MP_SMTP_HOST": "",
        "MP_SECRET_KEY": SECRET_KEY,
    }
    if database is not None:
        env["MP_DATABASE_URL"] = database
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    log = tmp_path / "serve.log"
    command = [str(bin_dir / "manypens"), "serve", "--data-dir", str(data), "--port", str(port)]
    with log.open("w") as out:
        proc = subprocess.Popen(
            command, cwd=tmp_path, env=env, stdout=out, stderr=subprocess.STDOUT
        )
    register_instance(proc.pid)
    try:
        for _ in range(300):
            if proc.poll() is not None:
                break
            try:
                if httpx.get(f"{base}/api/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        assert proc.poll() is None, log.read_text()[-3000:]
        key = re.search(r"Setup key[^:]*: (\S+)", log.read_text()).group(1)
        yield Instance(url=base, database_url=database or "", setup_key=key, log=log)
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        unregister_instance(proc.pid)
    assert "Traceback" not in log.read_text()


@pytest.mark.e2e
def test_the_shell_runs_without_a_tool_in_the_browser(platform_only, database, tmp_path, browser):
    """Sign-in, the start page with its notice instead of an error, the pages of a workspace,
    settings, and the administration work in the browser; there is no tool, so no switcher and
    nothing under the former path of the whiteboard."""
    with serving(platform_only, database, tmp_path) as instance:
        assert httpx.get(f"{instance.url}/api/tools", timeout=5).json() == {"tools": []}
        page = browser.new_context().new_page()
        browser_setup_admin(page, instance)  # the administration
        expect(page.get_by_test_id("admin-area")).to_contain_text("admin@example.test")
        page.get_by_test_id("logout").click()
        expect(page).to_have_url(f"{instance.url}/login")
        page.locator("#email").fill("admin@example.test")
        page.locator("#password").fill(ADMIN_PASSWORD)
        page.locator("button[type=submit]").click()
        expect(page).to_have_url(f"{instance.url}/admin")

        page.locator("header.topbar nav a").first.click()  # Home
        expect(page).to_have_url(f"{instance.url}/")
        expect(page.get_by_test_id("no-tools")).to_have_text(
            "No tool is installed on this server yet."
        )
        expect(page.get_by_test_id("load-error")).to_have_count(0)
        expect(page.get_by_test_id("tool-switcher")).to_have_count(0)
        page.goto(f"{instance.url}/draw/b/{uuid.uuid4()}")
        expect(page).to_have_url(f"{instance.url}/")
        expect(page.get_by_test_id("no-tools")).to_be_visible()

        # The members of a workspace are a page of the shell: they need no tool
        admin = api_client(instance.url)
        admin.post(
            "/api/auth/login", json={"email": "admin@example.test", "password": ADMIN_PASSWORD}
        ).raise_for_status()
        workspace = admin.post("/api/workspaces", json={"name": "Without tools"}).json()["id"]
        admin.close()
        page.goto(f"{instance.url}/w/{workspace}/members")
        expect(page.get_by_test_id("member-row")).to_contain_text("admin@example.test")
        page.goto(f"{instance.url}/w/{workspace}/keys")
        expect(page.get_by_test_id("key-list-empty")).to_be_visible()

        page.get_by_test_id("nav-settings").click()
        expect(page).to_have_url(f"{instance.url}/settings")
        api_set_language(instance.url, "admin@example.test", "de")
        page.goto(f"{instance.url}/")
        expect(page.get_by_test_id("no-tools")).to_have_text(interface_texts("de")["app.noTools"])
        page.get_by_test_id("nav-admin").click()
        expect(page.get_by_test_id("admin-area")).to_be_visible()
        page.context.close()
