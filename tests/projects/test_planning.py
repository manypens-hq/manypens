"""The main session plans a project through the SDK client against a running server: it creates
missions and tasks and changes their titles and descriptions, moves tasks into a mission and out of
it, and releases contexts to the worker access of the project, also with the start prompt, or
withdraws those releases.

The scene: mission M-1 with T-1 and T-2, T-3 without a mission, T-4 in another project. The shared
connection is the worker access of the project (T-1, T-3, and M-1 released to it), a key of its own
the manager access. Only a manager access the owner lets plan, of a key with the editor role,
plans; worker accesses and their runs never do, and nothing outside the project of the manager
access is found. Each rule has a call it allows next to the one it refuses."""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select

from manypens.core.models import AgentAction
from manypens.projects.access import CONTEXT_NOT_RELEASED
from manypens.projects.mcp_tools import (
    ANSWER_TOOLS,
    CLOSE_TOOLS,
    KEEP_OUT_OF_TEXT,
    NO_ACCESS,
    PLAN_EDITOR,
    PLAN_SWITCH,
    PLAN_TOOLS,
    USE_MANAGER,
)
from manypens.projects.models import Access, Message, Mission, PlanChange, Release, Task
from projects.agents import Agent, Result, access_key, act_as, connection
from projects.support import LiveClient, new_workspace
from projects.test_access import Scene, bind, ended_done, ended_unreleased, make_scene, read, start
from projects.test_work_items import create_project, create_task


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    return make_scene(live)


def let_plan(scene: Scene, may_plan: bool = True, access: str | None = None) -> dict[str, Any]:
    """The owner switches "may plan" of the manager access (or of `access`) on or off."""
    response = scene.owner.patch(
        f"/api/projects/access/{access or scene.manager_access}", {"mayPlan": may_plan}
    )
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


def planned(agent: Agent, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    result = agent.call(tool, arguments)
    assert not result.is_error, (tool, result.text)
    assert result.data is not None
    return result.data


# One call of each planning tool, as the main session makes it in the scene.
CALLS: tuple[tuple[str, dict[str, Any]], ...] = (
    ("projects_create_mission", {"title": "Shop", "description": "Sell the prints."}),
    ("projects_create_task", {"title": "Price the prints", "mission": "M-1"}),
    ("projects_update_mission", {"mission": "M-1", "title": "Launch soon"}),
    ("projects_update_task", {"task": "T-1", "description": "With the new photos."}),
    ("projects_assign", {"tasks": ["T-3"], "mission": "M-1"}),
    ("projects_start_prompt", {"context": "T-2"}),
    ("projects_release", {"context": "T-2"}),
    ("projects_withdraw", {"context": "T-3"}),
)


def plan_state(scene: Scene) -> tuple[Any, ...]:
    """What planning changes: missions with their texts, tasks with their mission and texts,
    releases, and recorded changes."""
    workspace = scene.workspace.id
    with scene.client.app.state.sessionmaker() as db:
        return (
            sorted(
                (m.number, m.title, m.goal)
                for m in db.scalars(select(Mission).where(Mission.workspace_id == workspace))
            ),
            sorted(
                (t.number, str(t.mission_id), t.title, t.description, t.state)
                for t in db.scalars(select(Task).where(Task.workspace_id == workspace))
            ),
            sorted(
                (str(r.mission_id or r.task_id), r.revoked_at is None)
                for r in db.scalars(select(Release).where(Release.workspace_id == workspace))
            ),
            db.scalar(
                select(func.count())
                .select_from(PlanChange)
                .where(PlanChange.workspace_id == workspace)
            ),
        )


def task_page(scene: Scene, task_id: str) -> dict[str, Any]:
    response = scene.owner.get(f"/api/projects/tasks/{task_id}")
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


def mission_page(scene: Scene, mission_id: str) -> dict[str, Any]:
    response = scene.owner.get(f"/api/projects/missions/{mission_id}")
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


def item_id(scene: Scene, ref: str) -> str:
    """The ID of a mission or a task of the workspace by its readable ID."""
    kind, number = ref.split("-")
    model = Mission if kind == "M" else Task
    with scene.client.app.state.sessionmaker() as db:
        found = db.scalar(
            select(model.id).where(
                model.workspace_id == scene.workspace.id, model.number == int(number)
            )
        )
        assert found is not None, ref
        return str(found)


# --- The main session plans -----------------------------------------------------------------------


def test_the_main_session_plans_a_mission_that_a_worker_run_starts_in(scene: Scene) -> None:
    let_plan(scene)
    mission = planned(
        scene.manager,
        "projects_create_mission",
        {"title": "Shop", "description": "Sell the *prints*."},
    )
    assert mission["id"] == "M-2"
    assert mission["title"] == "Shop"
    assert mission["description"] == "Sell the *prints*."
    first = planned(
        scene.manager,
        "projects_create_task",
        {"title": "Price the prints", "description": "Per size.", "mission": "M-2"},
    )
    second = planned(scene.manager, "projects_create_task", {"title": "Pack the prints"})
    assert (first["id"], first["mission"], first["state"]) == ("T-5", "M-2", "open")
    assert (second["id"], second["mission"]) == ("T-6", None)
    assigned = planned(scene.manager, "projects_assign", {"tasks": ["T-6"], "mission": "M-2"})
    assert assigned["assigned"] == ["T-6"]
    assert assigned["tasks"] == [{"id": "T-6", "mission": "M-2"}]

    # An existing task joins the mission and leaves it again: it keeps its number and its page.
    t3 = scene.tasks["T-3"]["id"]
    joined = planned(scene.manager, "projects_assign", {"tasks": ["T-3"], "mission": "M-2"})
    assert joined["tasks"] == [{"id": "T-3", "mission": "M-2"}]
    assert task_page(scene, t3)["mission"]["ref"] == "M-2"
    left = planned(
        scene.manager, "projects_assign", {"tasks": ["T-3"], "mission": "M-2", "remove": True}
    )
    assert left["removed"] == ["T-3"]
    assert left["tasks"] == [{"id": "T-3", "mission": None}]
    page = task_page(scene, t3)
    assert (page["ref"], page["id"], page["mission"]) == ("T-3", t3, None)

    # Released to the only worker access of the project: a worker run starts in it and reaches
    # the tasks of the mission.
    released = planned(scene.manager, "projects_release", {"context": "M-2"})
    assert released["context"] == "M-2"
    assert released["created"] is True
    assert released["access"] == {
        "id": scene.worker_access,
        "label": "Coding agent",
        "agent": scene.worker.handle,
    }
    again = planned(scene.manager, "projects_release", {"context": "M-2"})
    assert (again["created"], again["release_id"]) == (False, released["release_id"])
    _, token = start(scene.worker, "M-2")
    found = read(scene.worker, "M-2", token)
    assert found.data is not None, found.text
    assert [t["id"] for t in found.data["tasks"]] == ["T-5", "T-6"]
    assert not read(scene.worker, "T-5", token).is_error

    # Withdrawn: the run ends, as when the owner revokes the release, and no run starts there.
    withdrawn = planned(scene.manager, "projects_withdraw", {"context": "M-2"})
    assert withdrawn["release_id"] == released["release_id"]
    # Ended at once, as the dashboard shows it before the run calls again.
    [run] = [r for r in scene.overview()["runs"] if r["context"]["ref"] == "M-2"]
    assert run["endedAt"] is not None
    assert run["active"] is False
    assert read(scene.worker, "M-2", token).text == ended_unreleased("M-2")
    refused = scene.worker.call("projects_start", {"context": "M-2"})
    assert refused.text == CONTEXT_NOT_RELEASED.format(ref="M-2")
    gone = scene.manager.call("projects_withdraw", {"context": "M-2"})
    assert gone.is_error
    assert gone.text == "M-2 has no active release to this worker access"


LOCALES = Path(__file__).parents[2] / "web" / "projects" / "locales"


def locale_text(language: str, key: str) -> str:
    """The text `key` of the interface in `language`, read from its locale."""
    for line in (LOCALES / f"{language}.ts").read_text(encoding="utf-8").splitlines():
        found = re.fullmatch(rf'\s*"{re.escape(key)}": (".*"),', line)
        if found:
            text: str = json.loads(found[1])
            return text
    raise AssertionError((language, key))


def general_part(language: str, ref: str, agent: str | None) -> str:
    """The general part of the start prompt, from its locale: the ID in backticks in place of
    {ref}, and the handle of the agent in backticks in place of {agent} (without one, the text
    that names the worker agent of the project)."""
    named = f"`{agent}`" if agent else locale_text(language, "prompt.someAgent")
    return (
        locale_text(language, "prompt.text").replace("{ref}", f"`{ref}`").replace("{agent}", named)
    )


def dashboard_prompt(scene: Scene, language: str, ref: str) -> str:
    """The start prompt the button of the dashboard copies: the server gives it to the page."""
    kind = "missions" if ref.startswith("M-") else "tasks"
    response = scene.owner.get(
        f"/api/projects/{kind}/{item_id(scene, ref)}/start-prompt?language={language}"
    )
    assert response.status_code == 200, response.text
    found: str = response.json()["prompt"]
    return found


def test_the_main_session_changes_titles_and_descriptions(scene: Scene) -> None:
    let_plan(scene)
    mission = planned(
        scene.manager,
        "projects_update_mission",
        {"mission": "M-1", "title": "Launch the site", "description": "Live by *Friday*."},
    )
    assert mission == {
        "id": "M-1",
        "title": "Launch the site",
        "description": "Live by *Friday*.",
        "worker_notes": "",
        "branch": None,
        "pr": None,
        "state": "open",
        "changed": True,
    }
    page = mission_page(scene, scene.mission["id"])
    assert (page["title"], page["goal"]) == ("Launch the site", "Live by *Friday*.")
    # What is not given stays; the task keeps its number, mission, and state.
    task = planned(scene.manager, "projects_update_task", {"task": "T-1", "title": "Write it"})
    assert (task["id"], task["title"], task["mission"], task["state"], task["changed"]) == (
        "T-1",
        "Write it",
        "M-1",
        "open",
        True,
    )
    t1 = task_page(scene, scene.tasks["T-1"]["id"])
    assert (t1["ref"], t1["title"], t1["description"]) == ("T-1", "Write it", "")
    cleared = planned(
        scene.manager, "projects_update_mission", {"mission": "M-1", "description": ""}
    )
    assert (cleared["title"], cleared["description"]) == ("Launch the site", "")
    # The same text again changes nothing and leaves no entry.
    again = planned(scene.manager, "projects_update_task", {"task": "T-1", "title": "Write it"})
    assert again["changed"] is False
    # A task that is done keeps its state, as when people change its text in the dashboard.
    scene.owner.patch(f"/api/projects/tasks/{scene.tasks['T-2']['id']}", {"state": "done"})
    done = planned(scene.manager, "projects_update_task", {"task": "T-2", "description": "Done."})
    assert (done["state"], done["changed"]) == ("done", True)

    # The history names the main session for each change, the action log the item.
    t1 = task_page(scene, scene.tasks["T-1"]["id"])
    plan = [e for e in t1["history"] if e["type"] == "plan"]
    # The release of T-1 by the owner comes before, by that person.
    assert [(e["change"], e["about"]["ref"], e["by"]) for e in plan] == [
        ("released", "T-1", {"kind": "person", "name": "owner"}),
        ("task_changed", "T-1", {"kind": "main_session", "label": "Main session"}),
    ]
    page = mission_page(scene, scene.mission["id"])
    assert [(e["change"], e["about"]["ref"]) for e in page["history"] if e["type"] == "plan"] == [
        ("released", "T-1"),
        ("released", "M-1"),
        ("mission_changed", "M-1"),
        ("task_changed", "T-1"),
        ("mission_changed", "M-1"),
        ("task_changed", "T-2"),
    ]
    with scene.client.app.state.sessionmaker() as db:
        logged = [
            (a.action, a.target_name)
            for a in db.scalars(
                select(AgentAction)
                .where(AgentAction.action.in_(("projects_update_mission", "projects_update_task")))
                .order_by(AgentAction.created_at)
            )
        ]
    assert logged[:2] == [
        ("projects_update_mission", "M-1 Launch the site"),
        ("projects_update_task", "T-1 Write it"),
    ]


def test_the_start_prompt_is_the_one_of_the_dashboard_and_releases_the_context(
    scene: Scene,
) -> None:
    let_plan(scene)
    planned(scene.manager, "projects_create_mission", {"title": "Shop"})
    planned(scene.manager, "projects_create_task", {"title": "Price", "mission": "M-2"})
    given = planned(scene.manager, "projects_start_prompt", {"context": "M-2"})
    assert given["prompt"] == dashboard_prompt(scene, "en", "M-2")
    assert given["prompt"] == "\n\n".join(
        [
            general_part("en", "M-2", scene.worker.handle),
            "**Assignment \u2013 M-2: Shop**",
            "Open tasks of the mission:\n- T-5 Price",
        ]
    )
    assert (given["context"], given["created"], given["language"]) == ("M-2", True, "en")
    assert given["access"] == {
        "id": scene.worker_access,
        "label": "Coding agent",
        "agent": scene.worker.handle,
    }
    # A worker session started with it opens a run in the context.
    run_id, token = start(scene.worker, "M-2")
    assert not read(scene.worker, "M-2", token).is_error
    # Again, in German: the same release, the German text of the dashboard.
    german = planned(scene.manager, "projects_start_prompt", {"context": "M-2", "language": "de"})
    assert german["prompt"] == dashboard_prompt(scene, "de", "M-2")
    assert (german["created"], german["release_id"]) == (False, given["release_id"])
    # No key and no token in the text, nor in what the call answers.
    for text in (json.dumps(given), json.dumps(german)):
        for secret in (scene.manager.key, scene.worker.key, token, run_id):
            assert secret not in text
    # Released by the main session, as with projects_release; withdrawn the same way.
    page = mission_page(scene, item_id(scene, "M-2"))
    assert [e["change"] for e in page["history"] if e["type"] == "plan"] == [
        "mission_created",
        "task_created",
        "released",
    ]
    planned(scene.manager, "projects_withdraw", {"context": "M-2"})
    assert read(scene.worker, "M-2", token).text == ended_unreleased("M-2")
    # A task without a mission, for the only worker access.
    task = planned(scene.manager, "projects_start_prompt", {"context": "T-3"})
    assert task["prompt"] == dashboard_prompt(scene, "en", "T-3")


def test_every_change_names_the_main_session_as_its_author(scene: Scene) -> None:
    let_plan(scene)
    planned(scene.manager, "projects_create_mission", {"title": "Shop"})
    planned(scene.manager, "projects_create_task", {"title": "Price", "mission": "M-2"})
    planned(scene.manager, "projects_assign", {"tasks": ["T-2"], "mission": "M-2"})
    planned(scene.manager, "projects_assign", {"tasks": ["T-2"], "mission": "M-2", "remove": True})
    planned(scene.manager, "projects_release", {"context": "M-2"})
    planned(scene.manager, "projects_withdraw", {"context": "M-2"})

    # The pages of the dashboard: who created the mission and the task, who released.
    shop = mission_page(scene, item_id(scene, "M-2"))
    main = {"kind": "main_session", "label": "Main session"}
    assert shop["createdBy"] == main
    assert task_page(scene, item_id(scene, "T-5"))["createdBy"] == main
    by_person = task_page(scene, scene.tasks["T-1"]["id"])["createdBy"]
    assert by_person == {"kind": "person", "name": "owner"}
    releases = {r["context"]["ref"]: r for r in scene.overview()["releases"]}
    assert releases["M-2"]["createdBy"] == main
    assert releases["M-2"]["revokedBy"] == main
    assert releases["M-2"]["active"] is False
    assert releases["T-1"]["createdBy"] == {"kind": "person", "name": "owner"}
    assert releases["T-1"]["revokedBy"] is None

    # The history of the mission and of the task, oldest first, with the main session.
    changes = [(e["change"], e["about"]["ref"]) for e in shop["history"] if e["type"] == "plan"]
    assert changes == [
        ("mission_created", "M-2"),
        ("task_created", "T-5"),
        ("task_assigned", "T-2"),
        ("task_removed", "T-2"),
        ("released", "M-2"),
        ("withdrawn", "M-2"),
    ]
    assert {e["by"]["kind"] for e in shop["history"] if e["type"] == "plan"} == {"main_session"}
    moved = [e for e in shop["history"] if e["type"] == "plan" and e["change"] == "task_assigned"]
    assert moved[0]["mission"]["ref"] == "M-2"
    assert moved[0]["fromMission"]["ref"] == "M-1"
    released = [e for e in shop["history"] if e["type"] == "plan" and e["change"] == "released"]
    assert released[0]["worker"] == {"id": scene.worker_access, "label": "Coding agent"}
    # The mission the task left shows the move too, and so does the task itself.
    # Launch also keeps the releases of T-1 and of itself by the owner.
    launch = mission_page(scene, scene.mission["id"])
    assert [(e["change"], e["by"]["kind"]) for e in launch["history"] if e["type"] == "plan"] == [
        ("released", "person"),
        ("released", "person"),
        ("task_assigned", "main_session"),
    ]
    t2 = task_page(scene, scene.tasks["T-2"]["id"])
    assert [e["change"] for e in t2["history"] if e["type"] == "plan"] == [
        "task_assigned",
        "task_removed",
    ]

    # The main session reads them in the history as well.
    read_back = planned(scene.manager, "projects_read", {"context": "M-2"})
    entries = [e for e in read_back["entries"] if e["type"] == "plan"]
    assert [e["change"] for e in entries] == [c for c, _ in changes]
    assert entries[2]["mission"] == "M-2"
    assert entries[2]["fromMission"] == "M-1"
    assert entries[0]["by"] == {"kind": "main_session", "label": "Main session"}

    # The action log: every call with its target, by the key of the main session.
    with scene.client.app.state.sessionmaker() as db:
        logged = [
            (a.action, a.target_name, a.result)
            for a in db.scalars(
                select(AgentAction)
                .where(AgentAction.action.in_(PLAN_TOOLS))
                .order_by(AgentAction.created_at, AgentAction.id)
            )
        ]
        keys = {
            str(a.key_id)
            for a in db.scalars(select(AgentAction).where(AgentAction.action.in_(PLAN_TOOLS)))
        }
    assert logged == [
        ("projects_create_mission", "M-2 Shop", "ok"),
        ("projects_create_task", "T-5 Price", "ok"),
        ("projects_assign", "M-2 Shop", "ok"),
        ("projects_assign", "M-2 Shop", "ok"),
        ("projects_release", "M-2 Shop", "ok"),
        ("projects_withdraw", "M-2 Shop", "ok"),
    ]
    assert keys == {scene.manager.key_id}


def test_the_label_of_the_manager_access_names_the_main_session(scene: Scene) -> None:
    planner = act_as(
        scene.owner, access_key(scene.owner, scene.workspace.id, "Planner key"), "Planner"
    )
    response = scene.owner.post(
        f"/api/projects/{scene.other_project}/access",
        {"agentId": planner.agent_id, "role": "manager"},
    )
    assert response.status_code == 201, response.text
    access = response.json()["id"]
    let_plan(scene, access=access)
    created = planned(planner, "projects_create_task", {"title": "Count the frames"})
    page = task_page(scene, item_id(scene, created["id"]))
    assert page["createdBy"] == {"kind": "main_session", "label": "Planner"}
    assert page["history"][0]["by"] == {"kind": "main_session", "label": "Planner"}
    assert page["project"]["id"] == scene.other_project


def test_assigning_is_all_or_nothing(scene: Scene) -> None:
    let_plan(scene)
    before = plan_state(scene)
    for arguments, message in (
        ({"tasks": ["T-3", "T-4"], "mission": "M-1"}, "T-4 not found"),
        ({"tasks": ["T-3", "T-99"], "mission": "M-1"}, "T-99 not found"),
        ({"tasks": ["T-3"], "mission": "M-9"}, "M-9 not found"),
        (
            {"tasks": ["T-1", "T-3"], "mission": "M-1", "remove": True},
            "T-3 is not in M-1: only tasks of the mission are taken out of it",
        ),
    ):
        refused = scene.manager.call("projects_assign", arguments)
        assert refused.is_error
        assert refused.text == message
    assert plan_state(scene) == before
    # A task in the mission already stays as it is; only the others move.
    moved = planned(scene.manager, "projects_assign", {"tasks": ["T-1", "T-3"], "mission": "M-1"})
    assert moved["assigned"] == ["T-3"]


def test_releasing_names_the_worker_access_when_there_are_several(scene: Scene) -> None:
    let_plan(scene)
    other = connection(scene.client, scene.workspace.editor, scene.workspace.id, "editor")
    second = bind(scene.owner, scene.project, other, "worker")
    refused = scene.manager.call("projects_release", {"context": "T-2"})
    assert refused.is_error
    assert scene.worker_access in refused.text
    assert second in refused.text
    released = planned(scene.manager, "projects_release", {"context": "T-2", "access": second})
    assert released["access"]["id"] == second
    start(other, "T-2")
    assert scene.worker.call("projects_start", {"context": "T-2"}).text == "T-2 not found"
    # The overview names the worker accesses to choose from.
    overview = planned(scene.manager, "projects_overview", {})
    assert [a["id"] for a in overview["workerAccesses"]] == [scene.worker_access, second]
    unknown = scene.manager.call(
        "projects_release", {"context": "T-2", "access": str(uuid.uuid4())}
    )
    assert unknown.text == "Worker access not found"


# --- Rules: who plans -----------------------------------------------------------------------------


def test_a_manager_access_plans_only_once_the_owner_lets_it(scene: Scene) -> None:
    accesses = {a["id"]: a for a in scene.overview()["accesses"]}
    assert accesses[scene.manager_access]["mayPlan"] is False
    before = plan_state(scene)
    for tool, arguments in CALLS:
        refused = scene.manager.call(tool, arguments)
        assert refused.is_error, tool
        assert refused.text == PLAN_SWITCH.format(tool=tool)
    assert plan_state(scene) == before
    overview = planned(scene.manager, "projects_overview", {})
    assert overview["planning"]["allowed"] is False

    let_plan(scene)
    for tool, arguments in CALLS:
        planned(scene.manager, tool, arguments)
    assert planned(scene.manager, "projects_overview", {})["planning"]["allowed"] is True

    # Switched off again: refused from the next call on; what was planned stays.
    let_plan(scene, False)
    after = plan_state(scene)
    for tool, arguments in CALLS:
        assert scene.manager.call(tool, arguments).text == PLAN_SWITCH.format(tool=tool)
    assert plan_state(scene) == after


def test_a_viewer_key_cannot_plan(scene: Scene) -> None:
    viewer = access_key(scene.owner, scene.workspace.id, "Reader", role="viewer")
    access = bind(scene.owner, scene.project, viewer, "manager")
    let_plan(scene, access=access)
    before = plan_state(scene)
    for tool, arguments in CALLS:
        refused = viewer.call(tool, arguments)
        assert refused.is_error, tool
        assert "viewer role" in refused.text
    assert plan_state(scene) == before
    # It still reads, and the overview tells it why it cannot plan.
    overview = planned(viewer, "projects_overview", {})
    assert overview["planning"]["allowed"] is False
    assert overview["planning"]["note"] == (
        "Planning needs the editor role; this call works with the viewer role."
    )
    # The editor key next to it plans.
    let_plan(scene)
    planned(scene.manager, "projects_create_task", {"title": "Allowed"})


def test_worker_accesses_and_their_runs_never_plan(scene: Scene) -> None:
    let_plan(scene)
    _, token = start(scene.worker, "M-1")
    before = plan_state(scene)
    for tool, arguments in CALLS:
        refused = scene.worker.call(tool, arguments)
        assert refused.is_error, tool
        assert refused.text == USE_MANAGER.format(tool=tool)
    assert plan_state(scene) == before
    assert not read(scene.worker, "M-1", token).is_error
    # Not even with the switch set on the worker access: the owner cannot set it there, and the
    # tools refuse a worker access whatever its row says.
    response = scene.owner.patch(f"/api/projects/access/{scene.worker_access}", {"mayPlan": True})
    assert response.status_code == 409
    assert response.json()["detail"] == {"code": "access_not_manager"}
    with scene.client.app.state.sessionmaker() as db:
        found = db.get(Access, uuid.UUID(scene.worker_access))
        assert found is not None
        found.may_plan = True
        db.commit()
    for tool, arguments in CALLS:
        assert scene.worker.call(tool, arguments).text == USE_MANAGER.format(tool=tool)
    assert plan_state(scene) == before


def test_a_key_without_access_cannot_plan(scene: Scene) -> None:
    loose = act_as(scene.owner, access_key(scene.owner, scene.workspace.id, "Loose key"))
    for tool, arguments in CALLS:
        refused = loose.call(tool, arguments)
        assert refused.is_error, tool
        assert refused.text == NO_ACCESS


# --- Rules: what is planned -----------------------------------------------------------------------


def test_nothing_outside_the_project_of_the_manager_access_is_found(scene: Scene) -> None:
    let_plan(scene)
    before = plan_state(scene)
    for tool, arguments, message in (
        ("projects_assign", {"tasks": ["T-4"], "mission": "M-1"}, "T-4 not found"),
        ("projects_release", {"context": "T-4"}, "T-4 not found"),
        ("projects_start_prompt", {"context": "T-4"}, "T-4 not found"),
        ("projects_update_task", {"task": "T-4", "title": "x"}, "T-4 not found"),
        ("projects_withdraw", {"context": "T-4"}, "T-4 not found"),
        ("projects_create_mission", {"title": "x", "project": scene.other_project}, None),
        ("projects_create_task", {"title": "x", "project": scene.other_project}, None),
        (
            "projects_create_task",
            {"title": "x", "mission": "M-1", "project": scene.other_project},
            "M-1 not found",
        ),
    ):
        refused = scene.manager.call(tool, arguments)
        assert refused.is_error, tool
        assert refused.text == (message or "Project not found"), (tool, refused.text)

    # Another workspace with a task T-1 of its own: its main session, which may plan there, does
    # not reach the missions and tasks of this one.
    other = new_workspace(scene.client, "Elsewhere")
    elsewhere = create_project(other.owner, other.id)
    create_task(other.owner, elsewhere, "A task elsewhere")
    stranger = access_key(other.owner, other.id, "Main elsewhere")
    stranger_access = bind(other.owner, elsewhere, stranger, "manager")
    response = other.owner.patch(f"/api/projects/access/{stranger_access}", {"mayPlan": True})
    assert response.status_code == 200
    for tool, arguments in (
        ("projects_assign", {"tasks": ["T-3"], "mission": "M-1"}),
        ("projects_release", {"context": "M-1"}),
        ("projects_start_prompt", {"context": "M-1"}),
        ("projects_update_mission", {"mission": "M-1", "title": "x"}),
        ("projects_update_task", {"task": "T-3", "title": "x"}),
        ("projects_withdraw", {"context": "T-3"}),
        ("projects_create_task", {"title": "x", "mission": "M-1"}),
    ):
        refused = stranger.call(tool, arguments)
        assert refused.is_error, tool
        assert refused.text.endswith("not found"), (tool, refused.text)
    assert plan_state(scene) == before
    # The owner of the other workspace cannot let the manager here plan.
    response = other.owner.patch(f"/api/projects/access/{scene.manager_access}", {"mayPlan": True})
    assert response.status_code == 404


def test_no_release_to_a_manager_access_nor_of_a_context_that_is_done(scene: Scene) -> None:
    let_plan(scene)
    to_manager = scene.manager.call(
        "projects_release", {"context": "T-2", "access": scene.manager_access}
    )
    assert to_manager.is_error
    assert to_manager.text == "access names a manager access: contexts are released to workers"
    done = scene.owner.patch(f"/api/projects/tasks/{scene.tasks['T-2']['id']}", {"state": "done"})
    assert done.status_code == 200
    for tool in ("projects_release", "projects_start_prompt"):
        refused = scene.manager.call(tool, {"context": "T-2"})
        assert refused.is_error
        assert refused.text == "T-2 is done: a context that is done is not released"
    to_manager = scene.manager.call(
        "projects_start_prompt", {"context": "T-3", "access": scene.manager_access}
    )
    assert to_manager.text == "access names a manager access: contexts are released to workers"
    # A mission whose tasks are all done is done as well.
    scene.owner.patch(f"/api/projects/tasks/{scene.tasks['T-1']['id']}", {"state": "done"})
    refused = scene.manager.call("projects_release", {"context": "M-1"})
    assert refused.text == "M-1 is done: a context that is done is not released"
    # An open task is released.
    planned(scene.manager, "projects_release", {"context": "T-3"})
    with scene.client.app.state.sessionmaker() as db:
        assert (
            db.scalar(
                select(func.count())
                .select_from(Release)
                .where(Release.access_id == uuid.UUID(scene.manager_access))
            )
            == 0
        )


def test_moving_the_last_open_task_ends_the_release_of_its_mission(scene: Scene) -> None:
    # As when people move it: the mission is done once only done tasks are left in it.
    let_plan(scene)
    scene.owner.patch(f"/api/projects/tasks/{scene.tasks['T-1']['id']}", {"state": "done"})
    _, token = start(scene.worker, "M-1")
    planned(scene.manager, "projects_assign", {"tasks": ["T-2"], "mission": "M-1", "remove": True})
    assert read(scene.worker, "M-1", token).text == ended_done("M-1")


def test_planning_deletes_nothing_and_leaves_states_to_the_close_tool(scene: Scene) -> None:
    # The tools of Projects: none deletes; only the two update tools change texts, and only the
    # close tool sets a state.
    tools = {t for t in scene.manager.tools() if t.startswith("projects_")}
    assert tools == {
        "projects_start",
        "projects_context",
        "projects_report",
        "projects_ask",
        "projects_focus",
        "projects_poll",
        "projects_ack",
        "projects_get",
        "projects_overview",
        "projects_read",
        "projects_send",
        *PLAN_TOOLS,
        *ANSWER_TOOLS,
        *CLOSE_TOOLS,
    }
    let_plan(scene)
    # A state or an ID given to create is no argument of the tool: the call is refused and changes
    # nothing, and T-1 stays as it is.
    before = plan_state(scene)
    created = scene.manager.call(
        "projects_create_task", {"title": "Open", "state": "done", "id": "T-1"}
    )
    assert created.is_error
    assert created.text == (
        "Invalid arguments for projects_create_task, nothing changed: state is not an argument of "
        "this tool; id is not an argument of this tool. The arguments of projects_create_task "
        "are: description, mission, project, title, and agent_token."
    )
    assert task_page(scene, scene.tasks["T-1"]["id"])["title"] == "Write the start page"
    # Updating a task changes its texts only: a state or a mission given is refused.
    updated = scene.manager.call(
        "projects_update_task",
        {"task": "T-3", "title": "Renamed", "state": "done", "mission": "M-1"},
    )
    assert updated.is_error
    assert updated.text == (
        "Invalid arguments for projects_update_task, nothing changed: state is not an argument of "
        "this tool; mission is not an argument of this tool. The arguments of "
        "projects_update_task are: branch, description, pr, task, title, worker_notes, and "
        "agent_token."
    )
    assert plan_state(scene) == before
    page = task_page(scene, scene.tasks["T-3"]["id"])
    assert (page["title"], page["state"], page["mission"]) == ("Choose the colors", "open", None)


def test_texts_are_checked_and_hold_no_run_token(scene: Scene) -> None:
    let_plan(scene)
    _, token = start(scene.worker, "T-1")
    before = plan_state(scene)
    for tool, arguments, message in (
        ("projects_create_mission", {"title": f"A {token}"}, KEEP_OUT_OF_TEXT.format(name="title")),
        (
            "projects_create_task",
            {"title": "A", "description": f"see {token}"},
            KEEP_OUT_OF_TEXT.format(name="description"),
        ),
        ("projects_create_mission", {"title": ""}, "title must be 1 to 200 characters long"),
        ("projects_create_mission", {"title": "x" * 201}, "title must be 1 to 200 characters long"),
        (
            "projects_create_task",
            {"title": "a\nb"},
            "title must be one line without control characters",
        ),
        ("projects_create_task", {"title": 5}, "title must be a text"),
        (
            "projects_create_task",
            {"title": "A", "description": "x" * 20_001},
            "description must be at most 20000 characters long",
        ),
        (
            "projects_create_mission",
            {"title": "A", "description": "x" * 4_001},
            "description must be at most 4000 characters long",
        ),
        (
            "projects_create_task",
            {"title": "A", "mission": "T-1"},
            "mission must be the ID of a mission (M-<n>)",
        ),
        ("projects_assign", {"tasks": ["M-1"], "mission": "M-1"}, None),
        (
            "projects_assign",
            {"tasks": ["T-1"], "mission": token},
            "mission must be the ID of a mission (M-<n>)",
        ),
        (
            "projects_assign",
            {"tasks": ["T-1"], "mission": "M-1", "remove": "yes"},
            "remove must be true or false",
        ),
        ("projects_release", {"context": "T-2", "access": token}, None),
        ("projects_release", {"context": token}, None),
        (
            "projects_update_mission",
            {"mission": "M-1", "title": f"A {token}"},
            KEEP_OUT_OF_TEXT.format(name="title"),
        ),
        (
            "projects_update_task",
            {"task": "T-1", "description": f"see {token}"},
            KEEP_OUT_OF_TEXT.format(name="description"),
        ),
        (
            "projects_update_task",
            {"task": "T-1"},
            "give title, description, worker_notes, branch, pr, or several",
        ),
        (
            "projects_update_mission",
            {"mission": "M-1"},
            "give title, description, worker_notes, branch, pr, or several",
        ),
        (
            "projects_update_task",
            {"task": "M-1", "title": "x"},
            "task must be the ID of a task (T-<n>)",
        ),
        (
            "projects_update_mission",
            {"mission": "T-1", "title": "x"},
            "mission must be the ID of a mission (M-<n>)",
        ),
        (
            "projects_update_task",
            {"task": "T-1", "title": ""},
            "title must be 1 to 200 characters long",
        ),
        (
            "projects_update_task",
            {"task": "T-1", "description": "x" * 20_001},
            "description must be at most 20000 characters long",
        ),
        (
            "projects_update_mission",
            {"mission": "M-1", "description": "x" * 4_001},
            "description must be at most 4000 characters long",
        ),
        (
            "projects_start_prompt",
            {"context": "T-2", "language": "fr"},
            "language must be en or de",
        ),
        ("projects_start_prompt", {"context": "T-2", "access": token}, None),
        ("projects_start_prompt", {"context": token}, None),
    ):
        refused = scene.manager.call(tool, arguments)
        assert refused.is_error, (tool, arguments)
        if message is not None:
            assert refused.text == message, (tool, refused.text)
        assert token not in refused.text
    assert plan_state(scene) == before
    with scene.client.app.state.sessionmaker() as db:
        logged = " ".join(
            f"{a.target_name} {a.message} {a.item_ids}" for a in db.scalars(select(AgentAction))
        )
    assert token not in logged


def test_the_overview_and_the_instructions_name_the_planning_tools(scene: Scene) -> None:
    instructions = scene.manager.instructions()
    for tool in PLAN_TOOLS:
        assert tool in instructions
    assert '"may plan"' in instructions
    overview = planned(scene.manager, "projects_overview", {})
    assert overview["planning"]["tools"] == list(PLAN_TOOLS)
    assert overview["planning"]["note"] == (
        'This manager access may not plan: the owner switches on "may plan" for it on the page '
        "Agents of the project."
    )
    assert overview["workerAccesses"] == [
        {"id": scene.worker_access, "label": "Coding agent", "agent": scene.worker.handle}
    ]


def test_events_name_the_changes(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    let_plan(scene)
    bus = scene.client.app.state.events
    seen: list[Any] = []
    monkeypatch.setattr(bus, "deliver", seen.append)
    planned(scene.manager, "projects_create_mission", {"title": "Shop"})
    planned(scene.manager, "projects_assign", {"tasks": ["T-3", "T-2"], "mission": "M-2"})
    planned(scene.manager, "projects_release", {"context": "M-2"})
    planned(scene.manager, "projects_release", {"context": "M-2"})
    planned(scene.manager, "projects_update_mission", {"mission": "M-2", "title": "Store"})
    planned(scene.manager, "projects_update_mission", {"mission": "M-2", "title": "Store"})
    planned(scene.manager, "projects_update_task", {"task": "T-3", "description": "New."})
    planned(scene.manager, "projects_start_prompt", {"context": "T-1"})
    found = [e.data for e in seen if e.name == "projects.plan.changed"]
    assert [(e["change"], e["context"]["name"], e["tasks"]) for e in found] == [
        ("mission_created", "M-2 Shop", 0),
        ("task_assigned", "M-2 Shop", 2),
        ("released", "M-2 Shop", 0),
        ("mission_changed", "M-2 Store", 0),
        ("task_changed", "T-3 Choose the colors", 0),
    ]
    assert found[0]["actor"] == {
        "kind": "agent",
        "id": scene.manager.agent_id,
        "name": "Main session",
    }


# --- The switch in the dashboard ------------------------------------------------------------------


@pytest.mark.parametrize("role", ["editor", "viewer"])
def test_only_owners_switch_may_plan(scene: Scene, role: str) -> None:
    person = scene.workspace.member(role)
    response = person.patch(f"/api/projects/access/{scene.manager_access}", {"mayPlan": True})
    assert response.status_code == 403
    outsider = scene.workspace.outsider.patch(
        f"/api/projects/access/{scene.manager_access}", {"mayPlan": True}
    )
    assert outsider.status_code == 404
    assert let_plan(scene)["mayPlan"] is True
    assert let_plan(scene, False)["mayPlan"] is False
    # A revoked access stays as it is.
    assert scene.owner.delete(f"/api/projects/access/{scene.manager_access}").status_code == 200
    revoked = scene.owner.patch(f"/api/projects/access/{scene.manager_access}", {"mayPlan": True})
    assert revoked.status_code == 409
    assert revoked.json()["detail"] == {"code": "access_revoked"}
    missing = scene.owner.patch(f"/api/projects/access/{uuid.uuid4()}", {"mayPlan": True})
    assert missing.status_code == 404
    unsent = scene.owner.patch(f"/api/projects/access/{scene.manager_access}", {})
    assert unsent.status_code == 422


def test_refused_calls_are_in_the_action_log(scene: Scene) -> None:
    result: Result = scene.manager.call("projects_create_mission", {"title": "Shop"})
    assert result.is_error
    with scene.client.app.state.sessionmaker() as db:
        found = db.scalars(
            select(AgentAction).where(AgentAction.action == "projects_create_mission")
        ).all()
    assert [(a.result, a.message) for a in found] == [
        ("denied", PLAN_SWITCH.format(tool="projects_create_mission"))
    ]


def test_the_history_pages_through_changes_of_the_same_time(scene: Scene) -> None:
    # Changes of one call share their time: paging with a cursor neither skips nor repeats them.
    let_plan(scene)
    planned(scene.manager, "projects_create_task", {"title": "Extra"})
    planned(scene.manager, "projects_assign", {"tasks": ["T-3", "T-5"], "mission": "M-1"})
    sent = scene.manager.call("projects_send", {"context": "M-1", "text": "Hello"})
    assert not sent.is_error, sent.text
    # The message and the changes at exactly the same time as well, so that a page can end on an
    # entry of another kind at the time of a change.
    with scene.client.app.state.sessionmaker() as db:
        at = db.scalar(select(func.max(PlanChange.created_at)))
        for change in db.scalars(select(PlanChange)):
            change.created_at = at
        for message in db.scalars(select(Message)):
            message.created_at = at
        db.commit()
    whole = planned(scene.manager, "projects_read", {"context": "M-1"})["entries"]
    # After the releases of T-1, T-3 (in M-1 now), and M-1 by the owner, which came before.
    releases = ["plan", "plan", "plan"]
    assert [e["type"] for e in whole] == [*releases, "message", "plan", "plan", "plan"]
    assert [e["by"]["kind"] for e in whole[:3]] == ["person", "person", "person"]
    for limit in (1, 2, 3):
        seen: list[Any] = []
        cursor = None
        for _ in range(len(whole) + 1):
            arguments: dict[str, Any] = {"context": "M-1", "limit": limit}
            if cursor is not None:
                arguments["cursor"] = cursor
            part = planned(scene.manager, "projects_read", arguments)
            seen.extend(part["entries"])
            cursor = part["next"]
            if not part["more"]:
                break
        assert seen == whole, limit


def test_the_tools_check_the_role_of_the_key_themselves(scene: Scene) -> None:
    # The platform refuses a viewer key for the action of a planning call before the tool runs;
    # the tool checks the role again, should a call reach it with another action.
    from manypens.extensions import Denied, Role
    from manypens.projects.mcp_tools import ProjectsTools

    with scene.client.app.state.sessionmaker() as db:
        access = db.get(Access, uuid.UUID(scene.manager_access))
        assert access is not None
        access.may_plan = True
        frame = ProjectsTools.__new__(ProjectsTools)
        key = {
            "id": uuid.UUID(scene.manager.key_id),
            "name": "Main session",
            "agent": {"id": access.agent_id, "name": "Main session"},
        }
        with pytest.raises(Denied) as refused:
            frame._planner({**key, "role": Role.VIEWER}, "projects_assign", access)
        assert refused.value.message == PLAN_EDITOR.format(tool="projects_assign")
        planner = frame._planner({**key, "role": Role.EDITOR}, "projects_assign", access)
        assert planner.label == "Main session"


def test_without_the_built_interface_there_is_no_start_prompt(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The texts come with the build of the web interface; a server without it says so and
    # releases nothing.
    from manypens.projects import start_prompt

    let_plan(scene)
    monkeypatch.setattr(start_prompt, "TEXTS", tmp_path / "missing.json")
    start_prompt._texts.cache_clear()
    before = plan_state(scene)
    try:
        refused = scene.manager.call("projects_start_prompt", {"context": "T-2"})
    finally:
        start_prompt._texts.cache_clear()
    assert plan_state(scene) == before
    assert refused.is_error
    assert refused.text == (
        "the start prompt comes with the built web interface, which this server lacks"
    )


def test_an_unknown_argument_is_refused_and_changes_nothing(scene: Scene) -> None:
    # The tools that read a mission call its description "goal": a call of the tool that writes
    # it with goal is refused, names the argument it takes, and creates no mission.
    let_plan(scene)
    before = plan_state(scene)
    result = scene.manager.call("projects_create_mission", {"title": "Second", "goal": "A goal"})
    assert result.is_error
    assert result.text == (
        "Invalid arguments for projects_create_mission, nothing changed: goal is not an argument "
        "of this tool (the goal of a mission is given as description). The arguments of "
        "projects_create_mission are: description, project, title, and agent_token."
    )
    result = scene.manager.call("projects_update_mission", {"mission": "M-1", "goal": "A goal"})
    assert result.is_error
    assert result.text == (
        "Invalid arguments for projects_update_mission, nothing changed: goal is not an argument "
        "of this tool (the goal of a mission is given as description). The arguments of "
        "projects_update_mission are: branch, description, mission, pr, title, worker_notes, and "
        "agent_token."
    )
    assert plan_state(scene) == before
    # The refusal is in the action log as invalid.
    with scene.client.app.state.sessionmaker() as db:
        actions = db.scalars(
            select(AgentAction).where(AgentAction.action == "projects_create_mission")
        ).all()
    assert [a.result for a in actions] == ["invalid"]
