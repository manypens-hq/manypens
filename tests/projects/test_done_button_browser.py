"""In the dashboard, the state of a task and of a mission stands on its own, and a button beside it
says what a click does: "Mark as done" for an open one, "Reopen" for a done one, in English and in
German, on a phone and on a desktop; a viewer sees the state without the button. A closed mission
takes no task and none of its tasks opens again: the page says why. Closing what still has open
tasks, active runs or open questions asks first and names them."""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, Locator, Page, expect

from projects.choices import choose, expect_value
from projects.support import LiveClient
from projects.test_access import Scene, make_scene, start
from projects.test_access_browser import signed_in
from projects.test_after_done import close
from projects.test_mission_state import set_state
from projects.test_planning import locale_text
from projects.test_reach_browser import speaks
from projects.test_reports import asked

pytestmark = pytest.mark.e2e


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    return make_scene(live)


def no_sideways_scrolling(page: Page) -> None:
    size = page.evaluate("() => [document.scrollingElement.scrollWidth, document.body.clientWidth]")
    assert size[0] <= size[1], size


def inside_the_screen(page: Page, item: Locator) -> None:
    box = item.bounding_box()
    viewport = page.viewport_size
    assert box is not None
    assert viewport is not None
    assert box["x"] >= 0, box
    assert box["x"] + box["width"] <= viewport["width"], (box, viewport)


def toggles(page: Page, language: str, prefix: str) -> None:
    """The state and the button of a task (prefix "") or a mission ("mission-"), both ways."""
    state = page.get_by_test_id(f"{prefix}state")
    button = page.get_by_test_id(f"{prefix}done-button")
    expect(state).to_have_text(locale_text(language, "tasks.stateOpen"))
    expect(state).to_have_attribute("data-state", "open")
    expect(button).to_have_text(locale_text(language, "tasks.markDone"))
    expect(button).to_have_attribute("type", "button")
    inside_the_screen(page, button)
    no_sideways_scrolling(page)
    button.click()
    expect(state).to_have_text(locale_text(language, "tasks.stateDone"))
    expect(state).to_have_attribute("data-state", "done")
    expect(button).to_have_text(locale_text(language, "tasks.reopen"))
    inside_the_screen(page, button)
    no_sideways_scrolling(page)
    button.click()
    expect(state).to_have_text(locale_text(language, "tasks.stateOpen"))
    expect(button).to_have_text(locale_text(language, "tasks.markDone"))


@pytest.mark.parametrize("width", [390, 1280])
@pytest.mark.parametrize("language", ["en", "de"])
def test_the_button_says_what_a_click_does(
    browser: Browser, live: LiveClient, scene: Scene, language: str, width: int
) -> None:
    speaks(scene, language)
    page = signed_in(browser, live, scene.owner)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"/projects/t/{scene.tasks['T-3']['id']}")
    toggles(page, language, "")
    # The state the server keeps, after a reload as well: reloaded once the server has answered (a
    # reload cancels a request still under way, and its change with it).
    with page.expect_response(lambda r: r.request.method == "PATCH" and "/tasks/" in r.url):
        page.get_by_test_id("done-button").click()
    page.reload()
    expect(page.get_by_test_id("state")).to_have_attribute("data-state", "done")

    close(scene, "T-1")
    close(scene, "T-2")
    page.goto(f"/projects/m/{scene.mission['id']}")
    toggles(page, language, "mission-")
    # The tasks of the mission have the same button.
    task = page.locator('[data-testid="mission-task"][data-ref="T-1"]')
    expect(task.get_by_test_id("state")).to_have_attribute("data-state", "done")
    # Among several, each button names its task to a screen reader.
    expect(task.get_by_test_id("done-button")).to_have_attribute(
        "aria-label", f"{locale_text(language, 'tasks.reopen')}: T-1 Write the start page"
    )
    task.get_by_test_id("done-button").click()
    expect(task.get_by_test_id("state")).to_have_attribute("data-state", "open")
    expect(task.get_by_test_id("done-button")).to_have_text(locale_text(language, "tasks.markDone"))


def test_a_viewer_sees_the_state_without_the_button(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    close(scene, "T-3")
    page = signed_in(browser, live, scene.workspace.viewer)
    page.goto(f"/projects/t/{scene.tasks['T-3']['id']}")
    expect(page.get_by_test_id("state")).to_have_text(locale_text("en", "tasks.stateDone"))
    expect(page.get_by_test_id("done-button")).to_have_count(0)
    page.goto(f"/projects/m/{scene.mission['id']}")
    expect(page.get_by_test_id("mission-state")).to_have_text(locale_text("en", "tasks.stateOpen"))
    expect(page.get_by_test_id("mission-done-button")).to_have_count(0)


@pytest.mark.parametrize("language", ["en", "de"])
def test_a_closed_mission_takes_no_task_in_the_dashboard(
    browser: Browser, live: LiveClient, scene: Scene, language: str
) -> None:
    speaks(scene, language)
    close(scene, "T-1")
    assert set_state(scene, "done").status_code == 200
    page = signed_in(browser, live, scene.owner)
    message = locale_text(language, "error.mission_closed")
    # Moving a task into it.
    page.goto(f"/projects/t/{scene.tasks['T-3']['id']}")
    choose(page.get_by_test_id("task-mission-select"), scene.mission["id"])
    expect(page.get_by_test_id("action-error")).to_have_text(message)
    page.reload()
    expect_value(page.get_by_test_id("task-mission-select"), "")
    # Opening one of its tasks again.
    page.goto(f"/projects/t/{scene.tasks['T-1']['id']}")
    page.get_by_test_id("done-button").click()
    expect(page.get_by_test_id("action-error")).to_have_text(message)
    expect(page.get_by_test_id("state")).to_have_attribute("data-state", "done")
    page.reload()
    expect(page.get_by_test_id("state")).to_have_attribute("data-state", "done")
    # On the page of the closed mission, its done task offers no button to open it again; its open
    # task can still be marked as done.
    page.goto(f"/projects/m/{scene.mission['id']}")
    done = page.locator('[data-testid="mission-task"][data-ref="T-1"]')
    still_open = page.locator('[data-testid="mission-task"][data-ref="T-2"]')
    expect(done.get_by_test_id("state")).to_have_attribute("data-state", "done")
    expect(done.get_by_test_id("done-button")).to_have_count(0)
    expect(still_open.get_by_test_id("done-button")).to_have_text(
        locale_text(language, "tasks.markDone")
    )


@pytest.mark.parametrize("language", ["en", "de"])
def test_closing_with_work_left_asks_first_and_names_it(
    browser: Browser, live: LiveClient, scene: Scene, language: str
) -> None:
    speaks(scene, language)
    _, token = start(scene.worker, "M-1")
    asked(scene.worker, token, "M-1", "Which colors?", ["Blue", "Green"])
    start(scene.worker, "T-1")
    page = signed_in(browser, live, scene.owner)
    page.goto(f"/projects/m/{scene.mission['id']}")
    state = page.get_by_test_id("mission-state")
    # A task of the mission names the run in it that closing it ends.
    row = page.locator('[data-testid="mission-task"][data-ref="T-1"]')
    row.get_by_test_id("done-button").click()
    dialog = page.get_by_test_id("close-confirm")
    expect(dialog.get_by_test_id("close-left").locator("li")).to_have_text(
        [locale_text(language, "tasks.leftRun").replace("{count}", "1")]
    )
    dialog.get_by_role("button", name=locale_text(language, "form.cancel")).click()
    expect(row.get_by_test_id("state")).to_have_attribute("data-state", "open")
    page.get_by_test_id("mission-done-button").click()
    expect(dialog).to_be_visible()
    lines = dialog.get_by_test_id("close-left").locator("li")
    expect(lines).to_have_text(
        [
            locale_text(language, "tasks.leftTasks").replace("{count}", "2"),
            locale_text(language, "tasks.leftRun").replace("{count}", "1"),
            locale_text(language, "tasks.leftQuestion").replace("{count}", "1"),
        ]
    )
    # Cancel leaves the mission open.
    dialog.get_by_role("button", name=locale_text(language, "form.cancel")).click()
    expect(dialog).to_have_count(0)
    expect(state).to_have_attribute("data-state", "open")
    # Confirmed, it closes.
    page.get_by_test_id("mission-done-button").click()
    dialog.get_by_role("button", name=locale_text(language, "tasks.markDone")).click()
    expect(dialog).to_have_count(0)
    expect(state).to_have_attribute("data-state", "done")
    # Opened again, nothing to ask about on the way back; a task without open work closes at once.
    page.get_by_test_id("mission-done-button").click()
    expect(state).to_have_attribute("data-state", "open")
    page.goto(f"/projects/t/{scene.tasks['T-3']['id']}")
    page.get_by_test_id("done-button").click()
    expect(page.get_by_test_id("close-confirm")).to_have_count(0)
    expect(page.get_by_test_id("state")).to_have_attribute("data-state", "done")
