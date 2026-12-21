"""Who reaches what with the MCP tools of Projects, through the SDK client against a running
server.

Every worker run uses the same key, the OAuth connection of the workspace (as every coding session
of an account shares one connection); the runs are told apart by their tokens alone. The main
session has a key of its own with the manager access. Each rule has a call it allows next to the one
it refuses."""

from __future__ import annotations

import base64
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select

from manypens.core.models import AgentAction
from manypens.projects import access as rules
from manypens.projects.access import (
    ACCESS_ENDED,
    CONTEXT_IS_DONE,
    CONTEXT_NOT_RELEASED,
    ENDED_BY_PERSON,
    RELEASED_AGAIN,
)
from manypens.projects.mcp_tools import NEEDS_AGENT, NO_ACCESS, RUN_ENDED, RUN_HAS_ENDED
from manypens.projects.models import DONE, Release, Run, Task
from projects.agents import Agent, Result, access_key, act_as, connection, grant, start_as
from projects.support import LiveClient, Person, Workspace, new_workspace
from projects.test_work_items import create_mission, create_project, create_task


@dataclass
class Scene:
    """A workspace with a project: mission M-1 with T-1 and T-2, and T-3 without a mission; a second
    project with T-4. The connection is the worker access of the project, with T-1, T-3, and M-1
    released to it (T-2 only through its mission); the manager key is its manager access."""

    client: LiveClient
    workspace: Workspace
    project: str
    other_project: str
    mission: dict[str, Any]
    tasks: dict[str, dict[str, Any]]
    worker: Agent
    manager: Agent
    worker_access: str
    manager_access: str

    @property
    def owner(self) -> Person:
        return self.workspace.owner

    def release(self, ref: str, access: str | None = None) -> dict[str, Any]:
        body = (
            {"missionId": self.mission["id"]}
            if ref == self.mission["ref"]
            else {"taskId": self.tasks[ref]["id"]}
        )
        response = self.owner.post(
            f"/api/projects/access/{access or self.worker_access}/releases", body
        )
        assert response.status_code in (200, 201), response.text
        found: dict[str, Any] = response.json()
        return found

    def overview(self) -> dict[str, Any]:
        response = self.owner.get(f"/api/projects/{self.project}/access")
        assert response.status_code == 200, response.text
        found: dict[str, Any] = response.json()
        return found


def ended_done(ref: str) -> str:
    """The refusal of a call of a run whose context `ref` is done."""
    return RUN_HAS_ENDED.format(reason=CONTEXT_IS_DONE.format(ref=ref))


def ended_unreleased(ref: str) -> str:
    """The refusal of a call of a run whose context `ref` is no longer released to its access."""
    return RUN_HAS_ENDED.format(reason=CONTEXT_NOT_RELEASED.format(ref=ref))


# The refusal of a call of a run that a person ended, and of one whose access has ended
ENDED_BY_A_PERSON = RUN_HAS_ENDED.format(reason=ENDED_BY_PERSON)
ENDED_WITH_THE_ACCESS = RUN_HAS_ENDED.format(reason=ACCESS_ENDED)


def bind(owner: Person, project: str, agent: Agent, role: str) -> str:
    """Admit the agent the client acts as (a new one named like its key, if it acts as none yet)
    to the project with the role; the ID of the access."""
    act_as(owner, agent)
    response = owner.post(
        f"/api/projects/{project}/access", {"agentId": agent.agent_id, "role": role}
    )
    assert response.status_code == 201, response.text
    access_id: str = response.json()["id"]
    return access_id


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    return make_scene(live)


def make_scene(live: LiveClient) -> Scene:
    workspace = new_workspace(live)
    owner = workspace.owner
    project = create_project(owner, workspace.id)
    mission = create_mission(owner, project, "Launch")
    tasks = {
        "T-1": create_task(owner, project, "Write the start page", missionId=mission["id"]),
        "T-2": create_task(owner, project, "Write the price page", missionId=mission["id"]),
        "T-3": create_task(owner, project, "Choose the colors"),
    }
    other_project = create_project(owner, workspace.id, "Shop")
    tasks["T-4"] = create_task(owner, other_project, "Count the products")
    assert [t["ref"] for t in tasks.values()] == ["T-1", "T-2", "T-3", "T-4"]
    worker = connection(live, owner, workspace.id, "editor")
    manager = access_key(owner, workspace.id, "Main session")
    found = Scene(
        client=live,
        workspace=workspace,
        project=project,
        other_project=other_project,
        mission=mission,
        tasks=tasks,
        worker=worker,
        manager=manager,
        worker_access=bind(owner, project, worker, "worker"),
        manager_access=bind(owner, project, manager, "manager"),
    )
    for ref in ("T-1", "T-3", "M-1"):
        found.release(ref)
    return found


def start(agent: Agent, context: str) -> tuple[str, str]:
    """A new run of `agent` in `context`: its ID and its token."""
    result = agent.call("projects_start", {"context": context})
    assert not result.is_error, result.text
    assert result.data is not None
    return result.data["run_id"], result.data["run_token"]


def read(agent: Agent, context: str, token: object) -> Result:
    return agent.call("projects_context", {"context": context, "run_token": token})


def reached(agent: Agent, context: str, token: str) -> bool:
    result = read(agent, context, token)
    if result.is_error:
        assert result.text == f"{context} not found", result.text
        return False
    assert result.data is not None
    assert result.data["id"] == context
    return True


# --- Reach of a run -------------------------------------------------------------------------------


def test_a_task_run_reaches_its_task_only(scene: Scene) -> None:
    _, token = start(scene.worker, "T-1")
    assert reached(scene.worker, "T-1", token)
    # Not another task, released or not, not the mission of its task, and not the other tasks of
    # that mission.
    for other in ("T-3", "T-2", "M-1", "T-4"):
        assert not reached(scene.worker, other, token), other

    # A second run with the same key, in another released context, reaches that one; neither
    # token reaches the context of the other run.
    _, second = start(scene.worker, "T-3")
    assert reached(scene.worker, "T-3", second)
    assert not reached(scene.worker, "T-1", second)
    assert not reached(scene.worker, "T-3", token)


def test_a_mission_run_reaches_its_mission_and_its_tasks(scene: Scene) -> None:
    _, token = start(scene.worker, "M-1")
    mission = read(scene.worker, "M-1", token)
    assert mission.data is not None
    assert mission.data["kind"] == "mission"
    assert [t["id"] for t in mission.data["tasks"]] == ["T-1", "T-2"]
    # T-2 is not released by itself: the run reaches it through its mission.
    assert reached(scene.worker, "T-1", token)
    assert reached(scene.worker, "T-2", token)
    assert not reached(scene.worker, "T-3", token)
    assert not reached(scene.worker, "T-4", token)

    # A task taken out of the mission is out of reach from the next call on; one put in, in reach.
    move = scene.owner.patch(f"/api/projects/tasks/{scene.tasks['T-2']['id']}", {"missionId": None})
    assert move.status_code == 200, move.text
    assert not reached(scene.worker, "T-2", token)
    move = scene.owner.patch(
        f"/api/projects/tasks/{scene.tasks['T-3']['id']}", {"missionId": scene.mission["id"]}
    )
    assert move.status_code == 200, move.text
    assert reached(scene.worker, "T-3", token)


def test_a_context_answers_as_a_worker_reads_it(scene: Scene) -> None:
    result = scene.worker.call("projects_start", {"context": "T-1"})
    assert result.data is not None
    assert result.data["context"] == {
        "id": "T-1",
        "kind": "task",
        "title": "Write the start page",
        "description": "",
        "state": "open",
        "mission": {"id": "M-1", "title": "Launch"},
        "sourceRef": None,
        "branch": None,
        "pr": None,
        "status": {
            "status": "not_started",
            "openQuestions": 0,
            "withManager": 0,
            "lastReportKind": None,
            "lastReportAt": None,
            "quiet": False,
            "answeredAt": None,
            "pickedUpAt": None,
        },
        "lastReport": None,
        "questions": [],
        "waiting": {"answers": 0, "messages": 0},
        "messages": [],
    }
    assert set(result.data) == {"run_id", "run_token", "context", "note", "poll"}
    assert result.data["poll"]["next_poll_s"] == 300


# --- Starting a run -------------------------------------------------------------------------------


def test_start_needs_a_released_context(scene: Scene) -> None:
    unknown = scene.worker.call("projects_start", {"context": "T-99"})
    assert unknown.is_error
    assert unknown.text == "T-99 not found"
    # T-2 exists in the project of the access but is not released by itself: the same answer.
    refused = scene.worker.call("projects_start", {"context": "T-2"})
    assert refused.is_error
    assert refused.text == "T-2 not found"
    # Released, it can be started.
    scene.release("T-2")
    start(scene.worker, "T-2")


def test_a_text_that_is_no_context_is_not_repeated(scene: Scene) -> None:
    result = scene.worker.call("projects_start", {"context": "mp_something secret"})
    assert result.is_error
    assert result.text == "Context not found"


# --- Run tokens -----------------------------------------------------------------------------------


def test_worker_calls_need_the_token_of_their_run(scene: Scene) -> None:
    _, token = start(scene.worker, "T-1")
    missing = scene.worker.call("projects_context", {"context": "T-1"})
    assert missing.is_error
    assert "run_token" in missing.text
    for wrong in ("", "x" * 43, token[:-1], token + "x", "y" * 1_000):
        result = read(scene.worker, "T-1", wrong)
        assert result.is_error
        assert result.text == RUN_ENDED
    # The token of a run in another context: that context is not found.
    _, other = start(scene.worker, "T-3")
    assert not reached(scene.worker, "T-1", other)
    assert reached(scene.worker, "T-1", token)


def test_a_token_works_with_the_key_of_its_run_only(scene: Scene) -> None:
    _, token = start(scene.worker, "T-1")
    # Another worker key of the same project.
    second = connection(scene.client, scene.workspace.editor, scene.workspace.id, "editor")
    bind(scene.owner, scene.project, second, "worker")
    scene.release("T-1", access=scene.overview()["accesses"][-1]["id"])
    result = read(second, "T-1", token)
    assert result.is_error
    assert result.text == RUN_ENDED
    assert reached(scene.worker, "T-1", token)


def test_run_tokens_are_random_256_bits() -> None:
    tokens = {rules.new_token() for _ in range(1_000)}
    assert len(tokens) == 1_000
    for token in list(tokens)[:20]:
        assert len(base64.urlsafe_b64decode(token + "=")) == 32


# --- Roles of accesses ----------------------------------------------------------------------------


def test_worker_and_manager_tools_refuse_the_other_access(scene: Scene) -> None:
    _, token = start(scene.worker, "T-1")
    for call in (
        scene.manager.call("projects_start", {"context": "T-1"}),
        scene.manager.call("projects_context", {"context": "T-1", "run_token": token}),
    ):
        assert call.is_error
        assert "use the worker agent" in call.text
    refused = scene.worker.call("projects_overview")
    assert refused.is_error
    assert "use the manager agent" in refused.text

    overview = scene.manager.call("projects_overview")
    assert not overview.is_error, overview.text
    assert overview.data is not None
    assert overview.data["project"]["id"] == scene.project
    assert [t["id"] for t in overview.data["tasks"]] == ["T-1", "T-2", "T-3"]
    assert [r["context"] for r in overview.data["activeRuns"]] == ["T-1"]
    assert token not in overview.text


def test_a_manager_of_several_projects_names_one(scene: Scene) -> None:
    bind(scene.owner, scene.other_project, scene.manager, "manager")
    ambiguous = scene.manager.call("projects_overview")
    assert ambiguous.is_error
    assert scene.other_project in ambiguous.text
    chosen = scene.manager.call("projects_overview", {"project": scene.other_project})
    assert chosen.data is not None
    assert [t["id"] for t in chosen.data["tasks"]] == ["T-4"]
    foreign = scene.manager.call("projects_overview", {"project": str(uuid.uuid4())})
    assert foreign.is_error
    assert foreign.text == "Project not found"


def test_a_viewer_connection_cannot_work(scene: Scene) -> None:
    viewer = connection(scene.client, scene.workspace.viewer, scene.workspace.id, "viewer")
    bind(scene.owner, scene.project, viewer, "worker")
    scene.release("T-1", access=scene.overview()["accesses"][-1]["id"])
    result = viewer.call("projects_start", {"context": "T-1"})
    assert result.is_error
    assert "viewer role" in result.text


# --- Other projects and workspaces ----------------------------------------------------------------


def test_other_projects_and_workspaces_are_not_found(scene: Scene) -> None:
    # A task of another project of the workspace, even released to an access of that project.
    shop = bind(scene.owner, scene.other_project, scene.worker, "worker")
    _, token = start(scene.worker, "T-1")
    assert not reached(scene.worker, "T-4", token)
    released = scene.owner.post(
        f"/api/projects/access/{shop}/releases", {"taskId": scene.tasks["T-4"]["id"]}
    )
    assert released.status_code == 201
    assert not reached(scene.worker, "T-4", token)
    _, shop_token = start(scene.worker, "T-4")
    assert not reached(scene.worker, "T-1", shop_token)

    # Another workspace with a project, a connection, and a released task of its own (T-1 there).
    other = new_workspace(scene.client, "Elsewhere")
    elsewhere = create_project(other.owner, other.id)
    create_task(other.owner, elsewhere, "A task elsewhere")
    stranger = connection(scene.client, other.owner, other.id, "editor")
    access = bind(other.owner, elsewhere, stranger, "worker")
    response = other.owner.post(f"/api/projects/{elsewhere}/tasks", {"title": "Second"})
    assert response.status_code == 201
    released = other.owner.post(
        f"/api/projects/access/{access}/releases", {"taskId": response.json()["id"]}
    )
    assert released.status_code == 201
    _, stranger_token = start(stranger, "T-2")
    # The tasks of the first workspace beyond its own numbers, and the token of a run there.
    for ref in ("T-3", "T-4", "M-1"):
        result = stranger.call("projects_start", {"context": ref})
        assert result.is_error
        assert result.text == f"{ref} not found"
    assert read(stranger, "T-2", token).text == RUN_ENDED
    assert read(scene.worker, "T-2", stranger_token).text == RUN_ENDED

    # An owner of the other workspace cannot admit an agent of the first one to a project there:
    # an agent only acts in its own workspace.
    for agent in (
        scene.worker,
        act_as(scene.owner, access_key(scene.owner, scene.workspace.id, "Loose key")),
    ):
        refused = other.owner.post(
            f"/api/projects/{elsewhere}/access", {"agentId": agent.agent_id, "role": "worker"}
        )
        assert (refused.status_code, refused.json()["detail"]["code"]) == (422, "agent_unknown")
    result = scene.worker.call("projects_start", {"context": "T-2"})
    assert result.is_error
    assert result.text == "T-2 not found"


def test_a_key_without_access_is_refused(scene: Scene) -> None:
    # A key that acts as no agent is told to start as one; an agent without an access is refused.
    loose = access_key(scene.owner, scene.workspace.id, "Loose key")
    calls: tuple[tuple[str, dict[str, Any]], ...] = (
        ("projects_start", {"context": "T-1"}),
        ("projects_context", {"context": "T-1", "run_token": "x"}),
        ("projects_overview", {}),
    )
    for tool, args in calls:
        result = loose.call(tool, args)
        assert result.is_error
        assert result.text == NEEDS_AGENT
    act_as(scene.owner, loose)
    for tool, args in calls:
        result = loose.call(tool, args)
        assert result.is_error
        assert result.text == NO_ACCESS
    access = bind(scene.owner, scene.project, loose, "worker")
    scene.release("T-1", access=access)
    start(loose, "T-1")


def test_a_session_works_as_the_agent_its_start_prompt_names(scene: Scene) -> None:
    # The owner makes the agent Ada, lets a key act as it, and admits it to the project as worker.
    key = access_key(scene.owner, scene.workspace.id, "Laptop")
    made = scene.owner.post(
        f"/api/workspaces/{scene.workspace.id}/agents",
        {"handle": "ada", "name": "Ada", "role": "editor"},
    )
    assert made.status_code == 201, made.text
    ada = made.json()["id"]
    grant(scene.owner, key, ada)
    admitted = scene.owner.post(
        f"/api/projects/{scene.project}/access", {"agentId": ada, "role": "worker"}
    )
    assert admitted.status_code == 201, admitted.text
    access = admitted.json()
    assert (access["label"], access["agent"]["handle"], access["keyId"]) == ("Ada", "ada", None)
    scene.release("T-3", access=access["id"])
    # The start prompt for the access names its agent before the context.
    prompt = scene.owner.get(
        f"/api/projects/tasks/{scene.tasks['T-3']['id']}/start-prompt?access={access['id']}"
    )
    assert prompt.status_code == 200, prompt.text
    text = prompt.json()["prompt"]
    assert text.index("`agent_start` with the agent `ada`") < text.index("`projects_start`")
    # Without agent_start the key (which may act as an agent now) is told to start as one; then it
    # works as Ada.
    refused = key.call("projects_start", {"context": "T-3"})
    assert refused.is_error
    assert "agent_start" in refused.text
    started = key.call("agent_start", {"agent": "ada"})
    assert not started.is_error, started.text
    assert started.data is not None
    key.agent_token = started.data["agent_token"]
    run_id, token = start(key, "T-3")
    # The main session, an agent too, may answer and listens.
    act_as(scene.owner, scene.manager)
    allowed = scene.owner.patch(f"/api/projects/access/{scene.manager_access}", {"mayAnswer": True})
    assert allowed.status_code == 200, allowed.text
    assert not scene.manager.call("projects_inbox", {}).is_error
    report = key.call(
        "projects_report", {"run_token": token, "about": "T-3", "kind": "start", "text": "Go."}
    )
    assert not report.is_error, report.text
    asked = key.call(
        "projects_ask",
        {"run_token": token, "about": "T-3", "question": "Blue?", "options": ["Yes", "No"]},
    )
    assert not asked.is_error, asked.text
    assert asked.data is not None
    question = asked.data["question_id"]
    with scene.client.app.state.sessionmaker() as db:
        run = db.get(Run, uuid.UUID(run_id))
        assert run is not None
        assert (run.access_label, str(run.key_id)) == ("Ada", key.key_id)
    # The main session answers; the worker picks the answer up with its next poll.
    answered = scene.manager.call("projects_answer", {"question": question, "option": 0})
    assert not answered.is_error, answered.text
    polled = key.call("projects_poll", {"run_token": token})
    assert not polled.is_error, polled.text
    assert polled.data is not None
    assert [(a["question_id"], a["option_text"]) for a in polled.data["answers"]] == [
        (question, "Yes")
    ]


def test_a_run_token_works_for_the_agent_of_its_run_only(scene: Scene) -> None:
    # One key acts as two worker agents of the project: the token of a run as one of them does not
    # work while the key acts as the other.
    _, token = start(scene.worker, "T-1")
    first = scene.worker.handle
    second = act_as(
        scene.owner, access_key(scene.owner, scene.workspace.id, "Other"), "Second worker"
    )
    bind(scene.owner, scene.project, second, "worker")
    assert second.agent_id is not None
    assert second.handle is not None
    grant(scene.owner, scene.worker, second.agent_id)
    start_as(scene.worker, second.agent_id, second.handle)
    result = read(scene.worker, "T-1", token)
    assert (result.is_error, result.text) == (True, RUN_ENDED)
    assert first is not None
    again = scene.worker.call("agent_start", {"agent": first})
    assert again.data is not None, again.text
    scene.worker.agent_token = again.data["agent_token"]
    assert reached(scene.worker, "T-1", token)


# --- Revoking -------------------------------------------------------------------------------------


def test_a_revoked_connection_stops_at_once(scene: Scene) -> None:
    _, token = start(scene.worker, "T-1")
    revoked = scene.owner.delete(f"/api/workspaces/{scene.workspace.id}/keys/{scene.worker.key_id}")
    assert revoked.status_code == 200, revoked.text
    assert scene.worker.status() == 401
    with pytest.raises(ExceptionGroup):
        read(scene.worker, "T-1", token)
    # The manager key, revoked as well, stops at once.
    assert scene.manager.status() == 200
    assert not scene.manager.call("projects_overview").is_error
    scene.owner.delete(f"/api/workspaces/{scene.workspace.id}/keys/{scene.manager.key_id}")
    assert scene.manager.status() == 401


def test_a_revoked_access_stops_at_once(scene: Scene) -> None:
    _, token = start(scene.worker, "T-1")
    revoked = scene.owner.delete(f"/api/projects/access/{scene.worker_access}")
    assert revoked.status_code == 200, revoked.text
    # The key has no other access: every call says so.
    assert read(scene.worker, "T-1", token).text == NO_ACCESS
    assert scene.worker.call("projects_start", {"context": "T-1"}).text == NO_ACCESS
    # Bound again, the old run and its releases stay ended; a new release starts a new run.
    access = bind(scene.owner, scene.project, scene.worker, "worker")
    assert scene.worker.call("projects_start", {"context": "T-1"}).text == "T-1 not found"
    assert read(scene.worker, "T-1", token).text == ENDED_WITH_THE_ACCESS
    scene.release("T-1", access=access)
    start(scene.worker, "T-1")

    manager = scene.owner.delete(f"/api/projects/access/{scene.manager_access}")
    assert manager.status_code == 200
    assert scene.manager.call("projects_overview").text == NO_ACCESS


def test_a_revoked_release_stops_at_once(scene: Scene) -> None:
    _, token = start(scene.worker, "T-1")
    _, other = start(scene.worker, "T-3")
    release = next(r for r in scene.overview()["releases"] if r["context"]["ref"] == "T-1")
    revoked = scene.owner.delete(f"/api/projects/releases/{release['id']}")
    assert revoked.status_code == 200, revoked.text
    assert read(scene.worker, "T-1", token).text == ended_unreleased("T-1")
    # The access had a run there: it learns why no new run starts.
    assert scene.worker.call("projects_start", {"context": "T-1"}).text == (
        CONTEXT_NOT_RELEASED.format(ref="T-1")
    )
    # The run in another context goes on.
    assert reached(scene.worker, "T-3", other)
    # Released again, the old run learns that its release was withdrawn and a new run may start.
    scene.release("T-1")
    assert read(scene.worker, "T-1", token).text == RUN_HAS_ENDED.format(
        reason=RELEASED_AGAIN.format(ref="T-1")
    )
    start(scene.worker, "T-1")


def test_an_ended_run_stops_at_once(scene: Scene) -> None:
    run_id, token = start(scene.worker, "T-1")
    _, other = start(scene.worker, "T-1")
    ended = scene.owner.post(f"/api/projects/runs/{run_id}/end")
    assert ended.status_code == 200, ended.text
    assert ended.json()["active"] is False
    assert read(scene.worker, "T-1", token).text == ENDED_BY_A_PERSON
    # The other run in the same context, and new ones, go on.
    assert reached(scene.worker, "T-1", other)
    start(scene.worker, "T-1")
    # Its release withdrawn and granted again later, the run stays one a person ended.
    release = next(r for r in scene.overview()["releases"] if r["context"]["ref"] == "T-1")
    assert scene.owner.delete(f"/api/projects/releases/{release['id']}").status_code == 200
    scene.release("T-1")
    assert read(scene.worker, "T-1", token).text == ENDED_BY_A_PERSON


def test_a_done_context_ends_its_release_and_runs(scene: Scene) -> None:
    _, task_token = start(scene.worker, "T-1")
    _, mission_token = start(scene.worker, "M-1")
    done = scene.owner.patch(f"/api/projects/tasks/{scene.tasks['T-1']['id']}", {"state": "done"})
    assert done.status_code == 200, done.text
    assert read(scene.worker, "T-1", task_token).text == ended_done("T-1")
    assert scene.worker.call("projects_start", {"context": "T-1"}).text == (
        CONTEXT_IS_DONE.format(ref="T-1")
    )
    # The mission still has an open task: its run goes on, until that one is done too.
    assert reached(scene.worker, "T-2", mission_token)
    scene.owner.patch(f"/api/projects/tasks/{scene.tasks['T-2']['id']}", {"state": "done"})
    assert read(scene.worker, "M-1", mission_token).text == ended_done("M-1")
    assert scene.worker.call("projects_start", {"context": "M-1"}).text == (
        CONTEXT_IS_DONE.format(ref="M-1")
    )
    # Opened again, the task needs a new release.
    scene.owner.patch(f"/api/projects/tasks/{scene.tasks['T-1']['id']}", {"state": "open"})
    assert scene.worker.call("projects_start", {"context": "T-1"}).text == (
        CONTEXT_NOT_RELEASED.format(ref="T-1")
    )
    scene.release("T-1")
    start(scene.worker, "T-1")


def test_a_mission_done_by_moving_its_open_task_out_ends_its_runs(scene: Scene) -> None:
    _, token = start(scene.worker, "M-1")
    scene.owner.patch(f"/api/projects/tasks/{scene.tasks['T-1']['id']}", {"state": "done"})
    assert reached(scene.worker, "M-1", token)
    scene.owner.patch(f"/api/projects/tasks/{scene.tasks['T-2']['id']}", {"missionId": None})
    assert read(scene.worker, "M-1", token).text == ended_done("M-1")


@pytest.mark.parametrize("back", ["change", "assignment", "new task"])
@pytest.mark.parametrize("into", ["change", "assignment"])
def test_an_empty_mission_done_by_a_done_task_stays_ended(
    scene: Scene, into: str, back: str
) -> None:
    """An empty mission is not done; a done task that joins it makes it done, which ends its
    releases at once, so an open task that joins it later does not bring its runs back."""
    owner = scene.owner
    empty = create_mission(owner, scene.project, "Later")
    released = owner.post(
        f"/api/projects/access/{scene.worker_access}/releases", {"ref": empty["ref"]}
    )
    assert released.status_code == 201, released.text
    _, token = start(scene.worker, empty["ref"])
    assert reached(scene.worker, empty["ref"], token)
    t3 = scene.tasks["T-3"]["id"]
    owner.patch(f"/api/projects/tasks/{t3}", {"state": "done"})
    if into == "change":
        moved = owner.patch(f"/api/projects/tasks/{t3}", {"missionId": empty["id"]})
    else:
        moved = owner.post(
            f"/api/projects/{scene.project}/assignment",
            {"taskIds": [t3], "missionId": empty["id"]},
        )
    assert moved.status_code == 200, moved.text
    t1 = scene.tasks["T-1"]["id"]
    if back == "change":
        added = owner.patch(f"/api/projects/tasks/{t1}", {"missionId": empty["id"]})
    elif back == "assignment":
        added = owner.post(
            f"/api/projects/{scene.project}/assignment",
            {"taskIds": [t1], "missionId": empty["id"]},
        )
    else:
        added = owner.post(
            f"/api/projects/{scene.project}/tasks", {"title": "Open", "missionId": empty["id"]}
        )
    assert added.status_code in (200, 201), added.text
    assert read(scene.worker, empty["ref"], token).text == ended_unreleased(empty["ref"])
    refused = scene.worker.call("projects_start", {"context": empty["ref"]})
    assert refused.text == CONTEXT_NOT_RELEASED.format(ref=empty["ref"])
    releases = {r["context"]["ref"]: r["active"] for r in scene.overview()["releases"]}
    assert releases[empty["ref"]] is False


def test_a_release_of_a_done_context_admits_nothing_even_before_it_ends(scene: Scene) -> None:
    """Every change that finishes a context ends its releases; should one be missed (a task set done
    by other means), the release admits nothing all the same."""
    _, token = start(scene.worker, "T-3")
    with scene.client.app.state.sessionmaker() as db:
        task = db.get(Task, uuid.UUID(scene.tasks["T-3"]["id"]))
        assert task is not None
        task.state = DONE
        db.commit()
    assert read(scene.worker, "T-3", token).text == ended_done("T-3")
    assert scene.worker.call("projects_start", {"context": "T-3"}).text == (
        CONTEXT_IS_DONE.format(ref="T-3")
    )


@pytest.mark.parametrize("move", ["change", "assignment", "new mission"])
def test_a_mission_done_by_a_move_stays_ended_when_tasks_come_back(scene: Scene, move: str) -> None:
    """Nobody calls between the move that leaves the mission with done tasks only and the one that
    brings an open task back: the release ended with the first move all the same."""
    _, token = start(scene.worker, "M-1")
    owner = scene.owner
    owner.patch(f"/api/projects/tasks/{scene.tasks['T-1']['id']}", {"state": "done"})
    t2 = scene.tasks["T-2"]["id"]
    if move == "change":
        moved = owner.patch(f"/api/projects/tasks/{t2}", {"missionId": None})
    elif move == "assignment":
        moved = owner.post(
            f"/api/projects/{scene.project}/assignment", {"taskIds": [t2], "missionId": None}
        )
    else:
        moved = owner.post(
            f"/api/projects/{scene.project}/missions", {"title": "Later", "taskIds": [t2]}
        )
    assert moved.status_code in (200, 201), moved.text
    back = owner.patch(
        f"/api/projects/tasks/{scene.tasks['T-3']['id']}", {"missionId": scene.mission["id"]}
    )
    assert back.status_code == 200, back.text
    assert read(scene.worker, "M-1", token).text == ended_unreleased("M-1")
    assert scene.worker.call("projects_start", {"context": "M-1"}).text == (
        CONTEXT_NOT_RELEASED.format(ref="M-1")
    )
    releases = {r["context"]["ref"]: r["active"] for r in scene.overview()["releases"]}
    assert releases["M-1"] is False


# --- What people see ------------------------------------------------------------------------------


def test_a_second_run_with_the_same_key_shows_in_the_dashboard(scene: Scene) -> None:
    first, _ = start(scene.worker, "T-1")
    second, _ = start(scene.worker, "T-3")
    runs = scene.overview()["runs"]
    assert {(r["id"], r["context"]["ref"], r["active"]) for r in runs} == {
        (first, "T-1", True),
        (second, "T-3", True),
    }
    assert {r["accessId"] for r in runs} == {scene.worker_access}
    page = scene.workspace.viewer.get(f"/api/projects/tasks/{scene.tasks['T-3']['id']}")
    assert [r["id"] for r in page.json()["runs"]] == [second]


def test_no_token_or_key_outside_the_answer_that_hands_it_out(scene: Scene) -> None:
    run_id, token = start(scene.worker, "T-1")
    read(scene.worker, "T-1", token)
    read(scene.worker, "T-3", token)
    read(scene.worker, "T-1", token + "x")
    scene.worker.call("projects_context", {"context": token, "run_token": token})
    scene.worker.call("projects_context", {"context": "T-1", "run_token": 5})
    for wrapped in ([token], {"token": token}):
        assert read(scene.worker, "T-1", wrapped).text == RUN_ENDED
    # A token in the wrong argument is refused without being repeated.
    for misplaced in (token, [token], {"t": token}):
        for tool, arguments in (
            ("projects_start", {"context": misplaced}),
            ("projects_context", {"context": misplaced, "run_token": token}),
        ):
            refused = scene.worker.call(tool, arguments)
            assert refused.is_error, refused.text
        for name in ("project", "mission", "state", "cursor"):
            refused = scene.manager.call("projects_overview", {name: misplaced})
            assert refused.is_error, refused.text
    scene.manager.call("projects_overview")
    secrets = (token, scene.worker.key, scene.manager.key, rules.token_hash(token))
    with scene.client.app.state.sessionmaker() as db:
        actions = db.scalars(select(AgentAction)).all()
        assert len(actions) >= 7
        logged = " ".join(f"{a.action} {a.target_name} {a.message} {a.item_ids}" for a in actions)
        run = db.get(Run, uuid.UUID(run_id))
        assert run is not None
        assert run.token_hash == rules.token_hash(token) != token
    log = scene.owner.get(f"/api/workspaces/{scene.workspace.id}/agent-log").text
    pages = [
        scene.overview(),
        scene.owner.get(f"/api/projects/tasks/{scene.tasks['T-1']['id']}").json(),
        scene.manager.call("projects_overview").text,
        read(scene.worker, "T-1", token).text,
    ]
    for secret in secrets:
        assert secret not in logged
        assert secret not in log
        for page in pages:
            assert secret not in str(page)


def test_releases_without_a_run_for_a_week_are_offered_for_cleaning_up(scene: Scene) -> None:
    start(scene.worker, "T-1")
    with scene.client.app.state.sessionmaker() as db:
        for release in db.scalars(select(Release)):
            release.created_at -= timedelta(days=8)
        for run in db.scalars(select(Run)):
            run.started_at -= timedelta(days=8)
            run.last_seen_at -= timedelta(days=8)
        db.commit()
    stale = {r["context"]["ref"]: r["stale"] for r in scene.overview()["releases"]}
    assert stale == {"T-1": True, "T-3": True, "M-1": True}
    _, token = start(scene.worker, "T-3")
    read(scene.worker, "T-3", token)
    stale = {r["context"]["ref"]: r["stale"] for r in scene.overview()["releases"]}
    assert stale == {"T-1": True, "T-3": False, "M-1": True}


def test_the_instructions_of_projects_stand_apart_from_the_whiteboard(scene: Scene) -> None:
    instructions = scene.worker.instructions()
    assert "ManyPens Projects is a tool of its own, separate from the whiteboard" in instructions
    tools = scene.worker.tools()
    assert {"projects_start", "projects_context", "projects_overview"} <= set(tools)
