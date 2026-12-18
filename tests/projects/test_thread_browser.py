"""The page of a task or a mission reads as one history: the open questions are pinned above it
and answered in two steps (choose a suggestion or write, then send); an answered question stands
in the history with its answer. Viewers read everything without a button, and on a phone every
control is large enough for a finger."""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, expect

from projects.support import LiveClient
from projects.test_access import make_scene, start
from projects.test_access_browser import signed_in
from projects.test_reports import OPTIONS, asked

pytestmark = pytest.mark.e2e


def test_an_answer_is_chosen_first_and_then_sent(browser: Browser, live: LiveClient) -> None:
    scene = make_scene(live)
    _, token = start(scene.worker, "T-3")
    first = asked(scene.worker, token, "T-3", "Which colors?", OPTIONS)
    second = asked(scene.worker, token, "T-3", "Which font?", OPTIONS)
    page = signed_in(browser, live, scene.workspace.editor)
    page.goto(f"/projects/t/{scene.tasks['T-3']['id']}")
    pinned = page.get_by_test_id("context-questions").get_by_test_id("question")
    expect(pinned).to_have_count(2)
    card = pinned.filter(has_text="Which colors?")

    # No send button before a choice; a choice is marked and can be taken back.
    expect(card.get_by_test_id("answer-send")).to_have_count(0)
    option = card.get_by_role("button", name=OPTIONS[1])
    option.click()
    expect(option).to_have_attribute("aria-pressed", "true")
    expect(card.get_by_test_id("answer-send")).to_be_visible()
    option.click()
    expect(option).to_have_attribute("aria-pressed", "false")
    expect(card.get_by_test_id("answer-send")).to_have_count(0)

    # Choosing does not send: nothing is answered until the button.
    option.click()
    expect(pinned).to_have_count(2)
    card.get_by_test_id("answer-send").click()
    expect(pinned).to_have_count(1)
    answered = page.get_by_test_id("history").locator(f'[data-type="question"]:has-text("{first}")')
    expect(answered.get_by_test_id("answer")).to_contain_text(OPTIONS[1])
    expect(answered.get_by_test_id("answer")).to_contain_text("editor, ")
    # The answer stands at its question, not as an entry of its own.
    expect(page.get_by_test_id("history").locator('[data-type="answer"]')).to_have_count(0)

    # The next question: words alone are an answer too, sent with Ctrl+Enter.
    card = pinned.filter(has_text="Which font?")
    field = card.get_by_test_id("answer-text")
    field.fill("The one of the brand.")
    expect(card.get_by_test_id("answer-send")).to_be_visible()
    field.press("Control+Enter")
    expect(pinned).to_have_count(0)
    answered = page.get_by_test_id("history").locator(
        f'[data-type="question"]:has-text("{second}")'
    )
    expect(answered.get_by_test_id("answer")).to_contain_text("The one of the brand.")


def test_only_the_first_open_question_shows_its_note_field(
    browser: Browser, live: LiveClient
) -> None:
    scene = make_scene(live)
    _, token = start(scene.worker, "T-3")
    asked(scene.worker, token, "T-3", "Which colors?", OPTIONS)
    asked(scene.worker, token, "T-3", "Which font?", OPTIONS)
    page = signed_in(browser, live, scene.workspace.editor)
    page.goto(f"/projects/t/{scene.tasks['T-3']['id']}")
    pinned = page.get_by_test_id("context-questions").get_by_test_id("question")
    later = pinned.filter(has_text="Which font?")
    expect(pinned.filter(has_text="Which colors?").get_by_test_id("answer-text")).to_be_visible()
    expect(later.get_by_test_id("answer-text")).to_have_count(0)
    later.get_by_test_id("answer-own-words").click()
    expect(later.get_by_test_id("answer-text")).to_be_focused()


def test_a_pinned_question_leads_to_its_place_in_the_history(
    browser: Browser, live: LiveClient
) -> None:
    scene = make_scene(live)
    _, token = start(scene.worker, "T-3")
    ref = asked(scene.worker, token, "T-3", "Which colors?", OPTIONS)
    page = signed_in(browser, live, scene.workspace.editor)
    page.goto(f"/projects/t/{scene.tasks['T-3']['id']}")
    page.get_by_test_id("tab-description").click()
    expect(page.get_by_test_id("history")).to_have_count(0)
    page.get_by_test_id("context-questions").get_by_test_id("show-in-history").click()
    expect(page.get_by_test_id("tab-history")).to_have_attribute("aria-selected", "true")
    entry = page.get_by_test_id("history").locator('[data-type="question"]')
    expect(entry).to_contain_text(ref)
    expect(entry).to_be_focused()


def test_the_views_of_a_task_follow_the_arrow_keys(browser: Browser, live: LiveClient) -> None:
    scene = make_scene(live)
    page = signed_in(browser, live, scene.workspace.editor)
    page.goto(f"/projects/t/{scene.tasks['T-3']['id']}")
    page.get_by_test_id("tab-history").focus()
    page.keyboard.press("ArrowRight")
    expect(page.get_by_test_id("tab-description")).to_be_focused()
    expect(page.get_by_test_id("tab-description")).to_have_attribute("aria-selected", "true")
    page.keyboard.press("End")
    expect(page.get_by_test_id("tab-notes")).to_have_attribute("aria-selected", "true")
    page.keyboard.press("Home")
    expect(page.get_by_test_id("tab-history")).to_have_attribute("aria-selected", "true")


def test_a_viewer_reads_the_task_without_a_button(browser: Browser, live: LiveClient) -> None:
    scene = make_scene(live)
    _, token = start(scene.worker, "T-3")
    asked(scene.worker, token, "T-3", "Which colors?", OPTIONS)
    page = signed_in(browser, live, scene.workspace.viewer)
    for path in (f"/projects/t/{scene.tasks['T-3']['id']}", f"/projects/m/{scene.mission['id']}"):
        page.goto(path)
        expect(page.get_by_test_id("details")).to_be_visible()
        for control in (
            "answer-option",
            "answer-send",
            "answer-own-words",
            "message-form",
            "edit-task-open",
            "edit-mission-open",
            "done-button",
            "mission-done-button",
            "task-menu",
            "mission-task-menu",
            "copy-prompt",
        ):
            expect(page.get_by_test_id(control)).to_have_count(0)
    page.goto(f"/projects/t/{scene.tasks['T-3']['id']}")
    question = page.get_by_test_id("context-questions").get_by_test_id("question")
    for option in OPTIONS:
        expect(question).to_contain_text(option)
    page.get_by_test_id("tab-notes").click()
    expect(page.get_by_test_id("worker-notes-edit")).to_have_count(0)


def test_on_a_phone_every_control_of_a_task_takes_a_finger(
    browser: Browser, live: LiveClient
) -> None:
    scene = make_scene(live)
    _, token = start(scene.worker, "T-3")
    asked(scene.worker, token, "T-3", "Which colors?", OPTIONS)
    page = signed_in(browser, live, scene.workspace.owner)
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"/projects/t/{scene.tasks['T-3']['id']}")
    page.get_by_test_id("context-questions").get_by_role("button", name=OPTIONS[0]).click()
    expect(page.get_by_test_id("answer-send")).to_be_visible()
    controls = page.locator(
        '.projects-context button:visible, .projects-context [role="tab"]:visible,'
        ' [data-testid="back"]'
    )
    assert controls.count() > 8
    small = [
        (controls.nth(i).get_attribute("data-testid") or controls.nth(i).inner_text(), box)
        for i in range(controls.count())
        if (box := controls.nth(i).bounding_box()) and (box["height"] < 43.5 or box["width"] < 43.5)
    ]
    assert small == [], small
    assert page.evaluate("document.documentElement.scrollWidth <= document.body.clientWidth")


def test_on_a_phone_every_control_of_a_mission_takes_a_finger(
    browser: Browser, live: LiveClient
) -> None:
    scene = make_scene(live)
    _, token = start(scene.worker, "M-1")
    asked(scene.worker, token, "M-1", "Launch on Monday?", OPTIONS)
    page = signed_in(browser, live, scene.workspace.owner)
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"/projects/m/{scene.mission['id']}")
    expect(page.get_by_test_id("mission-tasks")).to_be_visible()
    controls = page.locator(
        '.projects-context button:visible, .projects-context [role="tab"]:visible,'
        ' [data-testid="back"]'
    )
    assert controls.count() > 8
    small = [
        (controls.nth(i).get_attribute("data-testid") or controls.nth(i).inner_text(), box)
        for i in range(controls.count())
        if (box := controls.nth(i).bounding_box()) and (box["height"] < 43.5 or box["width"] < 43.5)
    ]
    assert small == [], small
    assert page.evaluate("document.documentElement.scrollWidth <= document.body.clientWidth")


def test_an_editor_changes_a_task_and_a_mission_in_a_dialog(
    browser: Browser, live: LiveClient
) -> None:
    scene = make_scene(live)
    page = signed_in(browser, live, scene.workspace.editor)
    for path, name in (
        (f"/projects/t/{scene.tasks['T-3']['id']}", "edit-task"),
        (f"/projects/m/{scene.mission['id']}", "edit-mission"),
    ):
        page.goto(path)
        page.get_by_test_id(f"{name}-open").click()
        dialog = page.get_by_test_id(name)
        title = dialog.get_by_test_id(f"{name}-title")
        # The title keeps to the length the server allows; an empty one cannot be sent.
        expect(title).to_have_attribute("maxlength", "200")
        title.fill("")
        expect(dialog.get_by_test_id(f"{name}-submit")).to_be_disabled()
        title.fill("  Pick the colors of the brand  ")
        dialog.get_by_test_id(f"{name}-text").fill("Two colors at most.")
        dialog.get_by_test_id(f"{name}-submit").click()
        # The dialog closes once the change is saved, and the page shows it.
        expect(page.get_by_test_id(name)).to_have_count(0)
        expect(page.get_by_role("heading", level=1)).to_contain_text("Pick the colors of the brand")
        page.reload()
        expect(page.get_by_role("heading", level=1)).to_contain_text("Pick the colors of the brand")
