"""The accesses of a project over REST: only owners admit agents, release contexts, and end runs;
editors and viewers may not, and someone outside the workspace learns nothing."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from projects.support import Workspace, new_workspace
from projects.test_work_items import create_mission, create_project, create_task


def new_agent(workspace: Workspace, handle: str | None = None, **fields: Any) -> dict[str, Any]:
    """A new agent of the workspace, as an owner creates it on the page of the agents."""
    handle = handle or f"agent-{uuid.uuid4().hex[:8]}"
    response = workspace.owner.post(
        f"/api/workspaces/{workspace.id}/agents",
        {"handle": handle, "name": fields.pop("name", handle.title()), "role": "editor", **fields},
    )
    assert response.status_code == 201, response.text
    found: dict[str, Any] = response.json()
    return found


def bind(workspace: Workspace, project: str, role: str = "worker") -> dict[str, Any]:
    """Admit a new agent of the workspace to the project with the role."""
    response = workspace.owner.post(
        f"/api/projects/{project}/access", {"agentId": new_agent(workspace)["id"], "role": role}
    )
    assert response.status_code == 201, response.text
    found: dict[str, Any] = response.json()
    return found


@pytest.mark.parametrize("role", ["editor", "viewer", "outsider"])
def test_only_owners_handle_accesses(workspace: Workspace, role: str) -> None:
    project = create_project(workspace.owner, workspace.id)
    task = create_task(workspace.owner, project, "Write")
    access = bind(workspace, project)
    person = workspace.member(role)
    status = 404 if role == "outsider" else 403
    agent = new_agent(workspace)["id"]
    for method, path, body in (
        ("GET", f"/api/projects/{project}/access", None),
        ("POST", f"/api/projects/{project}/access", {"agentId": agent, "role": "worker"}),
        ("POST", f"/api/projects/access/{access['id']}/releases", {"taskId": task["id"]}),
        ("DELETE", f"/api/projects/access/{access['id']}", None),
    ):
        assert person.request(method, path, body).status_code == status, (method, path)
    # The owner may.
    released = workspace.owner.post(
        f"/api/projects/access/{access['id']}/releases", {"taskId": task["id"]}
    )
    assert released.status_code == 201
    release = released.json()["id"]
    assert person.delete(f"/api/projects/releases/{release}").status_code == status
    assert workspace.owner.delete(f"/api/projects/releases/{release}").status_code == 200
    assert person.delete(f"/api/projects/access/{access['id']}").status_code == status
    assert workspace.owner.delete(f"/api/projects/access/{access['id']}").status_code == 200


def test_changes_need_the_csrf_token(workspace: Workspace) -> None:
    project = create_project(workspace.owner, workspace.id)
    response = workspace.owner.request(
        "POST",
        f"/api/projects/{project}/access",
        {"agentId": str(uuid.uuid4()), "role": "worker"},
        csrf=False,
    )
    assert response.status_code == 403


def test_an_agent_has_one_active_access_per_project(workspace: Workspace) -> None:
    project = create_project(workspace.owner, workspace.id)
    other = create_project(workspace.owner, workspace.id, "Shop")
    agent = new_agent(workspace, "ada", name="Ada")
    path = f"/api/projects/{project}/access"
    first = workspace.owner.post(path, {"agentId": agent["id"], "role": "worker"})
    assert first.status_code == 201
    # The access names its agent and keeps its name as the label of the history; it has no key.
    body = first.json()
    assert (body["label"], body["keyId"]) == ("Ada", None)
    assert body["agent"] == {
        "id": agent["id"],
        "handle": "ada",
        "name": "Ada",
        "color": agent["color"],
        "role": "editor",
        "disabled": False,
    }
    again = workspace.owner.post(path, {"agentId": agent["id"], "role": "manager"})
    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "access_exists"
    # In another project, and after the first one was revoked, it may.
    worker = {"agentId": agent["id"], "role": "worker"}
    assert workspace.owner.post(f"/api/projects/{other}/access", worker).status_code == 201
    workspace.owner.delete(f"/api/projects/access/{first.json()['id']}")
    assert workspace.owner.post(path, worker).status_code == 201
    listed = workspace.owner.get(path).json()["accesses"]
    assert [(a["agent"]["handle"], a["active"]) for a in listed] == [("ada", True), ("ada", False)]


def test_roles_and_agents_are_checked(workspace: Workspace, app: TestClient) -> None:
    project = create_project(workspace.owner, workspace.id)
    path = f"/api/projects/{project}/access"
    agent = new_agent(workspace)["id"]
    assert workspace.owner.post(path, {"agentId": agent, "role": "owner"}).status_code == 422
    assert workspace.owner.post(path, {"agentId": "ada", "role": "worker"}).status_code == 422

    def refused(agent_id: str) -> str:
        response = workspace.owner.post(path, {"agentId": agent_id, "role": "worker"})
        assert response.status_code == 422, response.text
        code: str = response.json()["detail"]["code"]
        return code

    # An agent there is not, one of another workspace, and a disabled one are not admitted.
    assert refused(str(uuid.uuid4())) == "agent_unknown"
    elsewhere = new_workspace(app, "Elsewhere")
    assert refused(new_agent(elsewhere)["id"]) == "agent_unknown"
    disabled = new_agent(workspace)["id"]
    changed = workspace.owner.patch(
        f"/api/workspaces/{workspace.id}/agents/{disabled}", {"disabled": True}
    )
    assert changed.status_code == 200, changed.text
    assert refused(disabled) == "agent_disabled"


def test_what_may_be_released(workspace: Workspace) -> None:
    project = create_project(workspace.owner, workspace.id)
    other = create_project(workspace.owner, workspace.id, "Shop")
    mission = create_mission(workspace.owner, project, "Launch")
    task = create_task(workspace.owner, project, "Write", missionId=mission["id"])
    foreign = create_task(workspace.owner, other, "Count")
    worker = bind(workspace, project)
    manager = bind(workspace, project, "manager")
    path = f"/api/projects/access/{worker['id']}/releases"

    first = workspace.owner.post(path, {"taskId": task["id"]})
    assert first.status_code == 201
    assert first.json()["context"] == {
        "kind": "task",
        "id": task["id"],
        "ref": task["ref"],
        "title": "Write",
    }
    # Released again: the same release.
    again = workspace.owner.post(path, {"taskId": task["id"]})
    assert again.status_code == 200
    assert again.json()["id"] == first.json()["id"]
    assert workspace.owner.post(path, {"missionId": mission["id"]}).status_code == 201
    # By the readable ID too, as a person types it.
    by_ref = workspace.owner.post(path, {"ref": f" {task['ref'].lower()} "})
    assert by_ref.status_code == 200
    assert by_ref.json()["id"] == first.json()["id"]
    second = create_task(workspace.owner, project, "Test")
    assert workspace.owner.post(path, {"ref": second["ref"]}).status_code == 201

    def refused(body: dict[str, Any], access: str = worker["id"]) -> str:
        response = workspace.owner.post(f"/api/projects/access/{access}/releases", body)
        assert response.status_code >= 400, response.text
        code: str = response.json()["detail"]["code"]
        return code

    assert refused({"taskId": foreign["id"]}) == "context_not_found"
    assert refused({"taskId": str(uuid.uuid4())}) == "context_not_found"
    assert refused({}) == "context_invalid"
    assert refused({"taskId": task["id"], "missionId": mission["id"]}) == "context_invalid"
    assert refused({"taskId": task["id"], "ref": task["ref"]}) == "context_invalid"
    assert refused({"ref": "task 1"}) == "context_invalid"
    assert refused({"ref": foreign["ref"]}) == "context_not_found"
    assert refused({"ref": "T-999"}) == "context_not_found"
    assert refused({"taskId": task["id"]}, manager["id"]) == "access_not_worker"
    done = create_task(workspace.owner, project, "Done already")
    workspace.owner.patch(f"/api/projects/tasks/{done['id']}", {"state": "done"})
    assert refused({"taskId": done["id"]}) == "context_done"
    workspace.owner.delete(f"/api/projects/access/{worker['id']}")
    assert refused({"taskId": task["id"]}) == "access_revoked"
    # Revoking the access ended its releases.
    listed = workspace.owner.get(f"/api/projects/{project}/access").json()
    assert [r["active"] for r in listed["releases"]] == [False, False, False]


def test_the_accesses_of_another_workspace_are_not_found(app: TestClient) -> None:
    first, second = new_workspace(app), new_workspace(app, "Second")
    project = create_project(first.owner, first.id)
    access = bind(first, project)
    task = create_task(first.owner, project, "Write")
    assert second.owner.get(f"/api/projects/{project}/access").status_code == 404
    released = second.owner.post(
        f"/api/projects/access/{access['id']}/releases", {"taskId": task["id"]}
    )
    assert released.status_code == 404
    assert second.owner.delete(f"/api/projects/access/{access['id']}").status_code == 404
    assert second.owner.post(f"/api/projects/runs/{uuid.uuid4()}/end").status_code == 404
    # A task of the second workspace is no context of a project of the first.
    elsewhere = create_project(second.owner, second.id)
    stranger = create_task(second.owner, elsewhere, "Elsewhere")
    response = first.owner.post(
        f"/api/projects/access/{access['id']}/releases", {"taskId": stranger["id"]}
    )
    assert response.status_code == 404


def test_deleting_a_project_removes_its_accesses(workspace: Workspace) -> None:
    project = create_project(workspace.owner, workspace.id)
    task = create_task(workspace.owner, project, "Write")
    access = bind(workspace, project)
    workspace.owner.post(f"/api/projects/access/{access['id']}/releases", {"taskId": task["id"]})
    assert workspace.owner.delete(f"/api/projects/{project}").status_code == 200
    assert workspace.owner.delete(f"/api/projects/access/{access['id']}").status_code == 404
