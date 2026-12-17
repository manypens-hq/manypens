"""In the dashboard an editor sets the branch and the pull request of a task and moves the task to
another project of the workspace; the history shows both, and a viewer sees the values but neither
form."""

from __future__ import annotations

import uuid

import pytest
from playwright.sync_api import Browser, expect

from manypens.core.models import Account
from manypens.projects.models import Task
from projects.choices import expect_options
from projects.support import LiveClient
from projects.test_access import make_scene, start
from projects.test_access_browser import signed_in
from projects.test_reports import reported
from projects.test_reports_browser import german

pytestmark = pytest.mark.e2e

PR = "https://github.com/acme/site/pull/12"


def test_an_editor_sets_branch_and_pr_and_moves_a_task(browser: Browser, live: LiveClient) -> None:
    scene = make_scene(live)
    page = signed_in(browser, live, scene.workspace.editor)
    page.goto(f"/projects/t/{scene.tasks['T-1']['id']}")
    expect(page.get_by_test_id("branch-none")).to_have_text("not set")
    expect(page.get_by_test_id("pr-none")).to_have_text("not set")

    # A branch git does not take is refused with the rule; nothing changes.
    page.get_by_test_id("links-edit-open").click()
    page.get_by_test_id("links-branch").fill("two..dots")
    page.get_by_test_id("links-save").click()
    expect(page.get_by_test_id("action-error")).to_contain_text("not a valid name of a git branch")
    page.get_by_test_id("links-branch").fill("feat/start-page")
    page.get_by_test_id("links-pr").fill(PR)
    page.get_by_test_id("links-save").click()
    expect(page.get_by_test_id("branch")).to_have_text("feat/start-page")
    link = page.get_by_test_id("pr")
    expect(link).to_have_attribute("href", PR)
    expect(link).to_have_attribute("rel", "noopener noreferrer")
    changes = page.get_by_test_id("context-change")
    expect(changes).to_have_text(
        [
            "editor set the branch of T-1 to feat/start-page",
            f"editor set the pull request of T-1 to {PR}",
        ]
    )

    # While a run works in it, it stays; ended, it moves to Shop and leaves its mission.
    run_id, _ = start(scene.worker, "T-1")
    page.get_by_test_id("task-menu").click()
    page.get_by_test_id("task-menu-move").click()
    target = page.get_by_test_id("move-target")
    expect_options(target, ["Shop"])
    page.get_by_test_id("move-task-submit").click()
    expect(page.get_by_test_id("form-error")).to_contain_text("A run still works in this task")
    ended = scene.owner.post(f"/api/projects/runs/{run_id}/end")
    assert ended.status_code == 200, ended.text
    page.get_by_test_id("move-task-submit").click()
    expect(page.get_by_test_id("move-task")).to_have_count(0)
    expect(page.get_by_test_id("task").get_by_role("link", name="Shop")).to_be_visible()
    expect(page.get_by_test_id("task-ref")).to_have_text("T-1")
    expect(changes.last).to_have_text(
        "editor moved T-1 from the project Website (out of M-1) to the project Shop"
    )
    expect(changes.last).to_have_attribute("data-change", "task_moved")
    expect(page.get_by_test_id("branch")).to_have_text("feat/start-page")

    # The mission it left shows the move too.
    page.goto(f"/projects/m/{scene.mission['id']}")
    page.get_by_test_id("tab-history").click()
    expect(page.get_by_test_id("context-change")).to_have_text(
        ["editor moved T-1 from the project Website (out of M-1) to the project Shop"]
    )


def test_a_viewer_sees_branch_and_pr_but_changes_nothing(
    browser: Browser, live: LiveClient
) -> None:
    scene = make_scene(live)
    scene.owner.patch(
        f"/api/projects/tasks/{scene.tasks['T-3']['id']}", {"branch": "feat/colors", "pr": PR}
    )
    page = signed_in(browser, live, scene.workspace.viewer)
    page.goto(f"/projects/t/{scene.tasks['T-3']['id']}")
    expect(page.get_by_test_id("branch")).to_have_text("feat/colors")
    expect(page.get_by_test_id("pr")).to_have_attribute("href", PR)
    expect(page.get_by_test_id("links-edit-open")).to_have_count(0)
    expect(page.get_by_test_id("task-menu")).to_have_count(0)


def test_the_german_task_page_names_the_move(browser: Browser, live: LiveClient) -> None:
    scene = make_scene(live)
    with live.app.state.sessionmaker() as db:
        account = db.get(Account, scene.workspace.editor.id)
        assert account is not None
        account.language = "de"
        db.commit()
    page = signed_in(browser, live, scene.workspace.editor)
    page.goto(f"/projects/t/{scene.tasks['T-3']['id']}")
    page.get_by_test_id("task-menu").click()
    expect(page.get_by_test_id("task-menu-move")).to_have_text(german("move.open"))
    page.get_by_test_id("task-menu-move").click()
    page.get_by_test_id("move-task-submit").click()
    moved = german("change.taskMoved").format(
        by="editor", ref="T-3", **{"from": "Website"}, to="Shop"
    )
    expect(page.get_by_test_id("context-change")).to_have_text([moved])
    expect(page.get_by_test_id("links-edit-open")).to_have_text(german("links.edit"))


def test_a_moved_task_keeps_its_reports_when_the_project_it_left_is_deleted(
    browser: Browser, live: LiveClient
) -> None:
    scene = make_scene(live)
    run_id, token = start(scene.worker, "T-3")
    reported(scene.worker, token, "T-3", "progress", "Half way")
    assert scene.owner.post(f"/api/projects/runs/{run_id}/end").status_code == 200
    response = scene.owner.post(
        f"/api/projects/tasks/{scene.tasks['T-3']['id']}/move", {"projectId": scene.other_project}
    )
    assert response.status_code == 200, response.text
    page = signed_in(browser, live, scene.owner)
    page.goto(f"/projects/p/{scene.project}")
    page.get_by_test_id("project-menu").click()
    page.get_by_test_id("project-menu-delete").click()
    page.get_by_test_id("delete-project").get_by_role("button", name="Delete").click()
    # Deleted, the page of the project is gone (the dashboard shows the projects left).
    expect(page).to_have_url(f"{live.url}/projects/w/{scene.workspace.id}")
    page.goto(f"/projects/t/{scene.tasks['T-3']['id']}")
    expect(page.get_by_test_id("history-entry").filter(has_text="Half way")).to_have_count(1)
    expect(page.get_by_test_id("context-change")).to_have_text(
        ["owner moved T-3 from the project Website to the project Shop"]
    )


def test_changing_the_branch_leaves_a_stored_pr_as_it_is(
    browser: Browser, live: LiveClient
) -> None:
    scene = make_scene(live)
    # A link stored before its rules were as strict as now: only what changes is sent.
    with live.app.state.sessionmaker() as db:
        task = db.get(Task, uuid.UUID(scene.tasks["T-3"]["id"]))
        assert task is not None
        task.pr_url = "http://old.example.test/pull/1"
        db.commit()
    page = signed_in(browser, live, scene.workspace.editor)
    page.goto(f"/projects/t/{scene.tasks['T-3']['id']}")
    page.get_by_test_id("links-edit-open").click()
    page.get_by_test_id("links-branch").fill("feat/colors")
    page.get_by_test_id("links-save").click()
    expect(page.get_by_test_id("branch")).to_have_text("feat/colors")
    expect(page.get_by_test_id("pr")).to_have_text("http://old.example.test/pull/1")
    expect(page.get_by_test_id("context-change")).to_have_text(
        ["editor set the branch of T-3 to feat/colors"]
    )


def test_branch_and_pr_are_changed_with_the_keyboard(browser: Browser, live: LiveClient) -> None:
    """The form opens with the focus in its first field; Escape closes it without a change and
    saving closes it too, each time with the focus back on the button that opened it."""
    scene = make_scene(live)
    page = signed_in(browser, live, scene.workspace.editor)
    page.goto(f"/projects/t/{scene.tasks['T-1']['id']}")
    opener = page.get_by_test_id("links-edit-open")
    opener.focus()
    page.keyboard.press("Enter")
    expect(page.get_by_test_id("links-branch")).to_be_focused()
    page.keyboard.type("feature/start-page")
    page.keyboard.press("Escape")
    expect(page.get_by_test_id("links-form")).to_have_count(0)
    expect(page.get_by_test_id("branch-none")).to_be_visible()
    expect(opener).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.get_by_test_id("links-branch")).to_be_focused()
    page.keyboard.type("feature/start-page")
    page.keyboard.press("Enter")
    expect(page.get_by_test_id("branch")).to_have_text("feature/start-page")
    expect(opener).to_be_focused()
    page.context.close()
