"""An owner lets the manager access of the main session plan with the switch "May plan" on the
page Access; the main session then plans, and the dashboard shows it as the author of what it
created, moved, and released, and the start prompt it gets is the one the dashboard copies.
Switched off again, the main session plans no more."""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, expect

from manypens.core.models import Account
from manypens.projects.mcp_tools import PLAN_SWITCH
from projects.support import LiveClient
from projects.test_access import make_scene, start
from projects.test_access_browser import signed_in
from projects.test_reports_browser import german

pytestmark = pytest.mark.e2e


def test_an_owner_lets_the_main_session_plan(browser: Browser, live: LiveClient) -> None:
    scene = make_scene(live)
    refused = scene.manager.call("projects_create_mission", {"title": "Shop"})
    assert refused.text == PLAN_SWITCH.format(tool="projects_create_mission")

    page = signed_in(browser, live, scene.owner)
    page.goto(f"/projects/p/{scene.project}/access")
    manager = page.locator(f'[data-testid="access-row"][data-access="{scene.manager_access}"]')
    worker = page.locator(f'[data-testid="access-row"][data-access="{scene.worker_access}"]')
    # The switch is there for the manager access only, and off.
    expect(worker.get_by_test_id("may-plan")).to_have_count(0)
    switch = manager.get_by_test_id("may-plan")
    expect(switch).not_to_be_checked()
    expect(manager).to_contain_text("May plan")
    switch.click()
    expect(switch).to_be_checked()
    page.reload()
    expect(manager.get_by_test_id("may-plan")).to_be_checked()

    created = scene.manager.call("projects_create_mission", {"title": "Shop"})
    assert created.data is not None, created.text
    task = scene.manager.call("projects_create_task", {"title": "Price", "mission": "M-2"})
    assert task.data is not None, task.text
    released = scene.manager.call("projects_release", {"context": "M-2"})
    assert released.data is not None, released.text
    start(scene.worker, "M-2")

    page.reload()
    row = page.get_by_test_id("releases").get_by_test_id("release-row").filter(has_text="Shop")
    expect(row.get_by_test_id("released-by")).to_have_text(
        "released by main session (Main session)"
    )
    others = page.get_by_test_id("released-by").filter(has_text="owner")
    expect(others).to_have_count(3)

    # The mission names the main session as its author, and its history the changes.
    page.get_by_test_id("releases").get_by_role("link", name="M-2 Shop").click()
    expect(page.get_by_test_id("created-by")).to_have_text("Created by main session (Main session)")
    page.get_by_test_id("tab-history").click()
    changes = page.get_by_test_id("plan-change")
    expect(changes).to_have_text(
        [
            "main session (Main session) created M-2",
            "main session (Main session) created T-5 in M-2",
            "main session (Main session) released M-2 to the worker access",
        ]
    )

    # The start prompt the main session gets is the text the button of the dashboard copies.
    page.get_by_test_id("copy-prompt").click()
    expect(page.get_by_test_id("prompt-text")).to_contain_text("context `M-2`")
    copied = page.evaluate("navigator.clipboard.readText()")
    given = scene.manager.call("projects_start_prompt", {"context": "M-2"})
    assert given.data is not None, given.text
    assert given.data["prompt"] == copied

    # Off again: the next call is refused, what was planned stays.
    page.goto(f"/projects/p/{scene.project}/access")
    manager.get_by_test_id("may-plan").click()
    expect(manager.get_by_test_id("may-plan")).not_to_be_checked()
    page.reload()
    expect(manager.get_by_test_id("may-plan")).not_to_be_checked()
    again = scene.manager.call("projects_create_mission", {"title": "Later"})
    assert again.text == PLAN_SWITCH.format(tool="projects_create_mission")

    # In German, as the owner may read it.
    with live.app.state.sessionmaker() as db:
        account = db.get(Account, scene.owner.id)
        assert account is not None
        account.language = "de"
        db.commit()
    page.reload()
    expect(manager).to_contain_text(german("access.mayPlan"))
    assert scene.manager.key not in page.content()
