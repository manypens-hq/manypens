"""Reports and questions of runs and the answers of people, through the SDK client against a running
server, with one shared connection for every worker run (as in test_access).

The scene: mission M-1 with T-1 and T-2, T-3 without a mission; T-1, T-3, and M-1 released to the
worker access of the connection. A mission run reports on its mission and on tasks of it, a task
run on its task; questions belong to the one context they are about; people answer them in the
dashboard, once, with a suggestion, a text, or both."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy import select

from manypens.core.models import AgentAction
from manypens.projects import access as rules
from manypens.projects.mcp_tools import ANSWER_SWITCH, NO_ACCESS, RUN_ENDED
from manypens.projects.models import DONE, Question, Report, Run, RunTask, Task
from projects.agents import Agent, Result, access_key, act_as
from projects.support import LiveClient, Person
from projects.test_access import (
    ENDED_BY_A_PERSON,
    Scene,
    bind,
    ended_done,
    ended_unreleased,
    make_scene,
    reached,
    read,
    start,
)
from projects.test_work_items import create_mission

OPTIONS = ["Keep the old colors", "Use the new colors", "Ask the designer"]


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    return make_scene(live)


def report(agent: Agent, token: str, about: str, kind: str, text: str = "") -> Result:
    return agent.call(
        "projects_report", {"run_token": token, "about": about, "kind": kind, "text": text}
    )


def reported(agent: Agent, token: str, about: str, kind: str, text: str = "") -> dict[str, Any]:
    result = report(agent, token, about, kind, text)
    assert not result.is_error, result.text
    assert result.data is not None
    return result.data


def ask(agent: Agent, token: str, about: str, text: str, options: Any = None) -> Result:
    arguments: dict[str, Any] = {"run_token": token, "about": about, "question": text}
    if options is not None:
        arguments["options"] = options
    return agent.call("projects_ask", arguments)


def asked(agent: Agent, token: str, about: str, text: str, options: Any = None) -> str:
    result = ask(agent, token, about, text, options)
    assert not result.is_error, result.text
    assert result.data is not None
    assert result.data["status"] == "open"
    question_id: str = result.data["question_id"]
    return question_id


def page(person: Person, kind: str, item_id: str) -> dict[str, Any]:
    response = person.get(f"/api/projects/{kind}s/{item_id}")
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


def mission_page(scene: Scene, person: Person | None = None) -> dict[str, Any]:
    return page(person or scene.owner, "mission", scene.mission["id"])


def task_page(scene: Scene, ref: str, person: Person | None = None) -> dict[str, Any]:
    return page(person or scene.owner, "task", scene.tasks[ref]["id"])


def project_page(scene: Scene, person: Person | None = None) -> dict[str, Any]:
    response = (person or scene.owner).get(f"/api/projects/{scene.project}")
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


def question_id(scene: Scene, ref: str) -> str:
    for q in project_page(scene)["inbox"] + mission_page(scene)["questions"]:
        if q["ref"] == ref:
            found: str = q["id"]
            return found
    for task in scene.tasks:
        for q in task_page(scene, task)["questions"]:
            if q["ref"] == ref:
                return str(q["id"])
    raise AssertionError(ref)


def answer(scene: Scene, ref: str, person: Person | None = None, **body: Any) -> Any:
    return (person or scene.workspace.editor).post(
        f"/api/projects/questions/{question_id(scene, ref)}/answer", body
    )


def marks(history: list[dict[str, Any]], kind: str = "report") -> list[tuple[Any, Any]]:
    """The entries of a kind in a history: what each is about, and its kind (reports) or ID."""
    return [
        (e["about"]["ref"], e["kind"] if kind == "report" else e.get("ref", e.get("question")))
        for e in history
        if e["type"] == kind
    ]


# --- Reports land where they are about ------------------------------------------------------------


def test_reports_land_on_the_mission_and_the_tasks_they_are_about(scene: Scene) -> None:
    mission_run, mission_token = start(scene.worker, "M-1")
    task_run, task_token = start(scene.worker, "T-3")
    reported(scene.worker, mission_token, "M-1", "start", "Starting the launch")
    reported(scene.worker, mission_token, "T-1", "progress", "Start page drafted")
    first = reported(scene.worker, mission_token, "T-2", "blocker", "Prices are missing")
    assert first["about"] == "T-2"
    assert first["kind"] == "blocker"
    reported(scene.worker, task_token, "T-3", "start", "Choosing colors")

    # The overview of the mission: its own report and those of its tasks, each marked.
    mission = mission_page(scene)
    assert marks(mission["history"]) == [
        ("M-1", "start"),
        ("T-1", "progress"),
        ("T-2", "blocker"),
    ]
    entry = next(e for e in mission["history"] if e["type"] == "report")
    assert entry["about"]["kind"] == "mission"
    assert entry["text"] == "Starting the launch"
    assert entry["run"]["id"] == mission_run
    assert {t["ref"]: t["status"]["status"] for t in mission["tasks"]} == {
        "T-1": "running",
        "T-2": "running",
    }
    assert mission["status"]["status"] == "running"
    # A task without a mission has its report on its own page only.
    assert marks(task_page(scene, "T-3")["history"]) == [("T-3", "start")]
    report = next(e for e in task_page(scene, "T-3")["history"] if e["type"] == "report")
    assert report["run"]["id"] == task_run
    assert marks(task_page(scene, "T-1")["history"]) == [("T-1", "progress")]
    assert marks(task_page(scene, "T-2")["history"]) == [("T-2", "blocker")]

    # In the database: one context per report, the one it is about.
    with scene.client.app.state.sessionmaker() as db:
        rows = db.execute(select(Report.mission_id, Report.task_id, Report.kind)).all()
        assert sorted((str(m or ""), str(t or ""), k) for m, t, k in rows) == sorted(
            [
                (scene.mission["id"], "", "start"),
                ("", scene.tasks["T-1"]["id"], "progress"),
                ("", scene.tasks["T-2"]["id"], "blocker"),
                ("", scene.tasks["T-3"]["id"], "start"),
            ]
        )
        # The tasks of the mission the run reported on are the tasks it works on.
        worked_on = db.scalars(
            select(RunTask.task_id).where(RunTask.run_id == uuid.UUID(mission_run))
        ).all()
        assert sorted(str(t) for t in worked_on) == sorted(
            [scene.tasks["T-1"]["id"], scene.tasks["T-2"]["id"]]
        )


def test_a_run_reports_only_within_its_reach(scene: Scene) -> None:
    _, mission_token = start(scene.worker, "M-1")
    _, task_token = start(scene.worker, "T-1")
    for token, about in (
        (task_token, "M-1"),  # the mission of its task
        (task_token, "T-2"),  # another task of that mission
        (task_token, "T-3"),
        (mission_token, "T-3"),  # a task outside the mission
        (mission_token, "T-4"),  # a task of another project
        (mission_token, "T-99"),  # no task at all
    ):
        for result in (
            report(scene.worker, token, about, "progress", "x"),
            ask(scene.worker, token, about, "x?"),
        ):
            assert result.is_error
            assert result.text == f"{about} not found"
    refused = report(scene.worker, mission_token, "a secret text", "progress")
    assert refused.text == "Context not found"
    with scene.client.app.state.sessionmaker() as db:
        assert db.scalars(select(Report)).all() == []
        assert db.scalars(select(Question)).all() == []
    # A task taken out of the mission is out of reach from then on.
    reported(scene.worker, mission_token, "T-2", "progress")
    scene.owner.patch(f"/api/projects/tasks/{scene.tasks['T-2']['id']}", {"missionId": None})
    assert report(scene.worker, mission_token, "T-2", "progress").text == "T-2 not found"


def test_reports_and_questions_need_a_live_run(scene: Scene) -> None:
    run_id, token = start(scene.worker, "T-1")
    missing = scene.worker.call("projects_report", {"about": "T-1", "kind": "start"})
    assert missing.is_error
    assert "run_token" in missing.text
    for call in (
        report(scene.worker, "", "T-1", "start"),
        report(scene.worker, token + "x", "T-1", "start"),
        ask(scene.worker, token[:-1], "T-1", "Which?"),
        report(scene.worker, 5, "T-1", "start"),  # type: ignore[arg-type]
    ):
        assert call.is_error
        assert call.text == RUN_ENDED
    # The manager access and a key without access are refused before anything else.
    assert "use the worker agent" in report(scene.manager, token, "T-1", "start").text
    assert "use the worker agent" in ask(scene.manager, token, "T-1", "Which?").text
    loose = act_as(scene.owner, access_key(scene.owner, scene.workspace.id, "Loose key"))
    assert report(loose, token, "T-1", "start").text == NO_ACCESS
    # An ended run, a revoked release.
    reported(scene.worker, token, "T-1", "start")
    scene.owner.post(f"/api/projects/runs/{run_id}/end")
    assert report(scene.worker, token, "T-1", "progress").text == ENDED_BY_A_PERSON
    assert ask(scene.worker, token, "T-1", "Which?").text == ENDED_BY_A_PERSON
    _, other = start(scene.worker, "T-3")
    release = next(r for r in scene.overview()["releases"] if r["context"]["ref"] == "T-3")
    scene.owner.delete(f"/api/projects/releases/{release['id']}")
    assert report(scene.worker, other, "T-3", "progress").text == ended_unreleased("T-3")
    with scene.client.app.state.sessionmaker() as db:
        assert [r.kind for r in db.scalars(select(Report))] == ["start"]


def test_a_run_in_a_done_context_reports_nothing_even_before_it_ends(scene: Scene) -> None:
    """Every change that finishes a context ends its runs; should one be missed (a task set done by
    other means), the run reports and asks nothing all the same, and is ended."""
    run_id, token = start(scene.worker, "T-3")
    reported(scene.worker, token, "T-3", "start")
    with scene.client.app.state.sessionmaker() as db:
        task = db.get(Task, uuid.UUID(scene.tasks["T-3"]["id"]))
        assert task is not None
        task.state = DONE
        db.commit()
    assert report(scene.worker, token, "T-3", "progress").text == ended_done("T-3")
    assert ask(scene.worker, token, "T-3", "Which?").text == ended_done("T-3")
    with scene.client.app.state.sessionmaker() as db:
        assert [r.kind for r in db.scalars(select(Report))] == ["start"]
        assert db.scalars(select(Question)).all() == []
        run = db.get(Run, uuid.UUID(run_id))
        assert run is not None
        assert run.ended_at is not None


def test_the_arguments_of_reports_and_questions(scene: Scene) -> None:
    _, token = start(scene.worker, "T-1")
    for arguments, message in (
        ({"kind": "finished"}, "kind must be one of start, progress, blocker, resume, done"),
        ({"kind": 3}, "kind must be one of"),
        ({"text": "x" * 4_001}, "text must be at most 4000 characters long"),
        ({"text": ["a"]}, "text must be a text"),
        ({"text": "a\x00b"}, "text must not contain control characters"),
        ({"about": 7}, "about must be a text"),
    ):
        call = {"run_token": token, "about": "T-1", "kind": "progress", "text": "", **arguments}
        result = scene.worker.call("projects_report", call)
        assert result.is_error
        assert message in result.text
    for question, options, message in (
        ("", None, "question must not be empty"),
        ("x" * 4_001, None, "question must be at most 4000 characters long"),
        ("Which?", ["a", "b", "c", "d"], "options must be a list of at most 3 texts"),
        ("Which?", "a", "options must be a list of at most 3 texts"),
        ("Which?", ["a", 2], "options must be a list of at most 3 texts"),
        ("Which?", ["x" * 201], "each option must be 1 to 200 characters long"),
        ("Which?", [" "], "each option must be 1 to 200 characters long"),
        ("Which?", ["a\nb"], "an option must be one line"),
    ):
        result = ask(scene.worker, token, "T-1", question, options)
        assert result.is_error
        assert message in result.text
    # Within the limits: a report of 4000 characters, multiple lines, and suggestions of 200.
    reported(scene.worker, token, "T-1", "progress", "line one\nline two\t" + "y" * 3_980)
    asked(scene.worker, token, "T-1", "z" * 4_000, ["o" * 200, "Two", "Three"])
    asked(scene.worker, token, "T-1", "Without suggestions?", [])
    with scene.client.app.state.sessionmaker() as db:
        assert len(db.scalars(select(Report)).all()) == 1
        assert [q.options for q in db.scalars(select(Question).order_by(Question.number))] == [
            ["o" * 200, "Two", "Three"],
            [],
        ]


# --- Questions and answers ------------------------------------------------------------------------


def test_a_question_with_three_suggestions_answered_by_suggestion_and_by_text(
    scene: Scene,
) -> None:
    _, token = start(scene.worker, "T-3")
    first = asked(scene.worker, token, "T-3", "Which colors?", OPTIONS)
    assert first == "Q-1"
    second = asked(scene.worker, token, "T-3", "Anything else?", OPTIONS)
    third = asked(scene.worker, token, "T-3", "And the logo?", OPTIONS)
    inbox = project_page(scene)["inbox"]
    assert [(q["ref"], q["about"]["ref"], q["options"]) for q in inbox] == [
        (first, "T-3", OPTIONS),
        (second, "T-3", OPTIONS),
        (third, "T-3", OPTIONS),
    ]
    assert task_page(scene, "T-3")["status"]["status"] == "needs_input"
    assert task_page(scene, "T-3")["status"]["openQuestions"] == 3

    by_option = answer(scene, first, option=1)
    assert by_option.status_code == 200, by_option.text
    assert by_option.json()["answer"]["optionText"] == "Use the new colors"
    by_text = answer(scene, second, text="Keep the footer as it is.")
    assert by_text.status_code == 200, by_text.text
    both = answer(scene, third, scene.owner, option=2, text="She is back on Monday.")
    assert both.status_code == 200, both.text

    # The worker reads the answers in its context; the inbox is empty; the task is answered.
    context = read(scene.worker, "T-3", token).data
    assert context is not None
    assert [(q["id"], q["status"], q["answer"]) for q in context["questions"]] == [
        (first, "answered", _answer(1, "Use the new colors", "", context, 0)),
        (second, "answered", _answer(None, None, "Keep the footer as it is.", context, 1)),
        (third, "answered", _answer(2, "Ask the designer", "She is back on Monday.", context, 2)),
    ]
    assert project_page(scene)["inbox"] == []
    task = task_page(scene, "T-3")
    assert task["status"]["status"] == "answered"
    assert task["status"]["pickedUpAt"] is None
    assert [q["answer"]["answeredBy"]["name"] for q in task["questions"]] == [
        "editor",
        "editor",
        "owner",
    ]
    assert marks(task["history"], "answer") == [("T-3", first), ("T-3", second), ("T-3", third)]
    # resume after the answers: the run works on.
    reported(scene.worker, token, "T-3", "resume")
    assert task_page(scene, "T-3")["status"]["status"] == "running"


def _answer(
    option: int | None, option_text: str | None, text: str, context: dict[str, Any], index: int
) -> dict[str, Any]:
    return {
        "option": option,
        "optionText": option_text,
        "text": text,
        "answeredAt": context["questions"][index]["answer"]["answeredAt"],
        "answeredBy": "person",
    }


def test_an_answer_is_given_once_by_an_editor_or_owner(scene: Scene) -> None:
    _, token = start(scene.worker, "T-3")
    ref = asked(scene.worker, token, "T-3", "Which colors?", OPTIONS[:2])
    target = question_id(scene, ref)
    path = f"/api/projects/questions/{target}/answer"
    workspace = scene.workspace
    assert workspace.viewer.post(path, {"option": 0}).status_code == 403
    assert workspace.outsider.post(path, {"option": 0}).status_code == 404
    assert (
        scene.owner.post(
            f"/api/projects/questions/{uuid.uuid4()}/answer", {"option": 0}
        ).status_code
        == 404
    )
    no_csrf = workspace.editor.request("POST", path, {"option": 0}, csrf=False)
    assert no_csrf.status_code == 403
    for body, code in (
        ({}, "answer_empty"),
        ({"text": "   "}, "answer_empty"),
        ({"option": 2}, "option_invalid"),
        ({"text": "x" * 4_001}, "text_too_long"),
        ({"text": "a\x00b"}, "text_control_characters"),
    ):
        refused = workspace.editor.post(path, body)
        assert refused.status_code == 422, (body, refused.text)
        assert refused.json()["detail"]["code"] == code
    for body in ({"option": -1}, {"option": 3}, {"option": "one"}):
        assert workspace.editor.post(path, body).status_code == 422
    assert task_page(scene, "T-3")["questions"][0]["open"] is True
    first = workspace.editor.post(path, {"option": 0, "text": "Fine."})
    assert first.status_code == 200, first.text
    again = scene.owner.post(path, {"option": 1})
    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "question_answered"
    after = task_page(scene, "T-3")["questions"][0]["answer"]
    assert (after["option"], after["text"], after["answeredBy"]["name"]) == (0, "Fine.", "editor")
    # A viewer reads the question and its answer.
    assert task_page(scene, "T-3", workspace.viewer)["questions"][0]["answer"]["option"] == 0


def test_no_run_answers_and_no_main_session_the_owner_did_not_let(scene: Scene) -> None:
    _, token = start(scene.worker, "T-1")
    ref = asked(scene.worker, token, "T-1", "Which headline?", OPTIONS)
    refused = scene.worker.call("projects_answer", {"question": ref, "option": 0})
    assert refused.is_error
    assert "use the manager agent" in refused.text
    # The manager access may not answer unless the owner lets it.
    refused = scene.manager.call("projects_answer", {"question": ref, "option": 0})
    assert refused.text == ANSWER_SWITCH.format(tool="projects_answer")
    assert task_page(scene, "T-1")["questions"][0]["open"] is True


def test_an_update_does_not_push_an_open_question_aside(scene: Scene) -> None:
    _, token = start(scene.worker, "T-1")
    reported(scene.worker, token, "T-1", "start")
    ref = asked(scene.worker, token, "T-1", "Which headline?", OPTIONS)
    for kind in ("progress", "resume", "blocker", "done"):
        reported(scene.worker, token, "T-1", kind, f"Still working ({kind})")
        task = task_page(scene, "T-1")
        assert task["status"]["status"] == "needs_input", kind
        assert task["status"]["lastReportKind"] == kind
        assert [q["ref"] for q in project_page(scene)["inbox"]] == [ref]
        assert mission_page(scene)["status"]["status"] == "needs_input"
    assert answer(scene, ref, option=0).status_code == 200
    assert task_page(scene, "T-1")["status"]["status"] == "answered"
    reported(scene.worker, token, "T-1", "progress")
    assert task_page(scene, "T-1")["status"]["status"] == "running"


def test_done_closes_nothing(scene: Scene) -> None:
    _, token = start(scene.worker, "T-1")
    _, mission_token = start(scene.worker, "M-1")
    done = reported(scene.worker, token, "T-1", "done", "The start page is live")
    assert done["kind"] == "done"
    # A task reported done does not report its mission done.
    assert task_page(scene, "T-1")["status"]["status"] == "reported_done"
    assert mission_page(scene)["status"]["status"] == "running"
    reported(scene.worker, mission_token, "M-1", "done", "Everything is done")
    task = task_page(scene, "T-1")
    assert task["state"] == "open"
    assert task["status"]["status"] == "reported_done"
    mission = mission_page(scene)
    assert mission["doneCount"] == 0
    assert mission["status"]["status"] == "reported_done"
    # The releases and the runs go on; the runs still report and ask.
    releases = {r["context"]["ref"]: r["active"] for r in scene.overview()["releases"]}
    assert releases == {"T-1": True, "T-3": True, "M-1": True}
    assert all(r["active"] for r in scene.overview()["runs"])
    reported(scene.worker, token, "T-1", "progress", "One more fix")
    asked(scene.worker, mission_token, "M-1", "Is it done?")
    assert task_page(scene, "T-1")["status"]["status"] == "running"


def test_a_mission_question_and_a_task_question_of_one_run(scene: Scene) -> None:
    _, token = start(scene.worker, "M-1")
    mission_question = asked(scene.worker, token, "M-1", "Launch on Monday?", OPTIONS)
    task_question = asked(scene.worker, token, "T-1", "Which headline?", OPTIONS)
    with scene.client.app.state.sessionmaker() as db:
        rows = {
            f"Q-{q.number}": (str(q.mission_id or ""), str(q.task_id or ""))
            for q in db.scalars(select(Question))
        }
    assert rows == {
        mission_question: (scene.mission["id"], ""),
        task_question: ("", scene.tasks["T-1"]["id"]),
    }
    # The overview of the mission shows each once, marked with where it belongs.
    mission = mission_page(scene)
    assert [(q["ref"], q["about"]["ref"]) for q in mission["questions"]] == [
        (mission_question, "M-1"),
        (task_question, "T-1"),
    ]
    assert marks(mission["history"], "question") == [
        ("M-1", mission_question),
        ("T-1", task_question),
    ]
    assert [q["ref"] for q in project_page(scene)["inbox"]] == [mission_question, task_question]
    assert [q["ref"] for q in task_page(scene, "T-1")["questions"]] == [task_question]
    assert task_page(scene, "T-2")["questions"] == []
    assert mission["status"]["openQuestions"] == 2
    # The run reads both in its mission, each once.
    context = read(scene.worker, "M-1", token).data
    assert context is not None
    assert [(q["id"], q["about"]) for q in context["questions"]] == [
        (mission_question, "M-1"),
        (task_question, "T-1"),
    ]
    # Each is answered once: the answer of one does not answer the other.
    assert answer(scene, task_question, option=2).status_code == 200
    assert answer(scene, task_question, option=1).status_code == 409
    mission = mission_page(scene)
    assert [q["open"] for q in mission["questions"]] == [True, False]
    assert mission["status"]["status"] == "needs_input"
    assert task_page(scene, "T-1")["status"]["status"] == "answered"
    assert answer(scene, mission_question, text="Yes").status_code == 200
    assert mission_page(scene)["status"]["status"] == "answered"
    assert project_page(scene)["inbox"] == []


def test_a_task_with_reports_and_a_question_joins_a_mission(scene: Scene) -> None:
    _, task_token = start(scene.worker, "T-3")
    reported(scene.worker, task_token, "T-3", "start", "Choosing colors")
    reported(scene.worker, task_token, "T-3", "progress", "Two palettes left")
    ref = asked(scene.worker, task_token, "T-3", "Which palette?", OPTIONS)
    before = task_page(scene, "T-3")
    _, mission_token = start(scene.worker, "M-1")
    assert read(scene.worker, "T-3", mission_token).text == "T-3 not found"

    moved = scene.owner.post(
        f"/api/projects/{scene.project}/assignment",
        {"taskIds": [scene.tasks["T-3"]["id"]], "missionId": scene.mission["id"]},
    )
    assert moved.status_code == 200, moved.text
    after = task_page(scene, "T-3")
    assert after["ref"] == "T-3"
    assert after["mission"]["ref"] == "M-1"
    assert after["history"] == before["history"]
    assert [(q["ref"], q["open"], q["about"]["ref"]) for q in after["questions"]] == [
        (ref, True, "T-3")
    ]
    # The mission takes in its history, its question, and its status.
    mission = mission_page(scene)
    assert marks(mission["history"]) == [("T-3", "start"), ("T-3", "progress")]
    assert [(q["ref"], q["about"]["ref"]) for q in mission["questions"]] == [(ref, "T-3")]
    assert mission["status"]["status"] == "needs_input"
    # The mission run sees them: the task, its latest report, and the question.
    context = read(scene.worker, "M-1", mission_token).data
    assert context is not None
    task = next(t for t in context["tasks"] if t["id"] == "T-3")
    assert task["status"] == "needs_input"
    assert task["lastReport"]["text"] == "Two palettes left"
    assert [(q["id"], q["about"], q["status"]) for q in context["questions"]] == [
        (ref, "T-3", "open")
    ]
    assert read(scene.worker, "T-3", mission_token).data is not None
    # The answer reaches both: the task run and the mission run read it.
    assert answer(scene, ref, option=0).status_code == 200
    for context_ref, token in (("T-3", task_token), ("M-1", mission_token)):
        found = read(scene.worker, context_ref, token).data
        assert found is not None
        assert found["questions"][0]["answer"]["optionText"] == OPTIONS[0]


# --- What people see ------------------------------------------------------------------------------


def test_the_project_shows_its_inbox_and_its_active_contexts(scene: Scene) -> None:
    _, mission_token = start(scene.worker, "M-1")
    _, task_token = start(scene.worker, "T-3")
    reported(scene.worker, mission_token, "T-1", "progress")
    reported(scene.worker, task_token, "T-3", "done")
    ref = asked(scene.worker, mission_token, "T-2", "Which prices?", OPTIONS)
    project = project_page(scene, scene.workspace.viewer)
    assert [(q["ref"], q["about"]["ref"], q["open"]) for q in project["inbox"]] == [
        (ref, "T-2", True)
    ]
    assert [(c["about"]["ref"], c["status"]) for c in project["activeContexts"]] == [
        ("M-1", "needs_input"),
        ("T-2", "needs_input"),
        ("T-3", "reported_done"),
        ("T-1", "running"),
    ]
    assert project["missions"][0]["status"]["status"] == "needs_input"
    backlog = scene.owner.get(f"/api/projects/{scene.project}/tasks").json()["tasks"]
    assert {t["ref"]: t["status"]["status"] for t in backlog} == {
        "T-1": "running",
        "T-2": "needs_input",
        "T-3": "reported_done",
    }
    # A task set done by a person leaves the active contexts; its status stays.
    scene.owner.patch(f"/api/projects/tasks/{scene.tasks['T-3']['id']}", {"state": "done"})
    project = project_page(scene)
    assert "T-3" not in [c["about"]["ref"] for c in project["activeContexts"]]


def test_the_manager_reads_status_reports_and_open_questions(scene: Scene) -> None:
    _, token = start(scene.worker, "M-1")
    reported(scene.worker, token, "T-1", "progress", "Half way")
    ref = asked(scene.worker, token, "M-1", "Launch on Monday?", OPTIONS)
    overview = scene.manager.call("projects_overview")
    assert overview.data is not None
    assert [(m["id"], m["status"]) for m in overview.data["missions"]] == [("M-1", "needs_input")]
    tasks = {t["id"]: t for t in overview.data["tasks"]}
    assert tasks["T-1"]["status"] == "running"
    assert tasks["T-1"]["lastReport"]["text"] == "Half way"
    assert tasks["T-3"]["status"] == "not_started"
    assert [(q["id"], q["about"], q["options"]) for q in overview.data["openQuestions"]] == [
        (ref, "M-1", OPTIONS)
    ]
    # With a mission, the open questions of the mission and of its tasks only.
    on_task = asked(scene.worker, token, "T-2", "Which prices?")
    _, task_token = start(scene.worker, "T-3")
    elsewhere = asked(scene.worker, task_token, "T-3", "Which colors?")
    later = create_mission(scene.owner, scene.project, "Later")
    released = scene.owner.post(
        f"/api/projects/access/{scene.worker_access}/releases", {"ref": later["ref"]}
    )
    assert released.status_code == 201, released.text
    _, later_token = start(scene.worker, later["ref"])
    other_mission = asked(scene.worker, later_token, later["ref"], "When?")
    everything = scene.manager.call("projects_overview").data
    assert everything is not None
    assert [q["id"] for q in everything["openQuestions"]] == [
        ref,
        on_task,
        elsewhere,
        other_mission,
    ]
    mission = scene.manager.call("projects_overview", {"mission": "M-1"}).data
    assert mission is not None
    assert [(q["id"], q["about"]) for q in mission["openQuestions"]] == [
        (ref, "M-1"),
        (on_task, "T-2"),
    ]


def test_events_name_reports_questions_and_answers(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    bus = scene.client.app.state.events
    seen: list[Any] = []
    monkeypatch.setattr(bus, "deliver", seen.append)
    _, token = start(scene.worker, "T-1")
    reported(scene.worker, token, "T-1", "progress", "Report text")
    ref = asked(scene.worker, token, "T-1", "Question text?", OPTIONS)
    answer(scene, ref, text="Answer text")
    events = {e.name: e.data for e in seen if e.name.startswith("projects.")}
    assert events["projects.report.created"]["kind"] == "progress"
    assert events["projects.report.created"]["context"]["name"] == "T-1 Write the start page"
    assert events["projects.question.asked"]["question"]["name"] == ref
    assert events["projects.question.asked"]["options"] == 3
    assert events["projects.question.answered"]["actor"]["id"] == str(scene.workspace.editor.id)
    assert events["projects.question.answered"]["question"]["name"] == ref
    for data in events.values():
        for text in ("Report text", "Question text?", "Answer text", token):
            assert text not in str(data)


# --- No token outside the answer that hands it out ------------------------------------------------


def test_no_token_in_reports_questions_or_the_action_log(scene: Scene) -> None:
    _, token = start(scene.worker, "M-1")
    good = {"run_token": token, "about": "M-1", "kind": "progress", "text": "fine"}
    for misplaced in (token, [token], {"t": token}, f"before {token} after"):
        for name in ("about", "kind", "text"):
            refused = scene.worker.call("projects_report", {**good, name: misplaced})
            assert refused.is_error, (name, refused.text)
            assert token not in refused.text
        question = {"run_token": token, "about": "M-1", "question": "Which?"}
        for name in ("about", "question", "options"):
            refused = scene.worker.call("projects_ask", {**question, name: misplaced})
            assert refused.is_error, (name, refused.text)
            assert token not in refused.text
        refused = scene.worker.call("projects_ask", {**question, "options": ["a", misplaced]})
        assert refused.is_error
    reported(scene.worker, token, "M-1", "progress", "fine")
    asked(scene.worker, token, "T-1", "Which?", OPTIONS)
    secrets = (token, rules.token_hash(token), scene.worker.key)
    with scene.client.app.state.sessionmaker() as db:
        actions = db.scalars(select(AgentAction)).all()
        logged = " ".join(f"{a.action} {a.target_name} {a.message} {a.item_ids}" for a in actions)
        stored = " ".join(f"{r.text}" for r in db.scalars(select(Report))) + " ".join(
            f"{q.text} {q.options}" for q in db.scalars(select(Question))
        )
        assert len(db.scalars(select(Report)).all()) == 1
        assert len(db.scalars(select(Question)).all()) == 1
    log = scene.owner.get(f"/api/workspaces/{scene.workspace.id}/agent-log").text
    pages = [
        mission_page(scene),
        task_page(scene, "T-1"),
        project_page(scene),
        scene.manager.call("projects_overview").text,
        read(scene.worker, "M-1", token).text,
    ]
    for secret in secrets:
        assert secret not in logged
        assert secret not in log
        assert secret not in stored
        for found in pages:
            assert secret not in str(found)
    # The action log names the context of each call, not its arguments.
    with scene.client.app.state.sessionmaker() as db:
        names = [
            a.target_name
            for a in db.scalars(select(AgentAction).where(AgentAction.result == "ok"))
            if a.action in ("projects_report", "projects_ask")
        ]
    assert names == ["M-1 Launch", "T-1 Write the start page"]


def test_no_run_stores_the_token_of_another_run(scene: Scene) -> None:
    _, mine = start(scene.worker, "M-1")
    _, other = start(scene.worker, "T-3")
    # An ended run's token is refused as well: it may belong to a run that is started again.
    _, ended = start(scene.worker, "T-1")
    with scene.client.app.state.sessionmaker() as db, db.begin():
        run = db.scalar(select(Run).where(Run.token_hash == rules.token_hash(ended)))
        assert run is not None
        run.ended_at = run.started_at
    for foreign in (other, ended):
        for text in (foreign, f"see {foreign}.", f"x{foreign}y"):
            refused = report(scene.worker, mine, "M-1", "progress", text)
            assert refused.is_error
            assert refused.text == "text must not contain a run_token: " + (
                "a token is for the calls of its own session only."
            )
            refused = ask(scene.worker, mine, "M-1", f"Which? {text}")
            assert refused.is_error
            assert "question must not contain a run_token" in refused.text
            refused = ask(scene.worker, mine, "M-1", "Which?", ["a", text])
            assert refused.is_error
            assert "options must not contain a run_token" in refused.text
            assert foreign not in refused.text
    with scene.client.app.state.sessionmaker() as db:
        assert db.scalars(select(Report)).all() == []
        assert db.scalars(select(Question)).all() == []
    # Text of the same characters that is no token is stored.
    lookalike = "A" * len(other)
    reported(scene.worker, mine, "M-1", "progress", f"see {lookalike}")
    asked(scene.worker, mine, "M-1", f"Which? {lookalike}", [lookalike])


def test_another_workspace_sees_nothing(scene: Scene) -> None:
    from projects.agents import connection
    from projects.support import new_workspace
    from projects.test_work_items import create_project, create_task

    _, token = start(scene.worker, "T-1")
    ref = asked(scene.worker, token, "T-1", "Which?", OPTIONS)
    target = question_id(scene, ref)
    other = new_workspace(scene.client, "Elsewhere")
    project = create_project(other.owner, other.id)
    task = create_task(other.owner, project, "A task elsewhere")
    stranger = connection(scene.client, other.owner, other.id, "editor")
    access = bind(other.owner, project, stranger, "worker")
    other.owner.post(f"/api/projects/access/{access}/releases", {"taskId": task["id"]})
    _, stranger_token = start(stranger, task["ref"])
    # The token of the first workspace is unknown there, and its tasks are not found.
    assert report(stranger, token, "T-1", "progress").text == RUN_ENDED
    assert report(stranger, stranger_token, "T-2", "progress").text == "T-2 not found"
    # Its owner cannot answer, nor read, a question of the first workspace.
    assert (
        other.owner.post(f"/api/projects/questions/{target}/answer", {"option": 0}).status_code
        == 404
    )
    assert other.owner.get(f"/api/projects/{scene.project}").status_code == 404


# --- Viewers and people outside the workspace change nothing --------------------------------------


def changing_routes(scene: Scene) -> set[tuple[str, str]]:
    """Every route of Projects that changes something, as (method, path with {id} for each ID),
    read from the route table of the application."""

    def routes(table: list[Any]) -> list[Any]:
        # The routers of a tool are included as a whole (FastAPI keeps them as _IncludedRouter)
        out: list[Any] = []
        for route in table:
            out += (
                routes(route.original_router.routes)
                if hasattr(route, "original_router")
                else [route]
            )
        return out

    found = set()
    for route in routes(scene.client.app.routes):
        path = getattr(route, "path", "")
        if not path.startswith("/api/projects/"):
            continue
        template = "/".join("{id}" if s.startswith("{") else s for s in path.split("/"))
        for method in getattr(route, "methods", set()) & {"POST", "PUT", "PATCH", "DELETE"}:
            found.add((method, template))
    return found


def test_viewers_and_outsiders_change_nothing_on_any_route(scene: Scene) -> None:
    """Every changing route of Projects, with a body it accepts and the IDs of things that exist: a
    viewer is refused (403), someone outside the workspace finds nothing (404), and what the owner
    reads afterwards is the same. The list follows the route table: a new changing route fails
    here until it is added."""
    run, token = start(scene.worker, "T-1")
    ref = asked(scene.worker, token, "T-1", "Which colors?", OPTIONS)
    question = question_id(scene, ref)
    release = scene.release("T-2")["id"]
    ws, project, mission = scene.workspace.id, scene.project, scene.mission["id"]
    task, other = scene.tasks["T-1"]["id"], scene.tasks["T-3"]["id"]
    access = scene.worker_access
    requests: list[tuple[str, str, Any]] = [
        ("POST", f"/api/projects/workspaces/{ws}", {"name": "Mine"}),
        ("PATCH", f"/api/projects/{project}", {"name": "Renamed"}),
        ("DELETE", f"/api/projects/{project}", None),
        ("POST", f"/api/projects/{project}/tasks", {"title": "New task"}),
        ("PATCH", f"/api/projects/tasks/{task}", {"title": "Renamed task"}),
        ("POST", f"/api/projects/{project}/assignment", {"taskIds": [other], "missionId": mission}),
        ("POST", f"/api/projects/tasks/{task}/move", {"projectId": scene.other_project}),
        ("POST", f"/api/projects/{project}/missions", {"title": "New mission"}),
        ("PATCH", f"/api/projects/missions/{mission}", {"goal": "Another goal."}),
        (
            "POST",
            f"/api/projects/{project}/access",
            {"agentId": str(uuid.uuid4()), "role": "worker"},
        ),
        ("PATCH", f"/api/projects/access/{access}", {"mayPlan": True}),
        ("DELETE", f"/api/projects/access/{access}", None),
        ("POST", f"/api/projects/access/{access}/releases", {"taskId": scene.tasks["T-4"]["id"]}),
        ("DELETE", f"/api/projects/releases/{release}", None),
        ("POST", f"/api/projects/runs/{run}/end", None),
        ("POST", f"/api/projects/questions/{question}/answer", {"option": 0}),
        ("POST", f"/api/projects/missions/{mission}/messages", {"text": "Hello"}),
        ("POST", f"/api/projects/tasks/{task}/messages", {"text": "Hello"}),
        (
            "PUT",
            f"/api/projects/workspaces/{ws}/quiet-hours",
            {"timezone": "Europe/Berlin", "start": "22:00", "end": "06:00"},
        ),
    ]
    ids = {str(i) for i in (ws, project, mission, task, access, release, run, question)}
    covered = {
        (m, "/".join("{id}" if s in ids else s for s in p.split("/"))) for m, p, _ in requests
    }
    assert covered == changing_routes(scene)

    def state() -> list[Any]:
        owner = scene.owner
        return [
            owner.get(f"/api/projects/workspaces/{ws}").json(),
            project_page(scene),
            mission_page(scene),
            [task_page(scene, t) for t in scene.tasks],
            scene.overview(),
            owner.get(f"/api/projects/workspaces/{ws}/quiet-hours").json(),
        ]

    before = state()
    for person, status in ((scene.workspace.viewer, 403), (scene.workspace.outsider, 404)):
        for method, path, body in requests:
            response = person.request(method, path, body)
            assert response.status_code == status, (method, path, response.text[:300])
    assert state() == before
    assert reached(scene.worker, "T-1", token)  # the run goes on
