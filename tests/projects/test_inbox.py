"""The inbox of the main session through the SDK client against a running server: the server keeps
the place of each manager access, so that calls without a cursor give nothing twice and a restart
goes on where the last call left off; a call waits for something new when asked to (wait_s) and
answers as soon as it comes; and one call reads every project the key is the manager access of.

The scene is that of the tests of the accesses: mission M-1 with T-1 and T-2, T-3 without a
mission in the project, T-4 in the project Shop; the shared connection is the worker access, a
key of its own the manager access of the project."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select

from manypens.extensions import utcnow
from manypens.projects import mcp_tools, messages
from manypens.projects.access import Context
from manypens.projects.api import lock_workspace
from manypens.projects.mcp_tools import INBOX_LOOK_AGAIN_S, INBOX_WAIT_MAX
from manypens.projects.models import Access, Answer, Question, Release, Report, Task
from projects.agents import Agent, _run_sync, access_key
from projects.support import LiveClient
from projects.test_access import Scene, bind, make_scene, start
from projects.test_answers import called, let_answer
from projects.test_reports import asked, reported


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    return make_scene(live)


@pytest.fixture
def pool() -> Iterator[ThreadPoolExecutor]:
    with ThreadPoolExecutor(max_workers=4) as found:
        yield found


def inbox(agent: Agent, **arguments: Any) -> dict[str, Any]:
    return called(agent, "projects_inbox", arguments)


def texts(found: dict[str, Any]) -> list[str]:
    """The texts of the reports among the entries of an inbox, in order."""
    return [e["text"] for e in found["entries"] if e["type"] == "report"]


def timed(make: Callable[[], dict[str, Any]]) -> tuple[dict[str, Any], float]:
    began = time.monotonic()
    found = make()
    return found, time.monotonic() - began


def waiting_inbox(
    pool: ThreadPoolExecutor, agent: Agent, **arguments: Any
) -> Future[tuple[dict[str, Any], float]]:
    """A call of projects_inbox that waits, in a thread of its own; it is under way once the
    server has its ear (a short pause covers the way there)."""
    found = pool.submit(timed, lambda: inbox(agent, **arguments))
    time.sleep(1.0)
    assert not found.done(), found.result()
    return found


def shop_worker(scene: Scene) -> tuple[str, str]:
    """The connection as the worker access of the project Shop too, with a run in T-4: the access
    and the token."""
    access = bind(scene.owner, scene.other_project, scene.worker, "worker")
    scene.release("T-4", access=access)
    _, token = start(scene.worker, "T-4")
    return access, token


# --- The place the server keeps -------------------------------------------------------------------


def test_calls_without_a_cursor_give_nothing_twice(scene: Scene) -> None:
    _, token = start(scene.worker, "T-1")
    reported(scene.worker, token, "T-1", "start", "Begun")
    first = inbox(scene.manager)
    assert texts(first) == ["Begun"]
    # Nothing new: nothing again.
    assert inbox(scene.manager)["entries"] == []
    reported(scene.worker, token, "T-1", "progress", "Half way")
    reported(scene.worker, token, "T-1", "done", "Finished")
    assert texts(inbox(scene.manager)) == ["Half way", "Finished"]
    assert inbox(scene.manager)["entries"] == []


def test_a_restarted_main_session_goes_on_where_it_left_off(scene: Scene) -> None:
    _, token = start(scene.worker, "T-1")
    reported(scene.worker, token, "T-1", "start", "Begun")
    assert texts(inbox(scene.manager)) == ["Begun"]
    reported(scene.worker, token, "T-1", "progress", "While it was away")
    # A new client of the same key (each call of Agent is a session of its own) without a cursor.
    again = Agent(scene.manager.url.removesuffix("/mcp"), scene.manager.key, scene.manager.key_id)
    again.agent_token = scene.manager.agent_token
    assert texts(inbox(again)) == ["While it was away"]


def test_a_cursor_reads_again_and_leaves_the_place_as_it_is(scene: Scene) -> None:
    _, token = start(scene.worker, "T-1")
    reported(scene.worker, token, "T-1", "start", "Begun")
    first = inbox(scene.manager)
    reported(scene.worker, token, "T-1", "progress", "Half way")
    # From the start of the first answer: both, as often as asked.
    beginning = first["cursor"]
    assert texts(inbox(scene.manager, cursor=beginning)) == ["Half way"]
    with scene.client.app.state.sessionmaker() as db:
        access = db.get(Access, uuid.UUID(scene.manager_access))
        assert access is not None
        kept = access.inbox_read_to
    assert texts(inbox(scene.manager, cursor=beginning)) == ["Half way"]
    with scene.client.app.state.sessionmaker() as db:
        access = db.get(Access, uuid.UUID(scene.manager_access))
        assert access is not None
        assert access.inbox_read_to == kept
    # The call without a cursor still gets it once: the place did not move.
    assert texts(inbox(scene.manager)) == ["Half way"]
    assert inbox(scene.manager)["entries"] == []


def test_a_full_page_goes_on_without_a_cursor(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The releases of the scene come first, in a page of their own.
    assert [e["change"] for e in inbox(scene.manager)["entries"]] == ["released"] * 3
    monkeypatch.setattr(mcp_tools, "INBOX_MAX", 3)
    _, token = start(scene.worker, "T-1")
    for number in range(5):
        reported(scene.worker, token, "T-1", "progress", f"Step {number}")
    first = inbox(scene.manager)
    assert (texts(first), first["more"]) == (["Step 0", "Step 1", "Step 2"], True)
    second = inbox(scene.manager)
    assert (texts(second), second["more"]) == (["Step 3", "Step 4"], False)
    assert inbox(scene.manager)["entries"] == []


def test_a_new_access_starts_at_the_open_questions(scene: Scene) -> None:
    let_answer(scene, False)
    _, token = start(scene.worker, "T-1")
    old = asked(scene.worker, token, "T-1", "Which colour?")
    answered = asked(scene.worker, token, "T-1", "Which font?")
    reported(scene.worker, token, "T-1", "progress", "Long ago")
    response = scene.owner.post(
        f"/api/projects/questions/{question_id(scene, answered)}/answer", {"text": "Serif"}
    )
    assert response.status_code == 200, response.text
    # Everything happened two hours ago: further back than the last 20 minutes.
    with scene.client.app.state.sessionmaker() as db, db.begin():
        for question in db.scalars(select(Question)):
            question.created_at -= timedelta(hours=2)
        for found in db.scalars(select(Report)):
            found.created_at -= timedelta(hours=2)
        for found in db.scalars(select(Answer)):
            found.answered_at -= timedelta(hours=2)
        for release in db.scalars(select(Release)):
            release.created_at -= timedelta(hours=2)
    # A new manager access begins with the oldest open question, and what came after it.
    entries = inbox(scene.manager)["entries"]
    assert [(e["type"], e.get("id") or e.get("question")) for e in entries][:1] == [
        ("question", old)
    ]
    assert {e["type"] for e in entries} == {"question", "answer", "report"}
    # Each access keeps a place of its own: a second key starts there as well.
    second = access_key(scene.owner, scene.workspace.id, "Second main session")
    bind(scene.owner, scene.project, second, "manager")
    assert inbox(second)["entries"] == entries
    assert inbox(scene.manager)["entries"] == []


def test_without_open_questions_a_new_access_starts_20_minutes_back(scene: Scene) -> None:
    _, token = start(scene.worker, "T-1")
    reported(scene.worker, token, "T-1", "start", "Long ago")
    reported(scene.worker, token, "T-1", "progress", "Just now")
    with scene.client.app.state.sessionmaker() as db, db.begin():
        first = db.scalars(select(Report).order_by(Report.created_at)).first()
        assert first is not None
        first.created_at -= timedelta(minutes=30)
    assert texts(inbox(scene.manager)) == ["Just now"]


def question_id(scene: Scene, ref: str) -> str:
    with scene.client.app.state.sessionmaker() as db:
        found = db.scalar(select(Question).where(Question.number == int(ref.split("-")[1])))
        assert found is not None
        return str(found.id)


# --- Waiting --------------------------------------------------------------------------------------


def test_a_waiting_call_ends_as_soon_as_a_question_comes(
    scene: Scene, pool: ThreadPoolExecutor
) -> None:
    let_answer(scene)
    _, token = start(scene.worker, "T-1")
    # Only the releases of the scene so far.
    assert {e["type"] for e in inbox(scene.manager)["entries"]} == {"plan"}
    assert inbox(scene.manager)["entries"] == []
    waiting = waiting_inbox(pool, scene.manager, wait_s=30)
    ref = asked(scene.worker, token, "T-1", "Which colour?")
    found, took = waiting.result(timeout=40)
    # Woken by the question, long before the call would have looked again by itself.
    assert took < INBOX_LOOK_AGAIN_S - 3, took
    assert [e["type"] for e in found["entries"]] == ["question"]
    assert [q["id"] for q in found["questions"]] == [ref]
    assert found["waited_s"] < INBOX_LOOK_AGAIN_S - 3


def test_a_waiting_call_wakes_for_an_answer_and_a_message_of_people(
    scene: Scene, pool: ThreadPoolExecutor
) -> None:
    let_answer(scene, False)
    _, token = start(scene.worker, "T-1")
    ref = asked(scene.worker, token, "T-1", "Which colour?")
    inbox(scene.manager)
    waiting = waiting_inbox(pool, scene.manager, wait_s=30)
    response = scene.owner.post(
        f"/api/projects/questions/{question_id(scene, ref)}/answer", {"text": "Blue"}
    )
    assert response.status_code == 200, response.text
    found, took = waiting.result(timeout=40)
    assert took < INBOX_LOOK_AGAIN_S - 3, took
    assert [e["type"] for e in found["entries"]] == ["answer"]
    waiting = waiting_inbox(pool, scene.manager, wait_s=30)
    response = scene.owner.post(
        f"/api/projects/tasks/{scene.tasks['T-1']['id']}/messages", {"text": "Use the logo"}
    )
    assert response.status_code == 201, response.text
    found, took = waiting.result(timeout=40)
    assert took < INBOX_LOOK_AGAIN_S - 3, took
    assert [e["type"] for e in found["entries"]] == ["message"]


def test_without_anything_new_a_waiting_call_ends_after_wait_s(scene: Scene) -> None:
    inbox(scene.manager)
    found, took = timed(lambda: inbox(scene.manager, wait_s=2))
    assert found["entries"] == []
    assert 2 <= took < 5, took
    assert 2 <= found["waited_s"] < 3
    # Without wait_s the call answers at once, as before.
    found, took = timed(lambda: inbox(scene.manager))
    assert took < 2, took
    assert found["waited_s"] == 0


def test_something_new_already_there_answers_at_once(scene: Scene) -> None:
    _, token = start(scene.worker, "T-1")
    reported(scene.worker, token, "T-1", "start", "Begun")
    found, took = timed(lambda: inbox(scene.manager, wait_s=INBOX_WAIT_MAX))
    assert texts(found) == ["Begun"]
    assert took < 3, took


def test_known_questions_do_not_end_the_wait(scene: Scene) -> None:
    let_answer(scene)
    inbox(scene.manager)
    _, token = start(scene.worker, "T-1")
    ref = asked(scene.worker, token, "T-1", "Which colour?")
    assert [q["id"] for q in inbox(scene.manager)["questions"]] == [ref]
    # The question still waits for the main session, but the inbox gave it already.
    found, took = timed(lambda: inbox(scene.manager, wait_s=2))
    assert took >= 2, took
    assert found["entries"] == []
    assert [q["id"] for q in found["questions"]] == [ref]


def test_the_wait_has_an_upper_bound(scene: Scene) -> None:
    for wrong in (INBOX_WAIT_MAX + 1, -1, True, "10", 3600):
        result = scene.manager.call("projects_inbox", {"wait_s": wrong})
        assert result.is_error, wrong
        assert result.text == f"wait_s must be a number of seconds from 0 to {INBOX_WAIT_MAX}"
    assert INBOX_WAIT_MAX == 50
    assert not scene.manager.call("projects_inbox", {"wait_s": 0.5}).is_error


def test_a_waiting_call_blocks_no_other_call(scene: Scene, pool: ThreadPoolExecutor) -> None:
    inbox(scene.manager)
    waiting = waiting_inbox(pool, scene.manager, wait_s=8)
    # Meanwhile the main session, the worker, and people go on as usual.
    _, overview = timed(lambda: called(scene.manager, "projects_overview"))
    assert overview < 3, overview
    _, token = start(scene.worker, "T-3")
    _, polled = timed(lambda: called(scene.worker, "projects_poll", {"run_token": token}))
    assert polled < 3, polled
    began = time.monotonic()
    response = scene.owner.get(f"/api/projects/{scene.project}/tasks")
    assert response.status_code == 200
    assert time.monotonic() - began < 3
    assert not waiting.done()
    found, took = waiting.result(timeout=20)
    assert found["entries"] == []
    assert took >= 7, took


def test_a_change_that_rings_no_bell_is_found_by_looking_again(
    scene: Scene, pool: ThreadPoolExecutor, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A message stored by another process (written straight to the database here) wakes no call;
    # the waiting call finds it when it looks again by itself.
    monkeypatch.setattr(mcp_tools, "INBOX_LOOK_AGAIN_S", 1)
    inbox(scene.manager)
    waiting = waiting_inbox(pool, scene.manager, wait_s=20)
    with scene.client.app.state.sessionmaker() as db, db.begin():
        task = db.scalar(select(Task).where(Task.number == 1))
        assert task is not None
        lock_workspace(db, scene.workspace.id)
        messages.send(
            db, Context(task), "From elsewhere", utcnow(), account_id=scene.owner.id, label="Owner"
        )
    found, took = waiting.result(timeout=30)
    assert [e["type"] for e in found["entries"]] == ["message"]
    assert took < 5, took


# --- Every project --------------------------------------------------------------------------------


def test_one_call_reads_every_project_of_the_key(scene: Scene) -> None:
    bind(scene.owner, scene.other_project, scene.manager, "manager")
    _, shop = shop_worker(scene)
    # The releases of both projects first.
    assert {e["change"] for e in inbox(scene.manager)["entries"]} == {"released"}
    _, token = start(scene.worker, "T-1")
    reported(scene.worker, token, "T-1", "start", "Site begun")
    reported(scene.worker, shop, "T-4", "start", "Shop begun")
    found = inbox(scene.manager)
    names = {scene.project: "Website", scene.other_project: "Shop"}
    assert texts(found) == ["Site begun", "Shop begun"]
    assert [e["project"]["id"] for e in found["entries"]] == [scene.project, scene.other_project]
    for entry in found["entries"]:
        assert entry["project"]["name"] == names[entry["project"]["id"]]
    assert {p["id"] for p in found["projects"]} == set(names)
    assert all("answering" in p for p in found["projects"])
    assert "project" not in found
    # With project: that one only, and its place alone moves.
    reported(scene.worker, token, "T-1", "progress", "Site half way")
    reported(scene.worker, shop, "T-4", "progress", "Shop half way")
    only = inbox(scene.manager, project=scene.project)
    assert texts(only) == ["Site half way"]
    assert only["project"] == {"id": scene.project, "name": "Website"}
    assert texts(inbox(scene.manager)) == ["Shop half way"]


def test_questions_of_every_project_name_their_project(scene: Scene) -> None:
    bind(scene.owner, scene.other_project, scene.manager, "manager")
    shop_access = next(
        a["id"]
        for a in scene.owner.get(f"/api/projects/{scene.other_project}/access").json()["accesses"]
        if a["role"] == "manager"
    )
    let_answer(scene)
    let_answer(scene, access=shop_access)
    inbox(scene.manager)
    _, shop = shop_worker(scene)
    ref = asked(scene.worker, shop, "T-4", "How many?")
    found = inbox(scene.manager)
    assert [(q["id"], q["project"]["id"]) for q in found["questions"]] == [
        (ref, scene.other_project)
    ]


def test_an_entry_of_the_second_project_wakes_a_waiting_call(
    scene: Scene, pool: ThreadPoolExecutor
) -> None:
    bind(scene.owner, scene.other_project, scene.manager, "manager")
    _, shop = shop_worker(scene)
    inbox(scene.manager)
    waiting = waiting_inbox(pool, scene.manager, wait_s=30)
    reported(scene.worker, shop, "T-4", "start", "Shop begun")
    found, took = waiting.result(timeout=40)
    assert took < INBOX_LOOK_AGAIN_S - 3, took
    assert texts(found) == ["Shop begun"]
    assert found["entries"][0]["project"]["id"] == scene.other_project


def test_no_project_without_the_right_shows(scene: Scene, pool: ThreadPoolExecutor) -> None:
    # The key is the manager access of the project only; in Shop the connection works.
    _, shop = shop_worker(scene)
    inbox(scene.manager)
    reported(scene.worker, shop, "T-4", "start", "Shop begun")
    assert inbox(scene.manager)["entries"] == []
    # Nor does an entry there wake a waiting call.
    waiting = waiting_inbox(pool, scene.manager, wait_s=3)
    reported(scene.worker, shop, "T-4", "progress", "Shop half way")
    found, took = waiting.result(timeout=20)
    assert found["entries"] == []
    assert took >= 3, took
    # A manager access of Shop of another key reads it; naming Shop here is not found.
    other = access_key(scene.owner, scene.workspace.id, "Shop main session")
    bind(scene.owner, scene.other_project, other, "manager")
    assert {e["project"]["id"] for e in inbox(other)["entries"]} == {scene.other_project}
    named = scene.manager.call("projects_inbox", {"project": scene.other_project})
    assert named.is_error
    assert named.text == "Project not found"
    # A worker access reads no inbox at all.
    worker = scene.worker.call("projects_inbox", {})
    assert worker.is_error
    assert worker.text == mcp_tools.USE_MANAGER.format(tool="projects_inbox")


def test_the_inbox_is_not_announced_as_a_call_without_effect(scene: Scene) -> None:
    # A call without a cursor moves the place on, so a client must not repeat it as if it changed
    # nothing; projects_read, which changes nothing, still says so.
    async def annotations(client: Any) -> Any:
        return {t.name: t.annotations for t in (await client.list_tools()).tools}

    found = _run_sync(lambda: scene.manager._session(annotations))
    inbox_hints = found["projects_inbox"]
    assert (inbox_hints.read_only_hint, inbox_hints.idempotent_hint) == (False, False)
    assert inbox_hints.destructive_hint is False
    read_hints = found["projects_read"]
    assert (read_hints.read_only_hint, read_hints.idempotent_hint) == (True, True)
