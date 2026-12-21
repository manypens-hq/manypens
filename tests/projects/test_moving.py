"""Moving a task to another project of its workspace: by a person in the dashboard (REST) and by the
main session with projects_move_task, through the SDK client against a running server.

The scene: project Website with mission M-1 (T-1, T-2) and T-3 without a mission, project Shop
with T-4. The connection is the worker access of Website (T-1, T-3, and M-1 released to it), a key
of its own the manager access of Website. Each rule has a move it allows next to the one it
refuses."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy import select

from manypens.extensions import utcnow
from manypens.projects import api
from manypens.projects.mcp_tools import (
    MOVE_REFUSED,
    NO_ACCESS,
    PLAN_SWITCH,
    USE_MANAGER,
)
from manypens.projects.models import ContextChange, PlanChange, Release, Run, RunTask, Task
from projects.agents import access_key, act_as
from projects.support import LiveClient, new_workspace
from projects.test_access import ENDED_WITH_THE_ACCESS, Scene, bind, make_scene, start
from projects.test_answers import called
from projects.test_planning import let_plan
from projects.test_reports import asked, mission_page, reported, task_page
from projects.test_work_items import create_mission, create_project, create_task


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    return make_scene(live)


def move(scene: Scene, ref: str, project: str, person: Any = None) -> Any:
    return (person or scene.workspace.editor).post(
        f"/api/projects/tasks/{scene.tasks[ref]['id']}/move", {"projectId": project}
    )


def moved(scene: Scene, ref: str, project: str) -> dict[str, Any]:
    response = move(scene, ref, project)
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


def refused(scene: Scene, ref: str, project: str) -> str:
    response = move(scene, ref, project)
    assert response.status_code == 409, response.text
    code: str = response.json()["detail"]["code"]
    return code


def changes_of(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in history if e["type"] == "change"]


def project_of(scene: Scene, ref: str) -> str:
    with scene.client.app.state.sessionmaker() as db:
        task = db.get(Task, uuid.UUID(scene.tasks[ref]["id"]))
        assert task is not None
        return str(task.project_id)


def end_run(scene: Scene, run_id: str) -> None:
    response = scene.owner.post(f"/api/projects/runs/{run_id}/end")
    assert response.status_code == 200, response.text


# --- A person moves a task ------------------------------------------------------------------------


def test_a_moved_task_keeps_its_number_and_its_history(scene: Scene) -> None:
    run_id, token = start(scene.worker, "T-1")
    reported(scene.worker, token, "T-1", "progress", "Half way")
    end_run(scene, run_id)
    body = moved(scene, "T-1", scene.other_project)
    assert (body["ref"], body["projectId"], body["mission"]) == ("T-1", scene.other_project, None)
    assert body["fromProject"] == {"id": scene.project, "name": "Website"}
    # The task is the same row, with its number; its report went with it.
    task = task_page(scene, "T-1")
    assert (task["id"], task["ref"], task["projectId"]) == (
        scene.tasks["T-1"]["id"],
        "T-1",
        scene.other_project,
    )
    assert [e["text"] for e in task["history"] if e["type"] == "report"] == ["Half way"]
    [entry] = changes_of(task["history"])
    assert entry["change"] == "task_moved"
    assert entry["about"]["ref"] == "T-1"
    assert entry["fromProject"] == {"id": scene.project, "name": "Website"}
    assert entry["toProject"] == {"id": scene.other_project, "name": "Shop"}
    assert entry["fromMission"]["ref"] == "M-1"
    assert entry["by"] == {"kind": "person", "name": "editor"}
    assert (entry["old"], entry["new"]) == (None, None)
    # The mission it left lost it and shows the move in its history.
    mission = mission_page(scene)
    assert [t["ref"] for t in mission["tasks"]] == ["T-2"]
    assert [(e["change"], e["about"]["ref"]) for e in changes_of(mission["history"])] == [
        ("task_moved", "T-1")
    ]
    # The backlog of each project.
    website = scene.owner.get(f"/api/projects/{scene.project}/tasks").json()["tasks"]
    shop = scene.owner.get(f"/api/projects/{scene.other_project}/tasks").json()["tasks"]
    assert [t["ref"] for t in website] == ["T-2", "T-3"]
    assert [t["ref"] for t in shop] == ["T-1", "T-4"]
    # Numbers stay unique in the workspace: the next task of either project is T-5.
    assert create_task(scene.owner, scene.other_project, "Next")["ref"] == "T-5"


def test_a_task_without_a_mission_moves_and_back_again(scene: Scene) -> None:
    moved(scene, "T-3", scene.other_project)
    back = moved(scene, "T-3", scene.project)
    assert back["fromProject"]["name"] == "Shop"
    history = changes_of(task_page(scene, "T-3")["history"])
    assert [
        (e["fromProject"]["name"], e["toProject"]["name"], e["fromMission"]) for e in history
    ] == [
        ("Website", "Shop", None),
        ("Shop", "Website", None),
    ]


def test_the_releases_of_a_moved_task_end(scene: Scene) -> None:
    with scene.client.app.state.sessionmaker() as db:
        open_releases = select(Release.id).where(
            Release.task_id == uuid.UUID(scene.tasks["T-3"]["id"]), Release.revoked_at.is_(None)
        )
        assert len(db.scalars(open_releases).all()) == 1
    moved(scene, "T-3", scene.other_project)
    with scene.client.app.state.sessionmaker() as db:
        assert db.scalars(open_releases).all() == []
    # A run cannot start in it any more: the worker access of Website no longer reaches it.
    result = scene.worker.call("projects_start", {"context": "T-3"})
    assert result.is_error
    # The release of the mission it left stays.
    assert not scene.worker.call("projects_start", {"context": "M-1"}).is_error


def test_a_move_drops_the_task_from_the_runs_of_the_mission_it_left(scene: Scene) -> None:
    run_id, token = start(scene.worker, "M-1")
    called(scene.worker, "projects_focus", {"run_token": token, "tasks": ["T-1", "T-2"]})
    # While the mission run works on T-1, T-1 stays; T-3 is not its work and moves.
    assert refused(scene, "T-1", scene.other_project) == "active_run"
    moved(scene, "T-3", scene.other_project)
    end_run(scene, run_id)
    moved(scene, "T-1", scene.other_project)
    with scene.client.app.state.sessionmaker() as db:
        focus = db.scalars(select(RunTask.task_id).where(RunTask.run_id == uuid.UUID(run_id)))
        assert [str(t) for t in focus] == [scene.tasks["T-2"]["id"]]


def test_a_mission_run_that_does_not_work_on_the_task_lets_it_move(scene: Scene) -> None:
    _, token = start(scene.worker, "M-1")
    called(scene.worker, "projects_focus", {"run_token": token, "tasks": ["T-2"]})
    moved(scene, "T-1", scene.other_project)
    focus = called(scene.worker, "projects_focus", {"run_token": token, "tasks": ["T-2"]})
    assert "T-1" not in str(focus["tasks"])


# --- What refuses a move --------------------------------------------------------------------------


def test_no_move_while_a_run_works_in_the_task(scene: Scene) -> None:
    run_id, _ = start(scene.worker, "T-3")
    before = project_of(scene, "T-3")
    assert refused(scene, "T-3", scene.other_project) == "active_run"
    assert project_of(scene, "T-3") == before
    end_run(scene, run_id)
    moved(scene, "T-3", scene.other_project)


def test_a_run_whose_release_was_withdrawn_does_not_hold_the_task(scene: Scene) -> None:
    start(scene.worker, "T-3")
    with scene.client.app.state.sessionmaker() as db:
        release = db.scalars(
            select(Release).where(Release.task_id == uuid.UUID(scene.tasks["T-3"]["id"]))
        ).one()
        release_id = str(release.id)
    response = scene.owner.delete(f"/api/projects/releases/{release_id}")
    assert response.status_code == 200, response.text
    moved(scene, "T-3", scene.other_project)


def test_a_run_whose_release_is_gone_holds_nothing_even_before_it_is_ended(scene: Scene) -> None:
    # A run row not ended yet, whose release no longer stands (as between the end of the release
    # and the end of its runs): the run cannot work, so the task is free.
    run_id, _ = start(scene.worker, "T-3")
    with scene.client.app.state.sessionmaker() as db:
        release = db.scalars(
            select(Release).where(Release.task_id == uuid.UUID(scene.tasks["T-3"]["id"]))
        ).one()
        release.revoked_at = utcnow()
        db.commit()
    with scene.client.app.state.sessionmaker() as db:
        run = db.get(Run, uuid.UUID(run_id))
        assert run is not None
        assert run.ended_at is None
    moved(scene, "T-3", scene.other_project)


def test_no_move_while_a_question_of_the_task_is_open(scene: Scene) -> None:
    run_id, token = start(scene.worker, "T-3")
    ref = asked(scene.worker, token, "T-3", "Which colors?")
    end_run(scene, run_id)
    assert refused(scene, "T-3", scene.other_project) == "open_question"
    answered = scene.workspace.editor.post(
        f"/api/projects/questions/{question_of(scene, ref)}/answer", {"text": "Blue"}
    )
    assert answered.status_code == 200, answered.text
    moved(scene, "T-3", scene.other_project)


def question_of(scene: Scene, ref: str) -> str:
    for q in task_page(scene, "T-3")["questions"]:
        if q["ref"] == ref:
            return str(q["id"])
    raise AssertionError(ref)


def test_no_move_into_the_project_it_is_in(scene: Scene) -> None:
    assert refused(scene, "T-3", scene.project) == "same_project"
    assert changes_of(task_page(scene, "T-3")["history"]) == []


def test_no_move_into_a_project_with_a_task_of_the_same_source(scene: Scene) -> None:
    with scene.client.app.state.sessionmaker() as db:
        for ref in ("T-3", "T-4"):
            task = db.get(Task, uuid.UUID(scene.tasks[ref]["id"]))
            assert task is not None
            task.source_ref = "card-17"
        db.commit()
    assert refused(scene, "T-3", scene.other_project) == "source_taken"
    with scene.client.app.state.sessionmaker() as db:
        task = db.get(Task, uuid.UUID(scene.tasks["T-4"]["id"]))
        assert task is not None
        task.source_ref = "card-18"
        db.commit()
    moved(scene, "T-3", scene.other_project)


def test_a_project_of_another_workspace_is_not_found(scene: Scene, live: LiveClient) -> None:
    other = new_workspace(live, "Other")
    foreign = create_project(other.owner, other.id, "Foreign")
    for target in (foreign, str(uuid.uuid4())):
        response = move(scene, "T-3", target)
        assert response.status_code == 404, response.text
        assert response.json()["detail"]["code"] == "project_not_found"
    assert project_of(scene, "T-3") == scene.project


@pytest.mark.parametrize("role", ["owner", "editor"])
def test_editors_and_owners_move_viewers_and_outsiders_do_not(scene: Scene, role: str) -> None:
    for person, status in ((scene.workspace.viewer, 403), (scene.workspace.outsider, 404)):
        response = move(scene, "T-3", scene.other_project, person)
        assert response.status_code == status, response.text
    assert project_of(scene, "T-3") == scene.project
    response = move(scene, "T-3", scene.other_project, scene.workspace.member(role))
    assert response.status_code == 200, response.text


def test_a_move_without_the_csrf_token_is_refused(scene: Scene) -> None:
    response = scene.workspace.editor.request(
        "POST",
        f"/api/projects/tasks/{scene.tasks['T-3']['id']}/move",
        {"projectId": scene.other_project},
        csrf=False,
    )
    assert response.status_code == 403
    assert project_of(scene, "T-3") == scene.project


def test_a_move_is_announced(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    bus = scene.client.app.state.events
    seen: list[Any] = []
    monkeypatch.setattr(bus, "deliver", seen.append)
    moved(scene, "T-3", scene.other_project)
    [event] = [e for e in seen if e.name == "projects.task.moved"]
    assert event.data["context"]["name"] == "T-3 Choose the colors"
    assert event.data["project"] == {"id": scene.other_project, "name": "Shop"}
    assert event.data["from_project"] == {"id": scene.project, "name": "Website"}
    assert event.data["actor"]["id"] == str(scene.workspace.editor.id)


# --- The main session moves a task ----------------------------------------------------------------


def manager_of_shop(scene: Scene) -> str:
    """The key of the main session as the manager access of Shop too; returns that access."""
    return bind(scene.owner, scene.other_project, scene.manager, "manager")


def move_call(scene: Scene, task: str, project: str, agent: Any = None) -> Any:
    return (agent or scene.manager).call("projects_move_task", {"task": task, "project": project})


def test_the_main_session_moves_a_task_into_a_project_it_plans_too(scene: Scene) -> None:
    shop = manager_of_shop(scene)
    let_plan(scene)
    let_plan(scene, access=shop)
    body = called(
        scene.manager, "projects_move_task", {"task": "T-1", "project": scene.other_project}
    )
    assert body["id"] == "T-1"
    assert body["project"]["id"] == scene.other_project
    assert body["fromProject"]["id"] == scene.project
    assert (body["fromMission"], body["mission"]) == ("M-1", None)
    assert project_of(scene, "T-1") == scene.other_project
    [entry] = changes_of(task_page(scene, "T-1")["history"])
    assert entry["by"] == {"kind": "main_session", "label": "Main session"}
    # It reads the moved task in Shop now, with the move in its history.
    read = called(scene.manager, "projects_read", {"context": "T-1"})
    moves = [e for e in read["entries"] if e["type"] == "change"]
    assert [(e["change"], e["fromProject"]["name"], e["toProject"]["name"]) for e in moves] == [
        ("task_moved", "Website", "Shop")
    ]
    assert moves[0]["fromMission"] == "M-1"


def test_the_main_session_moves_only_where_it_may_plan_in_both_projects(scene: Scene) -> None:
    # Shop is no project of the key: not found, whether it may plan or not.
    let_plan(scene)
    assert move_call(scene, "T-3", scene.other_project).text == "Project not found"
    shop = manager_of_shop(scene)
    # Not in Shop: refused with the switch it misses.
    refusal = move_call(scene, "T-3", scene.other_project)
    assert refusal.is_error
    assert refusal.text == PLAN_SWITCH.format(tool="projects_move_task")
    assert project_of(scene, "T-3") == scene.project
    # Not in Website: refused as well.
    let_plan(scene, False)
    let_plan(scene, access=shop)
    assert move_call(scene, "T-3", scene.other_project).text == PLAN_SWITCH.format(
        tool="projects_move_task"
    )
    assert project_of(scene, "T-3") == scene.project
    let_plan(scene)
    assert not move_call(scene, "T-3", scene.other_project).is_error
    assert project_of(scene, "T-3") == scene.other_project


def test_a_worker_or_a_key_without_access_moves_nothing(scene: Scene) -> None:
    let_plan(scene)
    let_plan(scene, access=manager_of_shop(scene))
    worker = move_call(scene, "T-3", scene.other_project, scene.worker)
    assert worker.text == USE_MANAGER.format(tool="projects_move_task")
    loose = act_as(scene.owner, access_key(scene.owner, scene.workspace.id, "Loose key"))
    assert move_call(scene, "T-3", scene.other_project, loose).text == NO_ACCESS
    assert project_of(scene, "T-3") == scene.project


def test_a_project_where_the_key_is_a_worker_access_is_not_found(scene: Scene) -> None:
    let_plan(scene)
    bind(scene.owner, scene.other_project, scene.manager, "worker")
    assert move_call(scene, "T-3", scene.other_project).text == "Project not found"
    assert project_of(scene, "T-3") == scene.project


def test_the_main_session_is_told_why_a_move_is_refused(scene: Scene) -> None:
    let_plan(scene)
    let_plan(scene, access=manager_of_shop(scene))
    assert move_call(scene, "T-3", scene.project).text == MOVE_REFUSED["same_project"].format(
        ref="T-3"
    )
    run_id, token = start(scene.worker, "T-3")
    assert move_call(scene, "T-3", scene.other_project).text == MOVE_REFUSED["active_run"].format(
        ref="T-3"
    )
    asked(scene.worker, token, "T-3", "Which colors?")
    end_run(scene, run_id)
    assert move_call(scene, "T-3", scene.other_project).text == MOVE_REFUSED[
        "open_question"
    ].format(ref="T-3")
    assert move_call(scene, "T-9", scene.other_project).text == "T-9 not found"
    assert project_of(scene, "T-3") == scene.project


def test_the_inbox_shows_a_move_once_in_both_projects_read_together(scene: Scene) -> None:
    shop = manager_of_shop(scene)
    let_plan(scene)
    let_plan(scene, access=shop)
    before = called(scene.manager, "projects_inbox", {})
    called(scene.manager, "projects_move_task", {"task": "T-3", "project": scene.other_project})
    found = called(scene.manager, "projects_inbox", {})
    moves = [e for e in found["entries"] if e["type"] == "change"]
    assert [(e["about"], e["project"]["id"]) for e in moves] == [("T-3", scene.other_project)]
    assert called(scene.manager, "projects_inbox", {})["entries"] == []
    # Read project by project, each holds it: Shop as the project it went to, Website as the one
    # it left.
    for project in (scene.project, scene.other_project):
        alone = called(
            scene.manager, "projects_inbox", {"project": project, "cursor": before["cursor"]}
        )
        assert [(e["about"], e["project"]["id"]) for e in alone["entries"]] == [("T-3", project)]


def test_the_inbox_of_the_project_a_task_left_shows_the_move(scene: Scene) -> None:
    called(scene.manager, "projects_inbox", {})
    moved(scene, "T-3", scene.other_project)
    found = called(scene.manager, "projects_inbox", {})
    moves = [e for e in found["entries"] if e["type"] == "change"]
    assert [(e["about"], e["project"]["id"], e["by"]) for e in moves] == [
        ("T-3", scene.project, {"kind": "person", "name": "editor"})
    ]


def test_the_move_is_stored_once_per_move(scene: Scene) -> None:
    moved(scene, "T-3", scene.other_project)
    with scene.client.app.state.sessionmaker() as db:
        rows = db.scalars(
            select(ContextChange).where(
                ContextChange.task_id == uuid.UUID(scene.tasks["T-3"]["id"])
            )
        ).all()
        assert [(r.change, str(r.project_id), str(r.from_project_id)) for r in rows] == [
            ("task_moved", scene.other_project, scene.project)
        ]


# --- What a move leaves behind --------------------------------------------------------------------


def test_deleting_the_project_a_task_left_keeps_the_changes_of_the_task(scene: Scene) -> None:
    writers = act_as(
        scene.owner, access_key(scene.owner, scene.workspace.id, "Writers"), "Copy writers"
    )
    response = scene.owner.post(
        f"/api/projects/{scene.project}/access", {"agentId": writers.agent_id, "role": "worker"}
    )
    assert response.status_code == 201, response.text
    scene.release("T-3", response.json()["id"])
    run_id, token = start(writers, "T-3")
    reported(writers, token, "T-3", "progress", "Colors picked")
    end_run(scene, run_id)
    let_plan(scene)
    called(scene.manager, "projects_update_task", {"task": "T-3", "title": "Choose the colours"})
    response = scene.workspace.editor.patch(
        f"/api/projects/tasks/{scene.tasks['T-3']['id']}", {"branch": "feat/colors"}
    )
    assert response.status_code == 200, response.text
    moved(scene, "T-3", scene.other_project)
    moved(scene, "T-3", scene.project)
    third = create_project(scene.owner, scene.workspace.id, "Archive")
    moved(scene, "T-3", third)
    before = task_page(scene, "T-3")["history"]
    kinds = [(e["type"], e.get("change")) for e in before]
    assert kinds == [
        ("plan", "released"),
        ("plan", "released"),
        ("report", None),
        ("plan", "task_changed"),
        ("change", "branch"),
        ("change", "task_moved"),
        ("change", "task_moved"),
        ("change", "task_moved"),
    ]
    # Website and Shop go; the task in Archive keeps every change, with the names of the projects,
    # and the release by the owner to the worker access of Website, with the label it had.
    for project in (scene.project, scene.other_project):
        response = scene.owner.delete(f"/api/projects/{project}")
        assert response.status_code == 200, response.text
    after = task_page(scene, "T-3")["history"]
    assert [(e["type"], e.get("change")) for e in after] == kinds
    assert [e["worker"] for e in after[:2]] == [
        {"id": None, "label": "Coding agent"},
        {"id": None, "label": "Copy writers"},
    ]
    assert {e["by"]["kind"] for e in after[:2]} == {"person"}
    # The report keeps the label of the access of its run.
    assert [e["run"] for e in after if e["type"] == "report"] == [
        {"id": run_id, "label": "Copy writers"}
    ]
    moves = [e for e in after if e.get("change") == "task_moved"]
    assert [(e["fromProject"], e["toProject"]) for e in moves] == [
        ({"id": None, "name": "Website"}, {"id": None, "name": "Shop"}),
        ({"id": None, "name": "Shop"}, {"id": None, "name": "Website"}),
        ({"id": None, "name": "Website"}, {"id": third, "name": "Archive"}),
    ]


def test_a_mission_given_while_the_task_moves_is_one_of_its_new_project(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The move happens between the check of the rights and the lock of the change: the change
    # takes the mission of the project the task is in by then.
    shop_mission = create_mission(scene.owner, scene.other_project, "Stock")
    task_id = uuid.UUID(scene.tasks["T-3"]["id"])
    original = api.locked_project

    def moved_meanwhile(db: Any, project: Any) -> Any:
        with scene.client.app.state.sessionmaker() as other:
            task = other.get(Task, task_id)
            assert task is not None
            task.project_id = uuid.UUID(scene.other_project)
            other.commit()
        return original(db, project)

    monkeypatch.setattr(api, "locked_project", moved_meanwhile)
    refused = scene.workspace.editor.patch(
        f"/api/projects/tasks/{task_id}", {"missionId": scene.mission["id"]}
    )
    assert refused.status_code == 404, refused.text
    assert refused.json()["detail"]["code"] == "mission_not_found"
    assert task_page(scene, "T-3")["mission"] is None
    taken = scene.workspace.editor.patch(
        f"/api/projects/tasks/{task_id}", {"missionId": shop_mission["id"]}
    )
    assert taken.status_code == 200, taken.text
    assert taken.json()["mission"]["id"] == shop_mission["id"]


def deleted(scene: Scene, project: str) -> None:
    response = scene.owner.delete(f"/api/projects/{project}")
    assert response.status_code == 200, response.text
    assert scene.owner.get(f"/api/projects/{project}").status_code == 404


def test_reports_and_questions_of_runs_of_a_deleted_project_stay_with_a_moved_task(
    scene: Scene,
) -> None:
    run_id, token = start(scene.worker, "T-3")
    reported(scene.worker, token, "T-3", "progress", "Half way")
    end_run(scene, run_id)
    moved(scene, "T-3", scene.other_project)
    # A mission run asks about T-1, which then leaves the mission and the project: the run stays,
    # without its mission, for the question.
    mission_run, mission_token = start(scene.worker, "M-1")
    ref = asked(scene.worker, mission_token, "T-1", "Which headline?")
    end_run(scene, mission_run)
    question_id = next(q["id"] for q in task_page(scene, "T-1")["questions"] if q["ref"] == ref)
    answered = scene.workspace.editor.post(
        f"/api/projects/questions/{question_id}/answer", {"text": "The short one"}
    )
    assert answered.status_code == 200, answered.text
    moved(scene, "T-1", scene.other_project)
    before = {r: task_page(scene, r)["history"] for r in ("T-1", "T-3")}
    deleted(scene, scene.project)
    for ref_, history in before.items():
        # Only the links to what is gone lose their IDs: the worker access of releases, and the
        # project and the mission a move left. Their labels, names, and readable IDs stay.
        for entry in history:
            if entry.get("change") == "released":
                entry["worker"] = {**entry["worker"], "id": None}
            if entry.get("change") == "task_moved":
                entry["fromProject"] = {**entry["fromProject"], "id": None}
                if entry["fromMission"] is not None:
                    entry["fromMission"] = {**entry["fromMission"], "id": None, "title": ""}
        after = task_page(scene, ref_)["history"]
        assert after == history, ref_
    t3 = task_page(scene, "T-3")
    assert [(e["kind"], e["text"]) for e in t3["history"] if e["type"] == "report"] == [
        ("progress", "Half way")
    ]
    # The run of the deleted access stays in the list of the task, ended, with the label it had.
    assert [(r["id"], r["accessId"], r["accessLabel"], r["active"]) for r in t3["runs"]] == [
        (run_id, None, "Coding agent", False)
    ]
    t1 = task_page(scene, "T-1")
    [question] = [q for q in t1["questions"] if q["ref"] == ref]
    assert (question["runId"], question["answer"]["text"]) == (mission_run, "The short one")
    with scene.client.app.state.sessionmaker() as db:
        run = db.get(Run, uuid.UUID(mission_run))
        assert run is not None
        assert (run.access_id, run.mission_id, run.task_id, run.ended_at is not None) == (
            None,
            None,
            None,
            True,
        )
    # Shop with T-1, T-3, and T-4 stays.
    shop = scene.owner.get(f"/api/projects/{scene.other_project}/tasks").json()["tasks"]
    assert [t["ref"] for t in shop] == ["T-1", "T-3", "T-4"]


def test_pickups_and_plan_entries_of_a_moved_task_stay_when_its_project_is_deleted(
    scene: Scene,
) -> None:
    # A message picked up by a run of the project: the pickup stays with the run.
    run_id, token = start(scene.worker, "T-3")
    sent = scene.workspace.editor.post(
        f"/api/projects/tasks/{scene.tasks['T-3']['id']}/messages", {"text": "Use blue"}
    )
    assert sent.status_code == 201, sent.text
    polled = called(scene.worker, "projects_poll", {"run_token": token})
    [message] = polled["messages"]
    called(scene.worker, "projects_ack", {"run_token": token, "ids": [message["message_id"]]})
    end_run(scene, run_id)
    moved(scene, "T-3", scene.other_project)
    # Entries of the main session that name a mission of the project: T-1 taken out of M-1 (the
    # mission it left), a task created by the main session in M-1 (the mission it joined).
    let_plan(scene)
    called(scene.manager, "projects_assign", {"tasks": ["T-1"], "mission": "M-1", "remove": True})
    created = called(scene.manager, "projects_create_task", {"title": "Price", "mission": "M-1"})
    moved(scene, "T-1", scene.other_project)
    response = scene.workspace.editor.post(
        f"/api/projects/tasks/{task_id_of(scene, created['id'])}/move",
        {"projectId": scene.other_project},
    )
    assert response.status_code == 200, response.text
    deleted(scene, scene.project)

    [kept] = [e for e in task_page(scene, "T-3")["history"] if e["type"] == "message"]
    assert [(p["runId"], p["label"]) for p in kept["pickups"]] == [(run_id, "Coding agent")]
    removed = [e for e in task_page(scene, "T-1")["history"] if e["type"] == "plan"]
    assert [(e["change"], e["fromMission"]) for e in removed] == [
        ("released", None),
        ("task_removed", {"kind": "mission", "id": None, "ref": "M-1", "title": ""}),
    ]
    response = scene.owner.get(f"/api/projects/tasks/{task_id_of(scene, created['id'])}")
    created_history = [e for e in response.json()["history"] if e["type"] == "plan"]
    assert [(e["change"], e["mission"]["ref"], e["mission"]["id"]) for e in created_history] == [
        ("task_created", "M-1", None)
    ]
    with scene.client.app.state.sessionmaker() as db:
        changes = db.scalars(select(PlanChange).where(PlanChange.task_id.is_not(None))).all()
        assert sorted((c.change, c.mission_number, c.from_mission_number) for c in changes) == [
            ("task_created", 1, None),
            ("task_removed", None, 1),
        ]


def test_an_answer_picked_up_by_a_run_of_a_deleted_project_stays_picked_up(scene: Scene) -> None:
    # A run of Shop asks about T-4 and ends; a person answers. T-4 comes to Website, and a task run
    # of Website, which reaches every question of its task, picks the answer up. Back in Shop, T-4
    # keeps that pickup when Website is deleted.
    shop_worker = access_key(scene.owner, scene.workspace.id, "Shop worker")
    scene.release("T-4", bind(scene.owner, scene.other_project, shop_worker, "worker"))
    run_id, token = start(shop_worker, "T-4")
    ref = asked(shop_worker, token, "T-4", "Which count?")
    end_run(scene, run_id)
    [question] = [q for q in task_page(scene, "T-4")["questions"] if q["ref"] == ref]
    answered = scene.workspace.editor.post(
        f"/api/projects/questions/{question['id']}/answer", {"text": "All"}
    )
    assert answered.status_code == 200, answered.text
    moved(scene, "T-4", scene.project)
    scene.release("T-4")
    website_run, token = start(scene.worker, "T-4")
    polled = called(scene.worker, "projects_poll", {"run_token": token})
    assert [answer["question_id"] for answer in polled["answers"]] == [ref]
    called(scene.worker, "projects_ack", {"run_token": token, "ids": [ref]})
    end_run(scene, website_run)
    moved(scene, "T-4", scene.other_project)
    deleted(scene, scene.project)
    [question] = [q for q in task_page(scene, "T-4")["questions"] if q["ref"] == ref]
    assert [p["runId"] for p in question["answer"]["pickups"]] == [website_run]


def test_runs_left_with_nothing_go_with_the_project(scene: Scene) -> None:
    # A mission run that did nothing about a task that moved away, and a task run of a task that
    # stays in the project: both go. The task run of T-3, which reported, stays.
    idle_run, _ = start(scene.worker, "M-1")
    stays_run, token = start(scene.worker, "T-3")
    reported(scene.worker, token, "T-3", "start")
    end_run(scene, stays_run)
    gone_run, _ = start(scene.worker, "T-1")
    moved(scene, "T-3", scene.other_project)
    deleted(scene, scene.project)
    with scene.client.app.state.sessionmaker() as db:
        left = db.scalars(select(Run.id).where(Run.workspace_id == scene.workspace.id)).all()
    assert {str(r) for r in left} == {stays_run}
    assert idle_run != gone_run


def test_a_mission_run_that_only_picked_up_a_message_stays_with_it(scene: Scene) -> None:
    # The mission run picks up a message to T-1 and reports nothing; T-1 leaves M-1 and the
    # project. The run loses its mission with the project, and stays for the pickup.
    run_id, token = start(scene.worker, "M-1")
    called(scene.worker, "projects_focus", {"run_token": token, "tasks": ["T-1"]})
    sent = scene.workspace.editor.post(
        f"/api/projects/tasks/{scene.tasks['T-1']['id']}/messages", {"text": "Keep it short"}
    )
    assert sent.status_code == 201, sent.text
    [message] = called(scene.worker, "projects_poll", {"run_token": token})["messages"]
    called(scene.worker, "projects_ack", {"run_token": token, "ids": [message["message_id"]]})
    end_run(scene, run_id)
    let_plan(scene)
    called(scene.manager, "projects_assign", {"tasks": ["T-1"], "mission": "M-1", "remove": True})
    moved(scene, "T-1", scene.other_project)
    deleted(scene, scene.project)
    with scene.client.app.state.sessionmaker() as db:
        run = db.get(Run, uuid.UUID(run_id))
        assert run is not None
        assert (run.mission_id, run.task_id) == (None, None)
    [kept] = [e for e in task_page(scene, "T-1")["history"] if e["type"] == "message"]
    assert [p["runId"] for p in kept["pickups"]] == [run_id]


def test_a_run_whose_access_is_gone_is_never_used_again(scene: Scene) -> None:
    # T-3 moves to Shop, where the same connection is the worker access too. The run in T-3 from
    # Website stays with the history but is of no use any more, even if it were not ended.
    run_id, token = start(scene.worker, "T-3")
    reported(scene.worker, token, "T-3", "progress", "Started in Website")
    end_run(scene, run_id)
    moved(scene, "T-3", scene.other_project)
    shop_access = bind(scene.owner, scene.other_project, scene.worker, "worker")
    scene.release("T-3", shop_access)
    deleted(scene, scene.project)
    with scene.client.app.state.sessionmaker() as db:
        run = db.get(Run, uuid.UUID(run_id))
        assert run is not None
        assert run.access_id is None
        run.ended_at = None
        db.commit()
    for tool, arguments in (
        ("projects_context", {"context": "T-3", "run_token": token}),
        ("projects_poll", {"run_token": token}),
        ("projects_report", {"run_token": token, "about": "T-3", "kind": "progress"}),
    ):
        result = scene.worker.call(tool, arguments)
        assert result.is_error, tool
        assert result.text == ENDED_WITH_THE_ACCESS, (tool, result.text)
    with scene.client.app.state.sessionmaker() as db:
        run = db.get(Run, uuid.UUID(run_id))
        assert run is not None
        assert run.ended_at is not None
    # The end of such a run is not found for people either; a new run in T-3 works through Shop.
    assert scene.owner.post(f"/api/projects/runs/{run_id}/end").status_code == 404
    new_run, new_token = start(scene.worker, "T-3")
    reported(scene.worker, new_token, "T-3", "progress", "Going on in Shop")
    runs = task_page(scene, "T-3")["runs"]
    assert [(r["id"], r["accessId"], r["active"]) for r in runs] == [
        (new_run, shop_access, True),
        (run_id, None, False),
    ]


def test_a_live_run_of_a_deleted_project_ends_and_keeps_its_reports(scene: Scene) -> None:
    # A mission run reports about T-1; T-1 then leaves the mission (the run is still live in M-1)
    # and the project. Deleting the project ends the run, which stays for its report.
    run_id, token = start(scene.worker, "M-1")
    reported(scene.worker, token, "T-1", "progress", "Headline drafted")
    let_plan(scene)
    called(scene.manager, "projects_assign", {"tasks": ["T-1"], "mission": "M-1", "remove": True})
    moved(scene, "T-1", scene.other_project)
    with scene.client.app.state.sessionmaker() as db:
        run = db.get(Run, uuid.UUID(run_id))
        assert run is not None
        assert run.ended_at is None
    deleted(scene, scene.project)
    with scene.client.app.state.sessionmaker() as db:
        run = db.get(Run, uuid.UUID(run_id))
        assert run is not None
        assert (run.access_id, run.mission_id, run.ended_at is not None) == (None, None, True)
    reports = [e for e in task_page(scene, "T-1")["history"] if e["type"] == "report"]
    assert [(e["text"], e["run"]["id"]) for e in reports] == [("Headline drafted", run_id)]
    # The worker key lost its only access with the project: it reaches nothing any more.
    assert scene.worker.call("projects_poll", {"run_token": token}).text == NO_ACCESS


def task_id_of(scene: Scene, ref: str) -> str:
    with scene.client.app.state.sessionmaker() as db:
        found = db.scalar(
            select(Task.id).where(
                Task.workspace_id == scene.workspace.id, Task.number == int(ref.split("-")[1])
            )
        )
        assert found is not None
        return str(found)
