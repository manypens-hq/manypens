"""In the dashboard, a person closes a mission whose tasks are all done and opens it again, writes
notes for the worker that the copied start prompt carries as the main session's prompt does, and
sees the runs that reported done and stopped polling, in English and in German."""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, expect

from manypens.core.models import Account
from manypens.projects import pickup
from projects.support import LiveClient
from projects.test_access import Scene, make_scene, start
from projects.test_access_browser import signed_in
from projects.test_after_done import close
from projects.test_pickup import rewind
from projects.test_planning import let_plan, locale_text, planned
from projects.test_reports import reported

pytestmark = pytest.mark.e2e


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    return make_scene(live)


def speaks(scene: Scene, language: str) -> None:
    """The owner of the scene reads the dashboard in `language`."""
    with scene.client.app.state.sessionmaker() as db:
        account = db.get(Account, scene.owner.id)
        assert account is not None
        account.language = language
        db.commit()


@pytest.mark.parametrize("language", ["en", "de"])
def test_a_person_closes_a_finished_mission_and_opens_it_again(
    browser: Browser, live: LiveClient, scene: Scene, language: str
) -> None:
    speaks(scene, language)
    page = signed_in(browser, live, scene.owner)
    page.goto(f"/projects/m/{scene.mission['id']}")
    expect(page.get_by_test_id("mission-state")).to_have_attribute("data-state", "open")
    expect(page.get_by_test_id("ready-to-close")).to_have_count(0)
    close(scene, "T-1")
    close(scene, "T-2")
    page.reload()
    # Every task is done: the page asks to close the mission.
    expect(page.get_by_test_id("ready-to-close")).to_have_text(
        locale_text(language, "missions.readyToClose")
    )
    page.goto(f"/projects/p/{scene.project}")
    row = page.locator('[data-testid="mission-row"][data-ref="M-1"]')
    expect(row.get_by_test_id("mission-ready")).to_be_visible()

    page.goto(f"/projects/m/{scene.mission['id']}")
    page.get_by_test_id("mission-done-button").click()
    expect(page.get_by_test_id("ready-to-close")).to_have_count(0)
    expect(page.get_by_test_id("mission-state")).to_have_attribute("data-state", "done")
    # The project page hides it, the filter shows it again, marked as closed.
    page.goto(f"/projects/p/{scene.project}")
    expect(row).to_have_count(0)
    page.get_by_test_id("show-done-missions").click()
    expect(row.get_by_test_id("mission-closed")).to_have_text(
        locale_text(language, "missions.closed")
    )
    # Opened again: listed by default, and the hint comes back.
    page.goto(f"/projects/m/{scene.mission['id']}")
    page.get_by_test_id("mission-done-button").click()
    expect(page.get_by_test_id("ready-to-close")).to_be_visible()
    page.goto(f"/projects/p/{scene.project}")
    expect(row).to_have_count(1)
    expect(row.get_by_test_id("mission-closed")).to_have_count(0)


def test_notes_for_the_worker_travel_with_the_copied_start_prompt(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    let_plan(scene)
    page = signed_in(browser, live, scene.owner)
    page.goto(f"/projects/m/{scene.mission['id']}")
    page.get_by_test_id("tab-notes").click()
    notes = page.get_by_test_id("worker-notes")
    expect(notes).to_contain_text(locale_text("en", "notes.none"))
    notes.get_by_test_id("worker-notes-edit").click()
    page.get_by_test_id("worker-notes-field").fill("Run the browser tests too.\nNo new packages.")
    page.get_by_test_id("worker-notes-dialog-submit").click()
    expect(notes.get_by_test_id("worker-notes-text")).to_have_text(
        "Run the browser tests too.\nNo new packages."
    )
    # A run token is refused, and the saved notes stay.
    _, token = start(scene.worker, "M-1")
    notes.get_by_test_id("worker-notes-edit").click()
    page.get_by_test_id("worker-notes-field").fill(f"Use {token}")
    page.get_by_test_id("worker-notes-dialog-submit").click()
    expect(page.get_by_test_id("form-error")).to_have_text(
        locale_text("en", "error.text_holds_secret")
    )
    page.reload()
    page.get_by_test_id("tab-notes").click()
    expect(notes.get_by_test_id("worker-notes-text")).to_have_text(
        "Run the browser tests too.\nNo new packages."
    )

    page.get_by_test_id("copy-prompt").click()
    shown = page.get_by_test_id("prompt-text")
    expect(shown).to_contain_text("**Assignment \u2013 M-1: Launch**")
    copied = page.evaluate("navigator.clipboard.readText()")
    assert copied == shown.inner_text()
    assert copied.endswith(
        locale_text("en", "prompt.notes") + "\nRun the browser tests too.\nNo new packages."
    )
    assert "- T-1 Write the start page" in copied
    # The very text the main session gets for the same context.
    given = planned(scene.manager, "projects_start_prompt", {"context": "M-1"})
    assert given["prompt"] == copied
    assert token not in copied


@pytest.mark.parametrize("language", ["en", "de"])
def test_the_project_page_shows_runs_that_stopped_polling_after_done(
    browser: Browser, live: LiveClient, scene: Scene, language: str
) -> None:
    speaks(scene, language)
    run_id, token = start(scene.worker, "T-3")
    reported(scene.worker, token, "T-3", "done", "Merged")
    page = signed_in(browser, live, scene.owner)
    page.goto(f"/projects/p/{scene.project}")
    item = page.locator('[data-testid="check-item"][data-ref="T-3"]')
    expect(item.get_by_test_id("check-detail")).not_to_contain_text(
        locale_text(language, "overview.reportedSilent").split("{name}")[1].strip()
    )
    expect(page.get_by_test_id("silent-runs")).to_have_count(0)
    rewind(scene, run_id, last_seen=pickup.DONE_SILENT_AFTER.total_seconds())
    page.reload()
    # The run is named at its task in "Check and close", not in a list of its own.
    expect(item.get_by_test_id("check-detail")).to_contain_text(
        locale_text(language, "overview.reportedSilent").split("{name}")[1].strip()
    )
    expect(page.get_by_test_id("silent-runs")).to_have_count(0)
    # On the page of its task, the run is marked as reported done too.
    page.goto(f"/projects/t/{scene.tasks['T-3']['id']}")
    expect(page.get_by_test_id("context-runs").get_by_test_id("run-done")).to_be_visible()
    # And still as active: it has not ended.
    state = page.get_by_test_id("context-runs").get_by_test_id("run-state")
    expect(state).to_be_visible()
    expect(state).to_have_text(locale_text(language, "access.runActive"))
