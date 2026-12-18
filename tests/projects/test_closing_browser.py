"""An owner lets the manager access of the main session close with the switch "May close" on the
page Agents; the main session then closes and opens tasks and missions, and their pages name it as
the one who set the state, in their history as well. Switched off again, it closes no more."""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, expect

from manypens.core.models import Account
from manypens.projects.mcp_tools import CLOSE_SWITCH
from projects.support import LiveClient
from projects.test_access import make_scene
from projects.test_access_browser import signed_in
from projects.test_reports_browser import german

pytestmark = pytest.mark.e2e


def test_an_owner_lets_the_main_session_close(browser: Browser, live: LiveClient) -> None:
    scene = make_scene(live)
    refused = scene.manager.call("projects_set_state", {"context": "T-3", "state": "done"})
    assert refused.text == CLOSE_SWITCH.format(tool="projects_set_state")

    page = signed_in(browser, live, scene.owner)
    page.goto(f"/projects/p/{scene.project}/access")
    manager = page.locator(f'[data-testid="access-row"][data-access="{scene.manager_access}"]')
    worker = page.locator(f'[data-testid="access-row"][data-access="{scene.worker_access}"]')
    # The switch is there for the manager access only, and off.
    expect(worker.get_by_test_id("may-close")).to_have_count(0)
    switch = manager.get_by_test_id("may-close")
    expect(switch).not_to_be_checked()
    expect(manager).to_contain_text("May close")
    switch.click()
    expect(switch).to_be_checked()
    page.reload()
    expect(manager.get_by_test_id("may-close")).to_be_checked()
    # The other switches stay as they were.
    expect(manager.get_by_test_id("may-plan")).not_to_be_checked()
    expect(manager.get_by_test_id("may-answer")).not_to_be_checked()

    for context, state in (("T-1", "done"), ("T-2", "done"), ("M-1", "done"), ("T-3", "done")):
        closed = scene.manager.call("projects_set_state", {"context": context, "state": state})
        assert closed.data is not None, closed.text

    page.goto(f"/projects/t/{scene.tasks['T-3']['id']}")
    setter = page.get_by_test_id("state-by")
    expect(setter).to_have_attribute("data-kind", "main_session")
    expect(setter).to_contain_text("Set to done by main session (Main session)")
    expect(page.get_by_test_id("plan-change")).to_contain_text(
        ["main session (Main session) set T-3 to done"]
    )

    page.goto(f"/projects/m/{scene.mission['id']}")
    expect(page.get_by_test_id("state-by")).to_contain_text(
        "Set to done by main session (Main session)"
    )
    page.get_by_test_id("tab-history").click()
    expect(page.get_by_test_id("plan-change")).to_contain_text(
        [
            "main session (Main session) set T-1 to done",
            "main session (Main session) set T-2 to done",
            "main session (Main session) closed M-1",
        ]
    )

    # Off again: the next call is refused, the states stay.
    page.goto(f"/projects/p/{scene.project}/access")
    manager.get_by_test_id("may-close").click()
    expect(manager.get_by_test_id("may-close")).not_to_be_checked()
    page.reload()
    expect(manager.get_by_test_id("may-close")).not_to_be_checked()
    again = scene.manager.call("projects_set_state", {"context": "M-1", "state": "open"})
    assert again.text == CLOSE_SWITCH.format(tool="projects_set_state")

    # In German, as the owner may read it.
    with live.app.state.sessionmaker() as db:
        account = db.get(Account, scene.owner.id)
        assert account is not None
        account.language = "de"
        db.commit()
    page.reload()
    expect(manager).to_contain_text(german("access.mayClose"))
    page.goto(f"/projects/m/{scene.mission['id']}")
    closed_text = (
        german("plan.missionClosed")
        .replace("{by}", german("messages.mainSessionNamed").replace("{label}", "Main session"))
        .replace("{ref}", "M-1")
    )
    page.get_by_test_id("tab-history").click()
    expect(page.get_by_test_id("plan-change")).to_contain_text([closed_text])
