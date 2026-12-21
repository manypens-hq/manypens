"""The pages of projects in the dashboard: the start page, the projects of a workspace, and the
views of a project with their addresses (overview, board, backlog, access), the link back above
the title, the overview with what waits for people on the left and what runs on the right, and
the backlog with its selection bar. Owners, editors, and viewers see the same, viewers without
buttons."""

from __future__ import annotations

import re
import uuid

import pytest
from playwright.sync_api import Browser, Dialog, Page, Route, expect

from manypens.projects.models import Task
from projects.choices import choose, expect_options
from projects.support import LiveClient, Person
from projects.test_access import Scene, make_scene, start
from projects.test_access_browser import signed_in
from projects.test_reports import asked, reported
from projects.test_work_items import create_mission, create_task

pytestmark = pytest.mark.e2e


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    found = make_scene(live)
    _, mission_token = start(found.worker, "M-1")
    _, task_token = start(found.worker, "T-3")
    reported(found.worker, mission_token, "T-1", "progress", "Half way")
    asked(found.worker, mission_token, "T-2", "Which prices?")
    reported(found.worker, task_token, "T-3", "done", "Finished")
    return found


def person(scene: Scene, role: str) -> Person:
    return scene.owner if role == "owner" else scene.workspace.member(role)


def open_page(browser: Browser, live: LiveClient, scene: Scene, role: str, path: str) -> Page:
    page = signed_in(browser, live, person(scene, role))
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(path)
    return page


def to_phone(page: Page) -> None:
    """Make the window as narrow as a phone and wait until the shell has its phone form.

    The styles of the page follow the new width at once, but the shell chooses the form of its
    sidebar in a script, after the browser reports the change of the width: until then the
    sidebar of a wide window still takes its room beside the page. Measuring before that sees
    neither layout."""
    page.set_viewport_size({"width": 390, "height": 900})
    expect(page.locator(".app")).to_have_attribute("data-sidebar-form", "small")


def view_names(page: Page) -> list[str]:
    links = page.get_by_test_id("project-views").get_by_role("link")
    expect(links.first).to_be_visible()
    return links.all_inner_texts()


# --- Addresses and the page head -----------------------------------------------------------------


def test_every_view_has_an_address_and_the_tabs_lead_to_them(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    base = f"{live.url}/projects/p/{scene.project}"
    page = open_page(browser, live, scene, "owner", f"/projects/p/{scene.project}")
    assert view_names(page) == ["Overview", "Board", "Backlog", "Agents"]
    expect(page.get_by_test_id("inbox")).to_be_visible()
    views = page.get_by_test_id("project-views")
    for name, suffix, shown in (
        ("Board", "/board", "board"),
        ("Backlog", "/backlog", "backlog"),
        ("Overview", "", "inbox"),
    ):
        views.get_by_role("link", name=name).click()
        expect(page).to_have_url(base + suffix)
        expect(page.get_by_test_id(shown)).to_be_visible()
        expect(views.get_by_role("link", name=name)).to_have_attribute("aria-current", "page")
    views.get_by_role("link", name="Agents").click()
    expect(page).to_have_url(base + "/access")
    # A view reloaded at its address shows the same view.
    page.goto(f"/projects/p/{scene.project}/backlog")
    expect(page.get_by_test_id("backlog")).to_be_visible()
    # The title of the window names the view; the overview is the project itself.
    expect(page).to_have_title("Backlog · Website · ManyPens")
    page.goto(f"/projects/p/{scene.project}/board")
    expect(page).to_have_title("Board · Website · ManyPens")
    page.goto(f"/projects/p/{scene.project}")
    expect(page).to_have_title("Website · ManyPens")


@pytest.mark.parametrize("role", ["editor", "viewer"])
def test_access_is_a_view_for_owners_only(
    browser: Browser, live: LiveClient, scene: Scene, role: str
) -> None:
    page = open_page(browser, live, scene, role, f"/projects/p/{scene.project}")
    assert view_names(page) == ["Overview", "Board", "Backlog"]


def test_the_former_addresses_lead_to_the_new_ones(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    page = open_page(browser, live, scene, "owner", f"/projects/a/{scene.project}")
    expect(page).to_have_url(f"{live.url}/projects/p/{scene.project}/access")
    # The history keeps no step through the former address.
    page.go_back()
    expect(page).not_to_have_url(f"{live.url}/projects/a/{scene.project}")
    # An unknown address leads to the start page (which may lead on to the workspace used last).
    page.goto(f"/projects/p/{scene.project}/nothing")
    expect(page).to_have_url(
        re.compile(rf"^{re.escape(live.url)}/projects(/w/{scene.workspace.id})?$")
    )


def test_one_link_leads_back_from_a_project_and_none_from_the_list(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    page = open_page(browser, live, scene, "viewer", f"/projects/p/{scene.project}/board")
    back = page.get_by_test_id("back")
    expect(back).to_have_count(1)
    expect(back).to_have_text("Projects")
    back.click()
    expect(page).to_have_url(f"{live.url}/projects/w/{scene.workspace.id}")
    expect(page.get_by_test_id("project-list")).to_be_visible()
    expect(page.get_by_test_id("back")).to_have_count(0)


# --- The start page and the projects of a workspace ---------------------------------------------


def test_the_start_page_leads_to_the_workspace_used_last(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    page = open_page(browser, live, scene, "viewer", f"/projects/w/{scene.workspace.id}")
    expect(page.get_by_test_id("project-list")).to_be_visible()
    # The shell keeps the workspace in the browser once it has confirmed it.
    page.wait_for_function("localStorage.getItem('manypens.workspace') !== null")
    page.goto("/projects")
    expect(page).to_have_url(f"{live.url}/projects/w/{scene.workspace.id}")
    # Without a workspace in the browser the start page shows the workspaces as cards. A browser of
    # its own, so that the shell of the page before cannot store the workspace again.
    expect(page.get_by_test_id("project-list")).to_be_visible()
    page.context.close()
    page = open_page(browser, live, scene, "viewer", "/projects")
    cards = page.get_by_test_id("workspace-row")
    expect(cards).to_have_count(1)
    expect(cards).to_contain_text("Viewer")
    cards.get_by_role("link").click()
    expect(page).to_have_url(f"{live.url}/projects/w/{scene.workspace.id}")


def test_the_list_shows_progress_and_open_questions(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    page = open_page(browser, live, scene, "owner", f"/projects/w/{scene.workspace.id}")
    expect(page.get_by_test_id("project-count")).to_have_text("2 projects")
    row = page.locator(f'[data-testid="project-row"][data-id="{scene.project}"]')
    expect(row.get_by_test_id("project-open-tasks")).to_have_text("Open tasks: 3 of 3")
    expect(row.get_by_test_id("project-waiting")).to_have_text("1 open question")
    other = page.locator(f'[data-testid="project-row"][data-id="{scene.other_project}"]')
    expect(other.get_by_test_id("project-waiting")).to_have_text("No open questions")
    # A task set done counts as progress.
    scene.owner.patch(f"/api/projects/tasks/{scene.tasks['T-3']['id']}", {"state": "done"})
    page.reload()
    expect(row.get_by_test_id("project-open-tasks")).to_have_text("Open tasks: 2 of 3")
    # Viewers see no open questions: they may not answer them.
    viewer = open_page(browser, live, scene, "viewer", f"/projects/w/{scene.workspace.id}")
    found = viewer.locator(f'[data-testid="project-row"][data-id="{scene.project}"]')
    expect(found.get_by_test_id("project-waiting")).to_have_text("No open questions")


def test_a_project_is_created_in_a_dialog(browser: Browser, live: LiveClient, scene: Scene) -> None:
    page = open_page(browser, live, scene, "editor", f"/projects/w/{scene.workspace.id}")
    page.get_by_test_id("create-project-open").click()
    dialog = page.get_by_test_id("create-project")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_test_id("create-project-title")).to_be_focused()
    # The name keeps to the length the server allows for the name of a project.
    expect(dialog.get_by_test_id("create-project-title")).to_have_attribute("maxlength", "100")
    dialog.get_by_test_id("create-project-title").fill("Newsletter")
    dialog.get_by_test_id("create-project-text").fill("Monthly mail")
    dialog.get_by_test_id("create-project-submit").click()
    expect(page.locator("h1")).to_have_text("Newsletter")
    expect(page).to_have_url(f"{live.url}/projects/p/" + page.url.rsplit("/", 1)[1])
    viewer = open_page(browser, live, scene, "viewer", f"/projects/w/{scene.workspace.id}")
    expect(viewer.get_by_test_id("project-list")).to_be_visible()
    expect(viewer.get_by_test_id("create-project-open")).to_have_count(0)


# --- The overview --------------------------------------------------------------------------------


def refs(page: Page, test_id: str) -> list[str]:
    items = page.get_by_test_id(test_id)
    return [items.nth(i).get_attribute("data-ref") or "" for i in range(items.count())]


def test_the_overview_splits_what_waits_from_what_runs(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    page = open_page(browser, live, scene, "owner", f"/projects/p/{scene.project}")
    inbox = page.get_by_test_id("inbox")
    expect(inbox.get_by_test_id("question")).to_have_count(1)
    expect(inbox.get_by_test_id("question-text")).to_have_text("Which prices?")
    expect(page.get_by_test_id("check-item")).to_have_count(1)
    expect(page.get_by_test_id("progress-item")).to_have_count(1)
    left, right = refs(page, "check-item"), refs(page, "progress-item")
    assert left == ["T-3"]
    assert right == ["T-1"]
    assert not set(left) & set(right)
    expect(page.get_by_test_id("mission-row")).to_have_attribute("data-ref", "M-1")
    expect(page.get_by_test_id("mission-row")).to_contain_text("0 of 2 tasks done")
    # One task is counted as one.
    single = create_mission(scene.owner, scene.project, "Polish")
    create_task(scene.owner, scene.project, "Round the corners", missionId=single["id"])
    page.reload()
    expect(page.locator('[data-testid="mission-row"][data-ref="M-2"]')).to_contain_text(
        "0 of 1 task done"
    )

    # "Mark as done" closes the task: it leaves "Check and close", which leaves the page once empty.
    page.get_by_test_id("check-done").click()
    expect(page.get_by_test_id("check-item")).to_have_count(0)
    expect(page.get_by_test_id("check-close")).to_have_count(0)
    expect(page.get_by_test_id("inbox")).to_be_visible()


def test_viewers_see_the_overview_without_buttons(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    page = open_page(browser, live, scene, "viewer", f"/projects/p/{scene.project}")
    expect(page.get_by_test_id("check-item")).to_have_count(1)
    expect(page.get_by_test_id("progress-item")).to_have_count(1)
    expect(page.get_by_test_id("check-open")).to_have_count(1)
    for test_id in ("check-done", "project-menu", "create-mission-open", "create-task-open"):
        expect(page.get_by_test_id(test_id)).to_have_count(0)
    expect(page.get_by_test_id("inbox").locator("button")).to_have_count(0)


def test_editors_create_but_only_owners_delete(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    page = open_page(browser, live, scene, "editor", f"/projects/p/{scene.project}")
    page.get_by_test_id("project-menu").click()
    expect(page.get_by_test_id("project-menu-edit")).to_be_visible()
    expect(page.get_by_test_id("project-menu-delete")).to_have_count(0)
    page.keyboard.press("Escape")
    page.get_by_test_id("create-task-open").click()
    page.get_by_test_id("create-task-title").fill("Write the about page")
    # The text fields count their characters up to the limit of the server.
    description = page.get_by_test_id("create-task-text")
    expect(description).to_have_attribute("maxlength", "20000")
    description.fill("About us")
    expect(page.get_by_test_id("create-task-count")).to_have_text("8 / 20,000 characters")
    page.get_by_test_id("create-task-submit").click()
    expect(page.get_by_test_id("create-task")).to_have_count(0)
    # The new task has no mission, so the overview does not list it: the page says where it went.
    created = page.get_by_test_id("task-created")
    expect(created).to_have_text("T-5 created, in the backlog.")
    created.get_by_role("link", name="T-5").click()
    expect(page.get_by_test_id("task-ref")).to_have_text("T-5")
    page.go_back()
    page.get_by_test_id("create-mission-open").click()
    expect(page.get_by_test_id("create-mission-text")).to_have_attribute("maxlength", "4000")
    expect(page.get_by_test_id("create-mission-count")).to_have_text("0 / 4,000 characters")
    page.keyboard.press("Escape")
    page.get_by_test_id("project-views").get_by_role("link", name="Backlog").click()
    expect(page.get_by_test_id("task-row")).to_have_count(4)


def test_deleting_a_project_asks_first_in_a_dialog(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    page = open_page(browser, live, scene, "owner", f"/projects/p/{scene.project}")
    dialogs: list[str] = []

    def refuse(dialog: Dialog) -> None:
        dialogs.append(dialog.message)
        dialog.dismiss()

    page.on("dialog", refuse)
    page.get_by_test_id("project-menu").click()
    page.get_by_test_id("project-menu-delete").click()
    confirm = page.get_by_test_id("delete-project")
    expect(confirm).to_be_visible()
    # Cancel keeps the project.
    confirm.get_by_role("button", name="Cancel").click()
    expect(confirm).to_have_count(0)
    expect(page).to_have_url(f"{live.url}/projects/p/{scene.project}")
    page.get_by_test_id("project-menu").click()
    page.get_by_test_id("project-menu-delete").click()
    page.get_by_test_id("delete-project").get_by_role("button", name="Delete").click()
    expect(page).to_have_url(f"{live.url}/projects/w/{scene.workspace.id}")
    expect(page.get_by_test_id("project-row")).to_have_count(1)
    assert dialogs == []


# --- The backlog ---------------------------------------------------------------------------------


def test_tasks_are_assigned_to_closed_missions_too(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    closed = create_mission(scene.owner, scene.project, "Polish")
    response = scene.owner.patch(f"/api/projects/missions/{closed['id']}", {"state": "done"})
    assert response.status_code == 200, response.text
    page = open_page(browser, live, scene, "editor", f"/projects/p/{scene.project}/backlog")
    page.locator('[data-testid="task-row"][data-ref="T-3"]').get_by_role("checkbox").check()
    expect_options(
        page.get_by_test_id("assign-target"), ["…", "M-1 Launch", "M-2 Polish", "New mission…"]
    )


def test_the_selection_bar_shows_only_while_tasks_are_selected(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    page = open_page(browser, live, scene, "editor", f"/projects/p/{scene.project}/backlog")
    expect(page.get_by_test_id("task-row")).to_have_count(3)
    expect(page.get_by_test_id("selection")).to_have_count(0)
    row = page.locator('[data-testid="task-row"][data-ref="T-3"]')
    row.get_by_role("checkbox").check()
    bar = page.get_by_test_id("selection")
    expect(bar).to_contain_text("1 selected")
    expect(row).to_have_attribute("data-selected", "true")
    choose(bar.get_by_test_id("assign-target"), label="M-1 Launch")
    bar.get_by_test_id("assign").click()
    expect(row.get_by_test_id("task-mission")).to_have_text("M-1")
    expect(page.get_by_test_id("selection")).to_have_count(0)
    viewer = open_page(browser, live, scene, "viewer", f"/projects/p/{scene.project}/backlog")
    expect(viewer.get_by_test_id("task-row")).to_have_count(3)
    expect(viewer.get_by_role("checkbox")).to_have_count(0)


# --- Phones --------------------------------------------------------------------------------------

# Every control of a view a finger may tap, and its size: [test ID or tag, width, height].
TARGETS = """(selector) => [...document.querySelectorAll(selector)]
  .map(el => [el, el.getBoundingClientRect()])
  .filter(([, r]) => r.width > 0)
  .map(([el, r]) => [
    el.dataset.testid || el.className || el.tagName, Math.round(r.width), Math.round(r.height)
  ])"""
CONTROLS = (
    ".projects-page button, .projects-search,"
    " .projects-page input:not([type=checkbox]):not(.projects-search input),"
    " .projects-page .view-tabs a, .projects-back a, .projects-check, a.projects-button-link"
)


WIDE = """() => [...document.querySelectorAll("body *")]
  .filter(e => e.getBoundingClientRect().right > 392)
  .slice(0, 12)
  .map(e => (e.dataset.testid || e.className || e.tagName)
    + " " + Math.round(e.getBoundingClientRect().right))"""


# The area that really takes a tap for each element: the points around it where the element
# (or what is inside it) is hit, as [test ID or class, width, height]. Unlike the box this sees
# an area cut by a scrolling parent and one grown by a pseudo-element.
HIT_AREAS = """(selector) => [...document.querySelectorAll(selector)]
  .filter(el => el.getBoundingClientRect().width > 0)
  .map(el => {
    el.scrollIntoView({block: "center", inline: "nearest"});
    const r = el.getBoundingClientRect();
    let left = Infinity, right = -Infinity, top = Infinity, bottom = -Infinity, holes = 0;
    for (let x = Math.floor(r.left) - 30; x <= r.right + 30; x++) {
      for (let y = Math.floor(r.top) - 30; y <= r.bottom + 30; y++) {
        const hit = document.elementFromPoint(x, y);
        const mine = hit && (hit === el || el.contains(hit));
        if (mine) {
          left = Math.min(left, x); right = Math.max(right, x);
          top = Math.min(top, y); bottom = Math.max(bottom, y);
        } else if (x >= r.left && x < r.right && y >= r.top && y < r.bottom) {
          holes++;
        }
      }
    }
    return [el.dataset.testid || el.className, right - left + 1, bottom - top + 1, holes];
  })"""

# The top of the title of a card opens the task: the area of a chip above it ends before the text.
TITLE_TOPS = """() => [...document.querySelectorAll('[data-testid="board-card-title"]')]
  .filter(el => el.getBoundingClientRect().width > 0)
  .map(el => {
    el.scrollIntoView({block: "center"});
    const r = el.getClientRects()[0];
    for (let x = Math.ceil(r.left); x < r.right; x += 2) {
      const hit = document.elementFromPoint(x, r.top + 1);
      const mine = hit && (hit === el || el.contains(hit));
      if (!mine) return [el.textContent, x - r.left, hit && hit.className];
    }
    return null;
  })
  .filter(found => found !== null)"""


def small_targets(page: Page) -> list[list[object]]:
    found: list[list[object]] = page.evaluate(TARGETS, CONTROLS)
    found += page.evaluate(HIT_AREAS, ".projects-check, a.projects-chip")
    small = [t for t in found if int(str(t[1])) < 44 or int(str(t[2])) < 44]
    # A tap anywhere on a control reaches it: nothing else covers a part of it.
    covered = [t for t in found if len(t) > 3 and int(str(t[3])) > 0]
    titles: list[list[object]] = page.evaluate(TITLE_TOPS)
    return small + covered + titles


@pytest.mark.parametrize("role", ["owner", "viewer"])
def test_a_finger_reaches_every_control_on_a_phone(
    browser: Browser, live: LiveClient, scene: Scene, role: str
) -> None:
    page = open_page(browser, live, scene, role, f"/projects/w/{scene.workspace.id}")
    to_phone(page)
    expect(page.get_by_test_id("project-row")).to_have_count(2)
    assert small_targets(page) == []
    for view, shown in (("", "inbox"), ("/board", "board"), ("/backlog", "backlog")):
        page.goto(f"/projects/p/{scene.project}{view}")
        expect(page.get_by_test_id(shown)).to_be_visible()
        page.wait_for_load_state("networkidle")
        assert small_targets(page) == [], view


@pytest.mark.parametrize("size", [(768, 1024), (1024, 768)])
def test_a_finger_reaches_every_control_on_a_tablet(
    browser: Browser, live: LiveClient, scene: Scene, size: tuple[int, int]
) -> None:
    """A tablet with touch is wider than a phone, but a finger is not smaller: its controls take the
    same area as on a phone, held either way."""
    context = browser.new_context(
        base_url=live.url,
        viewport={"width": size[0], "height": size[1]},
        has_touch=True,
        is_mobile=True,
    )
    token = scene.owner.cookie.removeprefix("mp_session=")
    context.add_cookies([{"name": "mp_session", "value": token, "url": live.url}])
    create_task(scene.owner, scene.other_project, "Count the prices")
    page = context.new_page()
    page.goto(f"/projects/w/{scene.workspace.id}")
    expect(page.get_by_test_id("project-row")).to_have_count(2)
    assert small_targets(page) == []
    pages = [
        (f"/projects/p/{scene.project}", "inbox"),
        (f"/projects/p/{scene.project}/board", "board"),
        (f"/projects/p/{scene.project}/backlog", "backlog"),
        (f"/projects/m/{scene.mission['id']}", "mission"),
        (f"/projects/t/{scene.tasks['T-2']['id']}", "task"),
        (f"/projects/p/{scene.project}/access", "access"),
        # Rows without a status line are lower: the area of a check box still takes a finger.
        (f"/projects/p/{scene.other_project}/backlog", "backlog"),
    ]
    for path, shown in pages:
        page.goto(path)
        expect(page.get_by_test_id(shown)).to_be_visible()
        page.wait_for_load_state("networkidle")
        assert small_targets(page) == [], path
    # The switches of a manager access, with the row that is their label.
    page.goto(f"/projects/p/{scene.project}/access")
    switch = page.get_by_test_id("may-plan")
    found = switch.bounding_box()
    assert found is not None
    assert found["width"] >= 44
    row = switch.locator("xpath=ancestor::label[1]").bounding_box()
    assert row is not None
    assert row["height"] >= 44
    context.close()


def test_the_backlog_keeps_its_table_on_a_phone(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    page = open_page(browser, live, scene, "editor", f"/projects/p/{scene.project}/backlog")
    to_phone(page)
    table = page.get_by_test_id("backlog-table")
    expect(table.locator("thead")).to_be_visible()
    expect(table.locator("th")).to_have_count(8)
    # The table scrolls sideways inside its card; the page does not.
    width = page.evaluate("[document.scrollingElement.scrollWidth, document.body.clientWidth]")
    assert width[0] <= width[1], (width, page.evaluate(WIDE))
    page.get_by_test_id("select-all").check()
    expect(page.get_by_test_id("selection")).to_contain_text("3 selected")
    page.get_by_label("Select T-2").uncheck()
    expect(page.get_by_test_id("selection")).to_contain_text("2 selected")


def test_a_long_name_wraps_on_a_phone(browser: Browser, live: LiveClient, scene: Scene) -> None:
    name = "Thelongnameofaprojectwithoutanyplacetobreakit" * 2
    assert len(name) <= 100
    assert scene.owner.patch(f"/api/projects/{scene.project}", {"name": name}).status_code == 200
    page = open_page(browser, live, scene, "viewer", f"/projects/p/{scene.project}")
    to_phone(page)
    for view in ("", "/board", "/backlog"):
        page.goto(f"/projects/p/{scene.project}{view}")
        expect(page.locator("h1")).to_have_text(name)
        width = page.evaluate("[document.scrollingElement.scrollWidth, document.body.clientWidth]")
        assert width[0] <= width[1], (view, width)


def test_a_mission_with_one_task_done_is_named_in_the_singular(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    single = create_mission(scene.owner, scene.project, "Polish")
    task = create_task(scene.owner, scene.project, "Round the corners", missionId=single["id"])
    scene.owner.patch(f"/api/projects/tasks/{task['id']}", {"state": "done"})
    page = open_page(browser, live, scene, "viewer", f"/projects/p/{scene.project}")
    item = page.locator('[data-testid="check-item"][data-ref="M-2"]')
    expect(item.get_by_test_id("check-detail")).to_have_text("Its 1 task is done")


# --- The state of a page that cannot be shown ----------------------------------------------------


def test_a_page_that_cannot_be_shown_says_so_in_its_heading(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    page = open_page(
        browser, live, scene, "editor", "/projects/m/00000000-0000-4000-8000-000000000000"
    )
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_have_count(1)
    expect(heading).to_have_attribute("data-testid", "no-access")
    expect(heading.get_by_role("alert")).to_have_text(
        "This mission does not exist, or you have no access to it."
    )

    def down(route: Route) -> None:
        route.fulfill(status=502, body="")

    page.route(re.compile(re.escape(f"/api/projects/missions/{scene.mission['id']}") + "$"), down)
    page.goto(f"/projects/m/{scene.mission['id']}")
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_have_count(1)
    expect(heading).to_have_attribute("data-testid", "load-failure")
    expect(heading).not_to_be_empty()
    page.unroute(re.compile(re.escape(f"/api/projects/missions/{scene.mission['id']}") + "$"))
    page.get_by_role("button", name="Try again").click()
    expect(page.get_by_role("heading", level=1)).to_contain_text(scene.mission["title"])


def test_the_backlog_shows_the_source_of_a_task_on_a_phone(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    with live.app.state.sessionmaker() as db:
        task = db.get(Task, uuid.UUID(scene.tasks["T-1"]["id"]))
        assert task is not None
        task.source_ref = "ISSUE-4"
        db.commit()
    page = open_page(browser, live, scene, "editor", f"/projects/p/{scene.project}/backlog")
    row = page.get_by_test_id("backlog-table").locator("[data-ref='T-1']")
    # A wide window: the source in its column, after the number of the task
    expect(row.locator("td.projects-source")).to_have_text("ISSUE-4")
    expect(row.get_by_test_id("task-source")).to_be_hidden()
    # A phone: the column would lie beyond the edge of the screen; the source stands below the
    # title, in sight
    to_phone(page)
    expect(row.locator("td.projects-source")).to_be_hidden()
    below = row.get_by_test_id("task-source")
    expect(below).to_have_text("ISSUE-4")
    box = below.bounding_box()
    assert box is not None
    assert 0 <= box["x"] <= 390 - box["width"], box
