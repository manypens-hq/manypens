"""People write messages to the runs of a task or a mission in the dashboard, and see on every
message in the history who sent it and which run picked it up when: "not picked up" until a run
confirms it. Viewers read messages but write none."""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, expect

from manypens.core.models import Account
from projects.support import LiveClient
from projects.test_access import make_scene, start
from projects.test_access_browser import signed_in
from projects.test_pickup import acked, polled
from projects.test_reports_browser import german

pytestmark = pytest.mark.e2e


def test_people_write_messages_and_see_who_picked_them_up(
    browser: Browser, live: LiveClient
) -> None:
    scene = make_scene(live)
    run_id, token = start(scene.worker, "T-3")

    page = signed_in(browser, live, scene.workspace.editor)
    page.goto(f"/projects/t/{scene.tasks['T-3']['id']}")
    form = page.get_by_test_id("message-form")
    expect(page.get_by_test_id("message-send")).to_be_disabled()
    form.get_by_test_id("message-text-field").fill("Use the colors of the logo.")
    page.get_by_test_id("message-send").click()
    listed = page.get_by_test_id("history").locator('[data-type="message"]')
    expect(listed).to_have_count(1)
    expect(listed.get_by_test_id("message-text")).to_have_text("Use the colors of the logo.")
    expect(listed.get_by_test_id("entry-who")).to_have_text("editor")
    expect(listed.get_by_test_id("pickup")).to_have_text("not picked up")
    expect(form.get_by_test_id("message-text-field")).to_have_value("")
    expect(listed).to_contain_text("message N-1")

    [message] = polled(scene, run_id, token)["messages"]
    assert message["text"] == "Use the colors of the logo."
    acked(scene, token, "N-1")
    page.reload()
    expect(listed.get_by_test_id("pickup")).to_contain_text(
        f"picked up by run Coding agent {run_id[:8]} at"
    )

    # A text with the token of a run is refused, and the reason is shown.
    form.get_by_test_id("message-text-field").fill(f"Your token: {token}")
    page.get_by_test_id("message-send").click()
    expect(form).to_contain_text("holds the token of a run")
    expect(listed).to_have_count(1)

    # The main session writes to the mission; the page of the mission names it.
    scene.manager.call("projects_send", {"context": "M-1", "text": "Launch on Friday."})
    mission = signed_in(browser, live, scene.workspace.viewer)
    mission.goto(f"/projects/m/{scene.mission['id']}")
    mission.get_by_test_id("tab-history").click()
    on_mission = mission.get_by_test_id("history").locator('[data-type="message"]')
    expect(on_mission).to_have_count(1)
    expect(on_mission.get_by_test_id("entry-who")).to_have_text("main session (Main session)")
    expect(mission.get_by_test_id("message-form")).to_have_count(0)

    # In German, as the people of the workspace may read it.
    with live.app.state.sessionmaker() as db:
        account = db.get(Account, scene.workspace.editor.id)
        assert account is not None
        account.language = "de"
        db.commit()
    page.reload()
    expect(page.get_by_test_id("message-send")).to_have_text(german("messages.send"))
    expect(listed.get_by_test_id("pickup")).to_contain_text(
        german("status.pickedUpBy").split("{run}")[0] + "Coding agent " + run_id[:8]
    )
    assert token not in page.content()
