"""The fixed-width text of the pages of Projects (readable IDs, the times of the history, code in a
description, a branch) is set in the fixed-width font of the shell (--mono), as in the rest of
ManyPens.

The scene is that of the tests of the accesses, with a description and a branch for T-1."""

from __future__ import annotations

import pytest
from conftest import LiveClient
from playwright.sync_api import Browser, expect
from test_access import Scene, make_scene
from test_access_browser import signed_in


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    found = make_scene(live)
    task = found.tasks["T-1"]["id"]
    response = found.owner.patch(
        f"/api/projects/tasks/{task}",
        {"description": "Run `make start` first.", "branch": "feature/start-page"},
    )
    assert response.status_code == 200, response.text
    return found


# The font of every element of the page in fixed-width type, by the rule that sets it, and the
# value of --mono of the shell.
FONTS = """() => {
  const mono = getComputedStyle(document.documentElement).getPropertyValue("--mono").trim();
  const found = {};
  for (const selector of [".projects-ref", ".projects-entry-time", ".projects-markdown code",
                          "code.projects-link-value"]) {
    found[selector] = [...document.querySelectorAll(selector)].map(
      (el) => getComputedStyle(el).fontFamily);
  }
  return { mono, found };
}"""


def test_fixed_width_text_uses_the_mono_font_of_the_shell(
    browser: Browser, live: LiveClient, scene: Scene
) -> None:
    page = signed_in(browser, live, scene.owner)
    page.goto(f"/projects/t/{scene.tasks['T-1']['id']}")
    expect(page.get_by_test_id("history")).to_be_visible()
    expect(page.locator("code.projects-link-value")).to_have_text("feature/start-page")
    in_history = page.evaluate(FONTS)
    # The description is in a tab of its own.
    page.get_by_test_id("tab-description").click()
    expect(page.locator(".projects-markdown code")).to_have_text("make start")
    in_description = page.evaluate(FONTS)
    assert in_history["mono"], in_history
    for selector in in_history["found"]:
        families = in_history["found"][selector] + in_description["found"][selector]
        assert families, selector
        assert set(families) == {in_history["mono"]}, (selector, families)
