"""The backlog in the browser: an editor selects tasks, assigns them to a new mission and takes one
out again (only where a selected task is in a mission), and every task keeps its ID; a viewer, who
reads the page in German, can select nothing.

The application runs as a server of its own (uvicorn) on the database of the test, with the built
web interface of the shell and of the tool."""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Browser, Locator, Page, expect
from sqlalchemy.orm import sessionmaker

from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.migrate import upgrade
from manypens.core.models import Account, Membership, Session, Workspace
from manypens.core.security import new_token, sha256_hex
from projects.choices import choose
from projects.support import SECRET_KEY

pytestmark = pytest.mark.e2e

GERMAN = Path(__file__).parents[2] / "web" / "projects" / "locales" / "de.ts"


@dataclass
class Server:
    url: str
    workspace_id: str
    # The session tokens of the editor and the viewer, and the CSRF token of the editor.
    editor: str
    editor_csrf: str
    viewer: str


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


def seed(settings: Settings) -> tuple[str, dict[str, tuple[str, str]]]:
    """A workspace with an editor (English) and a viewer (German), each with a session."""
    engine = make_engine(settings.database_url)
    sessions: dict[str, tuple[str, str]] = {}
    try:
        with sessionmaker(engine)() as db:
            workspace = Workspace(name="Shop")
            db.add(workspace)
            db.flush()
            for role, language in (("editor", "en"), ("viewer", "de")):
                account = Account(email=f"{role}@example.test", name=role, language=language)
                db.add(account)
                db.flush()
                db.add(Membership(workspace_id=workspace.id, account_id=account.id, role=role))
                token, csrf = new_token(), new_token()
                db.add(
                    Session(
                        token_hash=sha256_hex(token),
                        account_id=account.id,
                        csrf_token=csrf,
                        expires_at=datetime.now(UTC) + timedelta(days=1),
                    )
                )
                sessions[role] = (token, csrf)
            db.commit()
            return str(workspace.id), sessions
    finally:
        engine.dispose()


@pytest.fixture
def server(settings: Settings, tmp_path: Path) -> Iterator[Server]:
    upgrade(settings)
    workspace_id, sessions = seed(settings)
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    env = {
        **os.environ,
        "MP_DATABASE_URL": settings.database_url,
        "MP_SECRET_KEY": SECRET_KEY,
        "MP_DATA_DIR": str(settings.data_dir),
        "MP_BASE_URL": url,
    }
    log = tmp_path / "server.log"
    with log.open("w") as out:
        server = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "manypens.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--no-proxy-headers",
            ],
            env=env,
            stdout=out,
            stderr=subprocess.STDOUT,
        )
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                if httpx.get(f"{url}/api/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if server.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError(f"The server does not start:\n{log.read_text()[-2000:]}")
            time.sleep(0.1)
        yield Server(
            url, workspace_id, sessions["editor"][0], sessions["editor"][1], sessions["viewer"][0]
        )
    finally:
        server.terminate()
        server.wait(timeout=10)


def signed_in(browser: Browser, server: Server, token: str) -> Page:
    context = browser.new_context(base_url=server.url)
    context.add_cookies([{"name": "mp_session", "value": token, "url": server.url}])
    return context.new_page()


def german(key: str) -> str:
    """The German text `key` of the interface, as the translation file has it."""
    found = re.search(rf'^\s*"{re.escape(key)}": "([^"]*)",$', GERMAN.read_text(), re.M)
    assert found, key
    return found.group(1)


def row(page: Page, ref: str) -> Locator:
    return page.locator(f'[data-testid="task-row"][data-ref="{ref}"]')


def test_tasks_move_into_a_new_mission_and_out_again(browser: Browser, server: Server) -> None:
    headers = {"Cookie": f"mp_session={server.editor}", "X-CSRF-Token": server.editor_csrf}
    with httpx.Client(base_url=server.url, headers=headers) as api:
        project = api.post(
            f"/api/projects/workspaces/{server.workspace_id}", json={"name": "Web shop"}
        ).json()
        for title in ("Cart", "Payment", "Receipt", "Imprint"):
            assert api.post(
                f"/api/projects/{project['id']}/tasks", json={"title": title}
            ).is_success

    page = signed_in(browser, server, server.editor)
    page.goto(f"/projects/p/{project['id']}")
    # Tasks are created here or by the main session: there is no import any more.
    expect(page.get_by_test_id("project-menu")).to_be_visible()
    expect(page.get_by_role("button", name=re.compile("import", re.IGNORECASE))).to_have_count(0)
    # An editor renames the project; only an owner may delete it.
    page.get_by_test_id("project-menu").click()
    expect(page.get_by_test_id("project-menu-delete")).to_have_count(0)
    page.get_by_test_id("project-menu-edit").click()
    expect(page.get_by_test_id("edit-project-title")).to_have_attribute("maxlength", "100")
    page.get_by_test_id("edit-project-title").fill("Online shop")
    page.get_by_test_id("edit-project-submit").click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Online shop")
    page.goto(f"/projects/p/{project['id']}/backlog")
    expect(page.get_by_test_id("task-row")).to_have_count(4)
    for ref in ("T-1", "T-2", "T-3"):
        page.get_by_label(f"Select {ref}").check()
    expect(page.get_by_test_id("selection")).to_contain_text("3 selected")
    choose(page.get_by_test_id("assign-target"), label="New mission…")
    page.get_by_test_id("new-mission-title").fill("Checkout")
    page.get_by_test_id("assign").click()

    for ref in ("T-1", "T-2", "T-3"):
        expect(row(page, ref).get_by_test_id("task-mission")).to_have_text("M-1")
    expect(row(page, "T-4").get_by_test_id("task-mission")).to_have_text("No mission")
    expect(page.get_by_test_id("selection")).to_have_count(0)

    # Removing from a mission applies only where a selected task is in one.
    page.get_by_label("Select T-4").check()
    expect(page.get_by_test_id("unassign")).to_be_disabled()
    page.get_by_label("Select T-2").check()
    expect(page.get_by_test_id("unassign")).to_be_enabled()
    page.get_by_label("Select T-4").uncheck()
    page.get_by_test_id("unassign").click()
    expect(row(page, "T-2").get_by_test_id("task-mission")).to_have_text("No mission")
    expect(row(page, "T-2")).to_contain_text("Payment")

    choose(page.get_by_test_id("filter-mission"), label="No mission")
    expect(page.get_by_test_id("task-row")).to_have_count(2)
    expect(row(page, "T-2")).to_be_visible()
    expect(row(page, "T-4")).to_be_visible()

    # The overview shows the new mission with its progress.
    page.get_by_test_id("project-views").get_by_role("link", name="Overview").click()
    mission = page.get_by_test_id("mission-row")
    expect(mission).to_have_count(1)
    expect(mission).to_contain_text("M-1")
    expect(mission).to_contain_text("Checkout")
    expect(mission).to_contain_text("0 of 2 tasks done")
    mission.get_by_role("link", name="Checkout").click()
    expect(page.get_by_test_id("mission-ref")).to_have_text("M-1")
    tasks = page.get_by_test_id("mission-task")
    expect(tasks).to_have_count(2)
    expect(tasks.nth(0)).to_have_attribute("data-ref", "T-1")
    expect(tasks.nth(1)).to_have_attribute("data-ref", "T-3")
    tasks.nth(0).get_by_test_id("done-button").click()
    expect(page.get_by_test_id("mission-progress")).to_have_text("Tasks done: 1 of 2")

    # The viewer reads the same backlog in German and can neither select nor create anything.
    viewer = signed_in(browser, server, server.viewer)
    viewer.goto(f"/projects/p/{project['id']}/backlog")
    choose(viewer.get_by_test_id("filter-state"), "all")
    expect(viewer.get_by_test_id("task-row")).to_have_count(4)
    expect(row(viewer, "T-2").get_by_test_id("task-mission")).to_have_text(
        german("backlog.noMission")
    )
    expect(row(viewer, "T-1")).to_contain_text(german("tasks.stateDone"))
    expect(viewer.get_by_role("checkbox")).to_have_count(0)
    expect(viewer.get_by_test_id("create-task-open")).to_have_count(0)
    expect(viewer.get_by_test_id("create-mission-open")).to_have_count(0)
