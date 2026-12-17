"""Pages load again at once when the person comes back to them, and say so when what they show
could not be loaded again: how old it is, with a button that tries again. The clock of the page is
held, so that only the steps of a test move it and no load of the regular pace comes in between."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from playwright.sync_api import Browser, Locator, Page, Request, Route, expect
from sqlalchemy import delete

from manypens.core.models import Account, Session
from projects.support import LiveClient, new_workspace
from projects.test_access_browser import signed_in
from projects.test_reports_browser import german
from projects.test_work_items import create_project, create_task

pytestmark = pytest.mark.e2e

# The pace of the pages (REFRESH_MS of web/projects/ui.tsx).
REFRESH_MS = 10_000
START = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
HIDE = """() => {
  Object.defineProperty(document, "hidden", { configurable: true, get: () => true });
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "hidden" });
  document.dispatchEvent(new Event("visibilitychange"));
}"""
SHOW = """() => {
  Object.defineProperty(document, "hidden", { configurable: true, get: () => false });
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
  document.dispatchEvent(new Event("visibilitychange"));
}"""


def stand_still(page: Page) -> None:
    """Stop the clock of the page at START. It is installed a minute earlier: the installed clock
    runs until it is paused, and a pause can only go forward in time."""
    page.clock.install(time=START - timedelta(minutes=1))
    page.clock.pause_at(START)


class TaskPage:
    """The page of a task, open in a browser whose clock stands still, with the loads of the task
    the page has asked for."""

    def __init__(self, browser: Browser, live: LiveClient) -> None:
        workspace = new_workspace(live)
        self.live = live
        self.owner = workspace.owner
        self.viewer = workspace.viewer
        self.project = create_project(self.owner, workspace.id)
        self.task = create_task(self.owner, self.project, "Write the start page")
        self.api = f"/api/projects/tasks/{self.task['id']}"
        self.page = signed_in(browser, live, self.viewer)
        self.loads: list[str] = []
        self.page.on("request", self._count)
        stand_still(self.page)
        self.page.goto(f"/projects/t/{self.task['id']}")
        expect(self.title).to_contain_text("Write the start page")

    def _count(self, request: Request) -> None:
        if request.method == "GET" and request.url.endswith(self.api):
            self.loads.append(request.url)

    @property
    def title(self) -> Locator:
        return self.page.get_by_role("heading", level=1)

    def rename(self, title: str) -> None:
        response = self.owner.patch(self.api, {"title": title})
        assert response.status_code == 200, response.text

    def hide(self) -> None:
        self.page.evaluate(HIDE)

    def show(self) -> None:
        self.page.evaluate(SHOW)

    def fail_loads(self) -> None:
        """Every further load of the task fails as with a server that is down."""
        self.page.route(re.compile(re.escape(self.api) + "$"), self._fail)

    def _fail(self, route: Route) -> None:
        route.fulfill(status=502, body="")

    def hold_loads(self) -> list[Route]:
        """Every further load of the task waits until the test answers the route it is in."""
        held: list[Route] = []
        # A function of Python, not the method of the list: Playwright marks the handler it is
        # given with an attribute, which a built-in method cannot have.
        self.page.route(re.compile(re.escape(self.api) + "$"), lambda route: held.append(route))
        return held

    def answer_loads(self) -> None:
        self.page.unroute(re.compile(re.escape(self.api) + "$"))


@pytest.fixture
def task_page(browser: Browser, live: LiveClient) -> Iterator[TaskPage]:
    found = TaskPage(browser, live)
    yield found
    found.page.context.close()


def test_a_page_loads_again_at_once_when_it_becomes_visible(task_page: TaskPage) -> None:
    task_page.hide()
    task_page.rename("Write the welcome page")
    # Away for less than the pace: no load of the pace comes before the return.
    task_page.page.clock.run_for(REFRESH_MS // 2)
    task_page.show()
    expect(task_page.title).to_contain_text("Write the welcome page")


def test_a_page_loads_again_at_once_when_the_window_gets_the_focus(task_page: TaskPage) -> None:
    task_page.rename("Write the welcome page")
    # A return right after the first load is the same return; a second later it is a new one.
    task_page.page.clock.run_for(1_000)
    task_page.page.evaluate("() => window.dispatchEvent(new Event('focus'))")
    expect(task_page.title).to_contain_text("Write the welcome page")


def test_a_return_reported_twice_loads_once(task_page: TaskPage) -> None:
    task_page.hide()
    task_page.page.clock.run_for(REFRESH_MS * 2)
    before = len(task_page.loads)
    task_page.show()
    task_page.page.evaluate("() => window.dispatchEvent(new Event('focus'))")
    task_page.page.evaluate("() => window.dispatchEvent(new PageTransitionEvent('pageshow'))")
    task_page.page.wait_for_timeout(500)
    assert len(task_page.loads) == before + 1


def test_a_hidden_page_does_not_load_again(task_page: TaskPage) -> None:
    task_page.hide()
    before = len(task_page.loads)
    task_page.rename("Write the welcome page")
    task_page.page.clock.run_for(REFRESH_MS * 3)
    task_page.page.wait_for_timeout(500)
    assert len(task_page.loads) == before
    expect(task_page.title).to_contain_text("Write the start page")
    # The return shows what changed in the meantime.
    task_page.show()
    expect(task_page.title).to_contain_text("Write the welcome page")


def test_a_failed_load_marks_the_page_as_stale_until_one_succeeds(task_page: TaskPage) -> None:
    notice = task_page.page.get_by_test_id("stale-notice")
    expect(notice).to_have_count(0)
    task_page.fail_loads()
    task_page.page.clock.run_for(REFRESH_MS)
    expect(notice).to_contain_text("Could not refresh, last update less than a minute ago")
    expect(notice.get_by_test_id("stale-retry")).to_have_text("Retry")
    # What was loaded stays on the page.
    expect(task_page.title).to_contain_text("Write the start page")
    # The age follows the loads that keep failing.
    task_page.page.clock.run_for(3 * 60_000)
    expect(notice).to_contain_text("Could not refresh, last update 3 min ago")

    # The button tries again; while the server still fails, the notice stays.
    notice.get_by_test_id("stale-retry").click()
    task_page.page.wait_for_timeout(300)
    expect(notice).to_be_visible()

    # The next load of the pace that succeeds removes the notice and shows what changed.
    task_page.rename("Write the welcome page")
    task_page.answer_loads()
    task_page.page.clock.run_for(REFRESH_MS)
    expect(notice).to_have_count(0)
    expect(task_page.title).to_contain_text("Write the welcome page")


def test_the_button_of_the_notice_loads_again(task_page: TaskPage) -> None:
    notice = task_page.page.get_by_test_id("stale-notice")
    task_page.fail_loads()
    task_page.page.clock.run_for(REFRESH_MS)
    expect(notice).to_be_visible()
    task_page.rename("Write the welcome page")
    task_page.answer_loads()
    notice.get_by_test_id("stale-retry").click()
    expect(notice).to_have_count(0)
    expect(task_page.title).to_contain_text("Write the welcome page")


def test_a_load_that_fails_after_the_page_was_left_marks_nothing(task_page: TaskPage) -> None:
    # The load of the pace is under way when the person goes on to the project page; it fails only
    # then, and the project page does not take that failure for its own.
    held = task_page.hold_loads()
    task_page.page.clock.run_for(REFRESH_MS)
    for _ in range(50):
        if held:
            break
        task_page.page.wait_for_timeout(100)
    assert len(held) == 1
    task_page.page.locator(f'a[href$="/projects/p/{task_page.project}"]').first.click()
    expect(task_page.page).to_have_url(re.compile(re.escape(f"/projects/p/{task_page.project}")))
    held[0].fulfill(status=502, body="")
    task_page.page.wait_for_timeout(500)
    task_page.page.clock.run_for(REFRESH_MS)
    expect(task_page.page.get_by_test_id("stale-notice")).to_have_count(0)


def test_an_item_gone_after_a_load_marks_nothing_to_try_again(task_page: TaskPage) -> None:
    # The server answers clearly that the task is gone: nothing to try again.
    response = task_page.owner.delete(f"/api/projects/{task_page.project}")
    assert response.status_code in (200, 204), response.text
    before = len(task_page.loads)
    task_page.page.clock.run_for(REFRESH_MS)
    for _ in range(50):
        if len(task_page.loads) > before:
            break
        task_page.page.wait_for_timeout(100)
    assert len(task_page.loads) > before
    task_page.page.wait_for_timeout(500)
    expect(task_page.page.get_by_test_id("stale-notice")).to_have_count(0)
    # What was loaded stays on the page, as with any other failure.
    expect(task_page.title).to_contain_text("Write the start page")


def test_the_notice_speaks_the_language_of_the_person(browser: Browser, live: LiveClient) -> None:
    workspace = new_workspace(live)
    with live.app.state.sessionmaker() as db:
        account = db.get(Account, workspace.viewer.id)
        assert account is not None
        account.language = "de"
        db.commit()
    project = create_project(workspace.owner, workspace.id)
    task = create_task(workspace.owner, project, "Write the start page")
    page = signed_in(browser, live, workspace.viewer)
    stand_still(page)
    page.goto(f"/projects/t/{task['id']}")
    expect(page.get_by_role("heading", level=1)).to_contain_text("Write the start page")
    page.route(re.compile(rf"/api/projects/tasks/{task['id']}$"), lambda route: route.abort())
    page.clock.run_for(REFRESH_MS + 2 * 60_000)
    notice = page.get_by_test_id("stale-notice")
    expected = german("stale.notice").replace("{age}", german("age.minutes").replace("{n}", "2"))
    expect(notice).to_contain_text(expected)
    expect(notice.get_by_test_id("stale-retry")).to_have_text(german("stale.retry"))
    page.context.close()


def test_an_ended_session_leads_to_the_sign_in_when_the_page_returns(
    task_page: TaskPage,
) -> None:
    task_page.hide()
    with task_page.live.app.state.sessionmaker() as db:
        db.execute(delete(Session).where(Session.account_id == task_page.viewer.id))
        db.commit()
    task_page.page.clock.run_for(REFRESH_MS // 2)
    task_page.show()
    expect(task_page.page).to_have_url(re.compile(r"/login"))
