"""The board view of a project in the dashboard, at /projects/p/:id/board: the open tasks in four
columns by their status, read from left to right as the way of a task, and done as a fifth column
when all tasks are shown. Each card keeps its status, its mission, its branch and its pull request.
A line above the columns names a mission with a question about the mission itself. The filters are
the ones of the backlog and stay when the view changes. On a desktop (1280 pixels) the columns
stand side by side; on a phone (390 pixels) one column shows at a time, chosen in a row of buttons
large enough for a finger. The page never scrolls sideways. The shell frames the view with its
sidebar: a column on a desktop, a rail that unfolds over the page between 720 and 1279 pixels, and
a drawer behind its own top bar below 720 pixels."""

from __future__ import annotations

import re
import time
from typing import Any

import pytest
from playwright.sync_api import Browser, Page, Route, expect

from manypens.core.models import Account
from projects.choices import choose, expect_value
from projects.support import LiveClient
from projects.test_access import Scene, make_scene, start
from projects.test_access_browser import signed_in
from projects.test_reports import asked, reported
from projects.test_reports_browser import german

pytestmark = pytest.mark.e2e

PR = "https://github.com/acme/site/pull/12"
# One word without a place to break it: the card has to cut it itself.
LONG_BRANCH = "feature/" + "thelongnameofthestartpagewithallofitsvariants" * 2
COLUMNS = ["not_started", "in_progress", "waiting", "reported_done"]


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    found = make_scene(live)
    found.owner.patch(
        f"/api/projects/tasks/{found.tasks['T-1']['id']}", {"branch": LONG_BRANCH, "pr": PR}
    )
    _, mission_token = start(found.worker, "M-1")
    _, task_token = start(found.worker, "T-3")
    reported(found.worker, mission_token, "T-1", "progress", "Half way")
    asked(found.worker, mission_token, "T-2", "Which prices?")
    reported(found.worker, task_token, "T-3", "done", "Finished")
    return found


def in_column(page: Page, column: str) -> Any:
    return page.locator(f'[data-testid="board-column"][data-column="{column}"]')


def refs(page: Page, column: str) -> list[str]:
    cards = in_column(page, column).get_by_test_id("board-card")
    return [cards.nth(i).get_attribute("data-ref") or "" for i in range(cards.count())]


def open_board(
    browser: Browser, live: LiveClient, scene: Scene, width: int = 1280, who: str = "viewer"
) -> Page:
    person = scene.owner if who == "owner" else scene.workspace.viewer
    page = signed_in(browser, live, person)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"/projects/p/{scene.project}/board")
    expect(page.get_by_test_id("board-column")).to_have_count(4)
    return page


def test_the_board_shows_the_work_in_its_columns(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    page = open_board(browser, live, scene)
    columns = page.get_by_test_id("board-column")
    expect(columns.locator("h3")).to_have_text(
        ["Not started0", "In progress1", "Waits for an answer1", "Reported done1"]
    )
    assert [columns.nth(i).get_attribute("data-column") for i in range(4)] == COLUMNS
    assert refs(page, "in_progress") == ["T-1"]
    assert refs(page, "waiting") == ["T-2"]
    assert refs(page, "reported_done") == ["T-3"]
    expect(in_column(page, "not_started")).to_contain_text("Nothing here.")

    # The card keeps the exact status, the mission, the branch and the pull request.
    card = in_column(page, "in_progress").get_by_test_id("board-card")
    expect(card.get_by_test_id("board-card-status")).to_contain_text("Running, last report")
    expect(card.get_by_test_id("board-card-mission")).to_have_text("M-1")
    expect(card.get_by_test_id("board-card-branch")).to_have_text(LONG_BRANCH)
    expect(card.get_by_test_id("board-card-pr")).to_have_attribute("href", PR)
    expect(
        in_column(page, "waiting").get_by_test_id("board-card").get_by_test_id("board-card-status")
    ).to_contain_text("Needs input")

    # Done shows only with all tasks, in a fifth column.
    scene.owner.patch(f"/api/projects/tasks/{scene.tasks['T-3']['id']}", {"state": "done"})
    page.reload()
    expect(page.get_by_test_id("board-column")).to_have_count(4)
    expect(in_column(page, "reported_done")).to_contain_text("Nothing here.")
    choose(page.get_by_test_id("filter-state"), "all")
    expect(page.get_by_test_id("board-column")).to_have_count(5)
    expect(in_column(page, "done").get_by_test_id("board-card")).to_have_attribute(
        "data-ref", "T-3"
    )
    expect(in_column(page, "done").get_by_test_id("board-card-done")).to_have_text("done")

    # A card leads to its task.
    card.get_by_test_id("board-card-title").click()
    expect(page.get_by_test_id("task-ref")).to_have_text("T-1")


def test_a_question_about_the_mission_gets_a_line_above_the_columns(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    page = open_board(browser, live, scene, who="owner")
    # A mission whose task is at work, and with no question of its own, has no line.
    expect(page.get_by_test_id("mission-line")).to_have_count(0)

    _, token = start(scene.worker, "M-1")
    asked(scene.worker, token, "M-1", "Launch on Monday?")
    page.reload()
    line = page.get_by_test_id("mission-line")
    expect(line).to_have_count(1)
    expect(line).to_have_attribute("data-ref", "M-1")
    expect(line.get_by_test_id("mission-line-detail")).to_contain_text(
        "1 question about the mission itself"
    )
    # People who may answer get a black button, viewers a plain link; both lead to the mission.
    expect(line.get_by_test_id("mission-line-answer")).to_have_text("Answer")
    expect(line.get_by_test_id("mission-line-answer")).to_have_class("projects-button-link primary")
    viewer = open_board(browser, live, scene)
    answer = viewer.get_by_test_id("mission-line").get_by_test_id("mission-line-answer")
    expect(answer).to_have_text("Open")
    expect(answer).to_have_class("projects-button-link")
    answer.click()
    expect(viewer.get_by_test_id("mission-ref")).to_have_text("M-1")

    # Tasks without a mission show no mission line.
    choose(page.get_by_test_id("filter-mission"), "none")
    expect(page.get_by_test_id("mission-line")).to_have_count(0)
    assert refs(page, "reported_done") == ["T-3"]


def test_the_mission_lines_wait_for_all_open_tasks(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    # M-1 is at work through T-1. While a filter hides T-1, the board loads all open tasks
    # apart; until they are there, M-1 must not look as if it worked alone.
    page = open_board(browser, live, scene)
    expect(page.get_by_test_id("mission-line")).to_have_count(0)

    def slowly(route: Route) -> None:
        time.sleep(2)
        route.continue_()

    page.route(re.compile(r"/tasks\?state=open$"), slowly)
    page.get_by_test_id("filter-text").fill("colors")
    expect(page.get_by_test_id("board-card")).to_have_count(1)
    for _ in range(10):
        assert page.get_by_test_id("mission-line").count() == 0
        page.wait_for_timeout(250)
    expect(page.get_by_test_id("mission-line")).to_have_count(0)


def test_the_filters_are_shared_with_the_backlog(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    page = open_board(browser, live, scene)
    choose(page.get_by_test_id("filter-mission"), "none")
    expect(page.get_by_test_id("board-card")).to_have_count(1)
    page.get_by_test_id("project-views").get_by_role("link", name="Backlog").click()
    expect(page).to_have_url(f"{live.url}/projects/p/{scene.project}/backlog")
    expect_value(page.get_by_test_id("filter-mission"), "none")
    expect(page.get_by_test_id("task-row")).to_have_count(1)
    page.get_by_test_id("project-views").get_by_role("link", name="Board").click()
    expect_value(page.get_by_test_id("filter-mission"), "none")
    expect(page.get_by_test_id("board-card")).to_have_count(1)
    # The browser tab keeps the filter of the project when the page loads again.
    page.reload()
    expect_value(page.get_by_test_id("filter-mission"), "none")
    expect(page.get_by_test_id("board-card")).to_have_count(1)
    # Another project starts with its own filter.
    page.goto(f"/projects/p/{scene.other_project}/board")
    expect_value(page.get_by_test_id("filter-mission"), "")


def test_the_old_board_address_leads_to_the_board_view(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    page = signed_in(browser, live, scene.workspace.viewer)
    page.goto(f"/projects/b/{scene.project}")
    expect(page).to_have_url(f"{live.url}/projects/p/{scene.project}/board")
    expect(page.get_by_test_id("board-column")).to_have_count(4)


def layout(page: Page) -> dict[str, Any]:
    found: dict[str, Any] = page.evaluate(
        """() => {
          const columns = [...document.querySelectorAll('[data-testid="board-column"]')]
            .filter(c => c.getBoundingClientRect().width > 0);
          const over = [];
          for (const column of columns) {
            const box = column.getBoundingClientRect();
            for (const el of column.querySelectorAll("*")) {
              const r = el.getBoundingClientRect();
              if (r.width && r.right > box.right + 1) over.push(el.dataset.testid || el.tagName);
            }
          }
          const picks = [...document.querySelectorAll('[data-testid="column-pick"]')]
            .map(b => b.getBoundingClientRect())
            .filter(r => r.width > 0);
          return {
            scroll: document.scrollingElement.scrollWidth,
            client: document.body.clientWidth,
            shown: columns.map(c => c.dataset.column),
            tops: columns.map(c => Math.round(c.getBoundingClientRect().top)),
            lefts: columns.map(c => Math.round(c.getBoundingClientRect().left)),
            picks: picks.map(r => Math.round(Math.min(r.width, r.height))),
            over,
          };
        }"""
    )
    return found


def test_the_board_stands_side_by_side_on_a_desktop(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    page = open_board(browser, live, scene, 1280)
    found = layout(page)
    assert found["scroll"] <= found["client"], found
    assert found["over"] == [], found
    assert found["shown"] == COLUMNS, found
    assert len(set(found["tops"])) == 1, found
    assert found["lefts"] == sorted(found["lefts"]), found
    assert found["picks"] == [], found


def test_a_phone_shows_one_column_at_a_time(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    page = open_board(browser, live, scene, 390)
    found = layout(page)
    assert found["scroll"] <= found["client"], found
    assert found["over"] == [], found
    # In progress first, the others one tap away, each button large enough for a finger.
    assert found["shown"] == ["in_progress"], found
    assert len(found["picks"]) == 4, found
    assert min(found["picks"]) >= 44, found
    pick = page.locator('[data-testid="column-pick"][data-column="waiting"]')
    pick.click()
    expect(pick).to_have_attribute("aria-pressed", "true")
    found = layout(page)
    assert found["shown"] == ["waiting"], found
    assert found["over"] == [], found
    expect(in_column(page, "waiting").get_by_test_id("board-card")).to_be_visible()

    # Done goes away with the open tasks again: the board shows In progress instead of nothing.
    scene.owner.patch(f"/api/projects/tasks/{scene.tasks['T-3']['id']}", {"state": "done"})
    choose(page.get_by_test_id("filter-state"), "all")
    page.locator('[data-testid="column-pick"][data-column="done"]').click()
    assert layout(page)["shown"] == ["done"]
    choose(page.get_by_test_id("filter-state"), "open")
    expect(page.get_by_test_id("column-pick")).to_have_count(4)
    found = layout(page)
    assert found["shown"] == ["in_progress"], found
    pressed = page.locator('[data-testid="column-pick"][aria-pressed="true"]')
    expect(pressed).to_have_attribute("data-column", "in_progress")
    # The row of the columns shows the picked one again.
    row = page.locator(".projects-column-picker").bounding_box()
    button = pressed.bounding_box()
    assert row is not None
    assert button is not None
    # Within half a pixel: Firefox places a scrolled row at fractions of a pixel.
    assert row["x"] - 0.5 <= button["x"], (row, button)
    assert button["x"] + button["width"] <= row["x"] + row["width"] + 0.5, (row, button)
    # A row swiped aside stays there when the board shows a change on its next refresh.
    picker = page.locator(".projects-column-picker")
    picker.evaluate("row => { row.scrollLeft = row.scrollWidth; }")
    swiped = picker.evaluate("row => row.scrollLeft")
    assert swiped > 0
    renamed = {"title": "Write the new start page"}
    scene.owner.patch(f"/api/projects/tasks/{scene.tasks['T-1']['id']}", renamed)
    expect(page.get_by_text("Write the new start page")).to_be_attached(timeout=15_000)
    assert picker.evaluate("row => row.scrollLeft") == swiped


def test_the_german_board(browser: Browser, live: LiveClient, scene: Scene) -> None:
    with live.app.state.sessionmaker() as db:
        account = db.get(Account, scene.workspace.viewer.id)
        assert account is not None
        account.language = "de"
        db.commit()
    for width in (390, 1280):
        page = open_board(browser, live, scene, width)
        expect(page.get_by_test_id("board-column").locator("h3")).to_have_text(
            [
                german("board.column.not_started") + "0",
                german("board.column.in_progress") + "1",
                german("board.column.waiting") + "1",
                german("board.column.reported_done") + "1",
            ]
        )
        found = layout(page)
        assert found["scroll"] <= found["client"], (width, found)
        assert found["over"] == [], (width, found)
        page.context.close()


def test_the_shell_frames_the_board_with_its_sidebar(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    # Projects asks for no layout of its own: on a desktop the sidebar of the shell stands beside
    # the board as a column, with Projects marked as the tool of the page and its entry leading to
    # the projects of this workspace; there is no top bar.
    page = open_board(browser, live, scene, 1280)
    sidebar = page.get_by_test_id("sidebar")
    expect(sidebar).to_be_visible()
    expect(sidebar).to_have_attribute("data-form", "wide")
    expect(page.get_by_test_id("side-topbar")).to_have_count(0)
    entry = page.get_by_test_id("tool-projects")
    expect(entry).to_have_attribute("aria-current", "page")
    expect(entry).to_have_attribute("href", f"/projects/w/{scene.workspace.id}")
    box = sidebar.bounding_box()
    board = page.get_by_test_id("board-column").first.bounding_box()
    assert box is not None
    assert board is not None
    assert box["x"] + box["width"] <= board["x"], (box, board)

    # Between 720 and 1279 pixels the sidebar is a rail that unfolds over the board.
    page.set_viewport_size({"width": 1000, "height": 900})
    expect(sidebar).to_have_attribute("data-form", "medium")
    expect(page.get_by_test_id("side-topbar")).to_have_count(0)
    page.get_by_test_id("sidebar-fold").click()
    expect(page.locator("main").first).to_have_attribute("inert", "")
    page.keyboard.press("Escape")
    expect(page.locator("main").first).not_to_have_attribute("inert", "")
    expect(page.get_by_test_id("board-column")).to_have_count(4)


def test_below_720_pixels_the_top_bar_of_the_shell_opens_the_drawer(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    # Below 720 pixels the shell shows its own top bar above the board; its button opens the sidebar
    # as a drawer over the page, which is out of reach while it is open. Escape closes it, and the
    # entry of Projects in the drawer leads to the projects of the workspace.
    page = open_board(browser, live, scene, 390)
    top = page.get_by_test_id("side-topbar")
    expect(top).to_be_visible()
    drawer = page.get_by_test_id("sidebar")
    expect(drawer).to_have_count(0)
    found = layout(page)
    assert found["scroll"] <= found["client"], found
    assert found["shown"] == ["in_progress"], found
    head = top.bounding_box()
    column = in_column(page, "in_progress").bounding_box()
    assert head is not None
    assert column is not None
    assert head["y"] + head["height"] <= column["y"], (head, column)

    opener = page.get_by_test_id("sidebar-open")
    opener.click()
    expect(drawer).to_be_visible()
    expect(drawer).to_have_attribute("data-form", "small")
    expect(opener).to_have_attribute("aria-expanded", "true")
    expect(page.locator("main").first).to_have_attribute("inert", "")
    page.keyboard.press("Escape")
    expect(drawer).to_have_count(0)
    expect(opener).to_be_focused()
    expect(page.locator("main").first).not_to_have_attribute("inert", "")

    opener.click()
    page.get_by_test_id("tool-projects").click()
    expect(page).to_have_url(f"{live.url}/projects/w/{scene.workspace.id}")
    expect(drawer).to_have_count(0)


@pytest.mark.parametrize(
    ("width", "height", "touch", "shown"),
    [
        (390, 844, True, ["in_progress"]),
        (1024, 768, True, COLUMNS),
        (768, 1024, True, COLUMNS),
        (1440, 900, False, COLUMNS),
    ],
)
def test_the_board_loads_in_the_shell_on_a_phone_a_tablet_and_a_desktop(
    browser: Browser,
    live: LiveClient,
    scene: Scene,
    width: int,
    height: int,
    touch: bool,
    shown: list[str],
) -> None:
    context = browser.new_context(
        base_url=live.url,
        viewport={"width": width, "height": height},
        has_touch=touch,
        is_mobile=touch and width < 720,
    )
    token = scene.workspace.viewer.cookie.removeprefix("mp_session=")
    context.add_cookies([{"name": "mp_session", "value": token, "url": live.url}])
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(f"/projects/p/{scene.project}/board")
    expect(page.get_by_test_id("board-card").first).to_be_visible()
    # The shell frames the view: its top bar on a phone, its sidebar (a rail on a tablet) beside it.
    frame = "side-topbar" if width < 720 else "sidebar"
    expect(page.get_by_test_id(frame)).to_be_visible()
    found = layout(page)
    assert found["shown"] == shown, found
    assert found["scroll"] <= found["client"], found
    assert found["over"] == [], found
    # The filters are choices of the shell, as high as a finger needs on a touch screen, and
    # their lists open inside the window.
    for name in ("filter-mission", "filter-state"):
        select = page.get_by_test_id(name)
        box = select.bounding_box()
        assert box is not None
        assert box["x"] + box["width"] <= width, (name, box)
        if touch:
            assert box["height"] >= 42, (name, box)
        select.click()
        listed = page.locator(f"#{select.get_attribute('aria-controls')}")
        expect(listed).to_be_visible()
        page.wait_for_function("el => el.getAnimations().length === 0", arg=listed.element_handle())
        area = listed.bounding_box()
        assert area is not None
        assert area["x"] >= 0, (name, area)
        assert area["y"] >= 0, (name, area)
        assert area["x"] + area["width"] <= width, (name, area)
        assert area["y"] + area["height"] <= height, (name, area)
        select.press("Escape")
    assert errors == []


def test_the_dot_of_a_wrapped_status_stays_beside_its_first_line(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    """On a narrow column the words of a status wrap; its dot keeps to the first line of them."""
    page = open_board(browser, live, scene, width=768)
    lines = page.locator('[data-testid="board-card"] .projects-status-line')
    expect(lines.first).to_be_visible()
    wrapped = 0
    for line in lines.all():
        words = line.locator(".projects-status").bounding_box()
        dot = line.locator(".projects-dot").bounding_box()
        assert words is not None
        assert dot is not None
        first_line: float = line.evaluate("el => parseFloat(getComputedStyle(el).lineHeight)")
        if words["height"] > first_line * 1.5:
            wrapped += 1
        middle = dot["y"] + dot["height"] / 2
        assert words["y"] <= middle <= words["y"] + first_line
    assert wrapped > 0
