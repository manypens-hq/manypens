"""People see in the dashboard whether a run picked up an answer: "not picked up" until a run
confirms it, then which run picked it up when, and on the status of the context that the work on
after it is not reported yet; once the run reports that it works on, the context runs again."""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, expect

from manypens.core.models import Account
from projects.support import LiveClient
from projects.test_access import make_scene, start
from projects.test_access_browser import signed_in
from projects.test_pickup import acked, waiting
from projects.test_reports import OPTIONS, answer, asked, reported
from projects.test_reports_browser import german

pytestmark = pytest.mark.e2e


def test_people_see_which_run_picked_up_an_answer(browser: Browser, live: LiveClient) -> None:
    scene = make_scene(live)
    run_id, token = start(scene.worker, "T-3")
    question = asked(scene.worker, token, "T-3", "Which colors?", OPTIONS)
    assert answer(scene, question, option=1).status_code == 200

    page = signed_in(browser, live, scene.workspace.editor)
    page.goto(f"/projects/t/{scene.tasks['T-3']['id']}")
    listed = page.get_by_test_id("history").locator('[data-type="question"]')
    expect(listed.get_by_test_id("pickup")).to_have_text("not picked up")
    expect(page.get_by_test_id("context-status")).to_contain_text("Answer given · not picked up")

    assert waiting(scene, run_id, token) == [question]
    acked(scene, token, question)
    page.reload()
    pickup = listed.get_by_test_id("pickup")
    expect(pickup).to_have_count(1)
    expect(pickup).to_contain_text(f"picked up by run Coding agent {run_id[:8]} at")
    expect(page.get_by_test_id("context-status")).to_contain_text("Answer given · picked up")
    expect(page.get_by_test_id("context-status")).to_contain_text("work on not reported")

    # In German, as the people of the workspace may read it.
    with live.app.state.sessionmaker() as db:
        account = db.get(Account, scene.workspace.editor.id)
        assert account is not None
        account.language = "de"
        db.commit()
    page.reload()
    expect(listed.get_by_test_id("pickup")).to_contain_text(
        german("status.pickedUpBy").split("{run}")[0] + "Coding agent " + run_id[:8]
    )
    expect(page.get_by_test_id("context-status")).to_contain_text(
        german("status.pickedUp").split("{time}")[1]
    )

    reported(scene.worker, token, "T-3", "resume", "Going on")
    page.reload()
    expect(page.get_by_test_id("context-status")).not_to_contain_text(german("status.answered"))
    assert token not in page.content()
