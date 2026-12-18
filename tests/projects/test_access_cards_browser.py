"""The access page shows each access as a card with its switches, and asks in a dialog of the page,
never in a window of the browser, before anything ends: an access, a single release, the releases
without a run, or a run. Cancel keeps everything as it was. On a phone every control takes a
finger."""

from __future__ import annotations

from datetime import timedelta

import pytest
from playwright.sync_api import Browser, Page, expect
from sqlalchemy import select

from manypens.projects.models import Release
from projects.choices import expect_options
from projects.support import LiveClient
from projects.test_access import Scene, make_scene, start
from projects.test_access_browser import signed_in

pytestmark = pytest.mark.e2e


def no_window_dialogs(page: Page) -> list[str]:
    """The windows of the browser the page opens (alert, confirm): none is expected."""
    opened: list[str] = []

    def dismiss(dialog: object) -> None:
        opened.append(getattr(dialog, "message", ""))
        dialog.dismiss()  # type: ignore[attr-defined]

    page.on("dialog", dismiss)
    return opened


def t3_active(scene: Scene) -> bool:
    """Whether T-3 is still released to the worker access."""
    return any(r["active"] for r in scene.overview()["releases"] if r["context"]["ref"] == "T-3")


def test_revoking_a_single_release_asks_first(browser: Browser, live: LiveClient) -> None:
    scene = make_scene(live)
    page = signed_in(browser, live, scene.owner)
    opened = no_window_dialogs(page)
    page.goto(f"/projects/p/{scene.project}/access")
    row = page.get_by_test_id("release-row").filter(has_text="T-3")
    expect(row.get_by_test_id("revoke-release")).to_be_visible()

    # Cancel keeps the release.
    row.get_by_test_id("revoke-release").click()
    dialog = page.get_by_test_id("revoke-release-dialog")
    expect(dialog).to_contain_text("Revoke the release of T-3?")
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_have_count(0)
    expect(row.get_by_test_id("revoke-release")).to_be_visible()
    assert t3_active(scene)

    # Confirmed, it ends.
    row.get_by_test_id("revoke-release").click()
    dialog.get_by_role("button", name="Revoke").click()
    expect(dialog).to_have_count(0)
    expect(row.get_by_test_id("release-state")).to_have_text("ended")
    assert not t3_active(scene)
    assert opened == []


def test_revoking_an_access_and_ending_a_run_ask_in_the_page(
    browser: Browser, live: LiveClient
) -> None:
    scene = make_scene(live)
    run_id, _ = start(scene.worker, "T-1")
    page = signed_in(browser, live, scene.owner)
    opened = no_window_dialogs(page)
    page.goto(f"/projects/p/{scene.project}/access")

    run = page.locator(f'[data-testid="run"][data-run="{run_id}"]')
    run.get_by_test_id("end-run").click()
    ending = page.get_by_test_id("end-run-dialog")
    expect(ending).to_contain_text("End the run in T-1?")
    ending.get_by_role("button", name="Cancel").click()
    expect(run.get_by_test_id("run-state")).to_have_text("active")

    card = page.locator(f'[data-testid="access-row"][data-access="{scene.worker_access}"]')
    card.get_by_test_id("revoke-access").click()
    revoking = page.get_by_test_id("revoke-access-dialog")
    expect(revoking).to_contain_text("Its releases and runs end at once.")
    revoking.get_by_role("button", name="Cancel").click()
    expect(card.get_by_test_id("revoke-access")).to_be_visible()
    expect(run.get_by_test_id("run-state")).to_have_text("active")

    card.get_by_test_id("revoke-access").click()
    revoking.get_by_role("button", name="Revoke").click()
    expect(card.get_by_test_id("access-revoked")).to_contain_text("revoked")
    expect(card.get_by_test_id("revoke-access")).to_have_count(0)
    expect(run.get_by_test_id("run-state")).to_have_text("ended")
    assert opened == []


def test_cleaning_up_releases_asks_first(browser: Browser, live: LiveClient) -> None:
    scene = make_scene(live)
    page = signed_in(browser, live, scene.owner)
    opened = no_window_dialogs(page)
    page.goto(f"/projects/p/{scene.project}/access")
    # Released just now: nothing to clean up, and the page says so.
    expect(page.get_by_test_id("clean-up-open")).to_have_count(0)
    expect(page.get_by_test_id("clean-up-none")).to_have_text(
        "No release has been without a run for 7 days."
    )
    with live.app.state.sessionmaker() as db:
        for release in db.scalars(select(Release)):
            release.created_at -= timedelta(days=8)
        db.commit()
    page.reload()
    page.get_by_test_id("clean-up-open").click()
    dialog = page.get_by_test_id("clean-up-dialog")
    expect(dialog).to_contain_text("T-1")
    dialog.get_by_role("button", name="Cancel").click()
    expect(page.get_by_test_id("revoke-release")).to_have_count(3)
    page.get_by_test_id("clean-up-open").click()
    dialog.get_by_role("button", name="Revoke these 3 releases").click()
    expect(page.get_by_test_id("revoke-release")).to_have_count(0)
    assert opened == []


def test_the_manager_card_has_switches_and_the_worker_card_its_hint(
    browser: Browser, live: LiveClient
) -> None:
    scene = make_scene(live)
    page = signed_in(browser, live, scene.owner)
    page.goto(f"/projects/p/{scene.project}/access")
    manager = page.locator(f'[data-testid="access-row"][data-access="{scene.manager_access}"]')
    worker = page.locator(f'[data-testid="access-row"][data-access="{scene.worker_access}"]')
    expect(manager.get_by_role("switch")).to_have_count(3)
    # Each switch is named by its title alone and described by its sentence.
    expect(manager.get_by_role("switch", name="May plan", exact=True)).to_have_count(1)
    expect(manager.get_by_test_id("may-answer")).to_have_accessible_description(
        "Questions of runs go to the main session first while it is active;"
        " it answers them or hands them on to people."
    )
    expect(worker.get_by_role("switch")).to_have_count(0)
    expect(worker).to_contain_text("Each run enters only the one context it was released for.")
    # The whole row is the label of its switch.
    manager.get_by_text("May plan", exact=True).click()
    expect(manager.get_by_test_id("may-plan")).to_be_checked()
    page.reload()
    expect(manager.get_by_test_id("may-plan")).to_be_checked()
    # The way to the keys of the workspace.
    expect(page.get_by_test_id("access-keys-link")).to_have_attribute(
        "href", f"/w/{scene.workspace.id}/keys"
    )


def test_on_a_phone_every_control_of_the_access_takes_a_finger(
    browser: Browser, live: LiveClient
) -> None:
    scene = make_scene(live)
    start(scene.worker, "T-1")
    page = signed_in(browser, live, scene.owner)
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"/projects/p/{scene.project}/access")
    expect(page.get_by_test_id("run")).to_have_count(1)
    controls = page.locator(
        ".projects-access button:visible, .projects-access .projects-switch-row,"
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


def test_on_a_phone_the_fields_of_the_access_dialogs_take_a_finger(
    browser: Browser, live: LiveClient
) -> None:
    scene = make_scene(live)
    # An agent not yet in the project, so that the dialog to admit one lists it.
    made = scene.owner.post(
        f"/api/workspaces/{scene.workspace.id}/agents",
        {"handle": "reviewer", "name": "Reviewer", "role": "editor"},
    )
    assert made.status_code == 201, made.text
    page = signed_in(browser, live, scene.owner)
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"/projects/p/{scene.project}/access")
    for opener, dialog in (("bind-open", "bind-form"), ("release-open", "release-form")):
        page.get_by_test_id(opener).click()
        fields = page.get_by_test_id(dialog).locator("input, button")
        assert fields.count() >= 4
        low = [
            (fields.nth(i).get_attribute("data-testid") or fields.nth(i).inner_text(), box)
            for i in range(fields.count())
            if (box := fields.nth(i).bounding_box()) and box["height"] < 43.5
        ]
        assert low == [], low
        page.keyboard.press("Escape")
        expect(page.get_by_test_id(dialog)).to_have_count(0)


def test_the_worker_agent_is_named_by_its_name_in_the_start_prompt(
    browser: Browser, live: LiveClient
) -> None:
    scene = make_scene(live)
    page = signed_in(browser, live, scene.owner)
    page.goto(f"/projects/t/{scene.tasks['T-3']['id']}")
    # Named after its agent, as on the page Agents and in the dialog of a release.
    expect_options(page.get_by_test_id("prompt-access"), ["Coding agent (worker)"])
    page.get_by_test_id("copy-prompt").click()
    expect(page.get_by_test_id("prompt-note")).to_contain_text("released to Coding agent.")
