"""Messages of the main session and of people to the runs of a mission or a task, and what the main
session reads, through the SDK client against a running server.

The scene: mission M-1 with T-1 and T-2, T-3 without a mission, T-4 in another project. Every worker
run uses the one shared connection; three runs work in parallel: a mission run on M-1 that works on
T-1, a task run on T-2, and a task run on T-3. The main session has a key of its own with the
manager access. A message has exactly one addressee: one to a task reaches the runs of the task and
the mission runs that work on it; one to a mission reaches the runs in the mission only. Each rule
has a call it allows next to the one it refuses."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import select

from manypens.core.models import AgentAction
from manypens.projects import pickup
from manypens.projects.mcp_tools import (
    ANSWER_SWITCH,
    KEEP_OUT_OF_TEXT,
    NO_ACCESS,
    RUN_ENDED,
    TOO_SOON,
)
from manypens.projects.models import Answer, Message, Pickup, Question, Report, RunTask
from projects.agents import Agent, Result, access_key, act_as
from projects.support import LiveClient, Person, new_workspace
from projects.test_access import (
    ENDED_BY_A_PERSON,
    Scene,
    bind,
    ended_unreleased,
    make_scene,
    read,
    start,
)
from projects.test_pickup import ack, acked, get, go_quiet, polled, waiting
from projects.test_reports import OPTIONS, answer, asked, mission_page, reported, task_page
from projects.test_work_items import create_mission, create_project, create_task


@dataclass
class Runs:
    """The three parallel worker runs of the scene: (run ID, token) each."""

    mission: tuple[str, str]
    t2: tuple[str, str]
    t3: tuple[str, str]


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    found = make_scene(live)
    found.release("T-2")
    return found


@pytest.fixture
def runs(scene: Scene) -> Runs:
    mission = start(scene.worker, "M-1")
    assert focused(scene.worker, mission[1], ["T-1"]) == ["T-1"]
    return Runs(mission=mission, t2=start(scene.worker, "T-2"), t3=start(scene.worker, "T-3"))


def send(agent: Agent, context: Any, text: Any) -> Result:
    return agent.call("projects_send", {"context": context, "text": text})


def sent(scene: Scene, context: str, text: str = "Please check the footer too.") -> str:
    result = send(scene.manager, context, text)
    assert not result.is_error, result.text
    assert result.data is not None
    assert result.data["about"] == context
    message_id: str = result.data["message_id"]
    return message_id


def focus(agent: Agent, token: Any, tasks: Any, drop: Any = None) -> Result:
    arguments: dict[str, Any] = {"run_token": token, "tasks": tasks}
    if drop is not None:
        arguments["drop"] = drop
    return agent.call("projects_focus", arguments)


def focused(agent: Agent, token: str, tasks: list[str], drop: bool = False) -> list[str]:
    result = focus(agent, token, tasks, drop or None)
    assert not result.is_error, result.text
    assert result.data is not None
    found: list[str] = result.data["tasks"]
    return found


def messages(scene: Scene, run: tuple[str, str]) -> list[str]:
    """The IDs of the messages a poll of the run returns."""
    return [m["message_id"] for m in polled(scene, run[0], run[1])["messages"]]


def manager_read(scene: Scene, context: str, **arguments: Any) -> dict[str, Any]:
    result = scene.manager.call("projects_read", {"context": context, **arguments})
    assert not result.is_error, result.text
    assert result.data is not None
    return result.data


def manager_get(scene: Scene, item: str) -> Result:
    return scene.manager.call("projects_get", {"id": item})


def dashboard_message(person: Person, kind: str, item_id: str, text: Any) -> Any:
    return person.post(f"/api/projects/{kind}s/{item_id}/messages", {"text": text})


# --- Where a message goes -------------------------------------------------------------------------


def test_a_message_to_a_task_reaches_the_runs_that_work_on_it_and_no_other(
    scene: Scene, runs: Runs
) -> None:
    message = sent(scene, "T-1", "Use the short title on the start page.")
    found = polled(scene, *runs.mission)["messages"]
    assert found == [
        {
            "message_id": message,
            "about": "T-1",
            "sender": "main_session",
            "text": "Use the short title on the start page.",
            "created_at": found[0]["created_at"],
        }
    ]
    # Not the task run of another task of the mission, nor the one of a task without a mission.
    assert messages(scene, runs.t2) == []
    assert messages(scene, runs.t3) == []
    # A task run of T-1 gets it as well.
    t1 = start(scene.worker, "T-1")
    assert messages(scene, t1) == [message]


def test_a_message_to_a_mission_reaches_its_mission_runs_only(scene: Scene, runs: Runs) -> None:
    message = sent(scene, "M-1", "The launch moves to Friday.")
    assert messages(scene, runs.mission) == [message]
    # A task run of a task in the mission does not get it, nor one outside.
    assert messages(scene, runs.t2) == []
    assert messages(scene, runs.t3) == []
    t1 = start(scene.worker, "T-1")
    assert messages(scene, t1) == []


def test_a_message_to_a_mission_does_not_reach_the_runs_of_another_mission(
    scene: Scene, runs: Runs
) -> None:
    other = create_mission(scene.owner, scene.project, "Shop")
    create_task(scene.owner, scene.project, "Count", missionId=other["id"])
    release = scene.owner.post(
        f"/api/projects/access/{scene.worker_access}/releases", {"missionId": other["id"]}
    )
    assert release.status_code in (200, 201), release.text
    second = start(scene.worker, "M-2")
    message = sent(scene, "M-1")
    assert messages(scene, second) == []
    assert acked(scene, second[1], message) == {message: "not_found"}
    to_second = sent(scene, "M-2")
    assert messages(scene, second) == [to_second]
    assert messages(scene, runs.mission) == [message]


def test_a_mission_run_gets_no_message_to_a_task_it_does_not_work_on(
    scene: Scene, runs: Runs
) -> None:
    message = sent(scene, "T-2", "The prices change on Monday.")
    assert messages(scene, runs.t2) == [message]
    assert messages(scene, runs.mission) == []
    # Once it works on the task, it gets it; it no longer does once it drops it again.
    assert focused(scene.worker, runs.mission[1], ["T-2"]) == ["T-1", "T-2"]
    assert messages(scene, runs.mission) == [message]
    assert focused(scene.worker, runs.mission[1], ["T-2"], drop=True) == ["T-1"]
    assert messages(scene, runs.mission) == []
    assert acked(scene, runs.mission[1], message) == {message: "not_found"}


def test_a_report_on_a_task_makes_its_messages_reach_the_mission_run(
    scene: Scene, runs: Runs
) -> None:
    message = sent(scene, "T-2")
    assert messages(scene, runs.mission) == []
    reported(scene.worker, runs.mission[1], "T-2", "progress", "Looking at the prices")
    assert messages(scene, runs.mission) == [message]


def test_a_task_taken_out_of_the_mission_is_out_of_reach_of_its_messages(
    scene: Scene, runs: Runs
) -> None:
    message = sent(scene, "T-1")
    moved = scene.owner.patch(
        f"/api/projects/tasks/{scene.tasks['T-1']['id']}", {"missionId": None}
    )
    assert moved.status_code == 200, moved.text
    assert messages(scene, runs.mission) == []
    assert acked(scene, runs.mission[1], message) == {message: "not_found"}
    assert get(scene.worker, runs.mission[1], message).text == f"{message} not found"


def test_a_foreign_message_is_not_found_with_the_token_of_another_run(
    scene: Scene, runs: Runs
) -> None:
    to_t2 = sent(scene, "T-2")
    to_mission = sent(scene, "M-1")
    to_t1 = sent(scene, "T-1")
    for run, foreign in (
        (runs.t3, (to_t2, to_mission, to_t1)),
        (runs.t2, (to_mission, to_t1)),
        (runs.mission, (to_t2,)),
    ):
        assert acked(scene, run[1], *foreign) == dict.fromkeys(foreign, "not_found")
        for ref in foreign:
            refused = get(scene.worker, run[1], ref)
            assert refused.is_error
            assert refused.text == f"{ref} not found"
    # Nothing of them was picked up by the runs they are meant for.
    assert messages(scene, runs.t2) == [to_t2]
    assert messages(scene, runs.mission) == [to_mission, to_t1]
    # A message that does not exist answers the same.
    assert acked(scene, runs.t2[1], "N-99") == {"N-99": "not_found"}
    assert get(scene.worker, runs.t2[1], "N-99").text == "N-99 not found"


def test_two_mission_runs_both_get_a_mission_message_whoever_confirms_first(
    scene: Scene, runs: Runs
) -> None:
    second = start(scene.worker, "M-1")
    message = sent(scene, "M-1")
    assert messages(scene, runs.mission) == [message]
    assert messages(scene, second) == [message]
    assert acked(scene, second[1], message) == {message: "picked_up"}
    assert messages(scene, second) == []
    assert messages(scene, runs.mission) == [message]
    assert acked(scene, runs.mission[1], message) == {message: "picked_up"}
    assert messages(scene, runs.mission) == []
    # The other way round with the next message.
    later = sent(scene, "M-1")
    assert acked(scene, runs.mission[1], later) == {later: "picked_up"}
    assert messages(scene, second) == [later]
    assert acked(scene, second[1], later) == {later: "picked_up"}
    pickups = manager_get(scene, later).data
    assert pickups is not None
    assert {p["run_id"] for p in pickups["pickups"]} == {runs.mission[0], second[0]}


def test_a_message_taken_but_not_confirmed_comes_again(scene: Scene, runs: Runs) -> None:
    message = sent(scene, "T-2", "Round the prices.")
    assert messages(scene, runs.t2) == [message]
    # The connection broke before projects_ack: the message comes again, and can be read again.
    assert messages(scene, runs.t2) == [message]
    found = get(scene.worker, runs.t2[1], message).data
    assert found is not None
    assert found == {
        "id": message,
        "kind": "message",
        "about": "T-2",
        "sender": "main_session",
        "text": "Round the prices.",
        "created_at": found["created_at"],
        "picked_up": None,
    }
    assert acked(scene, runs.t2[1], message) == {message: "picked_up"}
    assert acked(scene, runs.t2[1], message) == {message: "already"}
    assert messages(scene, runs.t2) == []
    again = get(scene.worker, runs.t2[1], message).data
    assert again is not None
    assert again["picked_up"]["by_this_run"] is True


def test_the_context_of_a_run_counts_and_lists_its_messages(scene: Scene, runs: Runs) -> None:
    first = sent(scene, "T-1")
    second = sent(scene, "M-1")
    sent(scene, "T-2")
    acked(scene, runs.mission[1], first)
    context = read(scene.worker, "M-1", runs.mission[1]).data
    assert context is not None
    assert context["waiting"] == {"answers": 0, "messages": 1}
    assert context["focus"] == ["T-1"]
    assert [(m["message_id"], m["picked_up"]) for m in context["messages"]] == [
        (first, True),
        (second, False),
    ]
    task_context = read(scene.worker, "T-3", runs.t3[1]).data
    assert task_context is not None
    assert task_context["waiting"]["messages"] == 0
    assert task_context["messages"] == []
    assert "focus" not in task_context


def test_messages_do_not_change_the_interval_and_respect_the_shortest_one(
    scene: Scene, runs: Runs
) -> None:
    sent(scene, "T-2")
    found = polled(scene, *runs.t2)
    assert found["next_poll_s"] == pickup.POLL_RARELY
    # Sooner than the shortest interval: the interval only, not the message.
    too_soon = scene.worker.call("projects_poll", {"run_token": runs.t2[1]})
    assert too_soon.data == {"next_poll_s": pickup.POLL_RARELY, "note": TOO_SOON}


# --- Restarts -------------------------------------------------------------------------------------


def test_a_restarted_run_gets_what_was_not_picked_up_and_keeps_its_tasks(
    scene: Scene, runs: Runs
) -> None:
    first = sent(scene, "T-1")
    acked(scene, runs.mission[1], first)
    go_quiet(scene, runs.mission[0])
    second = sent(scene, "T-1")
    restarted = start(scene.worker, "M-1")
    # It takes over the tasks of the quiet run: messages to T-1 keep reaching the session.
    assert focused(scene.worker, restarted[1], ["T-1"]) == ["T-1"]
    with scene.client.app.state.sessionmaker() as db:
        held = db.scalars(select(RunTask).where(RunTask.run_id == uuid.UUID(restarted[0]))).all()
        assert len(held) == 1
    assert messages(scene, restarted) == [second]
    third = sent(scene, "T-1")
    assert messages(scene, restarted) == [second, third]
    found = get(scene.worker, restarted[1], first).data
    assert found is not None
    assert found["picked_up"]["by_this_run"] is False


def test_a_restarted_mission_run_takes_over_the_tasks_without_naming_them(
    scene: Scene, runs: Runs
) -> None:
    go_quiet(scene, runs.mission[0])
    restarted = start(scene.worker, "M-1")
    message = sent(scene, "T-1")
    assert messages(scene, restarted) == [message]
    context = read(scene.worker, "M-1", restarted[1]).data
    assert context is not None
    assert context["focus"] == ["T-1"]


def test_an_active_mission_run_gives_no_tasks_to_a_new_one(scene: Scene, runs: Runs) -> None:
    other = start(scene.worker, "M-1")
    message = sent(scene, "T-1")
    assert messages(scene, other) == []
    assert messages(scene, runs.mission) == [message]


# --- Releases and runs end the pickup ------------------------------------------------------------


def test_a_revoked_release_ends_the_pickup_of_its_runs_only(scene: Scene, runs: Runs) -> None:
    sent(scene, "T-2")
    sent(scene, "T-3")
    release = next(r for r in scene.overview()["releases"] if r["context"]["ref"] == "T-2")
    assert scene.owner.delete(f"/api/projects/releases/{release['id']}").status_code == 200
    for refused in (
        scene.worker.call("projects_poll", {"run_token": runs.t2[1]}),
        ack(scene.worker, runs.t2[1], ["N-1"]),
        get(scene.worker, runs.t2[1], "N-1"),
    ):
        assert refused.text == ended_unreleased("T-2")
    assert waiting(scene, *runs.t3) == []
    assert messages(scene, runs.t3) == ["N-2"]


def test_a_revoked_mission_release_ends_the_mission_run(scene: Scene, runs: Runs) -> None:
    sent(scene, "M-1")
    release = next(r for r in scene.overview()["releases"] if r["context"]["ref"] == "M-1")
    assert scene.owner.delete(f"/api/projects/releases/{release['id']}").status_code == 200
    assert scene.worker.call("projects_poll", {"run_token": runs.mission[1]}).text == (
        ended_unreleased("M-1")
    )
    assert focus(scene.worker, runs.mission[1], ["T-1"]).text == ended_unreleased("M-1")
    assert messages(scene, runs.t2) == []


def test_an_ended_run_picks_up_nothing(scene: Scene, runs: Runs) -> None:
    sent(scene, "T-3")
    assert scene.owner.post(f"/api/projects/runs/{runs.t3[0]}/end").status_code == 200
    assert scene.worker.call("projects_poll", {"run_token": runs.t3[1]}).text == ENDED_BY_A_PERSON
    assert ack(scene.worker, runs.t3[1], ["N-1"]).text == ENDED_BY_A_PERSON


# --- The main session -----------------------------------------------------------------------------


def test_the_main_session_reads_several_contexts(scene: Scene, runs: Runs) -> None:
    reported(scene.worker, runs.mission[1], "M-1", "start", "Starting the launch")
    reported(scene.worker, runs.mission[1], "T-1", "progress", "Start page drafted")
    question = asked(scene.worker, runs.t2[1], "T-2", "Which currency?", OPTIONS)
    assert answer(scene, question, option=0, text="Euro").status_code == 200
    message = sent(scene, "T-2", "Prices without cents.")
    acked(scene, runs.t2[1], question, message)
    reported(scene.worker, runs.t3[1], "T-3", "blocker", "No palette yet")

    mission = manager_read(scene, "M-1")
    assert (mission["context"], mission["kind"], mission["title"]) == ("M-1", "mission", "Launch")
    # The releases of the owner come first: T-1 and M-1 with the scene, T-2 with these tests.
    assert [(e["type"], e["about"]) for e in mission["entries"]] == [
        ("plan", "T-1"),
        ("plan", "M-1"),
        ("plan", "T-2"),
        ("report", "M-1"),
        ("report", "T-1"),
        ("question", "T-2"),
        ("answer", "T-2"),
        ("message", "T-2"),
    ]
    assert mission["more"] is False
    by_type = {e["type"]: e for e in mission["entries"]}
    assert by_type["question"]["id"] == question
    assert by_type["question"]["open"] is False
    assert by_type["answer"]["option"] == 0
    assert by_type["answer"]["answeredBy"] == {"kind": "person", "name": "editor"}
    assert [p["run_id"] for p in by_type["answer"]["pickups"]] == [runs.t2[0]]
    assert by_type["message"]["id"] == message
    assert by_type["message"]["text"] == "Prices without cents."
    assert by_type["message"]["sender"] == {"kind": "main_session", "label": "Main session"}
    assert [p["run_id"] for p in by_type["message"]["pickups"]] == [runs.t2[0]]

    task = manager_read(scene, "T-3")
    assert [(e["type"], e.get("change"), e.get("text")) for e in task["entries"]] == [
        ("plan", "released", None),
        ("report", None, "No palette yet"),
    ]
    assert manager_read(scene, "T-2")["entries"][-1]["id"] == message

    overview = scene.manager.call("projects_overview").data
    assert overview is not None
    assert {r["context"]: r["tasks"] for r in overview["activeRuns"]} == {
        "M-1": ["T-1"],
        "T-2": [],
        "T-3": [],
    }
    assert overview["messagesNotPickedUp"] == []


def test_the_history_reads_in_parts(scene: Scene, runs: Runs) -> None:
    for number in range(5):
        reported(scene.worker, runs.t3[1], "T-3", "progress", f"Step {number}")
    # The release of T-3 and five reports. More reports than asked for: announced, also without
    # any other entry after them.
    assert manager_read(scene, "T-3", limit=5)["more"] is True
    assert manager_read(scene, "T-3", limit=6)["more"] is False
    sent(scene, "T-3", "Last")
    first = manager_read(scene, "T-3", limit=4)
    assert [e.get("text", e["type"]) for e in first["entries"]] == [
        "plan",
        "Step 0",
        "Step 1",
        "Step 2",
    ]
    assert first["more"] is True
    rest = manager_read(scene, "T-3", since=first["entries"][-1]["at"], limit=4)
    assert [e["text"] for e in rest["entries"]] == ["Step 3", "Step 4", "Last"]
    assert rest["more"] is False
    # The release and five reports, limit 6: the message after them is still announced.
    assert manager_read(scene, "T-3", limit=6)["more"] is True
    for bad in ({"limit": 0}, {"limit": 201}, {"limit": True}, {"limit": "5"}):
        refused = scene.manager.call("projects_read", {"context": "T-3", **bad})
        assert refused.is_error
        assert refused.text == "limit must be a whole number from 1 to 200"
    for bad_since in ("yesterday", "2026-12-12T10:00:00", 5, "x" * 41):
        refused = scene.manager.call("projects_read", {"context": "T-3", "since": bad_since})
        assert refused.is_error
        assert refused.text == "since must be a time with its offset, as the entries give it in at"


def test_reading_in_parts_neither_skips_nor_repeats_entries_of_the_same_time(
    scene: Scene, runs: Runs
) -> None:
    reported(scene.worker, runs.t3[1], "T-3", "progress", "Before")
    for number in range(2):
        reported(scene.worker, runs.t3[1], "T-3", "progress", f"Same {number}")
    asked(scene.worker, runs.t3[1], "T-3", "Same question?")
    answered = asked(scene.worker, runs.t3[1], "T-3", "Same answered?")
    assert answer(scene, answered, text="Same answer").status_code == 200
    for number in range(2):
        sent(scene, "T-3", f"Same message {number}")
    reported(scene.worker, runs.t3[1], "T-3", "progress", "After")
    # Two reports, two questions, an answer, and two messages at exactly the same time.
    with scene.client.app.state.sessionmaker() as db:
        same = db.scalars(select(Report).where(Report.text == "Same 0")).one().created_at
        for report in db.scalars(select(Report).where(Report.text.startswith("Same"))):
            report.created_at = same
        for question in db.scalars(select(Question)):
            question.created_at = same
        for answer_ in db.scalars(select(Answer)):
            answer_.answered_at = same
        for message in db.scalars(select(Message)):
            message.created_at = same
        db.commit()
    whole = manager_read(scene, "T-3")
    assert whole["more"] is False
    assert whole["next"] is None
    # The release of T-3 by the owner comes first, as a change to the plan without a text.
    texts = [e.get("text", e["type"]) for e in whole["entries"]]
    assert texts[:2] == ["plan", "Before"]
    assert texts[-1] == "After"
    assert sorted(texts[2:-1]) == sorted(
        [
            "Same 0",
            "Same 1",
            "Same question?",
            "Same answered?",
            "Same answer",
            "Same message 0",
            "Same message 1",
        ]
    )
    assert len({e["at"] for e in whole["entries"][2:-1]}) == 1
    for limit in (1, 2, 3, 4):
        page = manager_read(scene, "T-3", limit=limit)
        read_ = list(page["entries"])
        # Every part brings at least one new entry: more parts than entries mean repeats.
        for _ in range(len(texts)):
            if not page["more"]:
                break
            page = manager_read(scene, "T-3", limit=limit, cursor=page["next"])
            read_ += page["entries"]
        assert page["more"] is False, limit
        assert [e.get("text", e["type"]) for e in read_] == texts, limit
        assert page["next"] is None
    # since still reads after a time: nothing of the same time comes again.
    after_same = manager_read(scene, "T-3", since=whole["entries"][2]["at"])
    assert [e["text"] for e in after_same["entries"]] == ["After"]
    for bad in (
        "yesterday",
        "2026-12-12T10:00:00+00:00/0",
        "2026-12-12T10:00:00/1/000000000001",
        "2026-12-12T10:00:00+00:00/4/000000000001",
        "2026-12-12T10:00:00+00:00/0/x",
        "2026-12-12T10:00:00+00:00/3/1",
        5,
        "x" * 101,
    ):
        refused = scene.manager.call("projects_read", {"context": "T-3", "cursor": bad})
        assert refused.is_error
        assert refused.text == "cursor must be the next of an earlier answer of projects_read"


def test_the_overview_shows_waiting_questions_messages_and_runs(scene: Scene, runs: Runs) -> None:
    question = asked(scene.worker, runs.t3[1], "T-3", "Dark or light?")
    to_t2 = sent(scene, "T-2")
    to_mission = sent(scene, "M-1")
    acked(scene, runs.mission[1], to_mission)
    overview = scene.manager.call("projects_overview").data
    assert overview is not None
    [open_question] = overview["openQuestions"]
    assert open_question["id"] == question
    assert 0 <= open_question["ageSeconds"] < 60
    assert [(m["id"], m["about"]) for m in overview["messagesNotPickedUp"]] == [(to_t2, "T-2")]
    labels = {r["label"] for r in overview["activeRuns"]}
    assert len(labels) == 1
    only_mission = scene.manager.call("projects_overview", {"mission": "M-1"}).data
    assert only_mission is not None
    assert [m["id"] for m in only_mission["messagesNotPickedUp"]] == [to_t2]
    sent(scene, "T-3")
    again = scene.manager.call("projects_overview", {"mission": "M-1"}).data
    assert again is not None
    assert [m["id"] for m in again["messagesNotPickedUp"]] == [to_t2]


def test_the_main_session_gets_questions_and_messages_of_its_project(
    scene: Scene, runs: Runs
) -> None:
    question = asked(scene.worker, runs.t2[1], "T-2", "Which currency?", OPTIONS)
    open_found = manager_get(scene, question).data
    assert open_found is not None
    assert (open_found["kind"], open_found["status"], open_found["answer"]) == (
        "question",
        "open",
        None,
    )
    answer(scene, question, option=1)
    acked(scene, runs.t2[1], question)
    answered = manager_get(scene, question).data
    assert answered is not None
    assert answered["answer"]["optionText"] == OPTIONS[1]
    assert [p["run_id"] for p in answered["answer"]["pickups"]] == [runs.t2[0]]

    message = sent(scene, "M-1", "Text")
    found = manager_get(scene, message).data
    assert found is not None
    assert found == {
        "kind": "message",
        "id": message,
        "about": "M-1",
        "text": "Text",
        "sender": {"kind": "main_session", "label": "Main session"},
        "sentAt": found["sentAt"],
        "pickups": [],
    }
    for unknown in ("N-99", "Q-99"):
        refused = manager_get(scene, unknown)
        assert refused.is_error
        assert refused.text == f"{unknown} not found"


def test_an_open_question_stays_open_after_a_message(scene: Scene, runs: Runs) -> None:
    question = asked(scene.worker, runs.t2[1], "T-2", "Which currency?", OPTIONS)
    message = sent(scene, "T-2", "Euro, I think.")
    assert waiting(scene, *runs.t2) == []
    assert messages(scene, runs.t2) == [message]
    assert acked(scene, runs.t2[1], question) == {question: "not_found"}
    page = task_page(scene, "T-2")
    assert page["status"]["status"] == "needs_input"
    assert page["questions"][0]["open"] is True
    overview = scene.manager.call("projects_overview").data
    assert overview is not None
    assert [q["id"] for q in overview["openQuestions"]] == [question]


def test_the_main_session_works_not_as_a_worker_nor_answers_unless_let(
    scene: Scene, runs: Runs
) -> None:
    question = asked(scene.worker, runs.t2[1], "T-2", "Which currency?")
    tools = scene.manager.tools()
    assert {"projects_send", "projects_read", "projects_focus", "projects_answer"} <= set(tools)
    refused = scene.manager.call("projects_answer", {"question": question, "text": "Euro"})
    assert refused.text == ANSWER_SWITCH.format(tool="projects_answer")
    token = runs.t2[1]
    for tool, arguments in (
        ("projects_start", {"context": "T-2"}),
        ("projects_poll", {"run_token": token}),
        ("projects_ack", {"run_token": token, "ids": [question]}),
        ("projects_get", {"run_token": token, "id": question}),
        ("projects_focus", {"run_token": token, "tasks": ["T-1"]}),
        ("projects_report", {"run_token": token, "about": "T-2", "kind": "done", "text": "x"}),
        ("projects_ask", {"run_token": token, "about": "T-2", "question": "x"}),
    ):
        refused = scene.manager.call(tool, arguments)
        assert refused.is_error, tool
        assert "use the worker agent" in refused.text, tool
    # A message answers nothing.
    sent(scene, "T-2", "Answer: Euro")
    assert task_page(scene, "T-2")["questions"][0]["open"] is True
    # Nothing of it reached the run of the token it held.
    assert waiting(scene, *runs.t2) == []


def test_a_worker_cannot_send_or_read_the_project(scene: Scene, runs: Runs) -> None:
    for tool, arguments in (
        ("projects_send", {"context": "T-2", "text": "Hello"}),
        ("projects_read", {"context": "T-2"}),
        ("projects_overview", {}),
    ):
        refused = scene.worker.call(tool, arguments)
        assert refused.is_error, tool
        assert "use the manager agent" in refused.text, tool
    # projects_get without a run_token is the call of the main session.
    refused = scene.worker.call("projects_get", {"id": "Q-1"})
    assert refused.text == RUN_ENDED
    with scene.client.app.state.sessionmaker() as db:
        assert db.scalars(select(Message)).all() == []


def test_other_projects_and_workspaces_are_out_of_reach(scene: Scene, runs: Runs) -> None:
    # A message and a question in the other project, which the main session has no access to.
    other = dashboard_message(scene.owner, "task", scene.tasks["T-4"]["id"], "Elsewhere")
    assert other.status_code == 201, other.text
    other_ref = other.json()["ref"]
    for tool, arguments in (
        ("projects_send", {"context": "T-4", "text": "Hello"}),
        ("projects_read", {"context": "T-4"}),
    ):
        refused = scene.manager.call(tool, arguments)
        assert refused.is_error
        assert refused.text == "T-4 not found"
    assert manager_get(scene, other_ref).text == f"{other_ref} not found"
    # Another workspace: its numbers are its own, its main session reaches nothing here.
    elsewhere = new_workspace(scene.client)
    project = create_project(elsewhere.owner, elsewhere.id)
    create_task(elsewhere.owner, project, "Count")
    manager = access_key(elsewhere.owner, elsewhere.id, "Main session")
    bind(elsewhere.owner, project, manager, "manager")
    mine = sent(scene, "T-2")
    assert manager.call("projects_get", {"id": mine}).text == f"{mine} not found"
    assert manager.call("projects_read", {"context": "T-2"}).text == "T-2 not found"
    assert manager.call("projects_send", {"context": "M-1", "text": "x"}).text == "M-1 not found"
    # A key without any access is refused before anything is looked up.
    loose = act_as(scene.owner, access_key(scene.owner, scene.workspace.id, "Loose"))
    for tool, arguments in (
        ("projects_send", {"context": "T-2", "text": "x"}),
        ("projects_read", {"context": "T-2"}),
        ("projects_get", {"id": mine}),
    ):
        assert loose.call(tool, arguments).text == NO_ACCESS
    assert messages(scene, runs.t2) == [mine]


def test_the_arguments_of_send(scene: Scene, runs: Runs) -> None:
    for text, error in (
        (None, "text must be a text"),
        ("", "text must not be empty"),
        ("   ", "text must not be empty"),
        ("x" * 4_001, "text must be at most 4000 characters long"),
        ("bad\x00text", "text must not contain control characters"),
        (["a"], "text must be a text"),
    ):
        refused = send(scene.manager, "T-2", text)
        assert refused.is_error
        assert refused.text == error
    assert send(scene.manager, "T-99", "x").text == "T-99 not found"
    assert send(scene.manager, "nonsense", "x").text == "Context not found"
    assert send(scene.manager, 5, "x").text == "context must be a text of at most 40 characters"
    assert not send(scene.manager, "T-2", "x" * 4_000).is_error
    # Line breaks and tabs are kept, white space around the text is not.
    kept = send(scene.manager, "T-2", "  first\r\n\tsecond  ").data
    assert kept is not None
    found = manager_get(scene, kept["message_id"]).data
    assert found is not None
    assert found["text"] == "first\n\tsecond"


def test_focus_names_tasks_of_the_mission_only(scene: Scene, runs: Runs) -> None:
    token = runs.mission[1]
    assert focus(scene.worker, token, ["T-3"]).text == "T-3 not found"
    assert focus(scene.worker, token, ["T-4"]).text == "T-4 not found"
    assert focus(scene.worker, token, ["T-99"]).text == "T-99 not found"
    for bad in ([], ["M-1"], "T-1", ["T-1"] * 51, [5], None):
        refused = focus(scene.worker, token, bad)
        assert refused.is_error
        assert refused.text == "tasks must be a list of 1 to 50 IDs of tasks (T-<n>)"
    assert focus(scene.worker, token, ["T-2"], "yes").text == "drop must be true or false"
    # A task run works on its task.
    refused = focus(scene.worker, runs.t2[1], ["T-2"])
    assert refused.text == "projects_focus is for a mission run: a task run works on its task."
    # Naming a task twice, or one the run works on already, changes nothing.
    assert focused(scene.worker, token, ["T-1", "T-1"]) == ["T-1"]
    assert focused(scene.worker, token, ["T-2"], drop=True) == ["T-1"]
    assert focus(scene.worker, "nonsense", ["T-1"]).text == RUN_ENDED


# --- People write messages in the dashboard -------------------------------------------------------


def test_people_write_messages_in_the_dashboard(scene: Scene, runs: Runs) -> None:
    workspace = scene.workspace
    task = scene.tasks["T-2"]["id"]
    written = dashboard_message(workspace.editor, "task", task, "  Check the VAT.  ")
    assert written.status_code == 201, written.text
    body = written.json()
    assert (body["ref"], body["text"], body["about"]["ref"]) == ("N-1", "Check the VAT.", "T-2")
    assert body["sender"] == {"kind": "person", "label": "editor"}
    assert (body["pickedUpAt"], body["pickups"]) == (None, [])
    by_owner = dashboard_message(workspace.owner, "mission", scene.mission["id"], "Go")
    assert by_owner.status_code == 201
    assert dashboard_message(workspace.viewer, "task", task, "x").status_code == 403
    assert dashboard_message(workspace.outsider, "task", task, "x").status_code == 404
    assert dashboard_message(workspace.owner, "task", str(uuid.uuid4()), "x").status_code == 404
    assert dashboard_message(workspace.owner, "task", task, "").status_code == 422
    assert dashboard_message(workspace.owner, "task", task, "a\x00b").status_code == 422
    assert dashboard_message(workspace.owner, "task", task, "x" * 4_001).status_code == 422
    # A text with the token of a run is refused: it would reach agents.
    holding = dashboard_message(workspace.owner, "task", task, f"use {runs.t3[1]}")
    assert holding.status_code == 422
    assert "message_holds_token" in holding.text

    found = polled(scene, *runs.t2)["messages"]
    assert [(m["message_id"], m["sender"], m["text"]) for m in found] == [
        ("N-1", "person", "Check the VAT.")
    ]
    assert messages(scene, runs.mission) == ["N-2"]
    acked(scene, runs.t2[1], "N-1")
    entries = [
        e for e in task_page(scene, "T-2", workspace.viewer)["history"] if e["type"] == "message"
    ]
    [entry] = entries
    assert entry["ref"] == "N-1"
    assert [p["runId"] for p in entry["pickups"]] == [runs.t2[0]]
    assert entry["pickedUpAt"] == entry["pickups"][0]["at"]
    mission_entries = [e for e in mission_page(scene)["history"] if e["type"] == "message"]
    assert [(e["ref"], e["about"]["ref"]) for e in mission_entries] == [
        ("N-1", "T-2"),
        ("N-2", "M-1"),
    ]
    with scene.client.app.state.sessionmaker() as db:
        assert len(db.scalars(select(Message)).all()) == 2


def test_numbers_of_messages_are_handed_out_once_per_workspace(scene: Scene, runs: Runs) -> None:
    # Questions have numbers of their own.
    assert asked(scene.worker, runs.t2[1], "T-2", "Which currency?") == "Q-1"
    assert [sent(scene, ref) for ref in ("T-1", "M-1", "T-2")] == ["N-1", "N-2", "N-3"]
    assert asked(scene.worker, runs.t2[1], "T-2", "Which date?") == "Q-2"
    written = dashboard_message(scene.owner, "task", scene.tasks["T-3"]["id"], "x")
    assert written.json()["ref"] == "N-4"


def test_events_name_messages_without_their_text(
    scene: Scene, runs: Runs, monkeypatch: pytest.MonkeyPatch
) -> None:
    bus = scene.client.app.state.events
    seen: list[Any] = []
    monkeypatch.setattr(bus, "deliver", seen.append)
    message = sent(scene, "T-2", "Secret plan")
    dashboard_message(scene.owner, "mission", scene.mission["id"], "Other plan")
    found = [e.data for e in seen if e.name == "projects.message.sent"]
    assert [e["message"]["name"] for e in found] == [message, "N-2"]
    assert found[0]["actor"]["kind"] == "agent"
    assert found[0]["context"]["name"] == "T-2 Write the price page"
    assert found[1]["actor"]["id"] == str(scene.owner.id)
    for data in found:
        for text in ("Secret plan", "Other plan"):
            assert text not in str(data)


# --- No token outside the answer that hands it out ------------------------------------------------


def test_no_token_in_messages_or_the_action_log(scene: Scene, runs: Runs) -> None:
    token = runs.t2[1]
    other = runs.t3[1]
    for holding in (token, f"before {other} after", f"{other}{other}"):
        refused = send(scene.manager, "T-2", holding)
        assert refused.is_error
        assert refused.text == KEEP_OUT_OF_TEXT.format(name="text")
    for misplaced in (token, [token], {"t": token}):
        for tool, arguments in (
            ("projects_send", {"context": misplaced, "text": "x"}),
            ("projects_read", {"context": misplaced}),
            ("projects_read", {"context": "T-2", "since": misplaced}),
            ("projects_read", {"context": "T-2", "limit": misplaced}),
            ("projects_get", {"id": misplaced}),
        ):
            refused = scene.manager.call(tool, arguments)
            assert refused.is_error, (tool, refused.text)
            assert token not in refused.text
        for arguments in (
            {"run_token": token, "tasks": misplaced},
            {"run_token": token, "tasks": ["T-1"], "drop": misplaced},
        ):
            refused = scene.worker.call("projects_focus", arguments)
            assert refused.is_error
            assert token not in refused.text
    message = sent(scene, "T-2", "A plain text")
    polled(scene, *runs.t2)
    acked(scene, token, message)
    get(scene.worker, token, message)
    manager_read(scene, "T-2")
    manager_get(scene, message)
    focused(scene.worker, runs.mission[1], ["T-2"])
    secrets = (token, other, runs.mission[1], scene.worker.key, scene.manager.key)
    with scene.client.app.state.sessionmaker() as db:
        actions = db.scalars(select(AgentAction)).all()
        logged = " ".join(f"{a.action} {a.target_name} {a.message} {a.item_ids}" for a in actions)
        stored = " ".join(m.text for m in db.scalars(select(Message)))
    assert "projects_send" in logged
    assert "projects_focus" in logged
    pages = [
        manager_read(scene, "T-2"),
        manager_read(scene, "M-1"),
        scene.manager.call("projects_overview").text,
        task_page(scene, "T-2"),
        mission_page(scene),
        read(scene.worker, "T-2", token).text,
    ]
    for secret in secrets:
        assert secret not in logged
        assert secret not in stored
        for page in pages:
            assert secret not in str(page)


def test_the_action_log_names_the_context_of_messages(scene: Scene, runs: Runs) -> None:
    message = sent(scene, "T-2")
    acked(scene, runs.t2[1], message)
    with scene.client.app.state.sessionmaker() as db:
        actions = {
            a.action: a
            for a in db.scalars(select(AgentAction).order_by(AgentAction.created_at))
            if a.action in ("projects_send", "projects_ack", "projects_read")
        }
    assert actions["projects_send"].target_name == "T-2 Write the price page"
    assert actions["projects_send"].item_ids == [message]
    assert actions["projects_ack"].target_name == "T-2 Write the price page"
    assert actions["projects_ack"].item_ids == [message]


def test_message_pickups_are_stored_per_run(scene: Scene, runs: Runs) -> None:
    message = sent(scene, "M-1")
    second = start(scene.worker, "M-1")
    acked(scene, runs.mission[1], message)
    acked(scene, second[1], message)
    with scene.client.app.state.sessionmaker() as db:
        found = db.scalars(select(Pickup).where(Pickup.item_kind == "message")).all()
    assert {str(p.run_id) for p in found} == {runs.mission[0], second[0]}
