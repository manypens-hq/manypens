"""The pages of a project on narrow and wide screens: the actions of a head lie beside the title or
in a row of their own below it at the right edge, and their menus open inside the window; the
backlog shows its check boxes whole and keeps long areas to two lines; the overview shows what waits
for a person only when something does, and its missions fill the width of their column.

The scene of test_access, in English and in German."""

from __future__ import annotations

import uuid
from itertools import pairwise
from typing import Any

import pytest
from playwright.sync_api import Browser, FloatRect, Page, expect

from manypens.projects.models import Task
from projects.support import LiveClient
from projects.test_access import Scene, make_scene, start
from projects.test_access_browser import signed_in
from projects.test_reports import asked
from projects.test_reports_browser import german
from projects.test_work_items import create_mission, create_task

pytestmark = pytest.mark.e2e

LONG_AREA = "frontend_and_design_system/navigation.sidebar_and_the_top_bar_of_every_page"
LONG_MISSION = "Rename src/manypens/projects/static/assets/very_long_module_name_without_spaces.tsx"


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    return make_scene(live)


def open_page(
    browser: Browser,
    live: LiveClient,
    scene: Scene,
    path: str,
    width: int,
    height: int,
    language: str = "en",
) -> Page:
    """The page in a window of `width` by `height` with a mouse."""
    assert scene.owner.patch("/api/account", {"language": language}).status_code == 200
    page = signed_in(browser, live, scene.owner)
    page.set_viewport_size({"width": width, "height": height})
    page.goto(path)
    page.get_by_test_id("project").or_(page.get_by_test_id("task")).or_(
        page.get_by_test_id("workspace-projects")
    ).first.wait_for()
    return page


def phone(
    browser: Browser, live: LiveClient, scene: Scene, path: str, width: int, language: str
) -> Page:
    """The page on a phone with touch, so that its targets have the size for a finger."""
    assert scene.owner.patch("/api/account", {"language": language}).status_code == 200
    context = browser.new_context(
        base_url=live.url, viewport={"width": width, "height": 800}, has_touch=True, is_mobile=True
    )
    token = scene.owner.cookie.removeprefix("mp_session=")
    context.add_cookies([{"name": "mp_session", "value": token, "url": live.url}])
    page = context.new_page()
    page.goto(path)
    page.locator("main h1").first.wait_for()
    return page


INSIDE = """(el) => { const r = el.getBoundingClientRect();
  return r.left >= -0.5 && r.right <= innerWidth + 0.5 && r.top >= -0.5; }"""


def box(page: Page, selector: str) -> FloatRect:
    found = page.locator(selector).first.bounding_box()
    assert found is not None, selector
    return found


@pytest.mark.parametrize("width", [320, 390, 600])
@pytest.mark.parametrize("language", ["en", "de"])
def test_the_menus_of_the_heads_open_inside_the_window(
    browser: Browser, live: LiveClient, scene: Scene, width: int, language: str
) -> None:
    pages = [
        (f"/projects/p/{scene.project}", "project-menu"),
        (f"/projects/w/{scene.workspace.id}", "workspace-menu"),
        (f"/projects/t/{scene.tasks['T-2']['id']}", "task-menu"),
    ]
    page = phone(browser, live, scene, pages[0][0], width, language)
    for path, menu in pages:
        page.goto(path)
        button = page.get_by_test_id(menu)
        button.tap()
        listed = page.locator(".action-menu-list")
        expect(listed).to_be_visible()
        assert listed.evaluate(INSIDE), (path, width)
        for entry in listed.get_by_role("menuitem").all():
            assert entry.evaluate(INSIDE), (path, entry.text_content())
        page.keyboard.press("Escape")
    page.context.close()


@pytest.mark.parametrize("width", [320, 390])
@pytest.mark.parametrize("language", ["en", "de"])
def test_on_a_phone_the_actions_lie_below_the_title_at_the_right_edge(
    browser: Browser, live: LiveClient, scene: Scene, width: int, language: str
) -> None:
    """The title keeps its width: the actions take a row of their own below it, at the right edge
    of the head and as wide as their content."""
    page = phone(browser, live, scene, f"/projects/p/{scene.project}", width, language)
    for path, actions in (
        (f"/projects/p/{scene.project}", ".projects-head-actions"),
        (f"/projects/w/{scene.workspace.id}", ".projects-head-actions"),
        (f"/projects/t/{scene.tasks['T-2']['id']}", ".projects-context-actions"),
    ):
        page.goto(path)
        page.locator(actions).first.wait_for()
        title = box(page, "main h1")
        row = box(page, actions)
        head = page.locator(actions).first.evaluate(
            "el => { const r = el.parentElement.getBoundingClientRect(); return r.right; }"
        )
        assert (
            row["y"] >= title["y"] + title["height"] - 0.5
            or row["x"] >= title["x"] + title["width"]
        ), path
        assert row["x"] + row["width"] == pytest.approx(head, abs=1), path
        # the title is not squeezed into a narrow column beside the actions
        assert title["width"] >= min(200, width - 60), path
        last = page.locator(f"{actions} > *").last.bounding_box()
        assert last is not None
        assert last["x"] + last["width"] == pytest.approx(head, abs=1), path
    page.context.close()


def set_area(live: LiveClient, task_id: str, area: str | None, severity: str | None) -> None:
    sessionmaker: Any = live.app.state.sessionmaker
    with sessionmaker() as db:
        task = db.get(Task, uuid.UUID(task_id))
        assert task is not None
        task.area = area
        task.severity = severity
        db.commit()


# Where the check boxes of the backlog lie and the box that clips them: the box of every element
# whose overflow cuts, up to the card
CHECKS = """() => {
  const found = [];
  const boxes = document.querySelectorAll('[data-testid=backlog-table] input[type=checkbox]');
  for (const input of boxes) {
    const r = input.getBoundingClientRect();
    let el = input.parentElement;
    while (el && !el.classList.contains('card')) {
      const style = getComputedStyle(el);
      if (style.overflowX !== 'visible') {
        const c = el.getBoundingClientRect();
        // room for the focus ring: 2 px wide, 2 px away from the box
        if (r.left - 4 < c.left - 0.5 || r.right + 4 > c.right + 0.5) found.push([r.left, c.left]);
      }
      el = el.parentElement;
    }
  }
  return found;
}"""


@pytest.mark.parametrize("width", [390, 1024, 1280, 1900])
def test_the_check_boxes_of_the_backlog_show_whole(
    browser: Browser, live: LiveClient, scene: Scene, width: int
) -> None:
    page = open_page(browser, live, scene, f"/projects/p/{scene.project}/backlog", width, 900, "de")
    expect(page.get_by_test_id("select-all")).to_be_visible()
    page.get_by_test_id("backlog-table").locator("[data-testid=task-row]").first.wait_for()
    assert page.evaluate(CHECKS) == []
    page.context.close()


@pytest.mark.parametrize("width", [390, 1280, 1900])
@pytest.mark.parametrize("language", ["en", "de"])
def test_a_long_area_takes_two_lines_and_shows_in_full_on_hover(
    browser: Browser, live: LiveClient, scene: Scene, width: int, language: str
) -> None:
    set_area(live, scene.tasks["T-1"]["id"], LONG_AREA, "critical")
    set_area(live, scene.tasks["T-2"]["id"], "web", "low")
    page = open_page(
        browser, live, scene, f"/projects/p/{scene.project}/backlog", width, 900, language
    )
    table = page.get_by_test_id("backlog-table")
    long = table.locator("[data-ref='T-1'] .projects-area > span")
    expect(long).to_have_attribute("title", f"{LONG_AREA} / critical")
    line = long.evaluate("el => parseFloat(getComputedStyle(el).lineHeight)")
    assert long.evaluate("el => el.getBoundingClientRect().height") <= 2 * line + 1
    # the text is cut by its lines, not by the width of the column
    assert long.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    short = table.locator("[data-ref='T-2'] .projects-area > span")
    assert short.evaluate("el => el.getBoundingClientRect().height") <= line + 1
    # the head of the column holds its name
    head = table.locator("th.projects-area-column")
    assert head.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    page.context.close()


@pytest.mark.parametrize(
    ("language", "calm"),
    [("en", "Nothing needs you right now."), ("de", german("overview.nothingWaits"))],
)
def test_the_overview_shows_only_what_waits_for_a_person(
    browser: Browser, live: LiveClient, scene: Scene, language: str, calm: str
) -> None:
    """With no question and nothing to check, the two sections are left out for a single calm line;
    a question brings its section back, without the empty other one."""
    page = open_page(browser, live, scene, f"/projects/p/{scene.project}", 1280, 900, language)
    expect(page.get_by_test_id("nothing-waits")).to_have_text(calm)
    expect(page.get_by_test_id("inbox")).to_have_count(0)
    expect(page.get_by_test_id("check-close")).to_have_count(0)
    expect(page.locator(".projects-section-count", has_text="0")).to_have_count(0)
    _, token = start(scene.worker, "M-1")
    asked(scene.worker, token, "M-1", "Which colors for the launch?", ["Keep", "Change"])
    page.reload()
    expect(page.get_by_test_id("inbox")).to_be_visible()
    expect(page.get_by_test_id("nothing-waits")).to_have_count(0)
    expect(page.get_by_test_id("check-close")).to_have_count(0)
    page.context.close()


@pytest.mark.parametrize("width", [1280, 1900])
def test_the_missions_fill_the_width_of_their_column(
    browser: Browser, live: LiveClient, scene: Scene, width: int
) -> None:
    for title in (LONG_MISSION, "Prices", "Docs", "Release", "Support", "Shop"):
        create_mission(scene.owner, scene.project, title)
    page = open_page(browser, live, scene, f"/projects/p/{scene.project}", width, 1000)
    grid = box(page, "[data-testid=mission-list]")
    cards = page.get_by_test_id("mission-row")
    expect(cards).to_have_count(7)
    page.wait_for_function("() => document.getAnimations().length === 0")
    boxes = [b for b in (c.bounding_box() for c in cards.all()) if b is not None]
    first_row = [b for b in boxes if abs(b["y"] - boxes[0]["y"]) < 0.5]
    assert len(first_row) >= 2
    assert first_row[-1]["x"] + first_row[-1]["width"] == pytest.approx(
        grid["x"] + grid["width"], abs=1
    )
    assert min(b["width"] for b in first_row) >= 240 - 0.5
    # the column on the right starts at the top of the main column
    main = box(page, ".projects-overview-main")
    aside = box(page, "[data-testid=in-progress]")
    assert aside["y"] == pytest.approx(main["y"], abs=1)
    # a title without spaces breaks inside its card, at most three lines, and in full on hover
    link = page.locator("[data-testid=mission-row]", has_text="Rename").get_by_test_id(
        "mission-link"
    )
    name = link.locator(".projects-clamp")
    expect(name).to_have_attribute("title", LONG_MISSION)
    assert name.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    line = name.evaluate("el => parseFloat(getComputedStyle(el).lineHeight)")
    assert name.evaluate("el => el.getBoundingClientRect().height") <= 3 * line + 1
    assert page.evaluate(
        "() => document.documentElement.scrollWidth <= document.body.clientWidth + 1"
    )
    page.context.close()


def test_a_long_task_title_breaks_at_its_separators(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    """A path in a title breaks after a slash rather than inside a word, where the line allows."""
    create_task(
        scene.owner, scene.project, "Fix src/manypens/projects/static/assets/the_backlog_table.tsx"
    )
    page = open_page(browser, live, scene, f"/projects/p/{scene.project}/backlog", 1280, 900)
    cell = page.get_by_test_id("backlog-table").locator("[data-ref='T-5'] .projects-title-cell")
    expect(cell.locator("wbr")).not_to_have_count(0)
    assert cell.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    page.context.close()


@pytest.mark.parametrize("width", [1024, 1366])
def test_on_a_touch_screen_the_search_is_as_high_as_the_filters(
    browser: Browser, live: LiveClient, scene: Scene, width: int
) -> None:
    """A tablet: the shell makes every field at least 44 pixels high for a finger. The search box
    of the board and the backlog takes that height like the filters beside it, and its field stays
    inside the border of the box."""
    context = browser.new_context(
        base_url=live.url, viewport={"width": width, "height": 768}, has_touch=True
    )
    token = scene.owner.cookie.removeprefix("mp_session=")
    context.add_cookies([{"name": "mp_session", "value": token, "url": live.url}])
    page = context.new_page()
    for view in ("board", "backlog"):
        page.goto(f"/projects/p/{scene.project}/{view}")
        page.locator(".projects-search").wait_for()
        # the page has come in: its boxes no longer move
        page.wait_for_function("() => document.getAnimations().length === 0")
        assert page.evaluate("() => matchMedia('(pointer: coarse)').matches")
        search = box(page, ".projects-search")
        field = box(page, ".projects-search input")
        select = box(page, ".projects-filters .filter-select")
        assert search["height"] == pytest.approx(44, abs=0.5), view
        assert search["height"] == pytest.approx(select["height"], abs=0.5), view
        assert search["y"] == pytest.approx(select["y"], abs=1), view
        # the field fills the box inside its border of one pixel
        assert field["y"] >= search["y"] + 0.5, view
        assert field["y"] + field["height"] <= search["y"] + search["height"] - 0.5, view
    context.close()


@pytest.mark.parametrize("width", [1000, 1280, 1440])
@pytest.mark.parametrize("language", ["en", "de"])
def test_the_mission_of_a_task_takes_one_line_in_the_backlog(
    browser: Browser, live: LiveClient, scene: Scene, width: int, language: str
) -> None:
    """The column of the mission keeps room for the number of a mission and for the words of a
    task without one: they stay on one line, so the row keeps its height, and the heads of the
    columns do not lie over each other."""
    page = open_page(
        browser, live, scene, f"/projects/p/{scene.project}/backlog", width, 900, language
    )
    table = page.get_by_test_id("backlog-table")
    expect(table.get_by_test_id("task-row")).to_have_count(3)
    for cell in table.get_by_test_id("task-mission").all():
        content = cell.locator("a, span").first
        line = content.evaluate("el => parseFloat(getComputedStyle(el).lineHeight)")
        assert content.evaluate("el => el.getBoundingClientRect().height") <= line + 1
        right = content.evaluate("el => el.getBoundingClientRect().right")
        assert right <= cell.evaluate("el => el.getBoundingClientRect().right")
    heads = table.locator("thead th").all()
    for first, second in pairwise(heads):
        a, b = first.bounding_box(), second.bounding_box()
        assert a is not None
        assert b is not None
        assert a["x"] + a["width"] <= b["x"] + 0.5
    names = table.locator("thead th").evaluate_all(
        "els => els.map(el => el.scrollWidth <= el.clientWidth + 1)"
    )
    assert all(names), names
    page.context.close()


@pytest.mark.parametrize("language", ["en", "de"])
def test_on_a_phone_the_state_of_a_task_of_a_mission_lies_below_its_title(
    browser: Browser, live: LiveClient, scene: Scene, language: str
) -> None:
    """The state of each task in the list of a mission takes the width of the title below it, not
    the narrow column of the readable ID."""
    _, token = start(scene.worker, "M-1")
    asked(scene.worker, token, "T-2", "Which prices?")
    page = phone(browser, live, scene, f"/projects/m/{scene.mission['id']}", 390, language)
    rows = page.get_by_test_id("mission-task")
    expect(rows).to_have_count(2)
    for row in rows.all():
        title = row.get_by_role("link").bounding_box()
        state = row.get_by_test_id("state").bounding_box()
        assert title is not None
        assert state is not None
        assert state["x"] == pytest.approx(title["x"], abs=1)
        assert state["y"] >= title["y"] + title["height"] - 0.5
        # one line: the state is not broken into a word per line
        assert state["height"] <= 30
    page.context.close()
