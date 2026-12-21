"""People close a mission: its state (open or done), set by editors and owners in the dashboard and
never by the main session, ends its releases with their runs, hides it from the open missions of
the overview and of the project page, and can be undone; a mission whose tasks are all done asks
to be closed.

Through REST and the SDK client against a running server, in the scene of test_access (M-1 with
T-1 and T-2, T-3 without a mission; T-1, T-3, and M-1 released to the worker connection)."""

from __future__ import annotations

from typing import Any

import pytest

from manypens.projects import pickup
from manypens.projects.access import CONTEXT_IS_DONE
from manypens.projects.mcp_tools import CONTEXT_DONE, MISSION_CLOSED
from projects.support import LiveClient, Person
from projects.test_access import Scene, ended_done, make_scene, read, start
from projects.test_after_done import close
from projects.test_pickup import poll, rewind
from projects.test_planning import let_plan, planned
from projects.test_reports import project_page, reported
from projects.test_work_items import create_mission


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    return make_scene(live)


def set_state(scene: Scene, state: str, person: Person | None = None) -> Any:
    return (person or scene.owner).patch(
        f"/api/projects/missions/{scene.mission['id']}", {"state": state}
    )


def mission(scene: Scene) -> dict[str, Any]:
    response = scene.owner.get(f"/api/projects/missions/{scene.mission['id']}")
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


def mission_release(scene: Scene) -> dict[str, Any]:
    releases: list[dict[str, Any]] = [
        r for r in scene.overview()["releases"] if r["context"]["ref"] == "M-1"
    ]
    return releases[0]


def overview(scene: Scene, **arguments: Any) -> dict[str, Any]:
    result = scene.manager.call("projects_overview", arguments)
    assert not result.is_error, result.text
    assert result.data is not None
    return result.data


def test_a_person_closes_a_mission_and_its_releases_and_runs_end(scene: Scene) -> None:
    run_id, token = start(scene.worker, "M-1")
    assert mission(scene)["state"] == "open"
    closed = set_state(scene, "done", scene.workspace.editor)
    assert closed.status_code == 200, closed.text
    found = closed.json()
    assert (found["state"], found["stateBy"]["name"], found["readyToClose"]) == (
        "done",
        "editor",
        False,
    )
    assert found["stateAt"] is not None
    # Its release ends, and with it the run: the run learns that its context is done.
    release = mission_release(scene)
    assert (release["active"], release["contextDone"]) == (False, True)
    assert release["revokedAt"] is not None
    rewind(scene, run_id, last_poll=pickup.POLL_FLOOR)
    assert poll(scene.worker, token).data == {"context_done": True, "note": CONTEXT_DONE}
    assert read(scene.worker, "M-1", token).text == ended_done("M-1")
    # A new run does not start, the mission is not released again.
    refused = scene.worker.call("projects_start", {"context": "M-1"})
    assert refused.text == CONTEXT_IS_DONE.format(ref="M-1")
    again = scene.owner.post(
        f"/api/projects/access/{scene.worker_access}/releases", {"missionId": scene.mission["id"]}
    )
    assert (again.status_code, again.json()["detail"]["code"]) == (409, "context_done")
    # Its tasks keep their state.
    assert [t["state"] for t in mission(scene)["tasks"]] == ["open", "open"]


def test_a_closed_mission_can_be_opened_again_without_its_old_releases(scene: Scene) -> None:
    old = mission_release(scene)
    assert set_state(scene, "done").status_code == 200
    reopened = set_state(scene, "open")
    assert reopened.status_code == 200
    assert (reopened.json()["state"], reopened.json()["stateBy"]["name"]) == ("open", "owner")
    # The release ended with the close stays ended; a new one may be made.
    ended = next(r for r in scene.overview()["releases"] if r["id"] == old["id"])
    assert ended["active"] is False
    assert scene.worker.call("projects_start", {"context": "M-1"}).text == "M-1 not found"
    scene.release("M-1")
    run_id, _ = start(scene.worker, "M-1")
    assert run_id


def test_only_editors_and_owners_set_the_state(scene: Scene) -> None:
    assert set_state(scene, "done", scene.workspace.viewer).status_code == 403
    assert set_state(scene, "done", scene.workspace.outsider).status_code == 404
    assert set_state(scene, "closed").status_code == 422
    assert mission(scene)["state"] == "open"


def test_the_main_session_does_not_close_a_mission(scene: Scene) -> None:
    let_plan(scene)
    alone = scene.manager.call("projects_update_mission", {"mission": "M-1", "state": "done"})
    assert alone.is_error
    # state is no argument of the tool: the call is refused as a whole, the title stays too.
    with_title = scene.manager.call(
        "projects_update_mission", {"mission": "M-1", "title": "Launch soon", "state": "done"}
    )
    assert with_title.is_error
    assert with_title.text == (
        "Invalid arguments for projects_update_mission, nothing changed: state is not an argument "
        "of this tool. The arguments of projects_update_mission are: branch, description, "
        "mission, pr, title, worker_notes, and agent_token."
    )
    assert mission(scene)["state"] == "open"
    assert mission(scene)["title"] == "Launch"
    assert mission_release(scene)["active"] is True


def test_a_mission_with_every_task_done_asks_to_be_closed(scene: Scene) -> None:
    assert mission(scene)["readyToClose"] is False
    close(scene, "T-1")
    assert mission(scene)["readyToClose"] is False
    close(scene, "T-2")
    assert mission(scene)["readyToClose"] is True
    listed = {m["ref"]: m for m in project_page(scene)["missions"]}
    assert listed["M-1"]["readyToClose"] is True
    # Closed, it asks no more; an empty mission never asks.
    assert set_state(scene, "done").status_code == 200
    assert mission(scene)["readyToClose"] is False
    empty = create_mission(scene.owner, scene.project, "Later")
    assert empty["readyToClose"] is False
    assert empty["state"] == "open"


def test_the_overview_hides_closed_missions_unless_asked(scene: Scene) -> None:
    run_id, token = start(scene.worker, "M-1")
    reported(scene.worker, token, "M-1", "progress", "Writing")
    assert [m["id"] for m in overview(scene)["missions"]] == ["M-1"]
    assert [c["about"]["ref"] for c in project_page(scene)["activeContexts"]] == ["M-1"]
    assert set_state(scene, "done").status_code == 200
    assert overview(scene)["missions"] == []
    every = overview(scene, state="all")["missions"]
    assert [(m["id"], m["state"]) for m in every] == [("M-1", "done")]
    named = overview(scene, mission="M-1")["missions"]
    assert [(m["id"], m["state"]) for m in named] == [("M-1", "done")]
    # Its open tasks stay in the list of open tasks.
    assert {t["id"] for t in overview(scene)["tasks"]} >= {"T-1", "T-2"}
    # Work under way on the project page leaves it out; the page lists it with its state.
    assert project_page(scene)["activeContexts"] == []
    assert [(m["ref"], m["state"]) for m in project_page(scene)["missions"]] == [("M-1", "done")]
    # Opened again, it is back.
    assert set_state(scene, "open").status_code == 200
    assert [m["id"] for m in overview(scene)["missions"]] == ["M-1"]
    assert run_id


# --- A closed mission takes no open task ----------------------------------------------------------


def task_state(scene: Scene, ref: str) -> tuple[str | None, str]:
    """The mission (its ref, or None) and the state of a task."""
    response = scene.owner.get(f"/api/projects/tasks/{scene.tasks[ref]['id']}")
    assert response.status_code == 200, response.text
    found = response.json()
    return (found["mission"]["ref"] if found["mission"] else None), found["state"]


def test_people_cannot_give_a_closed_mission_a_task(scene: Scene) -> None:
    assert set_state(scene, "done").status_code == 200
    mission_id = scene.mission["id"]
    created = scene.owner.post(
        f"/api/projects/{scene.project}/tasks", {"title": "Late task", "missionId": mission_id}
    )
    assert (created.status_code, created.json()["detail"]) == (409, {"code": "mission_closed"})
    moved = scene.owner.patch(
        f"/api/projects/tasks/{scene.tasks['T-3']['id']}", {"missionId": mission_id}
    )
    assert (moved.status_code, moved.json()["detail"]) == (409, {"code": "mission_closed"})
    assigned = scene.owner.post(
        f"/api/projects/{scene.project}/assignment",
        {"missionId": mission_id, "taskIds": [scene.tasks["T-3"]["id"]]},
    )
    assert (assigned.status_code, assigned.json()["detail"]) == (409, {"code": "mission_closed"})
    assert task_state(scene, "T-3") == (None, "open")
    # What stays allowed: a task of the mission sent with its mission as it is, and tasks that are
    # in it already.
    kept = scene.owner.patch(
        f"/api/projects/tasks/{scene.tasks['T-1']['id']}",
        {"missionId": mission_id, "title": "Write the new start page"},
    )
    assert kept.status_code == 200, kept.text
    again = scene.owner.post(
        f"/api/projects/{scene.project}/assignment",
        {"missionId": mission_id, "taskIds": [scene.tasks["T-1"]["id"]]},
    )
    assert again.status_code == 200, again.text
    # Opened again, the mission takes tasks as before.
    assert set_state(scene, "open").status_code == 200
    moved = scene.owner.patch(
        f"/api/projects/tasks/{scene.tasks['T-3']['id']}", {"missionId": mission_id}
    )
    assert moved.status_code == 200, moved.text
    assert task_state(scene, "T-3") == ("M-1", "open")


def test_a_task_of_a_closed_mission_does_not_open_again(scene: Scene) -> None:
    close(scene, "T-1")
    assert set_state(scene, "done").status_code == 200
    reopened = scene.owner.patch(
        f"/api/projects/tasks/{scene.tasks['T-1']['id']}", {"state": "open"}
    )
    assert (reopened.status_code, reopened.json()["detail"]) == (409, {"code": "mission_closed"})
    assert task_state(scene, "T-1") == ("M-1", "done")
    # Taken out of the mission first, it opens again; so does one of an open mission.
    out = scene.owner.patch(f"/api/projects/tasks/{scene.tasks['T-1']['id']}", {"missionId": None})
    assert out.status_code == 200, out.text
    reopened = scene.owner.patch(
        f"/api/projects/tasks/{scene.tasks['T-1']['id']}", {"state": "open"}
    )
    assert reopened.status_code == 200, reopened.text
    assert task_state(scene, "T-1") == (None, "open")


def test_the_main_session_cannot_give_a_closed_mission_a_task(scene: Scene) -> None:
    let_plan(scene)
    assert set_state(scene, "done").status_code == 200
    message = MISSION_CLOSED.format(ref="M-1")
    created = scene.manager.call("projects_create_task", {"title": "Late task", "mission": "M-1"})
    assert (created.is_error, created.text) == (True, message)
    assigned = scene.manager.call("projects_assign", {"tasks": ["T-3"], "mission": "M-1"})
    assert (assigned.is_error, assigned.text) == (True, message)
    # All or nothing: with a task of the mission among them, nothing moves either.
    mixed = scene.manager.call("projects_assign", {"tasks": ["T-1", "T-3"], "mission": "M-1"})
    assert (mixed.is_error, mixed.text) == (True, message)
    assert task_state(scene, "T-3") == (None, "open")
    assert [t["ref"] for t in mission(scene)["tasks"]] == ["T-1", "T-2"]
    # Tasks in it already, and taking a task out, stay allowed.
    planned(scene.manager, "projects_assign", {"tasks": ["T-1"], "mission": "M-1"})
    planned(scene.manager, "projects_assign", {"tasks": ["T-2"], "mission": "M-1", "remove": True})
    # Opened again, it takes tasks from the main session as well.
    assert set_state(scene, "open").status_code == 200
    planned(scene.manager, "projects_assign", {"tasks": ["T-3"], "mission": "M-1"})
    late = planned(scene.manager, "projects_create_task", {"title": "Late task", "mission": "M-1"})
    assert late["mission"] == "M-1"
