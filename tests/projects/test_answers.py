"""The main session answers the questions of runs through the SDK client against a running server:
it listens with projects_inbox, answers a question with projects_answer, or hands it on to people
with projects_escalate; a question goes to people by itself when the main session is not there or
leaves it for 20 minutes, and the first answer counts.

The scene is that of the tests of the accesses: mission M-1 with T-1 and T-2, T-3 without a
mission, T-4 in another project; the shared connection is the worker access, a key of its own the
manager access. Only a manager access the owner lets answer, of a key with the editor role,
answers; worker runs never do, and a question of another project is not found. Each rule has a
call it allows next to the one it refuses."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import func, select

from manypens.core.models import AgentAction
from manypens.extensions import utcnow
from manypens.projects import mcp_tools
from manypens.projects.mcp_tools import (
    ANSWER_EDITOR,
    ANSWER_SWITCH,
    ANSWER_TOOLS,
    INBOX_POLL_OPEN,
    INBOX_POLL_QUIET,
    INBOX_POLL_WAITING,
    KEEP_OUT_OF_TEXT,
    NO_ACCESS,
    USE_MANAGER,
)
from manypens.projects.models import MANAGER_WAIT, Access, Answer, Message, Question, Report
from projects.agents import Agent, access_key, act_as
from projects.support import LiveClient
from projects.test_access import Scene, bind, make_scene, start
from projects.test_pickup import acked, polled, waiting
from projects.test_reports import OPTIONS, answer, asked, project_page, reported, task_page


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    return make_scene(live)


def let_answer(scene: Scene, may_answer: bool = True, access: str | None = None) -> dict[str, Any]:
    """The owner switches "may answer" of the manager access (or of `access`) on or off."""
    response = scene.owner.patch(
        f"/api/projects/access/{access or scene.manager_access}", {"mayAnswer": may_answer}
    )
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


def called(agent: Agent, tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    result = agent.call(tool, arguments or {})
    assert not result.is_error, (tool, result.text)
    assert result.data is not None
    return result.data


def present(scene: Scene, agent: Agent | None = None) -> dict[str, Any]:
    """The main session listens once: from then on it is there for new questions."""
    return called(agent or scene.manager, "projects_inbox")


def question_row(scene: Scene, ref: str) -> Question:
    with scene.client.app.state.sessionmaker() as db:
        found: Question | None = db.scalar(
            select(Question).where(
                Question.workspace_id == scene.workspace.id,
                Question.number == int(ref.split("-")[1]),
            )
        )
        assert found is not None
        db.expunge(found)
        return found


def state(scene: Scene, ref: str) -> str:
    """The state of a question as the dashboard shows it."""
    for found in task_page(scene, "T-1")["questions"] + task_page(scene, "T-3")["questions"]:
        if found["ref"] == ref:
            value: str = found["state"]
            return value
    raise AssertionError(ref)


def pass_time(scene: Scene, minutes: float) -> None:
    """Questions and the last call of the main session move `minutes` into the past."""
    shift = timedelta(minutes=minutes)
    with scene.client.app.state.sessionmaker() as db, db.begin():
        for question in db.scalars(
            select(Question).where(Question.workspace_id == scene.workspace.id)
        ):
            question.created_at -= shift
            if question.with_manager_until is not None:
                question.with_manager_until -= shift
        for access in db.scalars(select(Access).where(Access.workspace_id == scene.workspace.id)):
            if access.answer_seen_at is not None:
                access.answer_seen_at -= shift


# --- Acceptance -----------------------------------------------------------------------------------


def test_the_main_session_reads_a_question_in_its_inbox_and_answers_it(scene: Scene) -> None:
    let_answer(scene)
    quiet = present(scene)
    assert (quiet["questions"], quiet["next_poll_s"]) == ([], INBOX_POLL_QUIET)
    assert quiet["answering"]["allowed"] is True
    run_id, token = start(scene.worker, "T-1")
    ref = asked(scene.worker, token, "T-1", "Which headline?", OPTIONS)
    assert state(scene, ref) == "with_manager"
    # The question waits for the main session, not for people.
    page = project_page(scene)
    assert [q["ref"] for q in page["withManager"]] == [ref]
    assert page["inbox"] == []
    assert task_page(scene, "T-1")["status"]["status"] == "with_manager"
    inbox = called(
        scene.manager, "projects_inbox", {"cursor": quiet["cursor"]} if quiet["cursor"] else {}
    )
    assert [q["id"] for q in inbox["questions"]] == [ref]
    found = inbox["questions"][0]
    assert (found["about"], found["question"], found["options"]) == (
        "T-1",
        "Which headline?",
        OPTIONS,
    )
    asked_at = question_row(scene, ref).created_at
    assert found["escalatesAt"] == (asked_at + MANAGER_WAIT).isoformat()
    assert inbox["next_poll_s"] == INBOX_POLL_WAITING
    assert [e["type"] for e in inbox["entries"]][-1] == "question"
    given = called(
        scene.manager, "projects_answer", {"question": ref, "option": 1, "text": "Short."}
    )
    assert (given["question_id"], given["about"], given["option_text"]) == (ref, "T-1", OPTIONS[1])
    # The worker picks it up as it would the answer of a person, and learns who gave it.
    answers = polled(scene, run_id, token)["answers"]
    assert [(a["question_id"], a["option_text"], a["text"], a["answered_by"]) for a in answers] == [
        (ref, OPTIONS[1], "Short.", "main_session")
    ]
    assert acked(scene, token, ref) == {ref: "picked_up"}
    # The dashboard names the main session as the one who answered.
    question = next(q for q in task_page(scene, "T-1")["questions"] if q["ref"] == ref)
    assert question["state"] == "answered"
    assert question["answer"]["answeredBy"] == {"kind": "main_session", "label": "Main session"}
    history = task_page(scene, "T-1")["history"]
    assert [e["type"] for e in history][-2:] == ["question", "answer"]
    assert history[-1]["answeredBy"]["kind"] == "main_session"
    # The inbox has nothing waiting any more; its entries name the answer and who gave it.
    after = called(scene.manager, "projects_inbox", {"cursor": inbox["cursor"]})
    assert after["questions"] == []
    assert [(e["type"], e["answeredBy"]) for e in after["entries"]] == [
        ("answer", {"kind": "main_session", "label": "Main session"})
    ]
    assert after["next_poll_s"] == INBOX_POLL_QUIET


def test_the_main_session_hands_a_question_on_and_a_person_answers_it(scene: Scene) -> None:
    let_answer(scene)
    present(scene)
    run_id, token = start(scene.worker, "T-1")
    ref = asked(scene.worker, token, "T-1", "May we spend money on fonts?", ["Yes", "No"])
    escalated = called(
        scene.manager, "projects_escalate", {"question": ref, "reason": "A question of budget."}
    )
    assert (escalated["question_id"], escalated["state"]) == (ref, "escalated")
    assert state(scene, ref) == "escalated"
    page = project_page(scene)
    assert ([q["ref"] for q in page["inbox"]], page["withManager"]) == ([ref], [])
    assert task_page(scene, "T-1")["status"]["status"] == "needs_input"
    question = next(q for q in page["inbox"] if q["ref"] == ref)
    assert question["escalation"]["reason"] == "manager"
    assert question["escalation"]["note"] == "A question of budget."
    assert question["escalation"]["by"] == {"kind": "main_session", "label": "Main session"}
    entry = task_page(scene, "T-1")["history"][-1]
    assert (entry["type"], entry["question"], entry["note"]) == (
        "escalation",
        ref,
        "A question of budget.",
    )
    # The main session no longer answers it; a person does, and the worker picks that up.
    refused = scene.manager.call("projects_answer", {"question": ref, "option": 0})
    assert refused.text == f"{ref} is with people now: they answer it in the dashboard"
    inbox = present(scene)
    assert (inbox["questions"], inbox["escalatedOpen"], inbox["next_poll_s"]) == (
        [],
        1,
        INBOX_POLL_OPEN,
    )
    assert answer(scene, ref, option=1).status_code == 200
    answers = polled(scene, run_id, token)["answers"]
    assert [(a["question_id"], a["option_text"], a["answered_by"]) for a in answers] == [
        (ref, "No", "person")
    ]
    by = next(q for q in task_page(scene, "T-1")["questions"] if q["ref"] == ref)["answer"]
    assert by["answeredBy"]["kind"] == "person"


def test_a_question_goes_to_people_at_once_when_the_main_session_is_not_there(
    scene: Scene,
) -> None:
    let_answer(scene)
    _, token = start(scene.worker, "T-1")
    # It has not called since it may answer: no one is there.
    first = asked(scene.worker, token, "T-1", "Which font?")
    assert state(scene, first) == "escalated"
    assert question_row(scene, first).escalation_reason == "no_manager"
    # Once it calls, the next question goes to it ...
    present(scene)
    second = asked(scene.worker, token, "T-1", "Which size?")
    assert state(scene, second) == "with_manager"
    # ... and after 20 minutes without a call, to people again.
    pass_time(scene, MANAGER_WAIT.total_seconds() / 60 + 1)
    third = asked(scene.worker, token, "T-1", "Which color?")
    assert state(scene, third) == "escalated"
    assert question_row(scene, third).escalation_reason == "no_manager"
    # A call just inside the 20 minutes still counts.
    present(scene)
    pass_time(scene, MANAGER_WAIT.total_seconds() / 60 - 1)
    fourth = asked(scene.worker, token, "T-1", "Which margin?")
    assert question_row(scene, fourth).escalated_at is None


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("projects_update_mission", {"mission": "M-1", "title": "Launch soon"}),
        ("projects_update_task", {"task": "T-1", "description": "With the new photos."}),
        ("projects_start_prompt", {"context": "T-2"}),
    ],
)
def test_every_manager_tool_counts_as_the_main_session_being_there(
    scene: Scene, tool: str, arguments: dict[str, Any]
) -> None:
    """Planning with the tools that change a mission or a task, or reading a start prompt, is a call
    of the main session like any other: the next question goes to it."""
    let_answer(scene)
    _, token = start(scene.worker, "T-1")
    scene.manager.call(tool, arguments)
    ref = asked(scene.worker, token, "T-1", "Which font?")
    assert state(scene, ref) == "with_manager"


def test_a_question_the_main_session_leaves_for_20_minutes_goes_to_people(scene: Scene) -> None:
    let_answer(scene)
    present(scene)
    run_id, token = start(scene.worker, "T-1")
    ref = asked(scene.worker, token, "T-1", "Which headline?", OPTIONS)
    pass_time(scene, MANAGER_WAIT.total_seconds() / 60 - 1)
    assert state(scene, ref) == "with_manager"
    pass_time(scene, 1)
    # Nothing moved it: the time did. No question waits for a process.
    row = question_row(scene, ref)
    assert row.escalated_at is None
    assert state(scene, ref) == "escalated"
    page = project_page(scene)
    assert ([q["ref"] for q in page["inbox"]], page["withManager"]) == ([ref], [])
    found = page["inbox"][0]
    assert found["escalation"] == {
        "at": row.with_manager_until.isoformat() if row.with_manager_until else None,
        "reason": "timeout",
        "note": "",
        "by": None,
    }
    assert task_page(scene, "T-1")["history"][-1]["type"] == "escalation"
    refused = scene.manager.call("projects_answer", {"question": ref, "text": "Late."})
    assert refused.text == f"{ref} is with people now: they answer it in the dashboard"
    refused = scene.manager.call("projects_escalate", {"question": ref, "reason": "Late."})
    assert refused.is_error
    assert answer(scene, ref, text="Take the first.").status_code == 200
    assert waiting(scene, run_id, token) == [ref]


def test_the_first_answer_counts(scene: Scene) -> None:
    let_answer(scene)
    present(scene)
    _, token = start(scene.worker, "T-1")
    ref = asked(scene.worker, token, "T-1", "Which headline?", OPTIONS)
    # A person answers a question that is with the main session.
    assert answer(scene, ref, option=0).status_code == 200
    refused = scene.manager.call("projects_answer", {"question": ref, "option": 1})
    assert refused.text == f"{ref} is answered already, by a person: the first answer counts"
    refused = scene.manager.call("projects_escalate", {"question": ref, "reason": "Too late."})
    assert refused.is_error
    # The other way round: the main session first, then the person gets 409.
    second = asked(scene.worker, token, "T-1", "Which subtitle?", OPTIONS)
    called(scene.manager, "projects_answer", {"question": second, "option": 2})
    late = answer(scene, second, option=0)
    assert late.status_code == 409
    # The refusal names the answer that came first, for the page to show.
    detail = late.json()["detail"]
    assert detail["code"] == "question_answered"
    assert (detail["answer"]["option"], detail["answer"]["answeredBy"]) == (
        2,
        {"kind": "main_session", "label": "Main session"},
    )
    with scene.client.app.state.sessionmaker() as db:
        options = sorted(a.option for a in db.scalars(select(Answer)))
    assert options == [0, 2]


def test_no_access_left_that_answers_hands_the_questions_on_at_once(scene: Scene) -> None:
    let_answer(scene)
    present(scene)
    _, token = start(scene.worker, "T-1")
    ref = asked(scene.worker, token, "T-1", "Which headline?")
    # A second manager access that may answer keeps it with the main session ...
    other = access_key(scene.owner, scene.workspace.id, "Second main session")
    other_access = bind(scene.owner, scene.project, other, "manager")
    let_answer(scene, access=other_access)
    let_answer(scene, False)
    assert state(scene, ref) == "with_manager"
    # ... until that one goes too.
    assert scene.owner.delete(f"/api/projects/access/{other_access}").status_code == 200
    assert state(scene, ref) == "escalated"
    assert question_row(scene, ref).escalation_reason == "manager_gone"
    # Switched off as the last one: the same.
    let_answer(scene)
    present(scene)
    second = asked(scene.worker, token, "T-1", "Which subtitle?")
    assert state(scene, second) == "with_manager"
    let_answer(scene, False)
    assert question_row(scene, second).escalation_reason == "manager_gone"
    # A main session that was there a moment ago but may no longer answer gets no new question.
    third = asked(scene.worker, token, "T-1", "Which footer?")
    assert state(scene, third) == "escalated"
    assert question_row(scene, third).escalation_reason == "no_manager"
    # Its last call, should it still be on record, does not count while it may not answer.
    with scene.client.app.state.sessionmaker() as db, db.begin():
        found = db.get(Access, uuid.UUID(scene.manager_access))
        assert found is not None
        found.answer_seen_at = utcnow()
    kept = asked(scene.worker, token, "T-1", "Which icon?")
    assert question_row(scene, kept).escalation_reason == "no_manager"
    # Switched on again, it counts as there only once it calls again: switching off forgets its
    # last call.
    let_answer(scene, False)
    let_answer(scene)
    fourth = asked(scene.worker, token, "T-1", "Which logo?")
    assert question_row(scene, fourth).escalation_reason == "no_manager"
    present(scene)
    fifth = asked(scene.worker, token, "T-1", "Which font?")
    assert state(scene, fifth) == "with_manager"


# --- Rights ---------------------------------------------------------------------------------------


def _asked_with_manager(scene: Scene) -> tuple[str, str]:
    """A question of a run on T-1 that is with the main session: its ID and the run token."""
    let_answer(scene)
    present(scene)
    _, token = start(scene.worker, "T-1")
    ref = asked(scene.worker, token, "T-1", "Which headline?", OPTIONS)
    assert state(scene, ref) == "with_manager"
    return ref, token


def test_a_manager_access_answers_only_once_the_owner_lets_it(scene: Scene) -> None:
    ref, _ = _asked_with_manager(scene)
    other = access_key(scene.owner, scene.workspace.id, "Second main session")
    other_access = bind(scene.owner, scene.project, other, "manager")
    assert other.call("projects_inbox", {}).is_error is False
    for tool, arguments in (
        ("projects_answer", {"question": ref, "option": 0}),
        ("projects_escalate", {"question": ref, "reason": "No."}),
    ):
        refused = other.call(tool, arguments)
        assert refused.text == ANSWER_SWITCH.format(tool=tool)
    assert state(scene, ref) == "with_manager"
    # Its calls do not count as the main session being there either.
    with scene.client.app.state.sessionmaker() as db:
        found = db.get(Access, uuid.UUID(other_access))
        assert found is not None
        assert found.answer_seen_at is None
    let_answer(scene, access=other_access)
    called(other, "projects_answer", {"question": ref, "option": 0})
    assert state(scene, ref) == "answered"
    overview = called(other, "projects_overview")
    assert overview["answering"]["allowed"] is True
    assert overview["answering"]["tools"] == list(ANSWER_TOOLS)


def test_a_viewer_key_cannot_answer(scene: Scene) -> None:
    ref, _ = _asked_with_manager(scene)
    viewer = access_key(scene.owner, scene.workspace.id, "Reader", role="viewer")
    access = bind(scene.owner, scene.project, viewer, "manager")
    let_answer(scene, access=access)
    for tool, arguments in (
        ("projects_answer", {"question": ref, "option": 0}),
        ("projects_escalate", {"question": ref, "reason": "No."}),
    ):
        refused = viewer.call(tool, arguments)
        assert refused.is_error, tool
        assert "viewer role" in refused.text, tool
    assert state(scene, ref) == "with_manager"
    # It reads its inbox, and its calls do not keep the main session there.
    inbox = present(scene, viewer)
    assert [q["id"] for q in inbox["questions"]] == [ref]
    assert inbox["answering"]["allowed"] is False
    with scene.client.app.state.sessionmaker() as db:
        found = db.get(Access, uuid.UUID(access))
        assert found is not None
        assert found.answer_seen_at is None


def test_the_tools_check_the_role_of_the_key_themselves(scene: Scene) -> None:
    # The frame refuses a viewer key for these tools already; the tools refuse it again.
    from manypens.extensions import Denied, Role
    from manypens.projects.mcp_tools import ProjectsTools

    with scene.client.app.state.sessionmaker() as db:
        access = db.get(Access, uuid.UUID(scene.manager_access))
        assert access is not None
        access.may_answer = True
        tools = ProjectsTools(scene.client.app)
        key = {
            "role": Role.VIEWER,
            "name": "Reader",
            "id": access.key_id,
            "agent": {"id": access.agent_id, "name": "Reader"},
        }
        with pytest.raises(Denied) as refused:
            tools._answerer(key, "projects_answer", access)
        assert refused.value.message == ANSWER_EDITOR.format(tool="projects_answer")
        key["role"] = Role.EDITOR
        assert tools._answerer(key, "projects_answer", access) == "Reader"


def test_worker_runs_never_answer(scene: Scene) -> None:
    ref, token = _asked_with_manager(scene)
    for tool, arguments in (
        ("projects_inbox", {}),
        ("projects_answer", {"question": ref, "option": 0}),
        ("projects_escalate", {"question": ref, "reason": "No."}),
    ):
        refused = scene.worker.call(tool, arguments)
        assert refused.text == USE_MANAGER.format(tool=tool), tool
    # A run_token is no argument of projects_answer: the call is refused before any answer.
    refused = scene.worker.call(
        "projects_answer", {"question": ref, "option": 0, "run_token": token}
    )
    assert refused.is_error
    assert refused.text == (
        "Invalid arguments for projects_answer, nothing changed: run_token is not an argument of "
        "this tool. The arguments of projects_answer are: option, question, text, and "
        "agent_token."
    )
    # Even with the switch forced on in the row of the worker access.
    with scene.client.app.state.sessionmaker() as db, db.begin():
        found = db.get(Access, uuid.UUID(scene.worker_access))
        assert found is not None
        found.may_answer = True
    refused = scene.worker.call("projects_answer", {"question": ref, "option": 0})
    assert refused.text == USE_MANAGER.format(tool="projects_answer")
    assert state(scene, ref) == "with_manager"
    # The owner cannot switch it on for a worker access.
    response = scene.owner.patch(f"/api/projects/access/{scene.worker_access}", {"mayAnswer": True})
    assert (response.status_code, response.json()["detail"]) == (
        409,
        {"code": "access_not_manager"},
    )


def test_a_key_without_access_learns_nothing(live: LiveClient, scene: Scene) -> None:
    ref, _ = _asked_with_manager(scene)
    stranger = act_as(scene.owner, access_key(scene.owner, scene.workspace.id, "Stranger"))
    for tool, arguments in (
        ("projects_inbox", {}),
        ("projects_answer", {"question": ref, "option": 0}),
        ("projects_escalate", {"question": ref, "reason": "No."}),
    ):
        assert stranger.call(tool, arguments).text == NO_ACCESS, tool


def test_a_question_of_another_project_is_not_found(scene: Scene) -> None:
    # A run in the other project asks; the manager access of the first project cannot reach it.
    let_answer(scene)
    present(scene)
    other_worker = access_key(scene.owner, scene.workspace.id, "Other worker")
    bind(scene.owner, scene.other_project, other_worker, "worker")
    task = scene.tasks["T-4"]
    released = scene.owner.post(
        f"/api/projects/access/{other_access_id(scene, other_worker)}/releases",
        {"taskId": task["id"]},
    )
    assert released.status_code == 201, released.text
    _, token = start(other_worker, "T-4")
    ref = asked(other_worker, token, "T-4", "Which products?")
    missing = f"Q-{int(ref.split('-')[1]) + 50}"
    for given in (ref, missing):
        refused = scene.manager.call("projects_answer", {"question": given, "option": 0})
        assert refused.text == f"{given} not found"
        refused = scene.manager.call("projects_escalate", {"question": given, "reason": "x"})
        assert refused.text == f"{given} not found"
    inbox = present(scene)
    assert all(e["about"] != "T-4" for e in inbox["entries"])
    assert inbox["questions"] == []


def other_access_id(scene: Scene, agent: Agent) -> str:
    response = scene.owner.get(f"/api/projects/{scene.other_project}/access")
    assert response.status_code == 200
    for found in response.json()["accesses"]:
        if found["role"] == "worker" and found["active"]:
            value: str = found["id"]
            return value
    raise AssertionError("no worker access")


# --- Texts, events, the action log, the inbox -----------------------------------------------------


def test_answers_and_reasons_hold_no_run_token_and_are_checked(scene: Scene) -> None:
    ref, token = _asked_with_manager(scene)
    for tool, name, arguments in (
        ("projects_answer", "text", {"question": ref, "text": f"Use {token}"}),
        ("projects_escalate", "reason", {"question": ref, "reason": f"See {token}"}),
    ):
        refused = scene.manager.call(tool, arguments)
        assert refused.text == KEEP_OUT_OF_TEXT.format(name=name), tool
    invalid: tuple[dict[str, Any], ...] = (
        {"question": ref},
        {"question": ref, "option": 3},
        {"question": ref, "option": True},
        {"question": ref, "text": "x" * 4001},
        {"question": "T-1", "option": 0},
    )
    for arguments in invalid:
        assert scene.manager.call("projects_answer", arguments).is_error, arguments
    assert scene.manager.call("projects_escalate", {"question": ref, "reason": ""}).is_error
    assert scene.manager.call("projects_escalate", {"question": ref, "reason": "x" * 501}).is_error
    # A question with two suggestions has no third one.
    second = asked(scene.worker, token, "T-1", "Yes or no?", ["Yes", "No"])
    refused = scene.manager.call("projects_answer", {"question": second, "option": 2})
    assert refused.text == f"option must name a suggestion of {second}"
    assert state(scene, ref) == "with_manager"
    with scene.client.app.state.sessionmaker() as db:
        texts = [
            f"{a.target_name} {a.message} {a.item_ids}" for a in db.scalars(select(AgentAction))
        ]
    assert not [t for t in texts if token in t]


def test_answers_and_escalations_are_in_the_action_log_and_send_events(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref, token = _asked_with_manager(scene)
    second = asked(scene.worker, token, "T-1", "Which subtitle?")
    bus = scene.client.app.state.events
    seen: list[Any] = []
    monkeypatch.setattr(bus, "deliver", seen.append)
    called(scene.manager, "projects_answer", {"question": ref, "option": 0})
    called(scene.manager, "projects_escalate", {"question": second, "reason": "People decide."})
    found = [e for e in seen if e.name.startswith("projects.question.")]
    assert [e.name for e in found] == ["projects.question.answered", "projects.question.escalated"]
    for event in found:
        assert event.data["actor"] == {
            "kind": "agent",
            "id": scene.manager.agent_id,
            "name": "Main session",
        }
        assert event.data["context"]["name"].startswith("T-1 ")
        assert "People decide." not in str(event.data)
    with scene.client.app.state.sessionmaker() as db:
        logged = [
            (a.action, a.result, a.target_name)
            for a in db.scalars(
                select(AgentAction)
                .where(AgentAction.action.in_(("projects_answer", "projects_escalate")))
                .order_by(AgentAction.created_at, AgentAction.id)
            )
        ]
    assert [(t, r) for t, r, _ in logged] == [
        ("projects_answer", "ok"),
        ("projects_escalate", "ok"),
    ]
    assert all(name and name.startswith("T-1 ") for _, _, name in logged)


def test_the_inbox_pages_without_skipping_or_repeating(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    let_answer(scene)
    start_cursor = present(scene)["cursor"]
    _, token = start(scene.worker, "T-1")
    reported(scene.worker, token, "T-1", "start")
    refs = [asked(scene.worker, token, "T-1", f"Question {n}?") for n in range(3)]
    sent = scene.manager.call("projects_send", {"context": "T-1", "text": "Hello"})
    assert not sent.is_error, sent.text
    called(scene.manager, "projects_answer", {"question": refs[0], "text": "Yes."})
    called(scene.manager, "projects_escalate", {"question": refs[1], "reason": "For people."})
    # Entries of every kind at exactly the same time, so that a page can end inside that time,
    # also on a kind that comes after the messages of that time.
    with scene.client.app.state.sessionmaker() as db, db.begin():
        at = db.scalar(select(func.max(Question.created_at)))
        for model in (Question, Answer, Message, Report):
            for row in db.scalars(select(model).where(model.workspace_id == scene.workspace.id)):
                if isinstance(row, Answer):
                    row.answered_at = at
                else:
                    row.created_at = at
                if isinstance(row, Question) and row.escalated_at is not None:
                    row.escalated_at = at
    whole = called(scene.manager, "projects_inbox", {"cursor": start_cursor})["entries"]
    kinds = {e["type"] for e in whole}
    assert {"report", "question", "message", "answer", "escalation"} <= kinds, kinds
    for size in (1, 2, 3):
        monkeypatch.setattr(mcp_tools, "INBOX_MAX", size)
        seen: list[dict[str, Any]] = []
        cursor = start_cursor
        for _ in range(len(whole) + 1):
            page = called(scene.manager, "projects_inbox", {"cursor": cursor})
            assert len(page["entries"]) <= size
            seen += page["entries"]
            cursor = page["cursor"]
            if not page["more"]:
                break
        assert seen == whole, size
        # Without new entries a further call brings none and keeps the cursor.
        again = called(scene.manager, "projects_inbox", {"cursor": cursor})
        assert (again["entries"], again["cursor"]) == ([], cursor)


def test_the_instructions_and_the_overview_name_the_answering_tools(scene: Scene) -> None:
    instructions = scene.manager.instructions()
    for tool in ANSWER_TOOLS:
        assert tool in instructions
    assert "may answer" in instructions
    assert "the main session or a person of the project answers it" in instructions
    overview = called(scene.manager, "projects_overview")
    assert overview["answering"]["allowed"] is False
    assert "may not answer" in overview["answering"]["note"]
    let_answer(scene)
    _, token = start(scene.worker, "T-1")
    present(scene)
    ref = asked(scene.worker, token, "T-1", "Which headline?")
    overview = called(scene.manager, "projects_overview")
    found = next(q for q in overview["openQuestions"] if q["id"] == ref)
    assert found["state"] == "with_manager"
    assert found["escalatesAt"]
    got = called(scene.manager, "projects_get", {"id": ref})
    assert (got["state"], got["escalation"]) == ("with_manager", None)


def test_a_viewer_reads_but_cannot_switch_and_only_owners_switch(scene: Scene) -> None:
    for person in (scene.workspace.editor, scene.workspace.viewer):
        response = person.patch(f"/api/projects/access/{scene.manager_access}", {"mayAnswer": True})
        assert response.status_code in (403, 404)
    found = let_answer(scene)
    assert (found["mayAnswer"], found["mayPlan"]) == (True, False)
    assert let_answer(scene, False)["mayAnswer"] is False


def test_a_call_read_before_the_switch_went_off_is_not_recorded(scene: Scene) -> None:
    # The main session read its access while it could answer; the owner switched "may answer" off
    # before the call recorded itself. The owner wins: the call does not count.
    from manypens.projects import answering

    let_answer(scene)
    with scene.client.app.state.sessionmaker() as db:
        stale = db.get(Access, uuid.UUID(scene.manager_access))
        assert stale is not None
        db.expunge(stale)
    let_answer(scene, False)
    with scene.client.app.state.sessionmaker() as db, db.begin():
        answering.note_manager(db, [stale], editor=True, now=utcnow())
    assert manager_row(scene).answer_seen_at is None
    # Allowed again, the same call counts.
    let_answer(scene)
    with scene.client.app.state.sessionmaker() as db, db.begin():
        answering.note_manager(db, [stale], editor=True, now=utcnow())
    assert manager_row(scene).answer_seen_at is not None
    # Switching off forgets a recorded call whatever the access row held when it was read.
    with scene.client.app.state.sessionmaker() as db, db.begin():
        db.get(Access, uuid.UUID(scene.manager_access)).answer_seen_at = utcnow()
    let_answer(scene, False)
    assert manager_row(scene).answer_seen_at is None
    # Nor does it count once the access is revoked.
    let_answer(scene)
    assert scene.owner.delete(f"/api/projects/access/{scene.manager_access}").status_code == 200
    with scene.client.app.state.sessionmaker() as db, db.begin():
        db.get(Access, uuid.UUID(scene.manager_access)).answer_seen_at = None
        answering.note_manager(db, [stale], editor=True, now=utcnow())
    assert manager_row(scene).answer_seen_at is None


def manager_row(scene: Scene) -> Access:
    with scene.client.app.state.sessionmaker() as db:
        found: Access | None = db.get(Access, uuid.UUID(scene.manager_access))
        assert found is not None
        db.expunge(found)
        return found
