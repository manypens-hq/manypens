"""The pages of a task and a mission in the browser: every member reads in the history who released
the context, a person by name.

The scene is that of the tests of the accesses: mission M-1 with T-1 and T-2, T-3 without a
mission; the owner released T-1, T-3, and M-1 to the worker access."""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, Page, expect

from projects.support import LiveClient
from projects.test_access import Scene, make_scene
from projects.test_access_browser import signed_in

pytestmark = pytest.mark.e2e


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    return make_scene(live)


def task_page(browser: Browser, live: LiveClient, scene: Scene, role: str) -> Page:
    page = signed_in(browser, live, scene.workspace.member(role))
    page.goto(f"/projects/t/{scene.tasks['T-1']['id']}")
    expect(page.get_by_test_id("history")).to_be_visible()
    return page


@pytest.mark.parametrize("role", ["owner", "editor", "viewer"])
def test_every_member_reads_who_released_the_task(
    browser: Browser, live: LiveClient, scene: Scene, role: str
) -> None:
    page = task_page(browser, live, scene, role)
    expect(page.get_by_test_id("plan-change")).to_have_text(
        ["owner released T-1 to the worker access"]
    )
    page.goto(f"/projects/m/{scene.mission['id']}")
    page.get_by_test_id("tab-history").click()
    expect(page.get_by_test_id("plan-change")).to_have_text(
        ["owner released T-1 to the worker access", "owner released M-1 to the worker access"]
    )
