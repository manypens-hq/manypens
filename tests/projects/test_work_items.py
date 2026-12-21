"""Projects, missions, and tasks over REST: what owners, editors, and viewers of a workspace may do
with them, the readable IDs of missions and tasks, moving tasks into and out of missions, the state
of a task, the backlog with its filters, and the rules for the texts people give."""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient

from projects.support import Person, Response, Workspace, new_workspace, sign_in

ROLES_THAT_EDIT = ("owner", "editor")


@dataclass
class Items:
    """A project with a mission and two tasks, one of them in the mission."""

    project: str
    mission: str
    task: str
    other_task: str


def create_project(person: Person, workspace_id: uuid.UUID, name: str = "Website") -> str:
    response = person.post(f"/api/projects/workspaces/{workspace_id}", {"name": name})
    assert response.status_code == 201, response.text
    project_id: str = response.json()["id"]
    return project_id


def create_task(person: Person, project_id: str, title: str, **fields: Any) -> dict[str, Any]:
    response = person.post(f"/api/projects/{project_id}/tasks", {"title": title, **fields})
    assert response.status_code == 201, response.text
    found: dict[str, Any] = response.json()
    return found


def create_mission(person: Person, project_id: str, title: str, **fields: Any) -> dict[str, Any]:
    response = person.post(f"/api/projects/{project_id}/missions", {"title": title, **fields})
    assert response.status_code == 201, response.text
    found: dict[str, Any] = response.json()
    return found


def backlog(person: Person, project_id: str, query: str = "") -> list[dict[str, Any]]:
    response = person.get(f"/api/projects/{project_id}/tasks{query}")
    assert response.status_code == 200, response.text
    tasks: list[dict[str, Any]] = response.json()["tasks"]
    return tasks


def refs(tasks: list[dict[str, Any]]) -> list[str]:
    return [t["ref"] for t in tasks]


@pytest.fixture
def items(workspace: Workspace) -> Items:
    project = create_project(workspace.owner, workspace.id)
    mission = create_mission(workspace.owner, project, "Launch")
    task = create_task(workspace.owner, project, "Write the start page", missionId=mission["id"])
    other = create_task(workspace.owner, project, "Choose the colors")
    return Items(project=project, mission=mission["id"], task=task["id"], other_task=other["id"])


# --- A mission with its tasks, and a task that moves ----------------------------------------------


@pytest.mark.parametrize("role", ROLES_THAT_EDIT)
def test_a_mission_with_three_tasks(workspace: Workspace, role: str) -> None:
    person = workspace.member(role)
    project = create_project(person, workspace.id)
    tasks = [create_task(person, project, title) for title in ("Draft", "Review", "Publish")]
    assert refs(tasks) == ["T-1", "T-2", "T-3"]
    assert all(t["mission"] is None and t["state"] == "open" for t in tasks)

    mission = create_mission(
        person, project, "First release", goal="Ship it.", taskIds=[t["id"] for t in tasks]
    )
    assert mission["ref"] == "M-1"
    assert (mission["taskCount"], mission["doneCount"]) == (3, 0)

    found = person.get(f"/api/projects/missions/{mission['id']}").json()
    assert found["title"] == "First release"
    assert found["goal"] == "Ship it."
    assert found["role"] == role
    assert found["project"]["id"] == project
    assert [(t["ref"], t["title"]) for t in found["tasks"]] == [
        ("T-1", "Draft"),
        ("T-2", "Review"),
        ("T-3", "Publish"),
    ]
    assert {t["mission"]["ref"] for t in found["tasks"]} == {"M-1"}

    listed = person.get(f"/api/projects/{project}").json()["missions"]
    assert [(m["ref"], m["taskCount"]) for m in listed] == [("M-1", 3)]


@pytest.mark.parametrize("role", ROLES_THAT_EDIT)
def test_a_task_keeps_its_id_in_and_out_of_a_mission(workspace: Workspace, role: str) -> None:
    person = workspace.member(role)
    project = create_project(person, workspace.id)
    create_task(person, project, "Earlier task")
    task = create_task(person, project, "Moving task")
    mission = create_mission(person, project, "Mission with a moving task")
    assert task["ref"] == "T-2"

    def current() -> dict[str, Any]:
        found: dict[str, Any] = person.get(f"/api/projects/tasks/{task['id']}").json()
        return found

    # Into the mission from the backlog, and out again.
    moved = person.post(
        f"/api/projects/{project}/assignment", {"taskIds": [task["id"]], "missionId": mission["id"]}
    )
    assert moved.status_code == 200, moved.text
    assert (current()["ref"], current()["mission"]["ref"]) == ("T-2", "M-1")
    assert refs(backlog(person, project, f"?mission={mission['id']}")) == ["T-2"]

    back = person.post(
        f"/api/projects/{project}/assignment", {"taskIds": [task["id"]], "missionId": None}
    )
    assert back.status_code == 200, back.text
    assert (current()["id"], current()["ref"], current()["mission"]) == (task["id"], "T-2", None)
    assert refs(backlog(person, project, "?mission=none")) == ["T-1", "T-2"]

    # The same on the page of the task.
    into = person.patch(f"/api/projects/tasks/{task['id']}", {"missionId": mission["id"]})
    assert into.json()["mission"]["ref"] == "M-1"
    out = person.patch(f"/api/projects/tasks/{task['id']}", {"missionId": None})
    assert (out.json()["ref"], out.json()["mission"]) == ("T-2", None)
    # A change of anything else leaves the mission as it is.
    person.patch(f"/api/projects/tasks/{task['id']}", {"missionId": mission["id"]})
    renamed = person.patch(f"/api/projects/tasks/{task['id']}", {"title": "Renamed"}).json()
    assert (renamed["ref"], renamed["title"], renamed["mission"]["ref"]) == (
        "T-2",
        "Renamed",
        "M-1",
    )


def test_numbers_count_per_workspace_and_are_never_handed_out_twice(
    app: TestClient, workspace: Workspace
) -> None:
    owner = workspace.owner
    first = create_project(owner, workspace.id, "First")
    assert refs([create_task(owner, first, t) for t in ("a", "b")]) == ["T-1", "T-2"]
    assert create_mission(owner, first, "Mission of the first project")["ref"] == "M-1"
    second = create_project(owner, workspace.id, "Second")
    assert create_task(owner, second, "c")["ref"] == "T-3"
    assert create_mission(owner, second, "Mission of the second project")["ref"] == "M-2"

    # The numbers of a deleted project stay taken.
    assert owner.delete(f"/api/projects/{second}").status_code == 200
    assert create_task(owner, first, "d")["ref"] == "T-4"
    assert create_mission(owner, first, "Another mission")["ref"] == "M-3"

    # Another workspace counts from 1.
    other = new_workspace(app, "Other")
    project = create_project(other.owner, other.id)
    assert create_task(other.owner, project, "e")["ref"] == "T-1"
    assert create_mission(other.owner, project, "Mission elsewhere")["ref"] == "M-1"


# --- Who may do what ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Route:
    method: str
    path: str
    body: Callable[[Items], Any] | None = None

    def call(self, person: Person, items: Items) -> Response:
        path = self.path.format(project=items.project, mission=items.mission, task=items.task)
        return person.request(self.method, path, self.body(items) if self.body else None)

    def __str__(self) -> str:
        return f"{self.method} {self.path}"


READING = (
    Route("GET", "/api/projects/{project}"),
    Route("GET", "/api/projects/{project}/tasks"),
    Route("GET", "/api/projects/missions/{mission}"),
    Route("GET", "/api/projects/tasks/{task}"),
)
# Every route that changes something, with a body that it accepts.
CHANGING = (
    Route("PATCH", "/api/projects/{project}", lambda _: {"name": "Renamed project"}),
    Route("POST", "/api/projects/{project}/tasks", lambda _: {"title": "New task"}),
    Route("POST", "/api/projects/{project}/missions", lambda _: {"title": "New mission"}),
    Route(
        "POST",
        "/api/projects/{project}/missions",
        lambda i: {"title": "Mission with a task", "taskIds": [i.other_task]},
    ),
    Route(
        "POST",
        "/api/projects/{project}/assignment",
        lambda i: {"taskIds": [i.other_task], "missionId": i.mission},
    ),
    Route(
        "POST",
        "/api/projects/{project}/assignment",
        lambda i: {"taskIds": [i.task], "missionId": None},
    ),
    Route("PATCH", "/api/projects/missions/{mission}", lambda _: {"goal": "A new goal."}),
    Route("PATCH", "/api/projects/tasks/{task}", lambda _: {"title": "Renamed task"}),
    Route("PATCH", "/api/projects/tasks/{task}", lambda _: {"description": "More words."}),
    Route("PATCH", "/api/projects/tasks/{task}", lambda _: {"missionId": None}),
    Route("PATCH", "/api/projects/tasks/{task}", lambda _: {"state": "done"}),
)
DELETING = (Route("DELETE", "/api/projects/{project}"),)


def snapshot(person: Person, items: Items) -> list[Any]:
    """Everything the routes can change, as the owner reads it."""
    return [
        person.get(f"/api/projects/workspaces/{workspace_of(person, items)}").json(),
        person.get(f"/api/projects/{items.project}").json(),
        backlog(person, items.project),
    ]


def workspace_of(person: Person, items: Items) -> str:
    found: str = person.get(f"/api/projects/{items.project}").json()["workspaceId"]
    return found


@pytest.mark.parametrize("route", CHANGING + DELETING, ids=str)
def test_a_viewer_can_change_nothing(workspace: Workspace, items: Items, route: Route) -> None:
    before = snapshot(workspace.owner, items)
    response = route.call(workspace.viewer, items)
    assert (response.status_code, response.json()["detail"]["code"]) == (403, "forbidden")
    assert snapshot(workspace.owner, items) == before


def test_a_viewer_cannot_create_a_project(workspace: Workspace) -> None:
    response = workspace.viewer.post(f"/api/projects/workspaces/{workspace.id}", {"name": "Mine"})
    assert response.status_code == 403
    listed = workspace.owner.get(f"/api/projects/workspaces/{workspace.id}").json()
    assert listed["projects"] == []


@pytest.mark.parametrize("role", ROLES_THAT_EDIT)
@pytest.mark.parametrize("route", CHANGING, ids=str)
def test_owners_and_editors_can_change(
    workspace: Workspace, items: Items, route: Route, role: str
) -> None:
    before = snapshot(workspace.owner, items)
    response = route.call(workspace.member(role), items)
    assert response.status_code in (200, 201), response.text
    assert snapshot(workspace.owner, items) != before


@pytest.mark.parametrize("role", ROLES_THAT_EDIT)
def test_owners_and_editors_can_create_projects(workspace: Workspace, role: str) -> None:
    create_project(workspace.member(role), workspace.id, f"Project of the {role}")
    listed = workspace.viewer.get(f"/api/projects/workspaces/{workspace.id}").json()
    assert [p["name"] for p in listed["projects"]] == [f"Project of the {role}"]


def test_only_an_owner_deletes_a_project(workspace: Workspace, items: Items) -> None:
    refused = workspace.editor.delete(f"/api/projects/{items.project}")
    assert refused.status_code == 403
    assert workspace.owner.delete(f"/api/projects/{items.project}").status_code == 200
    for route in READING:
        assert route.call(workspace.owner, items).status_code == 404, route


@pytest.mark.parametrize("role", ["owner", "editor", "viewer"])
def test_every_member_reads(workspace: Workspace, items: Items, role: str) -> None:
    person = workspace.member(role)
    for route in READING:
        response = route.call(person, items)
        assert response.status_code == 200, (route, response.text)
    listed = person.get(f"/api/projects/workspaces/{workspace.id}").json()
    assert listed["role"] == role
    assert [p["name"] for p in listed["projects"]] == ["Website"]
    assert person.get(f"/api/projects/tasks/{items.task}").json()["role"] == role


@pytest.mark.parametrize("route", READING + CHANGING + DELETING, ids=str)
def test_someone_outside_the_workspace_finds_nothing(
    workspace: Workspace, items: Items, route: Route
) -> None:
    before = snapshot(workspace.owner, items)
    response = route.call(workspace.outsider, items)
    assert (response.status_code, response.json()["detail"]["code"]) == (404, "not_found")
    assert snapshot(workspace.owner, items) == before
    listing = workspace.outsider.get(f"/api/projects/workspaces/{workspace.id}")
    assert listing.status_code == 404


def test_without_a_session_nothing_is_open(app: TestClient, items: Items) -> None:
    assert app.get(f"/api/projects/{items.project}").status_code == 401
    assert app.get(f"/api/projects/tasks/{items.task}").status_code == 401


def test_a_change_needs_the_csrf_token(workspace: Workspace, items: Items) -> None:
    response = workspace.owner.request(
        "PATCH", f"/api/projects/tasks/{items.task}", {"state": "done"}, csrf=False
    )
    assert (response.status_code, response.json()["detail"]["code"]) == (403, "csrf_invalid")
    assert workspace.owner.get(f"/api/projects/tasks/{items.task}").json()["state"] == "open"


def test_items_of_another_project_stay_apart(workspace: Workspace, items: Items) -> None:
    editor = workspace.editor
    other = create_project(editor, workspace.id, "Other")
    foreign_task = create_task(editor, other, "Elsewhere")
    foreign_mission = create_mission(editor, other, "Mission elsewhere")

    into_foreign = editor.post(
        f"/api/projects/{items.project}/assignment",
        {"taskIds": [items.other_task], "missionId": foreign_mission["id"]},
    )
    assert (into_foreign.status_code, into_foreign.json()["detail"]["code"]) == (
        404,
        "mission_not_found",
    )
    # All of them or none: a task of the other project spoils the whole request.
    mixed = editor.post(
        f"/api/projects/{items.project}/assignment",
        {"taskIds": [items.other_task, foreign_task["id"]], "missionId": items.mission},
    )
    assert (mixed.status_code, mixed.json()["detail"]["code"]) == (404, "task_not_found")
    assert editor.get(f"/api/projects/tasks/{items.other_task}").json()["mission"] is None

    patched = editor.patch(
        f"/api/projects/tasks/{items.task}", {"missionId": foreign_mission["id"]}
    )
    assert patched.status_code == 404
    created = editor.post(
        f"/api/projects/{items.project}/tasks",
        {"title": "Wrong mission", "missionId": foreign_mission["id"]},
    )
    assert created.status_code == 404
    new_mission = editor.post(
        f"/api/projects/{items.project}/missions",
        {"title": "Takes a foreign task", "taskIds": [foreign_task["id"]]},
    )
    assert new_mission.status_code == 404
    assert len(editor.get(f"/api/projects/{items.project}").json()["missions"]) == 1


def test_a_workspace_member_elsewhere_finds_nothing_here(
    app: TestClient, workspace: Workspace, items: Items
) -> None:
    stranger = new_workspace(app, "Elsewhere").owner
    for route in READING:
        assert route.call(stranger, items).status_code == 404, route


# --- The state of a task --------------------------------------------------------------------------


@pytest.mark.parametrize("role", ROLES_THAT_EDIT)
def test_a_person_sets_a_task_done_and_open_again(
    workspace: Workspace, items: Items, role: str
) -> None:
    person = workspace.member(role)
    done = person.patch(f"/api/projects/tasks/{items.task}", {"state": "done"})
    assert done.status_code == 200, done.text
    found = person.get(f"/api/projects/tasks/{items.task}").json()
    assert found["state"] == "done"
    assert found["stateBy"] == {"id": str(person.id), "name": role}
    assert found["stateAt"] is not None
    assert found["ref"] == "T-1"
    mission = person.get(f"/api/projects/missions/{items.mission}").json()
    assert (mission["taskCount"], mission["doneCount"]) == (1, 1)
    assert refs(backlog(person, items.project, "?state=open")) == ["T-2"]
    assert refs(backlog(person, items.project, "?state=all")) == ["T-1", "T-2"]

    reopened = person.patch(f"/api/projects/tasks/{items.task}", {"state": "open"}).json()
    assert reopened["state"] == "open"
    assert refs(backlog(person, items.project, "?state=open")) == ["T-1", "T-2"]


def test_the_time_of_the_last_change_moves_only_with_a_change(
    workspace: Workspace, items: Items
) -> None:
    editor = workspace.editor
    task = f"/api/projects/tasks/{items.task}"
    first = editor.get(task).json()
    unchanged = editor.patch(
        task, {"title": first["title"], "state": "open", "missionId": items.mission}
    ).json()
    assert unchanged["updatedAt"] == first["updatedAt"]
    editor.post(
        f"/api/projects/{items.project}/assignment",
        {"taskIds": [items.task], "missionId": items.mission},
    )
    assert editor.get(task).json()["updatedAt"] == first["updatedAt"]
    changed = editor.patch(task, {"title": "Another title"}).json()
    assert changed["updatedAt"] > first["updatedAt"]


def test_the_state_is_open_or_done(workspace: Workspace, items: Items) -> None:
    response = workspace.owner.patch(f"/api/projects/tasks/{items.task}", {"state": "closed"})
    assert response.status_code == 422


# --- The backlog ----------------------------------------------------------------------------------


def test_the_backlog_filters(workspace: Workspace) -> None:
    owner = workspace.owner
    project = create_project(owner, workspace.id)
    for title in ("Login form", "Logout button", "Search field", "Footer"):
        create_task(owner, project, title)
    mission = create_mission(
        owner,
        project,
        "Sign-in",
        taskIds=[t["id"] for t in backlog(owner, project) if t["title"].startswith("Log")],
    )
    tasks = {t["ref"]: t for t in backlog(owner, project)}
    owner.patch(f"/api/projects/tasks/{tasks['T-4']['id']}", {"state": "done"})

    assert refs(backlog(owner, project)) == ["T-1", "T-2", "T-3", "T-4"]
    assert refs(backlog(owner, project, "?state=open")) == ["T-1", "T-2", "T-3"]
    assert refs(backlog(owner, project, f"?mission={mission['id']}")) == ["T-1", "T-2"]
    assert refs(backlog(owner, project, "?mission=none")) == ["T-3", "T-4"]
    assert refs(backlog(owner, project, "?mission=none&state=open")) == ["T-3"]
    assert refs(backlog(owner, project, "?q=LOG")) == ["T-1", "T-2"]
    assert refs(backlog(owner, project, "?q=t-3")) == ["T-3"]
    assert refs(backlog(owner, project, "?q=%25")) == []
    assert refs(backlog(owner, project, "?q=_")) == []
    unknown = owner.get(f"/api/projects/{project}/tasks?mission=nonsense")
    assert unknown.status_code == 422
    listed = owner.get(f"/api/projects/workspaces/{workspace.id}").json()["projects"]
    assert [(p["taskCount"], p["openTaskCount"]) for p in listed] == [(4, 3)]


def test_the_workspace_lists_its_projects(workspace: Workspace, items: Items) -> None:
    found = workspace.viewer.get(f"/api/workspaces/{workspace.id}").json()
    assert found["projects"] == [{"id": items.project, "name": "Website"}]


# --- Texts ----------------------------------------------------------------------------------------


def test_titles_are_one_line_and_descriptions_may_have_several(
    workspace: Workspace, items: Items
) -> None:
    editor = workspace.editor
    task = f"/api/projects/tasks/{items.task}"

    def code(response: Response) -> tuple[int, str]:
        return response.status_code, response.json()["detail"]["code"]

    assert code(editor.patch(task, {"title": "Two\nlines"})) == (422, "name_control_characters")
    assert code(editor.patch(task, {"title": "Turned‮round"})) == (
        422,
        "name_control_characters",
    )
    assert code(editor.patch(task, {"title": "   "})) == (422, "name_invalid")
    assert code(editor.patch(task, {"title": "x" * 201})) == (422, "name_invalid")
    assert editor.patch(task, {"title": "  " + "x" * 200 + "  "}).status_code == 200
    assert code(editor.patch(task, {"description": "a\x00b"})) == (422, "text_control_characters")
    assert code(editor.patch(task, {"description": "x" * 20_001})) == (422, "text_too_long")

    kept = editor.patch(task, {"description": "# Steps\r\n\r\n- one\n\t- two\n"}).json()
    assert kept["description"] == "# Steps\n\n- one\n\t- two"
    assert code(editor.post(f"/api/projects/workspaces/{workspace.id}", {"name": "x" * 101})) == (
        422,
        "name_invalid",
    )
    assert code(editor.patch(f"/api/projects/missions/{items.mission}", {"goal": "x" * 4_001})) == (
        422,
        "text_too_long",
    )
    # A text that is too long names its field and its limit.
    too_long = {
        "description": (
            f"/api/projects/workspaces/{workspace.id}",
            "post",
            {"name": "Shop"},
            4_000,
        ),
        "goal": (f"/api/projects/missions/{items.mission}", "patch", {}, 4_000),
        "workerNotes": (task, "patch", {}, 4_000),
    }
    for field, (path, method, rest, limit) in too_long.items():
        answer = getattr(editor, method)(path, {**rest, field: "x" * (limit + 1)})
        assert answer.status_code == 422, answer.text
        assert answer.json()["detail"] == {"code": "text_too_long", "field": field, "max": limit}
    answer = editor.patch(task, {"description": "x" * 20_001})
    assert answer.json()["detail"] == {
        "code": "text_too_long",
        "field": "description",
        "max": 20_000,
    }


def test_the_readable_ids_have_their_form(workspace: Workspace, items: Items) -> None:
    for task in backlog(workspace.owner, items.project):
        assert re.fullmatch(r"T-[1-9][0-9]*", task["ref"])
    mission = workspace.owner.get(f"/api/projects/missions/{items.mission}").json()
    assert re.fullmatch(r"M-[1-9][0-9]*", mission["ref"])


def test_a_new_account_without_a_workspace_finds_nothing(app: TestClient, items: Items) -> None:
    newcomer = sign_in(app, "newcomer")
    assert newcomer.get(f"/api/projects/{items.project}").status_code == 404


# --- Tasks imported earlier -----------------------------------------------------------------------


def test_nothing_imports_and_tasks_imported_earlier_keep_their_source(
    workspace: Workspace, items: Items
) -> None:
    owner = workspace.owner
    # No route of an import is left, for any member.
    gone = uuid.uuid4()
    for method, path in (
        ("GET", f"/api/projects/{items.project}/imports"),
        ("POST", f"/api/projects/{items.project}/imports"),
        ("GET", f"/api/projects/imports/{gone}"),
        ("POST", f"/api/projects/imports/{gone}/parts"),
        ("POST", f"/api/projects/imports/{gone}/complete"),
        ("POST", f"/api/projects/imports/{gone}/apply"),
        ("DELETE", f"/api/projects/imports/{gone}"),
    ):
        for person in (owner, workspace.editor):
            body: dict[str, Any] | None = {} if method == "POST" else None
            assert person.request(method, path, body).status_code in (404, 405), (method, path)
    # A task an earlier version imported, closed in its source, still shows where it came from.
    from manypens.extensions import utcnow
    from manypens.projects.models import DONE, Import, Task

    sessionmaker = owner.client.app.state.sessionmaker  # type: ignore[attr-defined]
    with sessionmaker() as db:
        task = db.get(Task, uuid.UUID(items.other_task))
        assert task is not None
        earlier = Import(
            workspace_id=task.workspace_id,
            project_id=task.project_id,
            file_name="export.md",
            sha256="0" * 64,
            size=1,
            text="",
            status="applied",
            created_at=utcnow(),
        )
        db.add(earlier)
        db.flush()
        task.import_id = earlier.id
        task.source_ref = "ISSUE-4"
        task.source_status = "closed"
        task.state = DONE
        task.area = "web"
        db.commit()
    found = owner.get(f"/api/projects/tasks/{items.other_task}").json()
    assert (found["sourceRef"], found["sourceStatus"], found["area"]) == (
        "ISSUE-4",
        "closed",
        "web",
    )
    assert found["stateFromSource"] is True
    listed = {t["ref"]: t for t in backlog(owner, items.project, "?state=all")}
    assert listed[found["ref"]]["sourceRef"] == "ISSUE-4"
