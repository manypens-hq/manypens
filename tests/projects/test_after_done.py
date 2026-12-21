"""A worker stays reachable after it reported done: projects_report and projects_poll give it a
longer interval, projects_poll tells it once people have closed its context, and the overview of
the main session and the project page show the runs that reported done and stopped polling.

Through the SDK client against a running server, in the scene of test_access (M-1 with T-1 and
T-2, T-3 without a mission; T-1, T-3, and M-1 released to the worker connection)."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select

from manypens.projects import pickup
from manypens.projects.mcp_tools import CONTEXT_DONE, POLL_NOTE
from manypens.projects.models import Report
from projects.support import LiveClient
from projects.test_access import ENDED_BY_A_PERSON, Scene, ended_done, make_scene, start
from projects.test_pickup import ack, age_questions, poll, polled, rewind
from projects.test_reports import answer, asked, project_page, report, reported


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    return make_scene(live)


def close(scene: Scene, ref: str) -> None:
    """A person sets the task `ref` done."""
    response = scene.owner.patch(f"/api/projects/tasks/{scene.tasks[ref]['id']}", {"state": "done"})
    assert response.status_code == 200, response.text


def overview_runs(scene: Scene) -> dict[str, dict[str, Any]]:
    result = scene.manager.call("projects_overview", {})
    assert not result.is_error, result.text
    assert result.data is not None
    return {r["run_id"]: r for r in result.data["activeRuns"]}


# --- The interval after done ----------------------------------------------------------------------


def test_after_done_the_interval_is_longer() -> None:
    minute = timedelta(minutes=1)
    assert pickup.poll_interval(None, reported_done=True) == pickup.POLL_AFTER_DONE == 600
    assert pickup.poll_interval(None, reported_done=False) == pickup.POLL_RARELY
    # A question of its own still counts first: the run waits for its answer.
    assert pickup.poll_interval(5 * minute, reported_done=True) == pickup.POLL_SOON
    assert pickup.poll_interval(30 * minute, reported_done=True) == pickup.POLL_LATER


def test_a_report_done_gives_the_longer_interval_and_polls_keep_it(scene: Scene) -> None:
    run_id, token = start(scene.worker, "T-3")
    assert reported(scene.worker, token, "T-3", "progress", "Colors chosen")["next_poll_s"] == 300
    done = reported(scene.worker, token, "T-3", "done", "Pull request is open")
    assert done["next_poll_s"] == pickup.POLL_AFTER_DONE
    assert polled(scene, run_id, token) == {
        "answers": [],
        "messages": [],
        "next_poll_s": pickup.POLL_AFTER_DONE,
        "context_done": False,
    }
    # A message after done reaches the run at the next poll, which keeps the longer interval.
    sent = scene.manager.call("projects_send", {"context": "T-3", "text": "The check failed."})
    assert not sent.is_error, sent.text
    found = polled(scene, run_id, token)
    assert [m["text"] for m in found["messages"]] == ["The check failed."]
    assert found["next_poll_s"] == pickup.POLL_AFTER_DONE
    # Working on again: a question counts first, and a later report other than done ends the
    # longer interval.
    question = asked(scene.worker, token, "T-3", "Rebase or merge?")
    assert polled(scene, run_id, token)["next_poll_s"] == pickup.POLL_SOON
    answer(scene, question, text="Rebase")
    age_questions(scene, 1)
    assert polled(scene, run_id, token)["next_poll_s"] == pickup.POLL_AFTER_DONE
    assert reported(scene.worker, token, "T-3", "resume", "Rebasing")["next_poll_s"] == 300
    assert polled(scene, run_id, token)["next_poll_s"] == pickup.POLL_RARELY
    assert reported(scene.worker, token, "T-3", "done", "Fixed")["next_poll_s"] == 600


def test_done_of_another_run_does_not_count(scene: Scene) -> None:
    first_id, first = start(scene.worker, "T-3")
    second_id, second = start(scene.worker, "T-3")
    reported(scene.worker, first, "T-3", "done", "Finished")
    assert polled(scene, first_id, first)["next_poll_s"] == pickup.POLL_AFTER_DONE
    assert polled(scene, second_id, second)["next_poll_s"] == pickup.POLL_RARELY


def test_in_a_mission_only_done_about_the_mission_counts(scene: Scene) -> None:
    run_id, token = start(scene.worker, "M-1")
    # Done with one task of the mission: the run works on the next one, at the usual interval.
    assert reported(scene.worker, token, "T-1", "done", "Start page")["next_poll_s"] == 300
    assert polled(scene, run_id, token)["next_poll_s"] == pickup.POLL_RARELY
    assert overview_runs(scene)[run_id]["reportedDoneAt"] is None
    # Done with the mission itself: the longer interval.
    done = reported(scene.worker, token, "M-1", "done", "Both pages")
    assert done["next_poll_s"] == pickup.POLL_AFTER_DONE
    assert overview_runs(scene)[run_id]["reportedDoneAt"] == done["createdAt"]


def test_a_report_done_at_the_same_moment_as_another_does_not_count(scene: Scene) -> None:
    run_id, token = start(scene.worker, "T-3")
    reported(scene.worker, token, "T-3", "done", "Finished")
    reported(scene.worker, token, "T-3", "progress", "One more check")
    with scene.client.app.state.sessionmaker() as db:
        reports = db.scalars(select(Report).where(Report.run_id == uuid.UUID(run_id))).all()
        assert sorted(r.kind for r in reports) == ["done", "progress"]
        moment = max(r.created_at for r in reports)
        for r in reports:
            r.created_at = moment
        db.commit()
        assert pickup.done_reported(db, [uuid.UUID(run_id)]) == {}
    assert polled(scene, run_id, token)["next_poll_s"] == pickup.POLL_RARELY


# --- The context is done --------------------------------------------------------------------------


def test_poll_says_when_people_have_closed_the_context(scene: Scene) -> None:
    run_id, token = start(scene.worker, "T-3")
    reported(scene.worker, token, "T-3", "done", "Merged")
    assert polled(scene, run_id, token)["context_done"] is False
    close(scene, "T-3")
    rewind(scene, run_id, last_poll=pickup.POLL_FLOOR)
    closed = poll(scene.worker, token)
    assert not closed.is_error, closed.text
    # No interval: the run has ended with its context and polls no more.
    assert closed.data == {"context_done": True, "note": CONTEXT_DONE}
    # It says so again, also sooner than the shortest interval.
    assert poll(scene.worker, token).data == {"context_done": True, "note": CONTEXT_DONE}
    # The other tools refuse the ended run as before.
    assert ack(scene.worker, token, ["N-1"]).text == ended_done("T-3")
    assert report(scene.worker, token, "T-3", "progress", "More").text == ended_done("T-3")
    # The token is of no use with another key.
    assert poll(scene.manager, token).is_error


def test_a_mission_run_learns_that_its_mission_is_done(scene: Scene) -> None:
    run_id, token = start(scene.worker, "M-1")
    reported(scene.worker, token, "M-1", "done", "Both pages are written")
    close(scene, "T-1")
    assert polled(scene, run_id, token)["context_done"] is False
    close(scene, "T-2")
    rewind(scene, run_id, last_poll=pickup.POLL_FLOOR)
    assert poll(scene.worker, token).data == {"context_done": True, "note": CONTEXT_DONE}


def test_a_run_ended_by_a_person_is_refused_as_before(scene: Scene) -> None:
    run_id, token = start(scene.worker, "T-3")
    reported(scene.worker, token, "T-3", "done", "Merged")
    assert scene.owner.post(f"/api/projects/runs/{run_id}/end").status_code == 200
    # The context is not done: the run has ended, which the worker learns as from any call.
    assert poll(scene.worker, token).text == ENDED_BY_A_PERSON


# --- Runs that stopped polling --------------------------------------------------------------------


def test_the_overview_shows_runs_that_reported_done_and_stopped_polling(scene: Scene) -> None:
    run_id, token = start(scene.worker, "T-3")
    other_id, other = start(scene.worker, "T-1")
    first = overview_runs(scene)
    assert (first[run_id]["reportedDoneAt"], first[run_id]["silentAfterDone"]) == (None, False)
    done = reported(scene.worker, token, "T-3", "done", "Merged")
    reported(scene.worker, other, "T-1", "progress", "Writing")
    after = overview_runs(scene)
    assert after[run_id]["reportedDoneAt"] is not None
    assert after[run_id]["silentAfterDone"] is False
    assert project_page(scene)["silentRuns"] == []
    # Still polling within two intervals: not silent.
    rewind(scene, run_id, last_seen=pickup.DONE_SILENT_AFTER.total_seconds() - 60)
    assert overview_runs(scene)[run_id]["silentAfterDone"] is False
    rewind(scene, run_id, last_seen=60)
    rewind(scene, other_id, last_seen=pickup.DONE_SILENT_AFTER.total_seconds())
    silent = overview_runs(scene)
    assert silent[run_id]["silentAfterDone"] is True
    # A run that did not report done is not silent after done, however long it was not seen.
    assert silent[other_id]["silentAfterDone"] is False
    # The project page lists it, and so do the runs of the page Agents and of its task.
    [listed] = project_page(scene)["silentRuns"]
    assert (listed["id"], listed["context"]["ref"], listed["silentAfterDone"]) == (
        run_id,
        "T-3",
        True,
    )
    assert listed["reportedDoneAt"] == done["createdAt"]
    runs = {r["id"]: r for r in scene.overview()["runs"]}
    assert runs[run_id]["silentAfterDone"] is True
    assert runs[other_id]["silentAfterDone"] is False
    # It polls again: no longer silent.
    rewind(scene, run_id, last_poll=pickup.POLL_FLOOR)
    poll(scene.worker, token)
    assert overview_runs(scene)[run_id]["silentAfterDone"] is False
    assert project_page(scene)["silentRuns"] == []


def test_a_run_that_ended_is_not_listed_as_silent(scene: Scene) -> None:
    run_id, token = start(scene.worker, "T-3")
    reported(scene.worker, token, "T-3", "done", "Merged")
    rewind(scene, run_id, last_seen=pickup.DONE_SILENT_AFTER.total_seconds())
    assert [r["id"] for r in project_page(scene)["silentRuns"]] == [run_id]
    assert scene.owner.post(f"/api/projects/runs/{run_id}/end").status_code == 200
    assert project_page(scene)["silentRuns"] == []
    runs = {r["id"]: r for r in scene.overview()["runs"]}
    assert runs[run_id]["silentAfterDone"] is False


def test_silent_runs_of_another_project_stay_there(scene: Scene, live: LiveClient) -> None:
    other = make_scene(live)
    run_id, token = start(other.worker, "T-3")
    reported(other.worker, token, "T-3", "done", "Merged")
    rewind(other, run_id, last_seen=pickup.DONE_SILENT_AFTER.total_seconds())
    assert [r["id"] for r in project_page(other)["silentRuns"]] == [run_id]
    assert project_page(scene)["silentRuns"] == []


# --- What the worker is told ----------------------------------------------------------------------


def test_the_worker_is_told_to_keep_polling_after_done(scene: Scene) -> None:
    instructions = scene.worker.instructions()
    assert "After the report done, keep polling at the longer next_poll_s" in instructions
    assert "context_done" in instructions
    assert "the run is over: end without a further report" in instructions
    assert "After 24 hours without a message, report that with projects_report and end" in (
        instructions
    )
    assert "After the report done, keep polling at the longer next_poll_s" in POLL_NOTE
    assert "context_done" in POLL_NOTE
    assert "context_done or the run has ended (then end without a further report)" in POLL_NOTE
    assert "After 24 hours without a message, report that with projects_report and end" in POLL_NOTE
    # The rules of the start prompt, in the same words: about with every report and question, and
    # a blocker after 4 hours without an answer, with the run polling on.
    about = "Give about with every report and question: the context itself, or in a mission"
    blocker = (
        'Without an answer after 4 hours, report blocker ("still waiting for Q-n") and keep '
        "polling at the next_poll_s it returns: the question stays open."
    )
    flat = " ".join(instructions.split())
    assert about in flat
    assert blocker in flat
    assert blocker in POLL_NOTE
    started = scene.worker.call("projects_start", {"context": "T-3"})
    assert started.data is not None
    assert started.data["poll"]["note"] == POLL_NOTE
    tools = scene.worker.tool_descriptions()
    assert "context_done" in tools["projects_poll"]
    assert "after done longer" in tools["projects_report"]
