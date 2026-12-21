"""Picking up answers: projects_poll, projects_ack, and projects_get, through the SDK client against
a running server, with one shared connection for every worker run (as in test_access).

The scene: mission M-1 with T-1 and T-2, T-3 without a mission; T-1, T-3, and M-1 released to the
worker access of the connection. A run asks, a person answers in the dashboard, the run polls,
confirms, and reports that it works on. Polling marks nothing; every run picks up for itself; a run
that starts takes over the pickups of the quiet or ended runs of its access in its context. The
clock of a run is moved back in the database where a test needs time to pass."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select

from manypens.core.models import AgentAction
from manypens.extensions import utcnow
from manypens.projects import access as rules
from manypens.projects import pickup
from manypens.projects.mcp_tools import RUN_ENDED, TOO_SOON
from manypens.projects.models import Pickup, Question, Run, RunInherit
from projects.agents import Agent, Result, connection
from projects.support import LiveClient
from projects.test_access import (
    ENDED_BY_A_PERSON,
    Scene,
    bind,
    ended_unreleased,
    make_scene,
    read,
    start,
)
from projects.test_reports import (
    OPTIONS,
    answer,
    ask,
    asked,
    mission_page,
    report,
    reported,
    task_page,
)


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    return make_scene(live)


def poll(agent: Agent, token: Any, **arguments: Any) -> Result:
    return agent.call("projects_poll", {"run_token": token, **arguments})


def polled(scene: Scene, run_id: str, token: str, **arguments: Any) -> dict[str, Any]:
    """A poll of the run after the shortest interval has passed since its last one."""
    rewind(scene, run_id, last_poll=pickup.POLL_FLOOR)
    result = poll(scene.worker, token, **arguments)
    assert not result.is_error, result.text
    assert result.data is not None
    return result.data


def waiting(scene: Scene, run_id: str, token: str) -> list[str]:
    """The IDs of the questions whose answers a poll of the run returns."""
    return [a["question_id"] for a in polled(scene, run_id, token)["answers"]]


def ack(agent: Agent, token: Any, ids: Any) -> Result:
    return agent.call("projects_ack", {"run_token": token, "ids": ids})


def acked(scene: Scene, token: str, *ids: str) -> dict[str, str]:
    result = ack(scene.worker, token, list(ids))
    assert not result.is_error, result.text
    assert result.data is not None
    return {r["id"]: r["status"] for r in result.data["results"]}


def get(agent: Agent, token: Any, item: Any) -> Result:
    return agent.call("projects_get", {"run_token": token, "id": item})


def got(scene: Scene, token: str, item: str) -> dict[str, Any]:
    result = get(scene.worker, token, item)
    assert not result.is_error, result.text
    assert result.data is not None
    return result.data


def rewind(
    scene: Scene,
    run_id: str,
    *,
    last_poll: float | None = None,
    last_seen: float | None = None,
) -> None:
    """Move the clock of a run back: its last poll and its last call, by so many seconds."""
    with scene.client.app.state.sessionmaker() as db:
        run = db.get(Run, uuid.UUID(run_id))
        assert run is not None
        if last_poll is not None and run.last_poll_at is not None:
            run.last_poll_at -= timedelta(seconds=last_poll)
        if last_seen is not None:
            run.last_seen_at -= timedelta(seconds=last_seen)
        db.commit()


def last_poll_at(scene: Scene, run_id: str) -> datetime | None:
    """The time of the last poll of a run that counted as one."""
    with scene.client.app.state.sessionmaker() as db:
        run = db.get(Run, uuid.UUID(run_id))
        assert run is not None
        at: datetime | None = run.last_poll_at
        return at


def polled_ago(scene: Scene, run_id: str, seconds: float) -> None:
    """Set the last poll of a run to so many seconds before now."""
    with scene.client.app.state.sessionmaker() as db:
        run = db.get(Run, uuid.UUID(run_id))
        assert run is not None
        run.last_poll_at = utcnow() - timedelta(seconds=seconds)
        db.commit()


def go_quiet(scene: Scene, run_id: str) -> None:
    """The run makes no call for the time after which a later run takes it over: the interval of a
    run at work (which these runs were given at their last call) and QUIET_RUN more."""
    rewind(scene, run_id, last_seen=pickup.QUIET_RUN.total_seconds() + pickup.POLL_AT_WORK)


def age_questions(scene: Scene, minutes: float) -> None:
    """Every question was asked so many minutes earlier."""
    with scene.client.app.state.sessionmaker() as db:
        for question in db.scalars(select(Question)):
            question.created_at -= timedelta(minutes=minutes)
        db.commit()


def picked_runs(scene: Scene, ref: str) -> list[str]:
    """The runs that picked up the answer to the question `ref`, as the dashboard shows them."""
    pages = [mission_page(scene), *(task_page(scene, t) for t in ("T-1", "T-2", "T-3"))]
    for page in pages:
        for q in page["questions"]:
            if q["ref"] == ref and q["answer"] is not None:
                return [p["runId"] for p in q["answer"]["pickups"]]
    raise AssertionError(ref)


# --- A running worker picks up an answer ----------------------------------------------------------


def test_a_running_worker_picks_up_an_answer_from_the_dashboard_and_reports_resume(
    scene: Scene,
) -> None:
    run_id, token = start(scene.worker, "T-3")
    reported(scene.worker, token, "T-3", "start", "Choosing the colors")
    question = asked(scene.worker, token, "T-3", "Which colors?", OPTIONS)
    first = polled(scene, run_id, token, wait_hint=question)
    assert first == {"answers": [], "messages": [], "next_poll_s": 30, "context_done": False}
    assert task_page(scene, "T-3")["status"]["status"] == "needs_input"

    assert answer(scene, question, option=1, text="The blue one").status_code == 200
    status = task_page(scene, "T-3")["status"]
    assert (status["status"], status["pickedUpAt"]) == ("answered", None)

    found = polled(scene, run_id, token, wait_hint=question)
    assert found["messages"] == []
    assert found["next_poll_s"] == pickup.POLL_RARELY
    [given] = found["answers"]
    assert given["question_id"] == question
    assert given["about"] == "T-3"
    assert given["question"] == "Which colors?"
    assert (given["option"], given["option_text"], given["text"]) == (
        1,
        OPTIONS[1],
        "The blue one",
    )
    assert given["answered_at"]

    assert acked(scene, token, question) == {question: "picked_up"}
    page = task_page(scene, "T-3")
    assert page["status"]["status"] == "answered"
    assert page["status"]["pickedUpAt"] is not None
    [pickups] = [q["answer"]["pickups"] for q in page["questions"]]
    assert [(p["runId"], p["label"]) for p in pickups] == [(run_id, pickups[0]["label"])]
    assert page["questions"][0]["answer"]["pickedUpAt"] == pickups[0]["at"]

    reported(scene.worker, token, "T-3", "resume", "Going on with the blue one")
    assert task_page(scene, "T-3")["status"]["status"] == "running"
    assert waiting(scene, run_id, token) == []
    assert acked(scene, token, question) == {question: "already"}


def test_a_mission_status_shows_when_its_answers_are_picked_up(scene: Scene) -> None:
    run_id, token = start(scene.worker, "M-1")
    on_mission = asked(scene.worker, token, "M-1", "Which launch date?")
    on_task = asked(scene.worker, token, "T-1", "Which headline?")
    answer(scene, on_mission, text="Monday")
    answer(scene, on_task, text="The short one")
    assert mission_page(scene)["status"]["pickedUpAt"] is None
    assert waiting(scene, run_id, token) == [on_mission, on_task]
    acked(scene, token, on_mission)
    assert mission_page(scene)["status"]["pickedUpAt"] is None
    acked(scene, token, on_task)
    status = mission_page(scene)["status"]
    assert (status["status"], status["pickedUpAt"] is not None) == ("answered", True)


# --- A connection that breaks between poll and ack ------------------------------------------------


def test_an_answer_taken_but_not_confirmed_comes_again(scene: Scene) -> None:
    run_id, token = start(scene.worker, "T-3")
    question = asked(scene.worker, token, "T-3", "Which colors?", OPTIONS)
    answer(scene, question, option=0)
    assert waiting(scene, run_id, token) == [question]
    # The connection breaks: the run never confirms. The answer comes with every poll ...
    assert waiting(scene, run_id, token) == [question]
    assert waiting(scene, run_id, token) == [question]
    # ... and reads again at any time, not picked up yet.
    item = got(scene, token, question)
    assert item["status"] == "answered"
    assert item["answer"]["option_text"] == OPTIONS[0]
    assert item["picked_up"] is None
    assert task_page(scene, "T-3")["status"]["pickedUpAt"] is None

    assert acked(scene, token, question) == {question: "picked_up"}
    assert waiting(scene, run_id, token) == []
    again = got(scene, token, question)
    assert again["picked_up"] is not None
    assert again["picked_up"]["by_this_run"] is True
    assert again["answer"] == item["answer"]


def test_polling_marks_nothing(scene: Scene) -> None:
    run_id, token = start(scene.worker, "T-3")
    question = asked(scene.worker, token, "T-3", "Which colors?")
    answer(scene, question, text="Green")
    for _ in range(3):
        assert waiting(scene, run_id, token) == [question]
    got(scene, token, question)
    with scene.client.app.state.sessionmaker() as db:
        assert db.scalars(select(Pickup)).all() == []
    assert picked_runs(scene, question) == []


# --- After the process ends -----------------------------------------------------------------------


@pytest.mark.parametrize("ends", ["goes quiet", "is ended by a person"])
def test_after_the_process_ends_the_same_context_has_what_was_not_picked_up(
    scene: Scene, ends: str
) -> None:
    first_id, first = start(scene.worker, "T-3")
    reported(scene.worker, first, "T-3", "start", "Choosing the colors")
    confirmed = asked(scene.worker, first, "T-3", "Which colors?", OPTIONS)
    pending = asked(scene.worker, first, "T-3", "Which font?")
    answer(scene, confirmed, option=2)
    assert waiting(scene, first_id, first) == [confirmed]
    acked(scene, first, confirmed)
    answer(scene, pending, text="A plain one")
    # The process ends without a word: its run goes quiet, or a person ends it.
    if ends == "goes quiet":
        go_quiet(scene, first_id)
    else:
        assert scene.owner.post(f"/api/projects/runs/{first_id}/end").status_code == 200

    second_id, second = start(scene.worker, "T-3")
    with scene.client.app.state.sessionmaker() as db:
        inherits = db.scalars(
            select(RunInherit.from_run_id).where(RunInherit.run_id == uuid.UUID(second_id))
        ).all()
    assert inherits == [uuid.UUID(first_id)]
    context = read(scene.worker, "T-3", second).data
    assert context is not None
    assert context["waiting"] == {"answers": 1, "messages": 0}
    assert {q["id"]: q["status"] for q in context["questions"]} == {
        confirmed: "answered",
        pending: "answered",
    }
    assert waiting(scene, second_id, second) == [pending]
    earlier = got(scene, second, confirmed)
    assert earlier["picked_up"]["by_this_run"] is False
    assert earlier["answer"]["option_text"] == OPTIONS[2]
    assert acked(scene, second, confirmed, pending) == {
        confirmed: "already",
        pending: "picked_up",
    }
    history = task_page(scene, "T-3")["history"]
    # The release of T-3 by the owner first.
    assert [e["type"] for e in history] == [
        "plan",
        "report",
        "question",
        "question",
        "answer",
        "answer",
    ]
    assert picked_runs(scene, confirmed) == [first_id]
    assert picked_runs(scene, pending) == [second_id]
    # The earlier run stays visible next to the new one.
    assert {first_id, second_id} <= {r["id"] for r in scene.overview()["runs"]}


def test_an_active_run_is_not_taken_over(scene: Scene) -> None:
    first_id, first = start(scene.worker, "T-3")
    question = asked(scene.worker, first, "T-3", "Which colors?")
    answer(scene, question, text="Red")
    acked(scene, first, question)
    # The first run is still active: in doubt an answer comes twice, never not at all.
    second_id, second = start(scene.worker, "T-3")
    assert waiting(scene, second_id, second) == [question]
    assert acked(scene, second, question) == {question: "picked_up"}
    assert picked_runs(scene, question) == [first_id, second_id]


def test_a_run_goes_quiet_after_its_interval_and_fifteen_minutes(scene: Scene) -> None:
    first_id, first = start(scene.worker, "T-3")
    question = asked(scene.worker, first, "T-3", "Which colors?")
    answer(scene, question, text="Red")
    acked(scene, first, question)
    # Its last call that named an interval was its question (30 seconds): quiet after 15 minutes
    # and 30 seconds.
    rewind(scene, first_id, last_seen=timedelta(minutes=15).total_seconds())
    second_id, second = start(scene.worker, "T-3")
    assert waiting(scene, second_id, second) == [question]
    rewind(scene, first_id, last_seen=60)
    third_id, third = start(scene.worker, "T-3")
    assert waiting(scene, third_id, third) == []


def test_a_run_taken_over_that_comes_back_does_not_take_answers_away(scene: Scene) -> None:
    first_id, first = start(scene.worker, "T-3")
    question = asked(scene.worker, first, "T-3", "Which colors?")
    go_quiet(scene, first_id)
    second_id, second = start(scene.worker, "T-3")
    answer(scene, question, text="Red")
    # The first session was only quiet: it comes back and picks the answer up for itself.
    assert waiting(scene, first_id, first) == [question]
    assert acked(scene, first, question) == {question: "picked_up"}
    # The run that took it over still gets the answer: its pickups from before count, no later.
    assert waiting(scene, second_id, second) == [question]
    assert got(scene, second, question)["picked_up"] is None
    assert acked(scene, second, question) == {question: "picked_up"}


def test_a_run_back_to_life_takes_nothing_away_along_a_chain_of_restarts(scene: Scene) -> None:
    first_id, first = start(scene.worker, "T-3")
    question = asked(scene.worker, first, "T-3", "Which colors?")
    go_quiet(scene, first_id)
    second_id, second = start(scene.worker, "T-3")
    answer(scene, question, text="Red")
    # The first comes back and confirms; the second gets the answer but ends before it confirms.
    assert acked(scene, first, question) == {question: "picked_up"}
    assert waiting(scene, second_id, second) == [question]
    assert scene.owner.post(f"/api/projects/runs/{second_id}/end").status_code == 200
    # The restart of the second takes over both: the second, and through it the first, which is
    # active again, only up to its first takeover.
    third_id, third = start(scene.worker, "T-3")
    with scene.client.app.state.sessionmaker() as db:
        taken = db.scalars(
            select(RunInherit.from_run_id).where(RunInherit.run_id == uuid.UUID(third_id))
        ).all()
    assert set(taken) == {uuid.UUID(first_id), uuid.UUID(second_id)}
    assert waiting(scene, third_id, third) == [question]


def test_pickups_carry_over_restart_after_restart(scene: Scene) -> None:
    first_id, first = start(scene.worker, "T-3")
    question = asked(scene.worker, first, "T-3", "Which colors?")
    answer(scene, question, text="Red")
    acked(scene, first, question)
    go_quiet(scene, first_id)
    second_id, _ = start(scene.worker, "T-3")
    go_quiet(scene, second_id)
    # The first run is no longer quiet when the third starts; the third takes it over through the
    # second, which took it over when the first was quiet.
    rewind(scene, first_id, last_seen=-pickup.QUIET_RUN.total_seconds())
    third_id, third = start(scene.worker, "T-3")
    assert waiting(scene, third_id, third) == []
    assert acked(scene, third, question) == {question: "already"}


def test_only_runs_of_the_same_access_in_the_same_context_are_taken_over(
    scene: Scene, live: LiveClient
) -> None:
    other = connection(live, scene.owner, scene.workspace.id, "editor")
    bind(scene.owner, scene.other_project, other, "worker")
    mission_id, mission = start(scene.worker, "M-1")
    question = asked(scene.worker, mission, "T-1", "Which headline?")
    answer(scene, question, text="The short one")
    acked(scene, mission, question)
    go_quiet(scene, mission_id)
    # A run in another context of the same access takes over nothing.
    task_id, task = start(scene.worker, "T-1")
    assert waiting(scene, task_id, task) == [question]
    with scene.client.app.state.sessionmaker() as db:
        assert db.scalars(select(RunInherit)).all() == []
    # A second worker access in the same context takes over nothing either.
    second_access = bind(scene.owner, scene.project, other, "worker")
    scene.release("M-1", second_access)
    other_id, other_token = start(other, "M-1")
    rewind(scene, other_id, last_poll=pickup.POLL_FLOOR)
    found = poll(other, other_token)
    assert found.data is not None
    assert [a["question_id"] for a in found.data["answers"]] == [question]


# --- Parallel runs --------------------------------------------------------------------------------


def test_parallel_runs_each_pick_up_for_themselves(scene: Scene) -> None:
    first_id, first = start(scene.worker, "M-1")
    second_id, second = start(scene.worker, "M-1")
    question = asked(scene.worker, first, "M-1", "Which launch date?")
    answer(scene, question, text="Monday")
    assert acked(scene, first, question) == {question: "picked_up"}
    assert waiting(scene, first_id, first) == []
    assert waiting(scene, second_id, second) == [question]
    assert acked(scene, second, question) == {question: "picked_up"}
    assert picked_runs(scene, question) == [first_id, second_id]


# --- What reaches a run ---------------------------------------------------------------------------


def test_answers_reach_the_runs_of_the_context_they_are_about(scene: Scene) -> None:
    mission_id, mission = start(scene.worker, "M-1")
    task_id, task = start(scene.worker, "T-1")
    colors_id, colors = start(scene.worker, "T-3")
    on_mission = asked(scene.worker, mission, "M-1", "Which launch date?")
    task_from_mission = asked(scene.worker, mission, "T-1", "Which headline?")
    task_from_task = asked(scene.worker, task, "T-1", "Which picture?")
    other = asked(scene.worker, colors, "T-3", "Which colors?")
    for ref in (on_mission, task_from_mission, task_from_task, other):
        answer(scene, ref, text="Yes")
    # The mission run: the mission, and the task questions asked in the mission.
    assert waiting(scene, mission_id, mission) == [on_mission, task_from_mission]
    # The task run: every question about its task, also those of the mission run.
    assert waiting(scene, task_id, task) == [task_from_mission, task_from_task]
    assert waiting(scene, colors_id, colors) == [other]
    for token, out in (
        (mission, [task_from_task, other]),
        (task, [on_mission, other]),
        (colors, [on_mission, task_from_mission, task_from_task]),
    ):
        for ref in out:
            assert acked(scene, token, ref) == {ref: "not_found"}
            refused = get(scene.worker, token, ref)
            assert (refused.is_error, refused.text) == (True, f"{ref} not found")
    unknown = get(scene.worker, colors, "Q-999")
    assert (unknown.is_error, unknown.text) == (True, "Q-999 not found")
    with scene.client.app.state.sessionmaker() as db:
        assert db.scalars(select(Pickup)).all() == []


def test_a_task_taken_out_of_the_mission_is_out_of_reach_of_the_mission_run(
    scene: Scene,
) -> None:
    mission_id, mission = start(scene.worker, "M-1")
    question = asked(scene.worker, mission, "T-1", "Which headline?")
    answer(scene, question, text="The short one")
    assert waiting(scene, mission_id, mission) == [question]
    moved = scene.owner.patch(
        f"/api/projects/tasks/{scene.tasks['T-1']['id']}", {"missionId": None}
    )
    assert moved.status_code == 200, moved.text
    assert waiting(scene, mission_id, mission) == []
    assert get(scene.worker, mission, question).text == f"{question} not found"
    assert acked(scene, mission, question) == {question: "not_found"}


def test_another_workspace_reaches_nothing(scene: Scene, live: LiveClient) -> None:
    other = make_scene(live)
    _, token = start(scene.worker, "T-3")
    other_id, other_token = start(other.worker, "T-3")
    question = asked(other.worker, other_token, "T-3", "Which colors?")
    answer(other, question, text="Red")
    assert question == "Q-1"
    assert get(scene.worker, token, question).text == "Q-1 not found"
    assert acked(scene, token, question) == {question: "not_found"}
    # Its token is of no use with the key of this workspace.
    assert poll(scene.worker, other_token).text == RUN_ENDED
    assert waiting(other, other_id, other_token) == [question]


# --- The interval of the polls --------------------------------------------------------------------


def test_the_interval_follows_the_questions_of_the_run(scene: Scene) -> None:
    run_id, token = start(scene.worker, "T-3")
    assert polled(scene, run_id, token)["next_poll_s"] == 300
    question = asked(scene.worker, token, "T-3", "Which colors?")
    assert polled(scene, run_id, token)["next_poll_s"] == 30
    age_questions(scene, 9.9)
    assert polled(scene, run_id, token)["next_poll_s"] == 30
    age_questions(scene, 0.2)
    assert polled(scene, run_id, token)["next_poll_s"] == 60
    age_questions(scene, 49.8)
    assert polled(scene, run_id, token)["next_poll_s"] == 60
    age_questions(scene, 0.2)
    assert polled(scene, run_id, token)["next_poll_s"] == 300
    # A question of another run does not count, unless the run names it as the one it waits for.
    answer(scene, question, text="Red")
    _, other = start(scene.worker, "T-3")
    later = asked(scene.worker, other, "T-3", "Which font?")
    assert polled(scene, run_id, token)["next_poll_s"] == 300
    assert polled(scene, run_id, token, wait_hint=later)["next_poll_s"] == 30
    # An answered question it names does not count either.
    answer(scene, later, text="A plain one")
    assert polled(scene, run_id, token, wait_hint=later)["next_poll_s"] == 300


def test_a_restarted_run_waits_on_the_questions_it_took_over(scene: Scene) -> None:
    first_id, first = start(scene.worker, "T-3")
    asked(scene.worker, first, "T-3", "Which colors?")
    go_quiet(scene, first_id)
    age_questions(scene, 15)
    second_id, second = start(scene.worker, "T-3")
    assert polled(scene, second_id, second)["next_poll_s"] == 60
    # While the first run is active, a run that starts takes over nothing and waits for nothing.
    rewind(scene, first_id, last_seen=-pickup.QUIET_RUN.total_seconds())
    third_id, third = start(scene.worker, "T-3")
    assert polled(scene, third_id, third)["next_poll_s"] == 300


def test_the_intervals() -> None:
    minute = timedelta(minutes=1)
    assert pickup.poll_interval(None) == 300
    assert [pickup.poll_interval(m * minute) for m in (0, 9.99, 10, 59.99, 60, 600)] == [
        30,
        30,
        60,
        60,
        300,
        300,
    ]
    assert pickup.POLL_FLOOR == 15


def test_a_poll_sooner_than_the_shortest_interval_gets_the_interval_only(scene: Scene) -> None:
    run_id, token = start(scene.worker, "T-3")
    question = asked(scene.worker, token, "T-3", "Which colors?")
    answer(scene, question, text="Red")
    assert waiting(scene, run_id, token) == [question]
    last_real = last_poll_at(scene, run_id)
    assert last_real is not None
    for _ in range(3):
        soon = poll(scene.worker, token)
        assert soon.data == {"next_poll_s": 300, "note": TOO_SOON}
    # A poll that is too soon does not count as one: it leaves the time of the last real poll as
    # it was. The clock is then set from now, so that a slow machine does not pass the 15
    # seconds; the exact limit is checked on claim_poll with fixed times below.
    assert last_poll_at(scene, run_id) == last_real
    polled_ago(scene, run_id, pickup.POLL_FLOOR - 5)
    assert "answers" not in (poll(scene.worker, token).data or {})
    rewind(scene, run_id, last_poll=5)
    found = poll(scene.worker, token).data
    assert found is not None
    assert [a["question_id"] for a in found["answers"]] == [question]
    # The other worker tools do not count as polls.
    rewind(scene, run_id, last_poll=pickup.POLL_FLOOR)
    got(scene, token, question)
    acked(scene, token, question)
    read(scene.worker, "T-3", token)
    assert "answers" in (poll(scene.worker, token).data or {})


def test_two_polls_at_the_same_moment_pass_once(scene: Scene) -> None:
    run_id, _ = start(scene.worker, "T-3")
    now = utcnow()
    with scene.client.app.state.sessionmaker() as db, db.begin():
        run = db.get(Run, uuid.UUID(run_id))
        assert run is not None
        assert pickup.claim_poll(db, run, now) is True
        assert pickup.claim_poll(db, run, now) is False
        assert pickup.claim_poll(db, run, now + timedelta(seconds=14)) is False
        assert pickup.claim_poll(db, run, now + timedelta(seconds=15)) is True


# --- Arguments and refusals -----------------------------------------------------------------------


def test_the_arguments_of_poll_ack_and_get(scene: Scene) -> None:
    _, token = start(scene.worker, "T-3")
    question = asked(scene.worker, token, "T-3", "Which colors?")
    # An open question: nothing to pick up yet, but it reads.
    assert acked(scene, token, question) == {question: "not_found"}
    item = got(scene, token, question)
    assert (item["status"], item["answer"], item["picked_up"]) == ("open", None, None)
    # Messages: none reach a run yet.
    assert acked(scene, token, "N-1") == {"N-1": "not_found"}
    assert get(scene.worker, token, "N-1").text == "N-1 not found"
    # The IDs: a list of 1 to 50 readable IDs; each once in the answer.
    answer(scene, question, text="Red")
    assert acked(scene, token, question, question) == {question: "picked_up"}
    ids_message = "ids must be a list of 1 to 50 IDs of questions or messages (Q-<n> or N-<n>)"
    for wrong in ([], ["Q-1"] * 51, "Q-1", ["T-3"], ["q-1"], ["Q-0"], [1], None, {"Q-1": 1}):
        refused = ack(scene.worker, token, wrong)
        assert (refused.is_error, refused.text) == (True, ids_message), wrong
    for wrong_id in ("T-3", "Q-", "Q-01", 5, ["Q-1"], None):
        refused = get(scene.worker, token, wrong_id)
        assert refused.is_error
        assert refused.text == "id must be the ID of a question or a message (Q-<n> or N-<n>)"
    for hint in ("T-3", 5, ["Q-1"]):
        refused = poll(scene.worker, token, wait_hint=hint)
        assert refused.text.startswith("wait_hint must be the ID of a question"), refused.text
    assert poll(scene.worker, token, wait_hint="Q-999").text == "Q-999 not found"


def test_poll_ack_and_get_need_a_live_run_of_a_worker(scene: Scene) -> None:
    run_id, token = start(scene.worker, "T-3")
    for tool, arguments in (
        ("projects_poll", {}),
        ("projects_ack", {"ids": ["Q-1"]}),
        ("projects_get", {"id": "Q-1"}),
    ):
        for wrong in (None, "", token + "x", 5, [token]):
            refused = scene.worker.call(tool, {"run_token": wrong, **arguments})
            assert (refused.is_error, refused.text) == (True, RUN_ENDED), (tool, wrong)
        refused = scene.manager.call(tool, {"run_token": token, **arguments})
        assert refused.is_error
        assert refused.text == f"{tool} is a worker tool, and this agent is the manager " + (
            "of the project: use the worker agent for it."
        )
    assert scene.owner.post(f"/api/projects/runs/{run_id}/end").status_code == 200
    assert poll(scene.worker, token).text == ENDED_BY_A_PERSON
    _, live = start(scene.worker, "T-1")
    release = next(r for r in scene.overview()["releases"] if r["context"]["ref"] == "T-1")
    assert scene.owner.delete(f"/api/projects/releases/{release['id']}").status_code == 200
    assert poll(scene.worker, live).text == ended_unreleased("T-1")


def test_no_token_in_poll_ack_get_or_the_action_log(scene: Scene) -> None:
    run_id, token = start(scene.worker, "T-3")
    question = asked(scene.worker, token, "T-3", "Which colors?", OPTIONS)
    answer(scene, question, option=0)
    answers = [
        polled(scene, run_id, token),
        ack(scene.worker, token, [question]).text,
        get(scene.worker, token, question).text,
        poll(scene.worker, token).text,
    ]
    # A token in the wrong argument is refused without being repeated.
    for misplaced in (token, [token], {"t": token}):
        answers.append(poll(scene.worker, token, wait_hint=misplaced).text)
        answers.append(ack(scene.worker, token, misplaced).text)
        answers.append(ack(scene.worker, token, [misplaced]).text)
        answers.append(get(scene.worker, token, misplaced).text)
    with scene.client.app.state.sessionmaker() as db:
        actions = db.scalars(select(AgentAction)).all()
        logged = " ".join(f"{a.action} {a.target_name} {a.message} {a.item_ids}" for a in actions)
        called = {a.action for a in actions}
        pickups = ("projects_poll", "projects_ack", "projects_get")
        targets = {a.target_name for a in actions if a.action in pickups and a.result == "ok"}
    log = scene.owner.get(f"/api/workspaces/{scene.workspace.id}/agent-log").text
    pages = [task_page(scene, "T-3"), scene.overview()]
    for secret in (token, rules.token_hash(token)):
        assert secret not in logged
        assert secret not in log
        for text in [*answers, *pages]:
            assert secret not in str(text)
    # The target of every pickup call in the action log is the context of its run.
    assert targets == {"T-3 Choose the colors"}
    assert {"projects_poll", "projects_ack", "projects_get"} <= called


def test_the_tools_and_their_instructions(scene: Scene) -> None:
    tools = set(scene.worker.tools())
    assert {"projects_poll", "projects_ack", "projects_get"} <= tools
    instructions = scene.worker.instructions()
    assert "projects_poll" in instructions
    assert "background command that sleeps" in instructions
    result = scene.worker.call("projects_start", {"context": "T-3"})
    assert result.data is not None
    assert result.data["poll"]["next_poll_s"] == 300
    assert "projects_ack" in result.data["poll"]["note"]


def test_asking_and_reporting_give_the_interval_to_take_next(scene: Scene) -> None:
    started = scene.worker.call("projects_start", {"context": "T-3"})
    assert started.data is not None
    assert started.data["poll"]["next_poll_s"] == pickup.POLL_RARELY
    token = started.data["run_token"]
    # The answer of projects_ask counts from the question just asked.
    question = ask(scene.worker, token, "T-3", "Which colors?", OPTIONS)
    assert question.data is not None
    assert question.data["next_poll_s"] == pickup.POLL_SOON
    progress = report(scene.worker, token, "T-3", "progress", "Meanwhile the layout")
    assert progress.data is not None
    assert progress.data["next_poll_s"] == pickup.POLL_SOON
    age_questions(scene, 20)
    later = report(scene.worker, token, "T-3", "progress", "Still waiting")
    assert later.data is not None
    assert later.data["next_poll_s"] == pickup.POLL_LATER
    age_questions(scene, 45)
    much_later = report(scene.worker, token, "T-3", "progress", "Waiting for long")
    assert much_later.data is not None
    assert much_later.data["next_poll_s"] == pickup.POLL_RARELY
    assert answer(scene, question.data["question_id"], option=0).status_code == 200
    resumed = report(scene.worker, token, "T-3", "resume", "Going on")
    assert resumed.data is not None
    assert resumed.data["next_poll_s"] == pickup.POLL_RARELY
    # The agent is told to take the interval of the latest answer.
    instructions = scene.worker.instructions()
    assert "always the next_poll_s of the latest Projects answer" in instructions
    assert "(projects_start, projects_ask, projects_report, projects_poll)" in instructions
    assert "always the next_poll_s of the latest Projects answer" in started.data["poll"]["note"]
