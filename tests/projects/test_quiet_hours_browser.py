"""The quiet hours of a workspace open from the menu of its project list: owners change the start,
the end and the time zone; editors and viewers read what holds and whether it is the default of the
server, without a way to change it."""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, Page, expect

from manypens.core.models import Account
from manypens.projects.models import WorkspaceSettings
from projects.support import LiveClient
from projects.test_access import Scene, make_scene
from projects.test_access_browser import signed_in
from projects.test_reports_browser import german

pytestmark = pytest.mark.e2e


def open_quiet_hours(page: Page, scene: Scene) -> None:
    page.goto(f"/projects/w/{scene.workspace.id}")
    page.get_by_test_id("workspace-menu").click()
    page.get_by_test_id("workspace-menu-quiet-hours").click()
    expect(page.get_by_test_id("quiet-hours")).to_be_visible()


def quiet_hours(scene: Scene) -> dict[str, object]:
    response = scene.owner.get(f"/api/projects/workspaces/{scene.workspace.id}/quiet-hours")
    assert response.status_code == 200, response.text
    found: dict[str, object] = response.json()
    return found


def test_an_owner_sets_the_quiet_hours(browser: Browser, live: LiveClient) -> None:
    scene = make_scene(live)
    page = signed_in(browser, live, scene.owner)
    open_quiet_hours(page, scene)
    dialog = page.get_by_test_id("quiet-hours")
    expect(dialog.get_by_test_id("quiet-window")).to_contain_text("23:00 to 07:00")
    expect(dialog.get_by_test_id("quiet-origin")).to_have_attribute("data-default", "true")
    expect(dialog.get_by_test_id("quiet-start")).to_have_value("23:00")

    dialog.get_by_test_id("quiet-start").fill("22:30")
    dialog.get_by_test_id("quiet-end").fill("06:15")
    dialog.get_by_test_id("quiet-timezone").fill("Europe/Berlin")
    dialog.get_by_test_id("quiet-hours-submit").click()
    expect(dialog).to_have_count(0)
    assert quiet_hours(scene) == {
        "timezone": "Europe/Berlin",
        "start": "22:30",
        "end": "06:15",
        "default": False,
        "unknownTimezone": None,
    }

    open_quiet_hours(page, scene)
    expect(dialog.get_by_test_id("quiet-window")).to_have_text("22:30 to 06:15, Europe/Berlin")
    expect(dialog.get_by_test_id("quiet-origin")).to_have_text("Set for this workspace.")


def test_an_unknown_time_zone_is_refused_in_the_dialog(browser: Browser, live: LiveClient) -> None:
    scene = make_scene(live)
    page = signed_in(browser, live, scene.owner)
    open_quiet_hours(page, scene)
    dialog = page.get_by_test_id("quiet-hours")
    dialog.get_by_test_id("quiet-timezone").fill("Europe/Atlantis")
    dialog.get_by_test_id("quiet-hours-submit").click()
    expect(dialog.get_by_test_id("form-error")).to_have_text(
        "This is not a known time zone (an IANA name such as Europe/Berlin)."
    )
    assert quiet_hours(scene)["default"] is True


def test_editors_and_viewers_read_the_quiet_hours(browser: Browser, live: LiveClient) -> None:
    scene = make_scene(live)
    scene.owner.put(
        f"/api/projects/workspaces/{scene.workspace.id}/quiet-hours",
        {"timezone": "Asia/Tokyo", "start": "01:00", "end": "05:00"},
    )
    for role in ("editor", "viewer"):
        page = signed_in(browser, live, scene.workspace.member(role))
        open_quiet_hours(page, scene)
        dialog = page.get_by_test_id("quiet-hours")
        expect(dialog.get_by_test_id("quiet-window")).to_have_text("01:00 to 05:00, Asia/Tokyo")
        expect(dialog).to_contain_text("Only owners of the workspace change the quiet hours.")
        expect(dialog.locator("input")).to_have_count(0)
        expect(dialog.get_by_test_id("quiet-hours-submit")).to_have_count(0)
        dialog.get_by_role("button", name="Close").click()
        expect(dialog).to_have_count(0)


def test_the_quiet_hours_in_german(browser: Browser, live: LiveClient) -> None:
    scene = make_scene(live)
    with live.app.state.sessionmaker() as db:
        account = db.get(Account, scene.owner.id)
        assert account is not None
        account.language = "de"
        db.commit()
    page = signed_in(browser, live, scene.owner)
    page.goto(f"/projects/w/{scene.workspace.id}")
    page.get_by_test_id("workspace-menu").click()
    expect(page.get_by_test_id("workspace-menu-quiet-hours")).to_have_text(german("quiet.menu"))
    page.get_by_test_id("workspace-menu-quiet-hours").click()
    expect(page.get_by_test_id("quiet-origin")).to_have_text(german("quiet.default"))


def test_on_a_phone_the_quiet_hours_take_a_finger(browser: Browser, live: LiveClient) -> None:
    scene = make_scene(live)
    page = signed_in(browser, live, scene.owner)
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"/projects/w/{scene.workspace.id}")
    menu = page.get_by_test_id("workspace-menu").bounding_box()
    assert menu is not None
    assert menu["width"] >= 43.5
    assert menu["height"] >= 43.5
    open_quiet_hours(page, scene)
    for field in ("quiet-start", "quiet-end", "quiet-timezone"):
        box = page.get_by_test_id(field).bounding_box()
        assert box is not None
        assert box["height"] >= 43.5, field
    assert page.evaluate("document.documentElement.scrollWidth <= document.body.clientWidth")


def test_the_dialog_names_a_time_zone_the_server_does_not_know(
    browser: Browser, live: LiveClient
) -> None:
    scene = make_scene(live)
    scene.owner.put(
        f"/api/projects/workspaces/{scene.workspace.id}/quiet-hours",
        {"timezone": "Europe/Berlin", "start": "01:00", "end": "05:00"},
    )
    # The zone database of the server no longer knows the zone the workspace set.
    with live.app.state.sessionmaker() as db:
        found = db.get(WorkspaceSettings, scene.workspace.id)
        assert found is not None
        found.timezone = "Europe/Atlantis"
        db.commit()
    page = signed_in(browser, live, scene.owner)
    open_quiet_hours(page, scene)
    dialog = page.get_by_test_id("quiet-hours")
    expect(dialog.get_by_test_id("quiet-unknown-zone")).to_have_text(
        "The time zone Europe/Atlantis set for this workspace is unknown to the server, so the "
        "default holds until an owner sets the quiet hours again."
    )
    expect(dialog.get_by_test_id("quiet-origin")).to_have_attribute("data-default", "true")
    # Set again, the notice is gone.
    dialog.get_by_test_id("quiet-timezone").fill("Europe/Berlin")
    dialog.get_by_test_id("quiet-hours-submit").click()
    expect(dialog).to_have_count(0)
    open_quiet_hours(page, scene)
    expect(dialog.get_by_test_id("quiet-window")).to_have_text("23:00 to 07:00, Europe/Berlin")
    expect(dialog.get_by_test_id("quiet-unknown-zone")).to_have_count(0)
