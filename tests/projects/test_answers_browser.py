"""An owner lets the manager access of the main session answer with the switch "May answer" on the
page Agents. A question of a run then waits for the main session in a section of its own, where a
person may answer it too; one the main session hands on moves up to "Needs input" with the reason it
gave, and every answer names who gave it: a person, or the main session. A question in Markdown
shows as its goal does: rendered, on the overview, on its page and in the thread."""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, expect

from manypens.core.models import Account
from projects.support import LiveClient
from projects.test_access import make_scene, start
from projects.test_access_browser import signed_in
from projects.test_reports import OPTIONS, asked, task_page
from projects.test_reports_browser import german

pytestmark = pytest.mark.e2e


def test_questions_go_to_the_main_session_and_on_to_people(
    browser: Browser, live: LiveClient
) -> None:
    scene = make_scene(live)
    # Without the switch the main session may look, but not answer.
    quiet = scene.manager.call("projects_inbox", {}).data
    assert quiet is not None
    assert quiet["answering"]["allowed"] is False

    page = signed_in(browser, live, scene.owner)
    page.goto(f"/projects/p/{scene.project}/access")
    manager = page.locator(f'[data-testid="access-row"][data-access="{scene.manager_access}"]')
    worker = page.locator(f'[data-testid="access-row"][data-access="{scene.worker_access}"]')
    # The switch is there for the manager access only, and off.
    expect(worker.get_by_test_id("may-answer")).to_have_count(0)
    switch = manager.get_by_test_id("may-answer")
    expect(switch).not_to_be_checked()
    expect(manager).to_contain_text("May answer")
    switch.click()
    expect(switch).to_be_checked()
    page.reload()
    expect(manager.get_by_test_id("may-answer")).to_be_checked()

    # The main session listens; from then on questions go to it first.
    assert scene.manager.call("projects_inbox", {}).data is not None
    page.reload()
    expect(manager.get_by_test_id("answer-seen")).to_be_visible()
    _, token = start(scene.worker, "T-1")
    handed_on = asked(scene.worker, token, "T-1", "Which budget?", OPTIONS)
    answered = asked(scene.worker, token, "T-1", "Which headline?", OPTIONS)

    page.goto(f"/projects/p/{scene.project}")
    # The task runs without people: it is on the right, with its questions at the main session.
    running = page.locator('[data-testid="progress-item"][data-ref="T-1"]')
    expect(running).to_have_attribute("data-status", "with_manager")
    expect(running.get_by_test_id("progress-question")).to_have_count(2)
    expect(running.get_by_test_id("progress-question").first).to_contain_text(
        "is with the main session until"
    )
    expect(page.get_by_test_id("inbox").get_by_test_id("question")).to_have_count(0)
    # People may answer them too.
    running.get_by_test_id("answer-yourself").click()
    waiting = running.get_by_test_id("with-manager-questions").get_by_test_id("question")
    expect(waiting).to_have_count(2)
    expect(waiting.first.get_by_test_id("question-with-manager")).to_contain_text(
        "with the main session until"
    )

    note = "A budget is for people to decide."
    escalated = scene.manager.call("projects_escalate", {"question": handed_on, "reason": note})
    assert escalated.data is not None, escalated.text
    given = scene.manager.call("projects_answer", {"question": answered, "option": 1})
    assert given.data is not None, given.text

    page.reload()
    expect(page.get_by_test_id("progress-item")).to_have_count(0)
    needed = page.get_by_test_id("inbox").get_by_test_id("question")
    expect(needed).to_have_count(1)
    expect(needed.get_by_test_id("question-escalation")).to_have_text(
        f"handed on by main session (Main session): {note}"
    )
    expect(needed).to_have_attribute("data-ref", handed_on)
    # A person answers what the main session handed on.
    needed.get_by_test_id("answer-text").fill("Keep it under the last one.")
    needed.get_by_test_id("answer-send").click()
    expect(page.get_by_test_id("inbox").get_by_test_id("question")).to_have_count(0)

    # The thread of the task shows each answer at its question with who gave it, and the hand-over
    # with its reason.
    page.goto(f"/projects/t/{scene.tasks['T-1']['id']}")
    expect(page.get_by_test_id("context-questions")).to_have_count(0)
    questions = page.get_by_test_id("history").locator('[data-type="question"]')
    for ref, by in {handed_on: "owner, ", answered: "main session (Main session), "}.items():
        question = questions.filter(has_text=f"question {ref}")
        expect(question.get_by_test_id("answer")).to_contain_text(by)
    expect(page.get_by_test_id("history").locator('[data-type="answer"]')).to_have_count(0)
    escalation = page.get_by_test_id("history-entry").filter(has=page.get_by_test_id("escalation"))
    expect(escalation).to_have_count(1)
    expect(escalation).to_contain_text(f"question {handed_on}")
    expect(escalation.get_by_test_id("escalation")).to_have_text(
        f"handed on by main session (Main session): {note}"
    )

    # In German, as the owner may read it.
    with live.app.state.sessionmaker() as db:
        account = db.get(Account, scene.owner.id)
        assert account is not None
        account.language = "de"
        db.commit()
    _, token = start(scene.worker, "T-3")
    asked(scene.worker, token, "T-3", "Which colors?", OPTIONS)
    page.goto(f"/projects/p/{scene.project}")
    running = page.locator('[data-testid="progress-item"][data-ref="T-3"]')
    expect(running.get_by_test_id("progress-question")).to_contain_text(
        german("overview.withManagerUntil").split("{time}")[0].replace("{ref} ", "")
    )
    expect(running.get_by_test_id("answer-yourself")).to_have_text(
        german("overview.answerYourself")
    )
    page.goto(f"/projects/p/{scene.project}/access")
    expect(manager).to_contain_text(german("access.mayAnswer"))
    assert scene.manager.key not in page.content()


def test_an_answer_that_comes_second_says_who_was_first_and_keeps_the_text(
    browser: Browser, live: LiveClient
) -> None:
    scene = make_scene(live)
    _, token = start(scene.worker, "T-1")
    ref = asked(scene.worker, token, "T-1", "Logo left or centered?", OPTIONS)
    [question] = [q for q in task_page(scene, "T-1")["questions"] if q["ref"] == ref]
    page = signed_in(browser, live, scene.workspace.editor)
    page.goto(f"/projects/p/{scene.project}")
    card = page.get_by_test_id("inbox").locator(f'[data-testid="question"][data-ref="{ref}"]')
    expect(card).to_be_visible()
    # The owner answers in another browser while this page still shows the question.
    first = scene.owner.post(f"/api/projects/questions/{question['id']}/answer", {"option": 0})
    assert first.status_code == 200, first.text
    card.get_by_test_id("answer-option").nth(1).click()
    card.get_by_test_id("answer-text").fill("Centered, as in the style guide.")
    card.get_by_test_id("answer-send").click()
    late = page.get_by_test_id("late-answer")
    expect(late).to_have_attribute("data-ref", ref)
    expect(late).to_contain_text(f"{ref} was answered already, by owner: {OPTIONS[0]}.")
    expect(late).to_contain_text("Your answer was not sent.")
    expect(late.get_by_test_id("late-answer-mine")).to_have_value(
        f"{OPTIONS[1]} \u2013 Centered, as in the style guide."
    )
    # The notice stays after the page loaded the question as answered, until it is closed.
    expect(card).to_have_count(0)
    late.get_by_test_id("late-answer-close").click()
    expect(page.get_by_test_id("late-answer")).to_have_count(0)
    # Only the first answer counts.
    [after] = [q for q in task_page(scene, "T-1")["questions"] if q["ref"] == ref]
    assert after["answer"]["option"] == 0


def test_a_question_in_markdown_is_rendered_as_goals_are(
    browser: Browser, live: LiveClient
) -> None:
    scene = make_scene(live)
    _, token = start(scene.worker, "T-1")
    asked(scene.worker, token, "T-1", "Should the navigation stay **fixed** at the top?", OPTIONS)
    page = signed_in(browser, live, scene.owner)
    for path in (f"/projects/p/{scene.project}", f"/projects/t/{scene.tasks['T-1']['id']}"):
        page.goto(path)
        question = page.get_by_test_id("question-text").first
        expect(question).to_have_text("Should the navigation stay fixed at the top?")
        expect(question.locator("strong")).to_have_text("fixed")
    # Answered, the question stays in the thread, rendered too.
    page.get_by_test_id("answer-option").first.click()
    page.get_by_test_id("answer-send").click()
    entry = page.locator('[data-testid="history-entry"][data-type="question"]')
    expect(entry.locator(".projects-history-markdown strong")).to_have_text("fixed")
    expect(entry).not_to_contain_text("**")
