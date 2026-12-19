"""How many questions wait for people: openQuestionCount of each project in the project list of a
workspace, and the count of the whole workspace (GET /api/projects/workspaces/:id/open-questions).

A question counts as the inbox of its project lists it: open, not withdrawn, and not with the main
session. Both counts are of the questions a member may answer: a viewer gets 0. The scene is that
of the tests of the accesses: mission M-1 with T-1 and T-2, T-3 without a mission in Website, T-4
in Shop. Each rule has a question it counts next to the one it leaves out."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy import event, select

from manypens.extensions import utcnow
from manypens.projects.models import MANAGER_WAIT, Question
from projects.support import LiveClient, Person
from projects.test_access import Scene, make_scene, start
from projects.test_answers import let_answer, pass_time, present
from projects.test_reports import answer, asked, project_page
from projects.test_work_items import create_project, create_task


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    return make_scene(live)


def listed(scene: Scene, person: Person | None = None) -> dict[str, int]:
    """openQuestionCount of each project of the list, by the name of the project."""
    response = (person or scene.owner).get(f"/api/projects/workspaces/{scene.workspace.id}")
    assert response.status_code == 200, response.text
    return {p["name"]: p["openQuestionCount"] for p in response.json()["projects"]}


def total(scene: Scene, person: Person | None = None) -> int:
    response = (person or scene.owner).get(
        f"/api/projects/workspaces/{scene.workspace.id}/open-questions"
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"count"}, body
    count: int = body["count"]
    return count


def inboxes(scene: Scene) -> dict[str, int]:
    """The questions in the inbox of each project page, by the name of the project."""
    found: dict[str, int] = {}
    for project in (scene.project, scene.other_project):
        response = scene.owner.get(f"/api/projects/{project}")
        assert response.status_code == 200, response.text
        found[response.json()["name"]] = len(response.json()["inbox"])
    return found


def agree(scene: Scene, expected: dict[str, int]) -> None:
    """The list, the workspace, and the inboxes of the project pages say the same."""
    assert listed(scene) == expected
    assert inboxes(scene) == expected
    assert total(scene) == sum(expected.values())


def shop_token(scene: Scene) -> str:
    """A run in T-4 of Shop, released to a worker access of that project."""
    response = scene.owner.post(
        f"/api/projects/{scene.other_project}/access",
        {"agentId": scene.worker.agent_id, "role": "worker"},
    )
    assert response.status_code == 201, response.text
    access = response.json()["id"]
    response = scene.owner.post(
        f"/api/projects/access/{access}/releases", {"taskId": scene.tasks["T-4"]["id"]}
    )
    assert response.status_code == 201, response.text
    return start(scene.worker, "T-4")[1]


def question(scene: Scene, ref: str) -> uuid.UUID:
    with scene.client.app.state.sessionmaker() as db:
        found: uuid.UUID | None = db.scalar(
            select(Question.id).where(
                Question.workspace_id == scene.workspace.id,
                Question.number == int(ref.split("-")[1]),
            )
        )
        assert found is not None
        return found


# --- Counting -------------------------------------------------------------------------------------


def test_open_questions_with_people_count_per_project_and_in_the_workspace(scene: Scene) -> None:
    agree(scene, {"Website": 0, "Shop": 0})
    _, token = start(scene.worker, "M-1")
    # A question about the mission and one about a task of it count in Website.
    asked(scene.worker, token, "M-1", "Which launch date?")
    asked(scene.worker, token, "T-1", "Which headline?")
    agree(scene, {"Website": 2, "Shop": 0})
    shop = shop_token(scene)
    asked(scene.worker, shop, "T-4", "Which products?")
    agree(scene, {"Website": 2, "Shop": 1})


def test_an_answered_question_no_longer_counts(scene: Scene) -> None:
    _, token = start(scene.worker, "T-1")
    first = asked(scene.worker, token, "T-1", "Which headline?")
    asked(scene.worker, token, "T-1", "Which font?")
    agree(scene, {"Website": 2, "Shop": 0})
    assert answer(scene, first, text="The short one.").status_code == 200
    agree(scene, {"Website": 1, "Shop": 0})


def test_a_withdrawn_question_does_not_count(scene: Scene) -> None:
    _, token = start(scene.worker, "T-1")
    first = asked(scene.worker, token, "T-1", "Which headline?")
    asked(scene.worker, token, "T-1", "Which font?")
    with scene.client.app.state.sessionmaker() as db, db.begin():
        found = db.get(Question, question(scene, first))
        assert found is not None
        found.withdrawn_at = utcnow()
    agree(scene, {"Website": 1, "Shop": 0})


def test_a_question_with_the_main_session_counts_once_it_goes_to_people(scene: Scene) -> None:
    let_answer(scene)
    present(scene)
    _, token = start(scene.worker, "T-1")
    first = asked(scene.worker, token, "T-1", "Which headline?")
    second = asked(scene.worker, token, "T-1", "Which font?")
    # Both wait for the main session: none for people yet.
    agree(scene, {"Website": 0, "Shop": 0})
    assert len(project_page(scene)["withManager"]) == 2
    # The main session hands one on: it counts at once.
    handed = scene.manager.call("projects_escalate", {"question": first, "reason": "Yours."})
    assert not handed.is_error, handed.text
    agree(scene, {"Website": 1, "Shop": 0})
    # The other one goes to people when its time is up, without anything being written.
    pass_time(scene, MANAGER_WAIT.total_seconds() / 60 - 1)
    agree(scene, {"Website": 1, "Shop": 0})
    pass_time(scene, 1)
    agree(scene, {"Website": 2, "Shop": 0})
    with scene.client.app.state.sessionmaker() as db:
        row = db.get(Question, question(scene, second))
        assert row is not None
        assert row.escalated_at is None


def test_a_question_from_before_the_main_session_answered_counts(scene: Scene) -> None:
    # Questions asked before the main session could answer have neither a time with it nor a
    # time they went to people: they were with people from the start.
    _, token = start(scene.worker, "T-1")
    ref = asked(scene.worker, token, "T-1", "Which headline?")
    with scene.client.app.state.sessionmaker() as db, db.begin():
        found = db.get(Question, question(scene, ref))
        assert found is not None
        found.escalated_at = None
        found.escalation_reason = None
        found.with_manager_until = None
    agree(scene, {"Website": 1, "Shop": 0})


def test_questions_of_another_workspace_do_not_count(live: LiveClient, scene: Scene) -> None:
    other = make_scene(live)
    _, token = start(other.worker, "T-1")
    asked(other.worker, token, "T-1", "Which headline?")
    agree(scene, {"Website": 0, "Shop": 0})
    assert total(other) == 1


# --- Rights ---------------------------------------------------------------------------------------


def test_owners_and_editors_get_the_counts_viewers_zero_strangers_nothing(scene: Scene) -> None:
    _, token = start(scene.worker, "T-1")
    asked(scene.worker, token, "T-1", "Which headline?")
    workspace = scene.workspace
    for person in (workspace.owner, workspace.editor):
        assert listed(scene, person) == {"Website": 1, "Shop": 0}
        assert total(scene, person) == 1
    # A viewer cannot answer: nothing waits for it, in the list as in the workspace.
    assert listed(scene, workspace.viewer) == {"Website": 0, "Shop": 0}
    assert total(scene, workspace.viewer) == 0
    # The viewer still sees the question on the project page.
    assert len(project_page(scene, workspace.viewer)["inbox"]) == 1
    for path in (
        f"/api/projects/workspaces/{workspace.id}",
        f"/api/projects/workspaces/{workspace.id}/open-questions",
    ):
        assert workspace.outsider.get(path).status_code == 404, path
        assert workspace.owner.request("GET", path, csrf=False).status_code == 200, path
    unknown = f"/api/projects/workspaces/{uuid.uuid4()}/open-questions"
    assert workspace.owner.get(unknown).status_code == 404


def test_the_shell_gets_the_count_of_the_workspace_where_the_tool_names_it(scene: Scene) -> None:
    """The shell shows the number next to Projects from the path the tool names in GET /api/tools,
    with the ID of the workspace in place of {workspace}."""
    _, token = start(scene.worker, "T-1")
    asked(scene.worker, token, "T-1", "Which headline?")
    workspace = scene.workspace
    tools = {t["name"]: t for t in workspace.owner.get("/api/tools").json()["tools"]}
    path = tools["projects"]["countPath"].replace("{workspace}", str(workspace.id))
    for person, count in ((workspace.owner, 1), (workspace.editor, 1), (workspace.viewer, 0)):
        response = person.get(path)
        assert response.status_code == 200, response.text
        assert response.json() == {"count": count}
    assert workspace.outsider.get(path).status_code == 404


def test_signed_out_there_is_no_count(scene: Scene) -> None:
    response = scene.client.get(f"/api/projects/workspaces/{scene.workspace.id}/open-questions")
    assert response.status_code == 401


# --- One query ------------------------------------------------------------------------------------


@contextmanager
def counted(scene: Scene) -> Iterator[list[str]]:
    """The statements the database runs meanwhile; first the index of the search takes in the
    changes made so far, so that its statements do not count."""
    statements: list[str] = []
    state = scene.client.app.state
    assert state.events.wait_delivered(30) == 0
    assert state.search.wait_idle(30)
    engine = state.sessionmaker.kw["bind"]

    def note(*args: Any) -> None:
        statements.append(args[2])

    event.listen(engine, "before_cursor_execute", note)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", note)


def test_the_count_of_the_workspace_takes_as_many_statements_for_many_projects(
    live: LiveClient,
) -> None:
    few = make_scene(live)
    with counted(few) as statements:
        total(few)
    for n in range(4):
        project = create_project(few.owner, few.workspace.id, f"Extra {n}")
        create_task(few.owner, project, "Count")
    with counted(few) as more:
        total(few)
    assert len(more) == len(statements), (statements, more)
