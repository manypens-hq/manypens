"""An owner admits the agent of the coding sessions as the worker of a project, copies the start
prompt of a task and of a mission, releases another task by its ID, sees the runs that the sessions
start as that agent through one connection, ends one of them, and sees when no key may act as the
agent any more."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Browser, Page, expect

from manypens.projects.mcp_tools import RUN_ENDED
from projects.agents import Agent, access_key, connection, grant, start_as
from projects.choices import choose, expect_value
from projects.support import LiveClient, Person, new_workspace
from projects.test_access import read
from projects.test_work_items import create_mission, create_project, create_task

pytestmark = pytest.mark.e2e


def signed_in(browser: Browser, client: LiveClient, person: Person) -> Page:
    context = browser.new_context(base_url=client.url)
    # Chromium asks for these permissions; Firefox knows neither and lets the page read the
    # clipboard by its settings instead (CLIPBOARD_PREFS in conftest.py).
    if browser.browser_type.name == "chromium":
        context.grant_permissions(["clipboard-read", "clipboard-write"], origin=client.url)
    token = person.cookie.removeprefix("mp_session=")
    context.add_cookies([{"name": "mp_session", "value": token, "url": client.url}])
    return context.new_page()


def agent_for(owner: Person, client: Agent, handle: str, name: str) -> str:
    """A new agent of the workspace that the key of `client` may act as; its ID."""
    made = owner.post(
        f"/api/workspaces/{client.workspace_id}/agents",
        {"handle": handle, "name": name, "role": "editor"},
    )
    assert made.status_code == 201, made.text
    agent_id: str = made.json()["id"]
    grant(owner, client, agent_id)
    return agent_id


def test_an_owner_admits_the_agents_and_copies_start_prompts(
    browser: Browser, live: LiveClient
) -> None:
    workspace = new_workspace(live)
    owner = workspace.owner
    project = create_project(owner, workspace.id)
    mission = create_mission(owner, project, "Launch")
    task = create_task(owner, project, "Write the start page", missionId=mission["id"])
    create_task(owner, project, "Choose the colors")
    worker = connection(live, owner, workspace.id, "editor")
    manager = access_key(owner, workspace.id, "Main session")
    ada = agent_for(owner, worker, "ada", "Ada")
    agent_for(owner, manager, "lead", "Lead")
    start_as(worker, ada, "ada")

    page = signed_in(browser, live, owner)
    page.goto(f"/projects/p/{project}")
    page.get_by_test_id("project-views").get_by_role("link", name="Agents").click()
    expect(page).to_have_url(f"{live.url}/projects/p/{project}/access")
    # The access is a view of the project: its head, with the tab of the view marked.
    expect(page.get_by_role("heading", level=1)).to_have_text("Website")
    expect(
        page.get_by_test_id("project-views").get_by_role("link", name="Agents")
    ).to_have_attribute("aria-current", "page")
    # Which keys and connections act as the agents is set on the page of the keys in the shell.
    expect(page.get_by_test_id("access-keys-link")).to_have_attribute(
        "href", f"/w/{workspace.id}/keys"
    )
    # Ada is admitted as the worker, Lead (the main session) as the manager.
    page.get_by_test_id("bind-open").click()
    choose(page.get_by_test_id("bind-agent"), label="Ada (@ada, editor)")
    expect_value(page.get_by_test_id("bind-role"), "worker")
    page.get_by_test_id("bind-form-submit").click()
    expect(page.get_by_test_id("bind-form")).to_have_count(0)
    expect(page.get_by_test_id("access-row")).to_have_count(1)
    page.get_by_test_id("bind-open").click()
    choose(page.get_by_test_id("bind-agent"), label="Lead (@lead, editor)")
    choose(page.get_by_test_id("bind-role"), value="manager")
    page.get_by_test_id("bind-form-submit").click()
    expect(page.get_by_test_id("access-row")).to_have_count(2)
    expect(page.get_by_test_id("accesses")).to_contain_text("Worker")
    expect(page.get_by_test_id("accesses")).to_contain_text("Manager")
    # Each card names its agent, its handle, and the key or connection that acts as it.
    expect(page.get_by_test_id("accesses")).to_contain_text("@ada · acts through Coding agent")
    expect(page.get_by_test_id("accesses")).to_contain_text("@lead · acts through Main session")
    # Not released yet: the connection cannot start a run in the task.
    assert worker.call("projects_start", {"context": "T-1"}).text == "T-1 not found"
    assert worker.call("projects_start", {"context": "T-2"}).text == "T-2 not found"
    # Released here by its ID, as typed.
    page.get_by_test_id("release-open").click()
    page.get_by_test_id("release-ref").fill("t-2")
    page.get_by_test_id("release-form-submit").click()
    expect(page.get_by_test_id("release-form")).to_have_count(0)
    expect(page.get_by_test_id("releases").get_by_test_id("release-row")).to_have_count(1)
    expect(page.get_by_test_id("releases")).to_contain_text("Choose the colors")
    third = worker.call("projects_start", {"context": "T-2"})
    assert third.data is not None, third.text

    page.goto(f"/projects/t/{task['id']}")
    page.get_by_test_id("copy-prompt").click()
    prompt = page.get_by_test_id("prompt-text")
    expect(prompt).to_contain_text("ManyPens Projects \u2013 context `T-1`.")
    expect(prompt).to_contain_text("`agent_start` with the agent `ada`")
    copied = page.evaluate("navigator.clipboard.readText()")
    assert copied == prompt.inner_text()
    secrets = (worker.key, worker.key_id, manager.key, manager.key_id, "mp_", "mpa_")
    for secret in secrets:
        assert secret not in copied
    first = worker.call("projects_start", {"context": "T-1"})
    assert first.data is not None, first.text
    first_token = first.data["run_token"]
    assert first_token not in copied

    # A second run with the same connection, in the mission released the same way.
    page.goto(f"/projects/m/{mission['id']}")
    page.get_by_test_id("copy-prompt").click()
    expect(page.get_by_test_id("prompt-text")).to_contain_text("context `M-1`")
    second = worker.call("projects_start", {"context": "M-1"})
    assert second.data is not None, second.text
    page.reload()
    expect(page.get_by_test_id("context-runs").get_by_test_id("run")).to_have_count(1)

    page.goto(f"/projects/p/{project}/access")
    runs = page.get_by_test_id("access-runs").get_by_test_id("run")
    expect(runs).to_have_count(3)
    expect(page.get_by_test_id("access-runs")).to_contain_text("T-1")
    expect(page.get_by_test_id("access-runs")).to_contain_text("M-1")
    expect(page.get_by_test_id("releases").get_by_test_id("release-row")).to_have_count(3)
    task_run = page.locator(f'[data-testid="run"][data-run="{first.data["run_id"]}"]')
    task_run.get_by_test_id("end-run").click()
    page.get_by_test_id("end-run-dialog").get_by_role("button", name="End run").click()
    expect(task_run.get_by_test_id("run-state")).to_have_text("ended")
    assert read(worker, "T-1", first_token).text == RUN_ENDED
    assert not read(worker, "M-1", second.data["run_token"]).is_error

    # The connection revoked in the workspace: no key may act as Ada any more, which the card says.
    revoked = owner.delete(f"/api/workspaces/{workspace.id}/keys/{worker.key_id}")
    assert revoked.status_code == 200
    page.reload()
    expect(page.get_by_test_id("no-key")).to_have_text(
        re.compile("No key or connection may act as Ada")
    )
    # Its runs answer no more: none of them shows as active.
    expect(runs.get_by_test_id("run-state")).to_have_text(["ended", "ended", "ended"])
    expect(page.get_by_test_id("end-run")).to_have_count(0)
    for secret in (worker.key, manager.key, first_token, second.data["run_token"]):
        assert secret not in page.content()


def test_the_keys_of_the_workspace_are_one_link_away_for_owners_only(
    browser: Browser, live: LiveClient
) -> None:
    workspace = new_workspace(live)
    owner = workspace.owner
    project = create_project(owner, workspace.id)
    access_key(owner, workspace.id, "Main session")

    page = signed_in(browser, live, owner)
    page.goto(f"/projects/p/{project}/access")
    # One heading of the page: the list of keys is not shown inside it.
    expect(page.get_by_role("heading", level=1)).to_have_count(1)
    expect(page.get_by_role("heading", level=1)).to_have_text("Website")
    expect(page.get_by_test_id("access-keys")).to_contain_text(
        "which keys and connections act as them"
    )
    page.get_by_test_id("access-keys-link").click()
    expect(page).to_have_url(re.compile(rf"/w/{workspace.id}/keys$"))
    expect(page.get_by_test_id("key-list")).to_contain_text("Main session")

    # Anyone else gets no page of the agents in the project, and so no link.
    editor = signed_in(browser, live, workspace.member("editor"))
    editor.goto(f"/projects/p/{project}/access")
    expect(editor.get_by_text("only owners of the workspace may")).to_be_visible()
    expect(editor.get_by_test_id("access")).to_have_count(0)
    expect(editor.get_by_test_id("access-keys-link")).to_have_count(0)
