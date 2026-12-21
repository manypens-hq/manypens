"""ManyPens Projects in the shared search of the platform: what members and agents find, over the
web interface and the MCP tool `search`, and how the index follows the changes of people and
agents.

Members find every project of their workspace; agents only what their accesses reach (a manager
access the whole project, a worker access the contexts released to it); a key that acts as no agent
finds nothing of Projects; nobody finds anything of another workspace. A hit shows its text as it
reads, without the marks of Markdown."""

from __future__ import annotations

from typing import Any

import pytest

from manypens.projects.texts import plain
from projects.agents import Agent, access_key
from projects.support import LiveClient, Person, new_workspace
from projects.test_access import Scene, make_scene, start
from projects.test_reports import asked, question_id
from projects.test_work_items import create_mission, create_project, create_task

WAIT_S = 30


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    found = make_scene(live)
    settle(live)
    return found


def settle(client: LiveClient) -> None:
    """Wait until the index handled every change so far (it follows the events in a thread)."""
    assert client.app.state.search.wait_idle(WAIT_S)


def searched(person: Person, workspace_id: object, query: str, **options: str) -> Any:
    response = person.get(
        f"/api/workspaces/{workspace_id}/search?"
        + "&".join(f"{k}={v}" for k, v in {"q": query, **options}.items())
    )
    return response


def titles(person: Person, workspace_id: object, query: str, **options: str) -> list[str]:
    response = searched(person, workspace_id, query, app="projects", **options)
    assert response.status_code == 200, response.text
    return [hit["title"] for hit in response.json()["hits"]]


def agent_titles(agent: Agent, query: str, **options: Any) -> list[str]:
    result = agent.call("search", {"query": query, "app": "projects", **options})
    assert not result.is_error, result.text
    assert result.data is not None
    return [hit["title"] for hit in result.data["hits"]]


def test_members_find_every_project_of_their_workspace(scene: Scene) -> None:
    workspace = scene.workspace
    for role in ("owner", "editor", "viewer"):
        member = workspace.member(role)
        assert sorted(titles(member, workspace.id, "write page")) == [
            "T-1 Write the start page",
            "T-2 Write the price page",
        ]
        assert titles(member, workspace.id, "launch") == ["M-1 Launch"]
        assert titles(member, workspace.id, "count products") == ["T-4 Count the products"]
        assert titles(member, workspace.id, "shop", kind="project") == ["Shop"]
    # Readable IDs are words of their own: T-1 finds the task, not T-12 or M-1.
    assert titles(workspace.viewer, workspace.id, "T-1") == ["T-1 Write the start page"]
    assert titles(workspace.viewer, workspace.id, "M-1") == ["M-1 Launch"]
    # An account outside the workspace learns nothing, not even that it exists.
    assert searched(workspace.outsider, workspace.id, "launch").status_code == 404


def test_a_hit_names_its_project_and_opens_its_page(scene: Scene) -> None:
    response = searched(scene.owner, scene.workspace.id, "start page", app="projects")
    assert response.status_code == 200, response.text
    body = response.json()
    [hit] = body["hits"]
    task = scene.tasks["T-1"]
    assert hit["app"] == "projects"
    assert hit["kind"] == "task"
    assert hit["context"] == "Website · M-1"
    assert hit["path"] == f"/projects/t/{task['id']}"
    assert hit["ref"]["project"] == {"id": scene.project, "name": "Website"}
    assert hit["ref"]["context"] == "T-1"
    assert body["apps"]["projects"]["kinds"]["task"]["en"]


def test_other_workspaces_stay_apart(scene: Scene) -> None:
    other = new_workspace(scene.client, "Other")
    project = create_project(other.owner, other.id, "Hidden")
    create_task(other.owner, project, "Write the secret page")
    settle(scene.client)
    assert titles(other.owner, other.id, "secret") == ["T-1 Write the secret page"]
    assert titles(scene.owner, scene.workspace.id, "secret") == []
    assert searched(scene.owner, other.id, "secret").status_code == 404
    assert agent_titles(scene.manager, "secret") == []


def test_a_manager_finds_the_whole_project(scene: Scene) -> None:
    assert sorted(agent_titles(scene.manager, "page")) == [
        "T-1 Write the start page",
        "T-2 Write the price page",
    ]
    assert agent_titles(scene.manager, "colors") == ["T-3 Choose the colors"]
    assert agent_titles(scene.manager, "website", kind="project") == ["Website"]
    # Not the other project of the workspace, which is no project of its accesses.
    assert agent_titles(scene.manager, "count products") == []
    assert agent_titles(scene.manager, "shop") == []


def test_a_worker_finds_only_what_is_released_to_it(scene: Scene) -> None:
    worker = scene.worker
    # M-1 is released, with its tasks T-1 and T-2; T-3 on its own.
    assert sorted(agent_titles(worker, "page")) == [
        "T-1 Write the start page",
        "T-2 Write the price page",
    ]
    assert agent_titles(worker, "launch") == ["M-1 Launch"]
    assert agent_titles(worker, "colors") == ["T-3 Choose the colors"]
    # Not the project itself, nor the task of the other project.
    assert agent_titles(worker, "website", kind="project") == []
    assert agent_titles(worker, "count products") == []

    # A task that is not released stays hidden until it is.
    hidden = create_task(scene.owner, scene.project, "Write the imprint")
    settle(scene.client)
    assert agent_titles(worker, "imprint") == []
    assert agent_titles(scene.manager, "imprint") == ["T-5 Write the imprint"]
    scene.tasks["T-5"] = hidden
    scene.release("T-5")
    assert agent_titles(worker, "imprint") == ["T-5 Write the imprint"]
    assert hidden["ref"] == "T-5"


def test_a_task_a_new_mission_takes_leaves_the_worker_of_its_old_mission(scene: Scene) -> None:
    """A mission created in the dashboard with tasks moves them out of their missions: a worker
    released to the old mission no longer finds them, nor their questions."""
    _, token = start(scene.worker, "M-1")
    asked(scene.worker, token, "T-2", "Which prices go on the price page?", ["All", "Some"])
    settle(scene.client)
    assert sorted(agent_titles(scene.worker, "price")) == [
        "Q-1 Which prices go on the price page?",
        "T-2 Write the price page",
    ]
    task = scene.tasks["T-2"]
    mission = create_mission(scene.owner, scene.project, "Pricing", taskIds=[task["id"]])
    settle(scene.client)
    assert agent_titles(scene.worker, "price") == []
    assert sorted(agent_titles(scene.manager, "price")) == [
        "Q-1 Which prices go on the price page?",
        "T-2 Write the price page",
    ]
    hits = searched(scene.owner, scene.workspace.id, "price page", app="projects").json()["hits"]
    contexts = {hit["kind"]: hit["context"] for hit in hits}
    assert contexts == {"task": f"Website · {mission['ref']}", "question": "Website · T-2"}


def test_a_key_that_acts_as_no_agent_finds_nothing_of_projects(scene: Scene) -> None:
    key = access_key(scene.owner, scene.workspace.id, "Plain key")
    assert agent_titles(key, "launch") == []
    # It still finds what the other tools let every key find (none here), without an error.
    result = key.call("search", {"query": "launch"})
    assert not result.is_error, result.text


def test_questions_and_their_answers_are_found(scene: Scene) -> None:
    _, token = start(scene.worker, "T-1")
    ref = asked(
        scene.worker, token, "T-1", "Which headline fits the start page?", ["Bold claim", "Plain"]
    )
    settle(scene.client)
    expected = "Q-1 Which headline fits the start page?"
    assert titles(scene.workspace.viewer, scene.workspace.id, "headline") == [expected]
    assert agent_titles(scene.manager, "headline") == [expected]
    assert agent_titles(scene.worker, "headline") == [expected]

    response = searched(scene.owner, scene.workspace.id, "headline", app="projects")
    [hit] = response.json()["hits"]
    assert hit["kind"] == "question"
    assert hit["context"] == "Website · T-1"
    assert hit["path"] == f"/projects/t/{scene.tasks['T-1']['id']}"
    assert hit["ref"]["question"] == "Q-1"

    answered = scene.owner.post(
        f"/api/projects/questions/{question_id(scene, ref)}/answer",
        {"option": 1, "text": "Keep it calm"},
    )
    assert answered.status_code == 200, answered.text
    settle(scene.client)
    assert titles(scene.owner, scene.workspace.id, "keep calm") == [expected]


def test_hits_show_the_text_without_the_marks_of_markdown(scene: Scene) -> None:
    mission = scene.owner.patch(
        f"/api/projects/missions/{scene.mission['id']}",
        {
            "goal": "## Launch\n\n- Make the **footer** and the `imprint` [ready](https://example.com)"
        },
    )
    assert mission.status_code == 200, mission.text
    _, token = start(scene.worker, "T-1")
    asked(scene.worker, token, "T-1", "Should the navigation stay **fixed** at the top?", ["Yes"])
    settle(scene.client)
    response = searched(scene.owner, scene.workspace.id, "footer", app="projects")
    [hit] = response.json()["hits"]
    assert hit["excerpt"] == "Launch Make the footer and the imprint ready"
    response = searched(scene.owner, scene.workspace.id, "fixed", app="projects")
    [hit] = response.json()["hits"]
    assert hit["title"] == "Q-1 Should the navigation stay fixed at the top?"
    assert "*" not in hit["excerpt"]


@pytest.mark.parametrize(
    ("markdown", "text"),
    [
        ("Stay **fixed** or __scroll__?", "Stay fixed or scroll?"),
        ("An *em* and an _em_ word", "An em and an em word"),
        ("# Title\n> quoted\n1. one\n  - two", "Title\nquoted\none\n  two"),
        ("```\ncode()\n```", "\ncode()\n"),
        ("See ![logo](a.png) and [docs](https://example.com/a_b)", "See logo and docs"),
        (
            "Keep snake_case_names, 2 * 3 * 4 and a lone **",
            "Keep snake_case_names, 2 * 3 * 4 and a lone **",
        ),
        ("`a*b*c`", "a*b*c"),
    ],
)
def test_the_text_of_markdown_reads_without_its_marks(markdown: str, text: str) -> None:
    assert plain(markdown) == text


def test_the_index_follows_the_changes_of_people(scene: Scene) -> None:
    owner, workspace_id = scene.owner, scene.workspace.id
    task = scene.tasks["T-3"]

    changed = owner.patch(
        f"/api/projects/tasks/{task['id']}", {"description": "Warm tones with a green accent"}
    )
    assert changed.status_code == 200, changed.text
    renamed = owner.patch(f"/api/projects/{scene.project}", {"name": "Homepage"})
    assert renamed.status_code == 200, renamed.text
    mission = create_mission(owner, scene.project, "Polish", goal="Every page shines")
    settle(scene.client)
    assert titles(owner, workspace_id, "green accent") == ["T-3 Choose the colors"]
    assert titles(owner, workspace_id, "homepage", kind="project") == ["Homepage"]
    assert titles(owner, workspace_id, "website") == []
    hits = searched(owner, workspace_id, "start page", app="projects").json()["hits"]
    assert [hit["context"] for hit in hits] == ["Homepage · M-1"]
    assert titles(owner, workspace_id, "shines") == ["M-2 Polish"]

    # A task that moves to the other project is found there, under its new number.
    moved = owner.post(f"/api/projects/tasks/{task['id']}/move", {"projectId": scene.other_project})
    assert moved.status_code == 200, moved.text
    settle(scene.client)
    hits = searched(owner, workspace_id, "green accent", app="projects").json()["hits"]
    assert [(hit["title"], hit["context"]) for hit in hits] == [("T-3 Choose the colors", "Shop")]
    assert agent_titles(scene.manager, "green accent") == []

    # A deleted project takes everything in it out of the index.
    assert owner.delete(f"/api/projects/{scene.other_project}").status_code in (200, 204)
    settle(scene.client)
    assert titles(owner, workspace_id, "green accent") == []
    assert titles(owner, workspace_id, "count products") == []
    assert mission["ref"] == "M-2"


def test_the_index_follows_the_changes_of_agents(scene: Scene) -> None:
    allowed = scene.owner.patch(f"/api/projects/access/{scene.manager_access}", {"mayPlan": True})
    assert allowed.status_code == 200, allowed.text
    created = scene.manager.call(
        "projects_create_task", {"title": "Translate the start page", "description": "Dutch"}
    )
    assert not created.is_error, created.text
    settle(scene.client)
    assert titles(scene.owner, scene.workspace.id, "dutch") == ["T-5 Translate the start page"]
