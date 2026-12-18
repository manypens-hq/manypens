"""People answer the questions of runs in the dashboard: an editor answers one question of a mission
run with a click on a suggestion and another with a text, in the inbox of the project; on the page
of the mission each question shows once, marked with what it is about, and the history shows the
reports of the mission and of its tasks. A viewer reads the questions but cannot answer them. The
run reads the answers."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from playwright.sync_api import Browser, expect

from manypens.core.models import Account
from projects.support import LiveClient
from projects.test_access import make_scene, read, start
from projects.test_access_browser import signed_in
from projects.test_reports import OPTIONS, answer, asked, reported

pytestmark = pytest.mark.e2e

GERMAN = Path(__file__).parents[2] / "web" / "projects" / "locales" / "de.ts"


def german(key: str) -> str:
    """The German text of the web interface for `key`, as the locale file holds it."""
    match = re.search(rf'^  "{re.escape(key)}": ("(?:[^"\\]|\\.)*"),$', GERMAN.read_text(), re.M)
    assert match is not None, key
    found: str = json.loads(match[1])
    return found


def test_people_answer_in_the_dashboard(browser: Browser, live: LiveClient) -> None:
    scene = make_scene(live)
    _, token = start(scene.worker, "M-1")
    reported(scene.worker, token, "M-1", "start", "Starting the launch")
    reported(scene.worker, token, "T-1", "progress", "Start page drafted")
    by_option = asked(scene.worker, token, "M-1", "Launch on Monday?", OPTIONS)
    by_text = asked(scene.worker, token, "T-1", "Which headline?", OPTIONS)
    # A report after the questions does not push them aside.
    reported(scene.worker, token, "T-2", "progress", "Prices next")

    # A viewer sees the inbox, without a way to answer.
    viewer = signed_in(browser, live, scene.workspace.viewer)
    viewer.goto(f"/projects/p/{scene.project}")
    expect(viewer.get_by_test_id("inbox").get_by_test_id("question")).to_have_count(2)
    expect(viewer.get_by_test_id("answer-form")).to_have_count(0)

    page = signed_in(browser, live, scene.workspace.editor)
    page.goto(f"/projects/p/{scene.project}")
    inbox = page.get_by_test_id("inbox")
    questions = inbox.get_by_test_id("question")
    expect(questions).to_have_count(2)
    expect(questions.nth(0)).to_contain_text("Launch on Monday?")
    expect(questions.nth(0)).to_contain_text("M-1 Launch")
    expect(questions.nth(1)).to_contain_text("T-1 Write the start page")
    expect(page.locator('[data-testid="mission-row"][data-ref="M-1"]')).to_contain_text(
        "Needs input"
    )

    # A suggestion is chosen first, a note written beside it, then the answer is sent.
    first = inbox.locator(f'[data-testid="question"][data-ref="{by_option}"]')
    expect(first.get_by_test_id("answer-send")).to_have_count(0)
    first.get_by_role("button", name=OPTIONS[1]).click()
    first.get_by_test_id("answer-text").fill("Only if the prices are in.")
    first.get_by_test_id("answer-send").click()
    expect(inbox.get_by_test_id("question")).to_have_count(1)

    # The second question, now the first one open, shows its field: a text alone answers it.
    second = inbox.locator(f'[data-testid="question"][data-ref="{by_text}"]')
    expect(second.get_by_test_id("answer-send")).to_have_count(0)
    second.get_by_test_id("answer-text").fill("Launch with the short headline.")
    second.get_by_test_id("answer-send").click()
    # With no open question left, the section leaves the overview
    expect(inbox).to_have_count(0)

    # The page of the mission: each question once in its history, with its answer at it.
    page.goto(f"/projects/m/{scene.mission['id']}")
    expect(page.get_by_test_id("context-questions")).to_have_count(0)
    page.get_by_test_id("tab-history").click()
    history = page.get_by_test_id("history")
    listed = history.locator('[data-type="question"]')
    expect(listed).to_have_count(2)
    asked_first = history.locator(f'[data-type="question"]:has-text("{by_option}")')
    expect(asked_first.get_by_test_id("answer")).to_contain_text(OPTIONS[1])
    expect(asked_first.get_by_test_id("answer")).to_contain_text("Only if the prices are in.")
    expect(asked_first.get_by_test_id("pickup")).to_have_text("not picked up")
    asked_second = history.locator(f'[data-type="question"]:has-text("{by_text}")')
    expect(asked_second).to_have_attribute("data-about", "T-1")
    expect(asked_second.get_by_test_id("answer")).to_contain_text("Launch with the short headline.")
    expect(page.get_by_test_id("answer-form")).to_have_count(0)
    expect(page.get_by_test_id("context-status")).to_contain_text("Answer given")
    # The releases of T-1 and of the mission by the owner, then the work of the run; the
    # answers stand at their questions, not as entries of their own.
    expect(history.locator('[data-type="answer"]')).to_have_count(0)
    expect(page.get_by_test_id("plan-change")).to_have_text(
        ["owner released T-1 to the worker access", "owner released M-1 to the worker access"]
    )
    reports = history.locator('[data-type="report"]')
    expect(reports).to_have_count(3)
    expect(history.locator('[data-type="report"][data-about="T-2"]')).to_contain_text("Prices next")
    expect(history.locator('[data-type="report"][data-about="T-1"]')).to_contain_text(
        "Start page drafted"
    )
    expect(history).to_contain_text("Starting the launch")

    # The run reads both answers in its mission.
    context = read(scene.worker, "M-1", token).data
    assert context is not None
    answers = {q["id"]: q["answer"] for q in context["questions"]}
    assert answers[by_option]["optionText"] == OPTIONS[1]
    assert answers[by_option]["text"] == "Only if the prices are in."
    assert answers[by_text]["text"] == "Launch with the short headline."
    assert token not in page.content()

    # The page of the task: its own question only.
    page.goto(f"/projects/t/{scene.tasks['T-1']['id']}")
    expect(page.get_by_test_id("history").locator('[data-type="question"]')).to_have_count(1)
    expect(page.get_by_test_id("context-status")).to_contain_text("Answer given")


def test_the_viewer_reads_the_questions_in_german(browser: Browser, live: LiveClient) -> None:
    scene = make_scene(live)
    _, token = start(scene.worker, "T-3")
    asked(scene.worker, token, "T-3", "Which colors?", OPTIONS)
    with live.app.state.sessionmaker() as db:
        account = db.get(Account, scene.workspace.viewer.id)
        assert account is not None
        account.language = "de"
        db.commit()
    page = signed_in(browser, live, scene.workspace.viewer)
    page.goto(f"/projects/p/{scene.project}")
    inbox = page.get_by_test_id("inbox")
    expect(inbox.get_by_role("heading")).to_contain_text(german("overview.questions"))
    expect(inbox.get_by_test_id("question")).to_contain_text("Which colors?")
    expect(inbox).to_contain_text(german("questions.viewer"))
    expect(page.get_by_test_id("answer-form")).to_have_count(0)
    expect(inbox.get_by_test_id("question")).to_contain_text("T-3 Choose the colors")
    expect(page.get_by_test_id("progress-item")).to_have_count(0)


def test_an_answer_given_meanwhile_shows_instead_of_the_form(
    browser: Browser, live: LiveClient
) -> None:
    scene = make_scene(live)
    _, token = start(scene.worker, "T-3")
    ref = asked(scene.worker, token, "T-3", "Which colors?", OPTIONS)
    page = signed_in(browser, live, scene.workspace.editor)
    page.goto(f"/projects/t/{scene.tasks['T-3']['id']}")
    question = page.get_by_test_id("context-questions").get_by_test_id("question")
    expect(question.get_by_test_id("answer-form")).to_have_count(1)
    # The owner answers while the editor still has the form open.
    assert answer(scene, ref, scene.owner, option=2).status_code == 200
    question.get_by_role("button", name=OPTIONS[0]).click()
    question.get_by_test_id("answer-send").click()
    # The page loads again: the question is no longer pinned, its answer stands in the history.
    expect(page.get_by_test_id("context-questions")).to_have_count(0)
    asked_entry = page.get_by_test_id("history").locator('[data-type="question"]')
    expect(asked_entry.get_by_test_id("answer")).to_contain_text(OPTIONS[2])
    expect(page.get_by_test_id("answer-form")).to_have_count(0)
