"""The main session closes missions and tasks and opens them again with projects_set_state, through
the SDK client against a running server.

The scene: mission M-1 with T-1 and T-2, T-3 without a mission, T-4 in another project. The shared
connection is the worker access of the project (T-1, T-3, and M-1 released to it), a key of its own
the manager access. Only a manager access the owner lets close, of a key with the editor role,
closes; worker accesses and their runs never do, and nothing outside the project of the manager
access is found. Each rule has a call it allows next to the one it refuses."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy import select

from manypens.core.models import AgentAction
from manypens.projects.mcp_tools import (
    ANSWER_KEPT,
    CLOSE_EDITOR,
    CLOSE_NO_TASKS,
    CLOSE_OPEN_TASKS,
    CLOSE_SWITCH,
    CLOSE_TOOLS,
    CONTEXT_DONE,
    NO_ACCESS,
    OPEN_QUESTIONS_STAY,
    REOPEN_IN_CLOSED,
    USE_MANAGER,
)
from manypens.projects.models import (
    MANAGER_WAIT,
    Access,
    Mission,
    PlanChange,
    Question,
    Task,
)
from projects.agents import access_key, act_as
from projects.support import LiveClient, new_workspace
from projects.test_access import Scene, bind, ended_done, make_scene, read, start
from projects.test_answers import _asked_with_manager, called, let_answer, pass_time
from projects.test_answers import state as answer_state
from projects.test_planning import let_plan
from projects.test_reports import asked, mission_page, task_page
from projects.test_work_items import create_mission, create_project, create_task

TOOL = "projects_set_state"


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    return make_scene(live)


def let_close(scene: Scene, may_close: bool = True, access: str | None = None) -> dict[str, Any]:
    """The owner switches "may close" of the manager access (or of `access`) on or off."""
    response = scene.owner.patch(
        f"/api/projects/access/{access or scene.manager_access}", {"mayClose": may_close}
    )
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


def set_state(scene: Scene, context: str, state: str, agent: Any = None) -> dict[str, Any]:
    return called(agent or scene.manager, TOOL, {"context": context, "state": state})


def refused(scene: Scene, context: str, state: str, agent: Any = None) -> str:
    result = (agent or scene.manager).call(TOOL, {"context": context, "state": state})
    assert result.is_error, (context, state, result.text)
    return result.text


def states(scene: Scene) -> dict[str, str]:
    """The state of every mission and task of the workspace by its readable ID."""
    with scene.client.app.state.sessionmaker() as db:
        found = {
            f"M-{m.number}": m.state
            for m in db.scalars(select(Mission).where(Mission.workspace_id == scene.workspace.id))
        }
        found.update(
            {
                f"T-{t.number}": t.state
                for t in db.scalars(select(Task).where(Task.workspace_id == scene.workspace.id))
            }
        )
        return found


def plan_entries(history: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [(e["change"], e["about"]["ref"]) for e in history if e["type"] == "plan"]


def person_sets(scene: Scene, ref: str, state: str) -> None:
    if ref.startswith("M-"):
        path = f"/api/projects/missions/{scene.mission['id']}"
    else:
        path = f"/api/projects/tasks/{scene.tasks[ref]['id']}"
    response = scene.owner.patch(path, {"state": state})
    assert response.status_code == 200, response.text


# --- Rights ---------------------------------------------------------------------------------------


def test_a_manager_access_closes_only_once_the_owner_lets_it(scene: Scene) -> None:
    access = scene.overview()["accesses"]
    assert {a["id"]: a["mayClose"] for a in access} == {
        scene.worker_access: False,
        scene.manager_access: False,
    }
    before = states(scene)
    assert refused(scene, "T-3", "done") == CLOSE_SWITCH.format(tool=TOOL)
    # "May plan" and "may answer" do not let it close.
    let_plan(scene)
    response = scene.owner.patch(
        f"/api/projects/access/{scene.manager_access}", {"mayAnswer": True}
    )
    assert response.status_code == 200
    assert refused(scene, "T-3", "done") == CLOSE_SWITCH.format(tool=TOOL)
    assert states(scene) == before

    assert let_close(scene)["mayClose"] is True
    assert set_state(scene, "T-3", "done")["state"] == "done"
    assert states(scene)["T-3"] == "done"

    # Switched off again: refused from the next call on; what was closed stays.
    let_close(scene, False)
    assert refused(scene, "T-3", "open") == CLOSE_SWITCH.format(tool=TOOL)
    assert states(scene)["T-3"] == "done"
    # And it closes without "may plan" and "may answer" as well.
    let_plan(scene, False)
    scene.owner.patch(f"/api/projects/access/{scene.manager_access}", {"mayAnswer": False})
    let_close(scene)
    assert set_state(scene, "T-3", "open")["state"] == "open"


def test_a_viewer_key_cannot_close(scene: Scene) -> None:
    viewer = access_key(scene.owner, scene.workspace.id, "Reader", role="viewer")
    access = bind(scene.owner, scene.project, viewer, "manager")
    let_close(scene, access=access)
    before = states(scene)
    text = refused(scene, "T-3", "done", viewer)
    assert "viewer role" in text
    assert states(scene) == before
    overview = called(viewer, "projects_overview", {})
    assert overview["closing"] == {
        "allowed": False,
        "tools": list(CLOSE_TOOLS),
        "note": "Closing needs the editor role; this call works with the viewer role.",
    }
    # The editor key next to it closes.
    let_close(scene)
    set_state(scene, "T-3", "done")


def test_the_tool_checks_the_role_of_the_key_itself(scene: Scene) -> None:
    # The platform refuses a viewer key for the action of the call before the tool runs; the tool
    # checks the role again, should a call reach it with another action.
    from manypens.extensions import Denied, Role
    from manypens.projects.mcp_tools import ProjectsTools

    with scene.client.app.state.sessionmaker() as db:
        access = db.get(Access, uuid.UUID(scene.manager_access))
        assert access is not None
        access.may_close = True
        frame = ProjectsTools.__new__(ProjectsTools)
        key = {
            "id": uuid.UUID(scene.manager.key_id),
            "name": "Main session",
            "agent": {"id": access.agent_id, "name": "Main session"},
        }
        with pytest.raises(Denied) as denied:
            frame._closer({**key, "role": Role.VIEWER}, TOOL, access)
        assert denied.value.message == CLOSE_EDITOR.format(tool=TOOL)
        access.may_close = False
        with pytest.raises(Denied) as denied:
            frame._closer({**key, "role": Role.EDITOR}, TOOL, access)
        assert denied.value.message == CLOSE_SWITCH.format(tool=TOOL)
        access.may_close = True
        closer = frame._closer({**key, "role": Role.EDITOR}, TOOL, access)
        assert closer.label == "Main session"
        # A worker access is refused whatever its switch says.
        worker = db.get(Access, uuid.UUID(scene.worker_access))
        assert worker is not None
        worker.may_close = True
        with pytest.raises(Denied) as denied:
            frame._closer({**key, "role": Role.EDITOR}, TOOL, worker)
        assert denied.value.message == USE_MANAGER.format(tool=TOOL)


def test_worker_accesses_and_their_runs_never_close(scene: Scene) -> None:
    let_close(scene)
    _, token = start(scene.worker, "T-3")
    before = states(scene)
    assert refused(scene, "T-3", "done", scene.worker) == USE_MANAGER.format(tool=TOOL)
    # Not even with the switch set on the worker access: the owner cannot set it there, and the
    # tool refuses a worker access whatever its row says.
    response = scene.owner.patch(f"/api/projects/access/{scene.worker_access}", {"mayClose": True})
    assert response.status_code == 409
    assert response.json()["detail"] == {"code": "access_not_manager"}
    with scene.client.app.state.sessionmaker() as db:
        found = db.get(Access, uuid.UUID(scene.worker_access))
        assert found is not None
        found.may_close = True
        db.commit()
    for context in ("T-3", "M-1"):
        assert refused(scene, context, "done", scene.worker) == USE_MANAGER.format(tool=TOOL)
    assert states(scene) == before
    assert not read(scene.worker, "T-3", token).is_error


def test_a_key_without_access_cannot_close(scene: Scene) -> None:
    loose = act_as(scene.owner, access_key(scene.owner, scene.workspace.id, "Loose key"))
    assert refused(scene, "T-3", "done", loose) == NO_ACCESS


def test_nothing_outside_the_project_of_the_manager_access_is_found(scene: Scene) -> None:
    let_close(scene)
    before = states(scene)
    assert refused(scene, "T-4", "done") == "T-4 not found"
    assert refused(scene, "T-99", "done") == "T-99 not found"
    # The main session of another workspace, which may close there, does not reach this one.
    other = new_workspace(scene.client, "Elsewhere")
    elsewhere = create_project(other.owner, other.id)
    create_task(other.owner, elsewhere, "A task elsewhere")
    stranger = access_key(other.owner, other.id, "Main elsewhere")
    stranger_access = bind(other.owner, elsewhere, stranger, "manager")
    response = other.owner.patch(f"/api/projects/access/{stranger_access}", {"mayClose": True})
    assert response.status_code == 200
    assert refused(scene, "T-3", "done", stranger) == "T-3 not found"
    assert refused(scene, "M-1", "done", stranger) == "M-1 not found"
    assert states(scene) == before
    # The owner of the other workspace cannot let the manager here close.
    response = other.owner.patch(f"/api/projects/access/{scene.manager_access}", {"mayClose": True})
    assert response.status_code == 404


def test_only_open_and_done_are_states(scene: Scene) -> None:
    let_close(scene)
    before = states(scene)
    for state in ("closed", "", None, 1):
        result = scene.manager.call(TOOL, {"context": "T-3", "state": state})
        assert result.is_error, state
    assert states(scene) == before


# --- Rules ----------------------------------------------------------------------------------------


def test_closing_a_task_ends_its_releases_and_runs_as_a_person_closing_it(scene: Scene) -> None:
    let_close(scene)
    _, token = start(scene.worker, "T-3")
    closed = set_state(scene, "T-3", "done")
    assert (closed["id"], closed["state"], closed["changed"], closed["mission"]) == (
        "T-3",
        "done",
        True,
        None,
    )
    # The run learns that its context is done, and the release has ended.
    polled = called(scene.worker, "projects_poll", {"run_token": token})
    assert polled == {"context_done": True, "note": CONTEXT_DONE}
    assert read(scene.worker, "T-3", token).text == ended_done("T-3")
    released = [r for r in scene.overview()["releases"] if r["context"]["ref"] == "T-3"]
    assert [r["active"] for r in released] == [False]
    # Opened again, the release does not come back.
    set_state(scene, "T-3", "open")
    released = [r for r in scene.overview()["releases"] if r["context"]["ref"] == "T-3"]
    assert [(r["active"], r["revokedAt"] is not None) for r in released] == [(False, True)]


def test_closing_the_last_open_task_of_a_mission_ends_the_mission_runs(scene: Scene) -> None:
    let_close(scene)
    _, task_token = start(scene.worker, "T-1")
    _, mission_token = start(scene.worker, "M-1")
    set_state(scene, "T-1", "done")
    # T-2 is still open: the mission run works on.
    assert read(scene.worker, "T-1", task_token).text == ended_done("T-1")
    assert not read(scene.worker, "M-1", mission_token).is_error
    set_state(scene, "T-2", "done")
    assert read(scene.worker, "M-1", mission_token).text == ended_done("M-1")


def test_a_mission_is_closed_only_once_it_has_tasks_and_all_are_done(scene: Scene) -> None:
    let_close(scene)
    _, token = start(scene.worker, "M-1")
    assert refused(scene, "M-1", "done") == CLOSE_OPEN_TASKS.format(ref="M-1", tasks="T-1, T-2")
    set_state(scene, "T-1", "done")
    assert refused(scene, "M-1", "done") == CLOSE_OPEN_TASKS.format(ref="M-1", tasks="T-2")
    assert states(scene)["M-1"] == "open"
    person_sets(scene, "T-2", "done")
    closed = set_state(scene, "M-1", "done")
    assert (closed["state"], closed["changed"]) == ("done", True)
    assert "mission" not in closed
    assert read(scene.worker, "M-1", token).text == ended_done("M-1")

    # A mission without tasks: refused for the main session, while people may close it.
    empty = create_mission(scene.owner, scene.project, "Later")
    assert empty["ref"] == "M-2"
    assert refused(scene, "M-2", "done") == CLOSE_NO_TASKS.format(ref="M-2")
    assert states(scene)["M-2"] == "open"
    response = scene.owner.patch(f"/api/projects/missions/{empty['id']}", {"state": "done"})
    assert response.status_code == 200, response.text
    # Open again by the main session, it stays without tasks and open.
    assert set_state(scene, "M-2", "open")["state"] == "open"


def test_opening_a_mission_again_opens_none_of_its_tasks(scene: Scene) -> None:
    let_close(scene)
    for ref in ("T-1", "T-2", "M-1"):
        set_state(scene, ref, "done")
    # A task of the closed mission is not opened again.
    assert refused(scene, "T-1", "open") == REOPEN_IN_CLOSED.format(ref="T-1", mission="M-1")
    assert states(scene)["T-1"] == "done"
    opened = set_state(scene, "M-1", "open")
    assert (opened["state"], opened["changed"]) == ("open", True)
    found = states(scene)
    assert (found["M-1"], found["T-1"], found["T-2"]) == ("open", "done", "done")
    reopened = set_state(scene, "T-1", "open")
    assert (reopened["state"], reopened["mission"]) == ("open", "M-1")
    # The releases of the mission ended with its closing for good.
    released = [r for r in scene.overview()["releases"] if r["context"]["ref"] == "M-1"]
    assert [r["revokedAt"] is not None for r in released] == [True]


def test_a_state_it_has_already_changes_nothing(scene: Scene, monkeypatch: Any) -> None:
    let_close(scene)
    bus = scene.client.app.state.events
    seen: list[Any] = []
    monkeypatch.setattr(bus, "deliver", seen.append)
    assert set_state(scene, "T-3", "open")["changed"] is False
    assert set_state(scene, "T-3", "done")["changed"] is True
    again = set_state(scene, "T-3", "done")
    assert (again["state"], again["changed"]) == ("done", False)
    assert plan_entries(task_page(scene, "T-3")["history"]) == [
        ("released", "T-3"),
        ("task_closed", "T-3"),
    ]
    assert [e.data["change"] for e in seen if e.name == "projects.plan.changed"] == ["task_closed"]


# --- What it leaves behind ------------------------------------------------------------------------


def test_every_change_is_in_the_history_with_the_main_session(scene: Scene) -> None:
    let_close(scene)
    scene.owner.patch(f"/api/projects/access/{scene.manager_access}", {"mayAnswer": False})
    cursor = called(scene.manager, "projects_inbox")["cursor"]
    set_state(scene, "T-1", "done")
    set_state(scene, "T-2", "done")
    set_state(scene, "M-1", "done")
    set_state(scene, "M-1", "open")
    set_state(scene, "T-2", "open")
    history = mission_page(scene)["history"]
    changes = [e for e in history if e["type"] == "plan" and e["by"]["kind"] == "main_session"]
    assert [(e["change"], e["about"]["ref"]) for e in changes] == [
        ("task_closed", "T-1"),
        ("task_closed", "T-2"),
        ("mission_closed", "M-1"),
        ("mission_reopened", "M-1"),
        ("task_reopened", "T-2"),
    ]
    assert {e["by"]["label"] for e in changes} == {"Main session"}
    assert [e["mission"]["ref"] for e in changes] == ["M-1"] * 5

    # The pages name the main session as the one who set the state; a person afterwards replaces it.
    page = task_page(scene, "T-1")
    assert (page["state"], page["stateBy"], page["stateByMainSession"]) == (
        "done",
        None,
        {"kind": "main_session", "label": "Main session"},
    )
    assert mission_page(scene)["stateByMainSession"] == {
        "kind": "main_session",
        "label": "Main session",
    }
    person_sets(scene, "T-1", "open")
    page = task_page(scene, "T-1")
    assert page["stateByMainSession"] is None
    assert page["stateBy"]["id"] == str(scene.owner.id)
    person_sets(scene, "M-1", "done")
    page = mission_page(scene)
    assert (page["state"], page["stateByMainSession"]) == ("done", None)
    assert page["stateBy"]["id"] == str(scene.owner.id)

    # projects_read and projects_inbox show the changes as well.
    read_entries = called(scene.manager, "projects_read", {"context": "M-1"})["entries"]
    assert [e["change"] for e in read_entries if e["type"] == "plan" and "closed" in e["change"]][
        :3
    ] == ["task_closed", "task_closed", "mission_closed"]
    inbox = called(scene.manager, "projects_inbox", {"cursor": cursor})
    assert ("mission_reopened", "M-1") in [
        (e.get("change"), e["about"]) for e in inbox["entries"] if e["type"] == "plan"
    ]

    # Every call is in the action log with its context as the target.
    with scene.client.app.state.sessionmaker() as db:
        logged = db.scalars(
            select(AgentAction).where(AgentAction.action == TOOL).order_by(AgentAction.id)
        ).all()
        assert [(a.target_name, a.result) for a in logged] == [
            ("T-1 Write the start page", "ok"),
            ("T-2 Write the price page", "ok"),
            ("M-1 Launch", "ok"),
            ("M-1 Launch", "ok"),
            ("T-2 Write the price page", "ok"),
        ]
        stored = db.scalars(select(PlanChange).order_by(PlanChange.created_at)).all()
        assert [c.mission_number for c in stored if c.change == "mission_closed"] == [1]


def test_the_tasks_of_a_mission_page_name_who_set_their_state(scene: Scene) -> None:
    let_close(scene)
    set_state(scene, "T-1", "done")
    person_sets(scene, "T-2", "done")
    tasks = {t["ref"]: t for t in mission_page(scene)["tasks"]}
    assert (tasks["T-1"]["stateBy"], tasks["T-1"]["stateByMainSession"]) == (
        None,
        {"kind": "main_session", "label": "Main session"},
    )
    assert tasks["T-2"]["stateBy"] == {"id": str(scene.owner.id), "name": "owner"}
    assert tasks["T-2"]["stateByMainSession"] is None
    assert tasks["T-1"]["stateAt"] is not None
    assert tasks["T-2"]["stateAt"] is not None


def test_refused_calls_are_in_the_action_log(scene: Scene) -> None:
    assert refused(scene, "T-3", "done") == CLOSE_SWITCH.format(tool=TOOL)
    let_close(scene)
    refused(scene, "M-1", "done")
    with scene.client.app.state.sessionmaker() as db:
        found = db.scalars(
            select(AgentAction).where(AgentAction.action == TOOL).order_by(AgentAction.id)
        ).all()
    assert [(a.result, a.target_name) for a in found] == [
        ("denied", "T-3 Choose the colors"),
        ("invalid", "M-1 Launch"),
    ]


def test_events_name_the_changes(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    let_close(scene)
    bus = scene.client.app.state.events
    seen: list[Any] = []
    monkeypatch.setattr(bus, "deliver", seen.append)
    for ref, state in (("T-1", "done"), ("T-2", "done"), ("M-1", "done"), ("M-1", "open")):
        set_state(scene, ref, state)
    set_state(scene, "T-1", "open")
    found = [e.data for e in seen if e.name == "projects.plan.changed"]
    assert [(e["change"], e["context"]["name"]) for e in found] == [
        ("task_closed", "T-1 Write the start page"),
        ("task_closed", "T-2 Write the price page"),
        ("mission_closed", "M-1 Launch"),
        ("mission_reopened", "M-1 Launch"),
        ("task_reopened", "T-1 Write the start page"),
    ]
    assert found[0]["actor"] == {
        "kind": "agent",
        "id": scene.manager.agent_id,
        "name": "Main session",
    }


def test_the_overview_the_instructions_and_the_tool_name_the_switch(scene: Scene) -> None:
    instructions = scene.manager.instructions()
    assert TOOL in instructions
    assert '"may close"' in instructions
    description = scene.manager.tool_descriptions()[TOOL]
    assert '"may close"' in description
    assert "all of them are done" in description
    overview = called(scene.manager, "projects_overview", {})
    assert overview["closing"] == {
        "allowed": False,
        "tools": [TOOL],
        "note": 'This manager access may not close: the owner switches on "may close" for it on '
        "the page Agents of the project.",
    }
    let_close(scene)
    assert called(scene.manager, "projects_overview", {})["closing"]["allowed"] is True


# --- The switch in the dashboard ------------------------------------------------------------------


@pytest.mark.parametrize("role", ["editor", "viewer"])
def test_only_owners_switch_may_close(scene: Scene, role: str) -> None:
    person = scene.workspace.member(role)
    response = person.patch(f"/api/projects/access/{scene.manager_access}", {"mayClose": True})
    assert response.status_code == 403
    outsider = scene.workspace.outsider.patch(
        f"/api/projects/access/{scene.manager_access}", {"mayClose": True}
    )
    assert outsider.status_code == 404
    assert let_close(scene)["mayClose"] is True
    # The other switches stay as they are.
    found = let_close(scene, False)
    assert (found["mayClose"], found["mayPlan"], found["mayAnswer"]) == (False, False, False)
    assert scene.owner.delete(f"/api/projects/access/{scene.manager_access}").status_code == 200
    revoked = scene.owner.patch(f"/api/projects/access/{scene.manager_access}", {"mayClose": True})
    assert revoked.status_code == 409
    assert revoked.json()["detail"] == {"code": "access_revoked"}


# --- Open questions -------------------------------------------------------------------------------


def test_closing_with_an_open_question_names_it_and_keeps_it_with_the_main_session(
    scene: Scene,
) -> None:
    ref, _ = _asked_with_manager(scene)
    let_close(scene)
    closed = set_state(scene, "T-1", "done")
    assert closed["openQuestions"] == [ref]
    assert closed["note"] == OPEN_QUESTIONS_STAY.format(refs=ref)
    # Past the time with the main session, the question of the done task does not go to people.
    pass_time(scene, MANAGER_WAIT.total_seconds() / 60 + 1)
    assert answer_state(scene, ref) == "with_manager"
    page = task_page(scene, "T-1")
    [question] = [q for q in page["questions"] if q["ref"] == ref]
    assert (question["escalatesAt"], question["escalation"]) == (None, None)
    # The status of the task says so too: the question is with the main session, not with people.
    status = page["status"]
    assert (status["status"], status["openQuestions"], status["withManager"]) == (
        "with_manager",
        1,
        1,
    )
    count = scene.owner.get(f"/api/projects/workspaces/{scene.workspace.id}/open-questions")
    assert count.json() == {"count": 0}
    # It stays answerable; the answer says that no run picks it up.
    answered = called(scene.manager, "projects_answer", {"question": ref, "option": 0})
    assert answered["note"] == ANSWER_KEPT
    # A context without open questions is closed without them.
    assert "openQuestions" not in set_state(scene, "T-3", "done")


def test_a_question_that_went_to_people_when_asked_stays_with_them_after_closing(
    scene: Scene,
) -> None:
    # Asked while no main session could answer: it never was with the main session (as questions
    # asked before the main session could answer at all).
    _, token = start(scene.worker, "T-1")
    ref = asked(scene.worker, token, "T-1", "Which headline?", ["One", "Two"])
    with scene.client.app.state.sessionmaker() as db:
        question = db.scalars(select(Question).where(Question.number == int(ref[2:]))).one()
        question.with_manager_until = None
        question.escalated_at = None
        db.commit()
    assert answer_state(scene, ref) == "escalated"
    let_close(scene)
    set_state(scene, "T-1", "done")
    assert answer_state(scene, ref) == "escalated"
    count = scene.owner.get(f"/api/projects/workspaces/{scene.workspace.id}/open-questions")
    assert count.json() == {"count": 1}
    assert task_page(scene, "T-1")["status"]["withManager"] == 0
    # The main session neither has it in its inbox nor answers it.
    let_answer(scene)
    inbox = scene.manager.call("projects_inbox", {})
    assert inbox.data is not None
    assert inbox.data["questions"] == []


def test_an_open_question_of_a_reopened_task_goes_to_people_again(scene: Scene) -> None:
    ref, _ = _asked_with_manager(scene)
    let_close(scene)
    set_state(scene, "T-1", "done")
    pass_time(scene, MANAGER_WAIT.total_seconds() / 60 + 1)
    assert answer_state(scene, ref) == "with_manager"
    set_state(scene, "T-1", "open")
    assert answer_state(scene, ref) == "escalated"
