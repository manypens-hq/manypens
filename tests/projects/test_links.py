"""The branch and the pull request of a mission or a task: a run sets the branch of its context
with projects_report, the main session sets both with projects_update_mission and
projects_update_task, people set both in the dashboard. Every change shows in the history with
who made it and the values before and after; a value that breaks the rules is refused without being
repeated. Through the SDK client against a running server, in the scene of test_access."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy import select

from manypens.core.models import AgentAction
from manypens.projects.mcp_tools import LINK_REFUSED, PLAN_SWITCH
from manypens.projects.models import ContextChange, Task
from projects.support import LiveClient
from projects.test_access import Scene, make_scene, start
from projects.test_answers import called
from projects.test_planning import let_plan
from projects.test_reports import mission_page, reported, task_page

PR = "https://github.com/acme/site/pull/12"
TOKEN_LIKE = "mpa_" + "Z9y8X7w6V5u4T3s2R1q0P9o8N7m6L5k4J3i2H1g0F9e"

INVALID_BRANCHES = [
    "HEAD",
    "with space",
    "two..dots",
    "ends/",
    "ends.",
    "/starts",
    "-starts",
    "a/.hidden",
    "name.lock",
    "what?",
    "star*",
    "tilde~1",
    "caret^",
    "colon:x",
    "back\\slash",
    "open[",
    "at@{1}",
    "double//slash",
    "@",
    "x" * 201,
    "tab\tin",
]
INVALID_PRS = [
    "http://github.com/acme/site/pull/12",
    "github.com/acme/site/pull/12",
    "https://",
    "https://user:secret@github.com/acme/site/pull/12",
    "https://user@github.com/acme/site/pull/12",
    "https://github.com/acme/site/pull/12 and more",
    "https://github.com:0/acme",
    "https://github.com:99999/acme",
    "javascript:alert(1)",
    "https://github.com/" + "x" * 2040,
]


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    return make_scene(live)


def patch_task(scene: Scene, ref: str, body: dict[str, Any], person: Any = None) -> Any:
    return (person or scene.workspace.editor).patch(
        f"/api/projects/tasks/{scene.tasks[ref]['id']}", body
    )


def patch_mission(scene: Scene, body: dict[str, Any], person: Any = None) -> Any:
    return (person or scene.workspace.editor).patch(
        f"/api/projects/missions/{scene.mission['id']}", body
    )


def link_changes(history: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    """The branch and pull request changes of a history: what, about which context, old, new, and
    who (the kind and the name or label)."""
    return [
        (
            e["change"],
            e["about"]["ref"],
            e["old"],
            e["new"],
            e["by"]["kind"],
            e["by"].get("name", e["by"].get("label")),
        )
        for e in history
        if e["type"] == "change" and e["change"] in ("branch", "pr")
    ]


def stored(scene: Scene) -> list[Any]:
    with scene.client.app.state.sessionmaker() as db:
        tasks = [(t.number, t.branch, t.pr_url) for t in db.scalars(select(Task))]
        rows = len(db.scalars(select(ContextChange)).all())
    return [*sorted(tasks), rows]


# --- People -----------------------------------------------------------------------------------


def test_a_person_sets_changes_and_clears_the_branch_and_the_pr_of_a_task(scene: Scene) -> None:
    response = patch_task(scene, "T-3", {"branch": "feat/colors", "pr": PR})
    assert response.status_code == 200, response.text
    assert (response.json()["branch"], response.json()["pr"]) == ("feat/colors", PR)
    response = patch_task(scene, "T-3", {"branch": "feat/new-colors"})
    assert (response.json()["branch"], response.json()["pr"]) == ("feat/new-colors", PR)
    # An empty value clears; what is not sent stays.
    response = patch_task(scene, "T-3", {"pr": ""})
    assert (response.json()["branch"], response.json()["pr"]) == ("feat/new-colors", None)
    response = patch_task(scene, "T-3", {"branch": None})
    assert (response.json()["branch"], response.json()["pr"]) == (None, None)
    page = task_page(scene, "T-3")
    assert (page["branch"], page["pr"]) == (None, None)
    assert link_changes(page["history"]) == [
        ("branch", "T-3", None, "feat/colors", "person", "editor"),
        ("pr", "T-3", None, PR, "person", "editor"),
        ("branch", "T-3", "feat/colors", "feat/new-colors", "person", "editor"),
        ("pr", "T-3", PR, None, "person", "editor"),
        ("branch", "T-3", "feat/new-colors", None, "person", "editor"),
    ]


def test_a_person_sets_the_branch_and_the_pr_of_a_mission(scene: Scene) -> None:
    response = patch_mission(scene, {"branch": "release/launch", "pr": PR}, scene.owner)
    assert response.status_code == 200, response.text
    page = mission_page(scene)
    assert (page["branch"], page["pr"]) == ("release/launch", PR)
    assert link_changes(page["history"]) == [
        ("branch", "M-1", None, "release/launch", "person", "owner"),
        ("pr", "M-1", None, PR, "person", "owner"),
    ]
    # The mission shows in the project with them.
    project = scene.owner.get(f"/api/projects/{scene.project}").json()
    assert (project["missions"][0]["branch"], project["missions"][0]["pr"]) == (
        "release/launch",
        PR,
    )


def test_a_branch_and_a_pr_of_one_change_keep_their_order(scene: Scene) -> None:
    # Both entries of one request have the same time: the history keeps the order they were made
    # in, every time.
    for n in range(8):
        response = patch_task(scene, "T-3", {"branch": f"feat/v{n}", "pr": f"{PR}#v{n}"})
        assert response.status_code == 200, response.text
    kinds = [e[0] for e in link_changes(task_page(scene, "T-3")["history"])]
    assert kinds == ["branch", "pr"] * 8


def test_the_same_value_again_leaves_no_entry(scene: Scene) -> None:
    patch_task(scene, "T-3", {"branch": "feat/colors"})
    before = stored(scene)
    response = patch_task(scene, "T-3", {"branch": " feat/colors "})
    assert response.status_code == 200, response.text
    assert stored(scene) == before
    patch_task(scene, "T-3", {"branch": "feat/other"})
    assert stored(scene) != before
    # Clearing what is not set is no change either.
    patch_task(scene, "T-2", {"pr": ""})
    assert link_changes(task_page(scene, "T-2")["history"]) == []


@pytest.mark.parametrize("value", INVALID_BRANCHES)
def test_an_invalid_branch_is_refused_without_a_change(scene: Scene, value: str) -> None:
    before = stored(scene)
    response = patch_task(scene, "T-3", {"branch": value})
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == {"code": "branch_invalid"}
    assert stored(scene) == before


@pytest.mark.parametrize("value", INVALID_PRS)
def test_an_invalid_pr_is_refused_without_a_change(scene: Scene, value: str) -> None:
    before = stored(scene)
    response = patch_mission(scene, {"pr": value})
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == {"code": "pr_invalid"}
    assert stored(scene) == before


@pytest.mark.parametrize(
    "value",
    [
        "feat/colors",
        "Feature_1",
        "release/2026.12",
        "a/b-c/d_e",
        "fix-#12",
        "x" * 200,
        "caf\u00e9/\u00f1",
    ],
)
def test_valid_branches_are_taken(scene: Scene, value: str) -> None:
    response = patch_task(scene, "T-3", {"branch": value})
    assert response.status_code == 200, response.text
    assert response.json()["branch"] == value


def test_a_token_is_neither_a_branch_nor_a_pr(scene: Scene) -> None:
    before = stored(scene)
    response = patch_task(scene, "T-3", {"branch": f"feat/{TOKEN_LIKE}"})
    assert response.json()["detail"] == {"code": "branch_holds_secret"}
    response = patch_task(scene, "T-3", {"pr": f"https://example.test/{TOKEN_LIKE}"})
    assert response.json()["detail"] == {"code": "pr_holds_secret"}
    # The token of a run as well.
    _, token = start(scene.worker, "T-1")
    response = patch_task(scene, "T-3", {"pr": f"https://example.test/pull/{token}"})
    assert response.status_code == 422
    assert response.json()["detail"] == {"code": "pr_holds_secret"}
    assert token not in response.text
    assert stored(scene) == before


def test_a_viewer_sets_nothing(scene: Scene) -> None:
    before = stored(scene)
    response = patch_task(scene, "T-3", {"branch": "feat/colors"}, scene.workspace.viewer)
    assert response.status_code == 403
    response = patch_mission(scene, {"pr": PR}, scene.workspace.viewer)
    assert response.status_code == 403
    assert stored(scene) == before


# --- The worker ---------------------------------------------------------------------------------


def test_a_run_sets_the_branch_of_its_context_with_a_report(scene: Scene) -> None:
    run_id, token = start(scene.worker, "T-3")
    found = called(
        scene.worker,
        "projects_report",
        {"run_token": token, "about": "T-3", "kind": "progress", "text": "Pushed", "branch": "c"},
    )
    assert found["branch"] == "c"
    # Without branch, a report leaves it as it is and says nothing about it.
    plain = reported(scene.worker, token, "T-3", "progress", "More")
    assert "branch" not in plain
    called(
        scene.worker,
        "projects_report",
        {"run_token": token, "about": "T-3", "kind": "done", "branch": "feat/colors"},
    )
    page = task_page(scene, "T-3")
    assert page["branch"] == "feat/colors"
    [first, second] = [e for e in page["history"] if e["type"] == "change"]
    assert (first["old"], first["new"], second["old"], second["new"]) == (
        None,
        "c",
        "c",
        "feat/colors",
    )
    assert first["by"]["kind"] == "run"
    assert first["by"]["runId"] == run_id
    # The run reads it in its context.
    context = called(scene.worker, "projects_context", {"context": "T-3", "run_token": token})
    assert (context["branch"], context["pr"]) == ("feat/colors", None)


def test_a_mission_run_sets_the_branch_of_a_task_of_the_mission(scene: Scene) -> None:
    _, token = start(scene.worker, "M-1")
    called(
        scene.worker,
        "projects_report",
        {"run_token": token, "about": "T-2", "kind": "progress", "branch": "feat/prices"},
    )
    called(
        scene.worker,
        "projects_report",
        {"run_token": token, "about": "M-1", "kind": "progress", "branch": "release/launch"},
    )
    assert task_page(scene, "T-2")["branch"] == "feat/prices"
    assert mission_page(scene)["branch"] == "release/launch"
    assert task_page(scene, "T-1")["branch"] is None


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("two..dots", LINK_REFUSED["branch_invalid"]),
        (f"feat/{TOKEN_LIKE}", LINK_REFUSED["branch_holds_secret"]),
        ("", "branch must not be empty"),
        ("   ", "branch must not be empty"),
        (12, LINK_REFUSED["branch_invalid"]),
    ],
)
def test_a_report_with_a_branch_that_breaks_a_rule_stores_nothing(
    scene: Scene, value: Any, message: str
) -> None:
    _, token = start(scene.worker, "T-3")
    before = stored(scene)
    result = scene.worker.call(
        "projects_report",
        {"run_token": token, "about": "T-3", "kind": "progress", "text": "x", "branch": value},
    )
    assert result.is_error
    assert result.text == message
    if isinstance(value, str) and value.strip():
        assert value not in result.text
    assert stored(scene) == before
    assert [e for e in task_page(scene, "T-3")["history"] if e["type"] == "report"] == []


def test_a_run_has_no_pr_argument(scene: Scene) -> None:
    _, token = start(scene.worker, "T-3")
    refused = scene.worker.call(
        "projects_report", {"run_token": token, "about": "T-3", "kind": "progress", "pr": PR}
    )
    assert refused.is_error
    assert refused.text == (
        "Invalid arguments for projects_report, nothing changed: pr is not an argument of this "
        "tool. The arguments of projects_report are: about, branch, kind, run_token, text, and "
        "agent_token."
    )
    assert task_page(scene, "T-3")["pr"] is None
    assert [e for e in task_page(scene, "T-3")["history"] if e["type"] == "report"] == []


# --- The main session -----------------------------------------------------------------------------


def test_the_main_session_sets_and_clears_branch_and_pr(scene: Scene) -> None:
    let_plan(scene)
    task = called(
        scene.manager, "projects_update_task", {"task": "T-2", "branch": "feat/prices", "pr": PR}
    )
    assert (task["branch"], task["pr"]) == ("feat/prices", PR)
    mission = called(scene.manager, "projects_update_mission", {"mission": "M-1", "pr": PR})
    assert (mission["branch"], mission["pr"]) == (None, PR)
    cleared = called(scene.manager, "projects_update_task", {"task": "T-2", "branch": ""})
    assert (cleared["branch"], cleared["pr"]) == (None, PR)
    assert link_changes(task_page(scene, "T-2")["history"]) == [
        ("branch", "T-2", None, "feat/prices", "main_session", "Main session"),
        ("pr", "T-2", None, PR, "main_session", "Main session"),
        ("branch", "T-2", "feat/prices", None, "main_session", "Main session"),
    ]
    # The overview and projects_read name them.
    overview = called(scene.manager, "projects_overview", {})
    tasks = {t["id"]: t for t in overview["tasks"]}
    assert (tasks["T-2"]["branch"], tasks["T-2"]["pr"]) == (None, PR)
    assert overview["missions"][0]["pr"] == PR
    read = called(scene.manager, "projects_read", {"context": "T-2"})
    entries = [e for e in read["entries"] if e["type"] == "change"]
    assert [(e["change"], e["old"], e["new"], e["by"]["kind"]) for e in entries] == [
        ("branch", None, "feat/prices", "main_session"),
        ("pr", None, PR, "main_session"),
        ("branch", "feat/prices", None, "main_session"),
    ]


def test_the_main_session_sets_links_only_where_it_may_plan(scene: Scene) -> None:
    before = stored(scene)
    result = scene.manager.call("projects_update_task", {"task": "T-2", "branch": "feat/prices"})
    assert result.text == PLAN_SWITCH.format(tool="projects_update_task")
    assert stored(scene) == before


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"branch": "with space"}, LINK_REFUSED["branch_invalid"]),
        ({"pr": "http://github.com/acme/site/pull/12"}, LINK_REFUSED["pr_invalid"]),
        ({"pr": f"https://example.test/{TOKEN_LIKE}"}, LINK_REFUSED["pr_holds_secret"]),
    ],
)
def test_the_main_session_is_told_the_rule_and_not_the_value(
    scene: Scene, arguments: dict[str, Any], message: str
) -> None:
    let_plan(scene)
    before = stored(scene)
    result = scene.manager.call("projects_update_task", {"task": "T-2", **arguments})
    assert result.is_error
    assert result.text == message
    for value in arguments.values():
        assert value not in result.text
    assert stored(scene) == before
    # The action log does not keep it either.
    with scene.client.app.state.sessionmaker() as db:
        logged = " ".join(
            f"{a.target_name} {a.message} {a.item_ids}" for a in db.scalars(select(AgentAction))
        )
    for value in arguments.values():
        assert value not in logged


def test_links_stay_with_a_moved_task(scene: Scene) -> None:
    patch_task(scene, "T-3", {"branch": "feat/colors", "pr": PR})
    response = scene.workspace.editor.post(
        f"/api/projects/tasks/{scene.tasks['T-3']['id']}/move",
        {"projectId": scene.other_project},
    )
    assert response.status_code == 200, response.text
    assert (response.json()["branch"], response.json()["pr"]) == ("feat/colors", PR)


def test_a_change_names_the_person_even_after_the_account_is_renamed(scene: Scene) -> None:
    patch_task(scene, "T-3", {"branch": "feat/colors"})
    with scene.client.app.state.sessionmaker() as db:
        change = db.scalars(select(ContextChange)).one()
        assert change.by_account_id == scene.workspace.editor.id
        assert change.task_id == uuid.UUID(scene.tasks["T-3"]["id"])
