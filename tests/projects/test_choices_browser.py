"""The choices of one value on the pages of Projects: every one is the `Select` of the shell (a
button with the role combobox and a listbox), none the select element of the browser. A person
chooses with the keyboard or the pointer, the choice reaches the server, Escape in a dialog closes
only the list, and the list stays inside the window, also on a phone."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest
from playwright.sync_api import Browser, Locator, Page, expect

from projects.agents import connection
from projects.choices import choose, expect_value, listbox, options
from projects.support import LiveClient
from projects.test_access import Scene, bind, make_scene
from projects.test_access_browser import signed_in

pytestmark = pytest.mark.e2e


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    return make_scene(live)


def open_page(
    browser: Browser, live: LiveClient, scene: Scene, path: str, width: int = 1280
) -> Page:
    page = signed_in(browser, live, scene.owner)
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(path)
    return page


def no_native_select(page: Page) -> None:
    expect(page.locator("select")).to_have_count(0)


def inside_the_window(page: Page, select: Locator) -> None:
    """The open list of `select` lies within the window, and the page does not scroll sideways."""
    found = listbox(select)
    expect(found).to_be_visible()
    # The list fades in from a slightly smaller size; measure it once it stands still.
    page.wait_for_function("el => el.getAnimations().length === 0", arg=found.element_handle())
    box = found.bounding_box()
    size = page.viewport_size
    assert box is not None
    assert size is not None
    assert box["x"] >= 0, box
    assert box["y"] >= 0, box
    assert box["x"] + box["width"] <= size["width"], (box, size)
    assert box["y"] + box["height"] <= size["height"], (box, size)
    wider = page.evaluate("() => document.documentElement.scrollWidth - document.body.clientWidth")
    assert wider <= 0, wider


def eventually(check: Callable[[], bool]) -> None:
    """Waits up to five seconds for `check` (a request of the page that is still on its way)."""
    deadline = time.monotonic() + 5
    while not check():
        assert time.monotonic() < deadline, "the server did not get the choice"
        time.sleep(0.1)


def task(scene: Scene, ref: str) -> dict[str, Any]:
    response = scene.owner.get(f"/api/projects/tasks/{scene.tasks[ref]['id']}")
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


def mission_of(scene: Scene, ref: str) -> str | None:
    mission = task(scene, ref)["mission"]
    return None if mission is None else str(mission["id"])


def test_the_mission_of_a_task_is_chosen_with_the_keyboard(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    page = open_page(browser, live, scene, f"/projects/t/{scene.tasks['T-3']['id']}")
    select = page.get_by_test_id("task-mission-select")
    expect(select).to_have_attribute("role", "combobox")
    expect_value(select, "")
    no_native_select(page)
    # The label of the field names the button.
    expect(page.get_by_role("combobox", name="Mission")).to_have_count(1)
    select.focus()
    select.press("ArrowDown")
    expect(select).to_have_attribute("aria-expanded", "true")
    expect(options(select)).to_have_text(["No mission", "M-1 Launch"])
    select.press("ArrowDown")
    select.press("Enter")
    expect(select).to_have_attribute("aria-expanded", "false")
    expect(select).to_be_focused()
    expect_value(select, scene.mission["id"])
    eventually(lambda: mission_of(scene, "T-3") == scene.mission["id"])
    # Back to no mission by typing its first letter; Escape before changes nothing.
    select.press("ArrowUp")
    select.press("Escape")
    expect(select).to_have_attribute("aria-expanded", "false")
    expect_value(select, scene.mission["id"])
    select.press("n")
    select.press("Enter")
    expect_value(select, "")
    eventually(lambda: mission_of(scene, "T-3") is None)
    page.reload()
    expect_value(page.get_by_test_id("task-mission-select"), "")


def test_the_filters_of_the_backlog_are_chosen_with_the_pointer(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    page = open_page(browser, live, scene, f"/projects/p/{scene.project}/backlog")
    expect(page.get_by_test_id("task-row")).to_have_count(3)
    no_native_select(page)
    asked: list[str] = []
    page.on(
        "request",
        lambda request: asked.append(request.url) if "/tasks?" in request.url else None,
    )
    choose(page.get_by_test_id("filter-mission"), label="No mission")
    expect(page.get_by_test_id("task-row")).to_have_count(1)
    expect_value(page.get_by_test_id("filter-mission"), "none")
    assert any("mission=none" in url for url in asked), asked
    # A click next to the open list closes it without a change.
    page.get_by_test_id("filter-state").click()
    expect(listbox(page.get_by_test_id("filter-state"))).to_be_visible()
    page.mouse.click(5, 790)
    expect(page.get_by_test_id("filter-state")).to_have_attribute("aria-expanded", "false")
    expect_value(page.get_by_test_id("filter-state"), "open")


def test_the_selected_tasks_go_to_a_mission_chosen_in_the_list(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    page = open_page(browser, live, scene, f"/projects/p/{scene.project}/backlog", width=390)
    page.locator('[data-testid="task-row"][data-ref="T-3"]').get_by_role("checkbox").check()
    target = page.get_by_test_id("assign-target")
    expect(page.get_by_role("combobox", name="Assign to")).to_have_count(1)
    target.click()
    inside_the_window(page, target)
    # The first entry only says that nothing is chosen yet: it cannot be chosen.
    expect(options(target).first).to_have_attribute("aria-disabled", "true")
    options(target).first.click(force=True)
    expect(target).to_have_attribute("aria-expanded", "true")
    listbox(target).get_by_role("option", name="M-1 Launch").click()
    expect_value(target, scene.mission["id"])
    page.get_by_test_id("assign").click()
    eventually(lambda: mission_of(scene, "T-3") == scene.mission["id"])


def test_a_choice_in_the_selection_bar_keeps_its_place(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    page = open_page(browser, live, scene, f"/projects/p/{scene.project}/backlog")
    page.locator('[data-testid="task-row"][data-ref="T-3"]').get_by_role("checkbox").check()
    target = page.get_by_test_id("assign-target")
    assign = page.get_by_test_id("assign")
    before = [target.bounding_box(), assign.bounding_box()]
    choose(target, label="M-1 Launch")
    after = [target.bounding_box(), assign.bounding_box()]
    assert after == before


def test_a_choice_in_a_dialog_closes_only_its_list_with_escape(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    second = connection(live, scene.owner, scene.workspace.id, "editor")
    second_access = bind(scene.owner, scene.project, second, "worker")
    page = open_page(browser, live, scene, f"/projects/p/{scene.project}/access")
    no_native_select(page)
    page.get_by_test_id("release-open").click()
    dialog = page.get_by_test_id("release-form")
    select = dialog.get_by_test_id("release-access")
    expect_value(select, scene.worker_access)
    select.focus()
    select.press("ArrowDown")
    expect(listbox(select)).to_be_visible()
    select.press("Escape")
    expect(select).to_have_attribute("aria-expanded", "false")
    expect(dialog).to_be_visible()
    no_native_select(page)
    # With the keyboard: the second worker, then the release reaches it.
    select.press("End")
    select.press("Enter")
    expect_value(select, second_access)
    dialog.get_by_test_id("release-ref").fill("T-2")
    dialog.get_by_test_id("release-form-submit").click()
    expect(dialog).to_have_count(0)

    def released() -> bool:
        detail = scene.owner.get(f"/api/projects/{scene.project}/access").json()
        return any(
            r["accessId"] == second_access and r["context"]["ref"] == "T-2" and r["active"]
            for r in detail["releases"]
        )

    eventually(released)


def test_the_role_of_a_new_access_is_chosen_in_its_dialog(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    made = scene.owner.post(
        f"/api/workspaces/{scene.workspace.id}/agents",
        {"handle": "third", "name": "Third", "role": "editor"},
    )
    assert made.status_code == 201, made.text
    third = made.json()["id"]
    page = open_page(browser, live, scene, f"/projects/p/{scene.project}/access", width=390)
    page.get_by_test_id("bind-open").click()
    agent = page.get_by_test_id("bind-agent")
    agent.click()
    inside_the_window(page, agent)
    listbox(agent).locator(f'[role=option][data-value="{third}"]').click()
    role = page.get_by_test_id("bind-role")
    expect_value(role, "worker")
    choose(role, label="Manager")
    expect_value(role, "manager")
    page.get_by_test_id("bind-form-submit").click()
    expect(page.get_by_test_id("bind-form")).to_have_count(0)
    accesses = scene.owner.get(f"/api/projects/{scene.project}/access").json()["accesses"]
    assert [a["role"] for a in accesses if a["agent"] and a["agent"]["id"] == third] == ["manager"]


def test_a_task_moves_to_the_project_chosen_in_the_dialog_on_a_phone(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    context = browser.new_context(
        base_url=live.url,
        viewport={"width": 390, "height": 700},
        has_touch=True,
        is_mobile=True,
    )
    token = scene.owner.cookie.removeprefix("mp_session=")
    context.add_cookies([{"name": "mp_session", "value": token, "url": live.url}])
    page = context.new_page()
    page.goto(f"/projects/t/{scene.tasks['T-3']['id']}")
    page.get_by_test_id("task-menu").click()
    page.get_by_test_id("task-menu-move").click()
    target = page.get_by_test_id("move-target")
    # A finger gets a button and entries of at least 44 px.
    box = target.bounding_box()
    assert box is not None
    assert box["height"] >= 44, box
    target.tap()
    inside_the_window(page, target)
    entry = options(target).first
    entry_box = entry.bounding_box()
    assert entry_box is not None
    assert entry_box["height"] >= 44, entry_box
    entry.tap()
    expect_value(target, scene.other_project)
    page.get_by_test_id("move-task-submit").tap()
    expect(page.get_by_test_id("move-task")).to_have_count(0)
    eventually(lambda: task(scene, "T-3")["project"]["id"] == scene.other_project)


def test_the_access_of_a_start_prompt_is_chosen_in_the_list(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    second = connection(live, scene.owner, scene.workspace.id, "editor")
    second_access = bind(scene.owner, scene.project, second, "worker")
    page = open_page(browser, live, scene, f"/projects/t/{scene.tasks['T-2']['id']}")
    select = page.get_by_test_id("prompt-access")
    expect(select).to_have_accessible_name("Worker agent")
    choose(select, second_access)
    page.get_by_test_id("copy-prompt").click()
    expect(page.get_by_test_id("prompt-text")).to_be_visible()

    def released() -> bool:
        detail = scene.owner.get(f"/api/projects/{scene.project}/access").json()
        return any(
            r["accessId"] == second_access and r["context"]["ref"] == "T-2" and r["active"]
            for r in detail["releases"]
        )

    eventually(released)
