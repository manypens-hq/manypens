"""Releases by people in the history of a mission or a task: every release an owner made shows as a
change to the plan by that person, on the pages of the dashboard for every member, in projects_read
and in projects_inbox, in order with the other entries, and paging neither skips nor repeats one.

The releases of the main session are changes to the plan already and show once. Releasing a
context released already, as copying the start prompt again does, reuses the release and adds no
entry. Who revoked a release is not stored, so the history shows a release as it was made.

The scene is that of the tests of the accesses: mission M-1 with T-1 and T-2, T-3 without a
mission, T-4 in another project; the owner released T-1, T-3, and M-1 to the worker access."""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import func, select

from manypens.core.models import Account, Membership
from manypens.projects import mcp_tools, reports
from manypens.projects.mcp_tools import INBOX_LOOK_AGAIN_S
from manypens.projects.models import Access, Message, PlanChange, Release, Report
from projects.support import LiveClient, Person, sign_in
from projects.test_access import Scene, make_scene, start
from projects.test_inbox import inbox, pool, waiting_inbox  # noqa: F401
from projects.test_messages import manager_read
from projects.test_planning import let_plan, mission_page, planned, task_page
from projects.test_reports import reported

LABEL = "Coding agents"


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    found = make_scene(live)
    with found.client.app.state.sessionmaker() as db, db.begin():
        access = db.get(Access, uuid.UUID(found.worker_access))
        assert access is not None
        access.label = LABEL
        # The releases of the scene are made already: they keep the label of the access as it is
        # when they are made, so they take it as well.
        for row in db.scalars(select(Release).where(Release.access_id == access.id)):
            row.access_label = LABEL
    return found


def releases(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in history if e["type"] == "plan" and e["change"] == "released"]


def release_rows(scene: Scene) -> dict[str, Release]:
    """The releases of the scene by the ID of their mission or task."""
    with scene.client.app.state.sessionmaker() as db:
        rows = db.scalars(select(Release).where(Release.workspace_id == scene.workspace.id)).all()
        for row in rows:
            db.expunge(row)
        return {str(r.task_id or r.mission_id): r for r in rows}


def about(scene: Scene, ref: str) -> dict[str, Any]:
    if ref == scene.mission["ref"]:
        item = scene.mission
        return {"kind": "mission", "id": item["id"], "ref": ref, "title": item["title"]}
    item = scene.tasks[ref]
    return {"kind": "task", "id": item["id"], "ref": ref, "title": item["title"]}


def expected(scene: Scene, ref: str, name: str | None = "owner") -> dict[str, Any]:
    """The entry of the release of `ref` by the owner to the worker access of the scene."""
    item = about(scene, ref)
    row = release_rows(scene)[item["id"]]
    return {
        "type": "plan",
        "id": str(row.id),
        "change": "released",
        "about": item,
        "mission": item if item["kind"] == "mission" else None,
        "fromMission": None,
        "worker": {"id": scene.worker_access, "label": LABEL},
        "by": {"kind": "person", "name": name},
        "at": row.created_at.isoformat(),
    }


def release(scene: Scene, ref: str, person: Person | None = None) -> Any:
    body = (
        {"missionId": scene.mission["id"]}
        if ref == scene.mission["ref"]
        else {"taskId": scene.tasks[ref]["id"]}
    )
    return (person or scene.owner).post(
        f"/api/projects/access/{scene.worker_access}/releases", body
    )


def page_of(scene: Scene, ref: str, person: Person | None = None) -> dict[str, Any]:
    kind = "missions" if ref == scene.mission["ref"] else "tasks"
    item = scene.mission if kind == "missions" else scene.tasks[ref]
    response = (person or scene.owner).get(f"/api/projects/{kind}/{item['id']}")
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


# --- The history ----------------------------------------------------------------------------------


def test_the_releases_of_people_are_in_the_history(scene: Scene) -> None:
    assert releases(task_page(scene, scene.tasks["T-1"]["id"])["history"]) == [
        expected(scene, "T-1")
    ]
    assert releases(task_page(scene, scene.tasks["T-3"]["id"])["history"]) == [
        expected(scene, "T-3")
    ]
    # A mission shows its own release and those of the tasks in it now.
    assert releases(mission_page(scene, scene.mission["id"])["history"]) == [
        expected(scene, "T-1"),
        expected(scene, "M-1"),
    ]
    # T-2 is released only through its mission: its own history has no release.
    assert releases(task_page(scene, scene.tasks["T-2"]["id"])["history"]) == []


def test_every_member_sees_the_releases_and_strangers_nothing(scene: Scene) -> None:
    workspace = scene.workspace
    for person in (workspace.owner, workspace.editor, workspace.viewer):
        assert releases(page_of(scene, "T-1", person)["history"]) == [expected(scene, "T-1")]
        assert releases(page_of(scene, "M-1", person)["history"]) == [
            expected(scene, "T-1"),
            expected(scene, "M-1"),
        ]
    path = f"/api/projects/tasks/{scene.tasks['T-1']['id']}"
    assert workspace.outsider.get(path).status_code == 404


def test_old_releases_take_their_place_among_the_other_entries(scene: Scene) -> None:
    _, token = start(scene.worker, "T-1")
    reported(scene.worker, token, "T-1", "start", "Begun")
    # The release dates from before the report, as releases made before the history knew them.
    with scene.client.app.state.sessionmaker() as db, db.begin():
        row = db.get(Release, release_rows(scene)[scene.tasks["T-1"]["id"]].id)
        report = db.scalar(select(Report))
        assert row is not None
        assert report is not None
        row.created_at = report.created_at - timedelta(minutes=5)
    history = task_page(scene, scene.tasks["T-1"]["id"])["history"]
    assert [(e["type"], e.get("change", e.get("kind"))) for e in history] == [
        ("plan", "released"),
        ("report", "start"),
    ]
    # Later than the report, it comes after it.
    with scene.client.app.state.sessionmaker() as db, db.begin():
        row = db.get(Release, release_rows(scene)[scene.tasks["T-1"]["id"]].id)
        assert row is not None
        row.created_at += timedelta(minutes=10)
    history = task_page(scene, scene.tasks["T-1"]["id"])["history"]
    assert [e["type"] for e in history] == ["report", "plan"]


def test_releasing_again_adds_no_entry(scene: Scene) -> None:
    before = task_page(scene, scene.tasks["T-1"]["id"])["history"]
    # Copying the start prompt again releases the context again: the release is reused.
    response = release(scene, "T-1")
    assert response.status_code == 200, response.text
    assert task_page(scene, scene.tasks["T-1"]["id"])["history"] == before


def test_a_revoked_release_stays_as_it_was_made_and_a_new_one_shows_too(scene: Scene) -> None:
    first = expected(scene, "T-3")
    response = scene.owner.delete(f"/api/projects/releases/{first['id']}")
    assert response.status_code == 200, response.text
    # Who revoked it is not stored: the release shows as it was made, nothing more.
    assert releases(task_page(scene, scene.tasks["T-3"]["id"])["history"]) == [first]
    response = release(scene, "T-3")
    assert response.status_code == 201, response.text
    found = releases(task_page(scene, scene.tasks["T-3"]["id"])["history"])
    assert [e["id"] for e in found] == [first["id"], response.json()["id"]]
    assert found[1]["by"] == {"kind": "person", "name": "owner"}


def test_a_release_of_the_main_session_shows_once(scene: Scene) -> None:
    let_plan(scene)
    planned(scene.manager, "projects_release", {"context": "T-2"})
    found = releases(task_page(scene, scene.tasks["T-2"]["id"])["history"])
    assert len(found) == 1
    assert found[0]["by"] == {"kind": "main_session", "label": "Main session"}
    with scene.client.app.state.sessionmaker() as db:
        assert db.scalar(select(func.count()).select_from(PlanChange)) == 1
    # The page Agents names the worker access of the release with its label, as for people.
    listed = scene.owner.get(f"/api/projects/{scene.project}/access").json()["releases"]
    [made] = [r for r in listed if r["context"]["ref"] == "T-2"]
    assert (made["accessId"], made["accessLabel"]) == (scene.worker_access, LABEL)
    # A person releasing it again reuses the release of the main session: still one entry.
    assert release(scene, "T-2").status_code == 200
    assert releases(task_page(scene, scene.tasks["T-2"]["id"])["history"]) == found
    # The main session releasing a context a person released already adds nothing either.
    planned(scene.manager, "projects_release", {"context": "T-3"})
    assert releases(task_page(scene, scene.tasks["T-3"]["id"])["history"]) == [
        expected(scene, "T-3")
    ]


def test_a_deleted_account_is_named_by_no_one(live: LiveClient, scene: Scene) -> None:
    second = sign_in(live, "second owner")
    with live.app.state.sessionmaker() as db, db.begin():
        db.add(Membership(workspace_id=scene.workspace.id, account_id=second.id, role="owner"))
    response = release(scene, "T-2", second)
    assert response.status_code == 201, response.text
    assert releases(task_page(scene, scene.tasks["T-2"]["id"])["history"])[0]["by"] == {
        "kind": "person",
        "name": "second owner",
    }
    with live.app.state.sessionmaker() as db, db.begin():
        account = db.get(Account, second.id)
        assert account is not None
        db.delete(account)
    found = releases(task_page(scene, scene.tasks["T-2"]["id"])["history"])
    assert found == [expected(scene, "T-2", name=None)]


# --- MCP ------------------------------------------------------------------------------------------


def test_the_main_session_reads_the_releases_of_people(scene: Scene) -> None:
    read = manager_read(scene, "M-1")["entries"]
    plan = [e for e in read if e["type"] == "plan"]
    worker = {"id": scene.worker_access, "label": LABEL}
    assert plan == [
        {
            "type": "plan",
            "at": expected(scene, "T-1")["at"],
            "about": "T-1",
            "change": "released",
            "mission": None,
            "fromMission": None,
            "worker": worker,
            "by": {"kind": "person", "name": "owner"},
        },
        {
            "type": "plan",
            "at": expected(scene, "M-1")["at"],
            "about": "M-1",
            "change": "released",
            "mission": "M-1",
            "fromMission": None,
            "worker": worker,
            "by": {"kind": "person", "name": "owner"},
        },
    ]
    # The description of projects_read names who made a change to the plan.
    description = scene.manager.tool_descriptions()["projects_read"]
    assert "for a release a person made {kind: person, name" in description


def test_the_inbox_gives_a_new_release_once(scene: Scene) -> None:
    # Before: the releases of the scene, once.
    first = inbox(scene.manager)
    assert [e["about"] for e in first["entries"] if e["type"] == "plan"] == ["T-1", "T-3", "M-1"]
    assert inbox(scene.manager)["entries"] == []
    assert release(scene, "T-2").status_code == 201
    found = inbox(scene.manager)["entries"]
    assert [(e["type"], e["about"], e["by"]) for e in found] == [
        ("plan", "T-2", {"kind": "person", "name": "owner"})
    ]
    assert found[0]["project"]["id"] == scene.project
    assert inbox(scene.manager)["entries"] == []


def test_a_release_wakes_a_waiting_inbox(
    scene: Scene,
    pool: ThreadPoolExecutor,  # noqa: F811
) -> None:
    inbox(scene.manager)
    waiting = waiting_inbox(pool, scene.manager, wait_s=30)
    assert release(scene, "T-2").status_code == 201
    found, took = waiting.result(timeout=40)
    # Woken by the release, long before the call would have looked again by itself.
    assert took < INBOX_LOOK_AGAIN_S - 3, took
    assert [(e["type"], e["about"]) for e in found["entries"]] == [("plan", "T-2")]


# --- Paging ---------------------------------------------------------------------------------------


def same_time(scene: Scene) -> None:
    """Every release, change to the plan, message, and report of the workspace at one time, so
    that a page can end on any kind of entry at the time of a release."""
    with scene.client.app.state.sessionmaker() as db, db.begin():
        at = db.scalar(select(func.max(Release.created_at)))
        assert at is not None
        for model in (Release, PlanChange, Message, Report):
            for row in db.scalars(select(model)):
                row.created_at = at


def paged(read: Any, whole: list[dict[str, Any]], key: str) -> None:
    """Paging with every limit gives the whole list, each entry once."""
    for limit in range(1, len(whole) + 1):
        seen: list[Any] = []
        cursor = None
        for _ in range(len(whole) + 1):
            part = read(limit, cursor)
            seen.extend(part["entries"])
            cursor = part[key]
            if not part["more"]:
                break
        assert seen == whole, limit


def test_reading_pages_through_releases_of_the_same_time(scene: Scene) -> None:
    let_plan(scene)
    # T-2 released by the main session, that release revoked, and released again by the owner: a
    # change to the plan and a release of a person about T-2; and a message and a report.
    planned(scene.manager, "projects_release", {"context": "T-2"})
    with scene.client.app.state.sessionmaker() as db, db.begin():
        for row in db.scalars(select(Release).where(Release.created_by_access.is_not(None))):
            row.revoked_at = row.created_at
    assert release(scene, "T-2").status_code == 201
    _, token = start(scene.worker, "M-1")
    reported(scene.worker, token, "T-1", "progress", "Half way")
    sent = scene.manager.call("projects_send", {"context": "M-1", "text": "Hello"})
    assert not sent.is_error, sent.text
    same_time(scene)
    whole = manager_read(scene, "M-1")["entries"]
    assert sorted(e["type"] for e in whole) == ["message", "plan", "plan", "plan", "plan", "report"]
    assert [e["by"]["kind"] for e in whole if e["type"] == "plan"].count("person") == 3

    def read(limit: int, cursor: str | None) -> dict[str, Any]:
        arguments: dict[str, Any] = {"limit": limit}
        if cursor is not None:
            arguments["cursor"] = cursor
        return manager_read(scene, "M-1", **arguments)

    paged(read, whole, "next")


def test_the_inbox_pages_through_releases_of_the_same_time(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, token = start(scene.worker, "M-1")
    reported(scene.worker, token, "T-1", "progress", "Half way")
    assert release(scene, "T-2").status_code == 201
    sent = scene.manager.call("projects_send", {"context": "T-3", "text": "Hello"})
    assert not sent.is_error, sent.text
    same_time(scene)
    with scene.client.app.state.sessionmaker() as db:
        at = db.scalar(select(func.min(Release.created_at)))
        assert at is not None
    start_cursor = reports.Position(
        at - timedelta(minutes=1), reports.LAST_KIND, reports.LAST_OWN
    ).cursor()
    whole = inbox(scene.manager, cursor=start_cursor)["entries"]
    assert sorted(e["type"] for e in whole) == ["message", "plan", "plan", "plan", "plan", "report"]
    for size in range(1, len(whole) + 1):
        monkeypatch.setattr(mcp_tools, "INBOX_MAX", size)

        seen: list[Any] = []
        cursor = None
        for _ in range(len(whole) + 1):
            part = inbox(scene.manager, cursor=cursor or start_cursor)
            assert len(part["entries"]) <= size
            seen.extend(part["entries"])
            cursor = part["cursor"]
            if not part["more"]:
                break
        assert seen == whole, size


def test_an_inbox_place_kept_before_releases_had_entries_still_holds(scene: Scene) -> None:
    # The place a manager access kept before: after every entry of a time, named by the kind that
    # was the last one then. Its inbox goes on after it, without the releases made before it.
    with scene.client.app.state.sessionmaker() as db, db.begin():
        last = db.scalar(select(func.max(Release.created_at)))
        assert last is not None
        access = db.get(Access, uuid.UUID(scene.manager_access))
        assert access is not None
        access.inbox_read_to = f"{last.isoformat()}/{reports.CHANGE_ORDER}/~"
    assert inbox(scene.manager)["entries"] == []
    _, token = start(scene.worker, "T-1")
    reported(scene.worker, token, "T-1", "start", "Begun")
    assert [e["type"] for e in inbox(scene.manager)["entries"]] == ["report"]
    # A cursor of that form, as an inbox gave it out, reads on from the same place.
    found = inbox(scene.manager, cursor=f"{last.isoformat()}/{reports.CHANGE_ORDER}/~")
    assert [e["type"] for e in found["entries"]] == ["report"]
    # That form names no place for any other kind.
    for kind in (reports.QUESTION_ORDER, reports.MESSAGE_ORDER):
        with pytest.raises(ValueError, match="no cursor"):
            reports.parse_cursor(f"{last.isoformat()}/{kind}/~")
