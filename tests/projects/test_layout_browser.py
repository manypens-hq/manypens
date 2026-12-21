"""The views of a project keep to the width of the screen and every card holds its content: on a
phone (390 pixels) the page uses the whole width and the suggestions of a question in the overview
wrap inside its card; on a desktop (1280 and 1440 pixels) the backlog stays in its card however long
its titles and statuses are. A wide table scrolls inside its card, never the page.

The scene of test_access with a backlog of long titles (one with a file path that cannot wrap), a
run that reports on every task (a long status), and a question with long suggestions, in English
and in German."""

from __future__ import annotations

from typing import Any

import pytest
from playwright.sync_api import Browser, Page, expect

from manypens.core.models import Account
from projects.support import LiveClient
from projects.test_access import Scene, make_scene, start
from projects.test_access_browser import signed_in
from projects.test_reports import asked, reported
from projects.test_work_items import create_task

pytestmark = pytest.mark.e2e

LONG_OPTIONS = [
    "Keep the old colors of the start page and change only the buttons of the price page",
    "Use the new colors everywhere, also on the pages that are not part of the launch yet",
    "Ask the designer first, and wait with the launch until the colors are decided for all",
]

# Every card of the page and how far its content reaches beyond it, ignoring what scrolls inside a
# box of its own (overflow-x auto or scroll): a list of [test ID or class, the overflow in pixels].
OVERFLOWS = """() => {
  const scrolls = (el) => ["auto", "scroll"].includes(getComputedStyle(el).overflowX);
  const found = [];
  for (const card of document.querySelectorAll(".projects-page .card")) {
    const box = card.getBoundingClientRect();
    const name = card.dataset.testid || card.className;
    const wider = card.scrollWidth - card.clientWidth;
    if (wider > 1) found.push([name, wider]);
    for (const el of card.querySelectorAll("*")) {
      let inner = el.parentElement;
      let clipped = false;
      while (inner && inner !== card) {
        if (scrolls(inner)) clipped = true;
        inner = inner.parentElement;
      }
      if (clipped) continue;
      const r = el.getBoundingClientRect();
      if (!r.width) continue;
      const over = Math.max(r.right - box.right, box.left - r.left);
      const part = el.dataset.testid || el.tagName;
      if (over > 1) found.push([name + " > " + part, Math.round(over)]);
    }
  }
  return found;
}"""


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    found = make_scene(live)
    for n in range(4):
        create_task(
            found.owner,
            found.project,
            f"Write the long description of the product number {n} with all its variants",
            missionId=found.mission["id"],
        )
    # A file path in a title cannot wrap: the backlog gets wider than its column.
    create_task(
        found.owner,
        found.project,
        "Fix src/manypens/projects/static/assets/the-backlog-table-of-the-project-page.tsx",
        missionId=found.mission["id"],
    )
    _, token = start(found.worker, "M-1")
    for ref in ("M-1", "T-1", "T-2", "T-5", "T-6", "T-7", "T-8", "T-9"):
        reported(found.worker, token, ref, "progress", "Writing")
    asked(found.worker, token, "M-1", "Which colors for the launch?", LONG_OPTIONS)
    return found


def page_width(page: Page) -> dict[str, Any]:
    """The width of the document, the room for it beside the scroll bar of the page (the width of
    the body: the root element reports the whole window), and the width of the page."""
    found: dict[str, Any] = page.evaluate(
        """() => ({
          scroll: document.scrollingElement.scrollWidth,
          client: document.body.clientWidth,
          page: document.querySelector(".projects-page").getBoundingClientRect().width,
        })"""
    )
    return found


def open_project(browser: Browser, live: LiveClient, scene: Scene, width: int) -> Page:
    page = signed_in(browser, live, scene.workspace.editor)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"/projects/p/{scene.project}")
    expect(page.get_by_test_id("answer-option")).to_have_count(3)
    return page


def open_backlog(page: Page) -> None:
    page.get_by_test_id("project-views").get_by_role("link", name="Backlog").click()
    expect(page.get_by_test_id("task-row")).to_have_count(8)


@pytest.mark.parametrize("width", [390, 1280, 1440])
def test_the_project_page_keeps_to_the_screen_and_its_cards(
    browser: Browser, live: LiveClient, scene: Scene, width: int
) -> None:
    page = open_project(browser, live, scene, width)
    size = page_width(page)
    # The page never scrolls sideways.
    assert size["scroll"] <= size["client"], size
    assert page.evaluate(OVERFLOWS) == []
    if width == 390:
        # The whole width of the window, less the room kept for a scroll bar (the width of the
        # body) and less the margins of the shell.
        assert size["page"] >= size["client"] - 2 * 16 - 1, size
        # The suggestions stand below each other, each inside the card of the question.
        boxes = [o.bounding_box() for o in page.get_by_test_id("answer-option").all()]
        assert all(b is not None for b in boxes)
        lefts = {round(b["x"]) for b in boxes if b is not None}
        assert len(lefts) == 1, boxes
    open_backlog(page)
    size = page_width(page)
    assert size["scroll"] <= size["client"], size
    assert page.evaluate(OVERFLOWS) == []
    # The table stays within its card, scrolled inside it if it has to be.
    card = page.get_by_test_id("backlog-table").locator("xpath=../..").bounding_box()
    table = page.get_by_test_id("backlog-table").bounding_box()
    assert card is not None
    assert table is not None
    assert table["x"] >= card["x"], (table, card)


def test_the_german_page_keeps_to_the_screen_too(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    with live.app.state.sessionmaker() as db:
        account = db.get(Account, scene.workspace.editor.id)
        assert account is not None
        account.language = "de"
        db.commit()
    for width in (390, 1280):
        page = open_project(browser, live, scene, width)
        size = page_width(page)
        assert size["scroll"] <= size["client"], (width, size)
        assert page.evaluate(OVERFLOWS) == [], width
        open_backlog(page)
        size = page_width(page)
        assert size["scroll"] <= size["client"], (width, size)
        assert page.evaluate(OVERFLOWS) == [], width
        page.context.close()


@pytest.mark.parametrize("width", [390, 1280])
def test_words_without_a_break_wrap_inside_their_cards(
    browser: Browser, live: LiveClient, width: int
) -> None:
    """A suggestion of 200 letters without a space (a long path or link) and a goal of a mission
    with a long compound word wrap inside their cards on the overview, on the mission page and in
    the tab of the goal."""
    scene = make_scene(live)
    word = "Supercalifragilisticexpialidocious" * 7
    response = scene.owner.patch(
        f"/api/projects/missions/{scene.mission['id']}", {"goal": f"Find the {word} soon."}
    )
    assert response.status_code == 200, response.text
    _, token = start(scene.worker, "M-1")
    asked(scene.worker, token, "M-1", "Which one?", ["A" * 200, "Short"])
    page = signed_in(browser, live, scene.owner)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"/projects/p/{scene.project}")
    expect(page.get_by_test_id("answer-option")).to_have_count(2)
    size = page_width(page)
    assert size["scroll"] <= size["client"], size
    assert page.evaluate(OVERFLOWS) == []
    page.goto(f"/projects/m/{scene.mission['id']}")
    expect(page.get_by_test_id("answer-option")).to_have_count(2)
    page.get_by_test_id("tab-goal").click()
    expect(page.get_by_test_id("mission-goal")).to_contain_text("Find the")
    size = page_width(page)
    assert size["scroll"] <= size["client"], size
    assert page.evaluate(OVERFLOWS) == []
