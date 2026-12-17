"""The small coloured labels of the pages (the status that needs input, a task done, a run that is
active) keep a contrast of at least 4.5:1 to the card they lie on, in the light and the dark
theme."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Browser, Page, expect

from manypens.projects import pickup
from projects.support import LiveClient
from projects.test_access import Scene, make_scene, start
from projects.test_pickup import rewind
from projects.test_reports import asked, reported

pytestmark = pytest.mark.e2e

# The contrast ratio (WCAG) of the text of `el` to what lies behind it: every colour is resolved by
# painting it on a canvas, and the backgrounds of the element and its ancestors are laid over each
# other from the page down, so that a wash with transparency counts as it is seen.
CONTRAST = """(el) => {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 1;
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  const layers = [];
  for (let node = el; node; node = node.parentElement) {
    layers.unshift(getComputedStyle(node).backgroundColor);
  }
  ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, 1, 1);
  for (const color of layers) { ctx.fillStyle = color; ctx.fillRect(0, 0, 1, 1); }
  const back = [...ctx.getImageData(0, 0, 1, 1).data];
  ctx.fillStyle = getComputedStyle(el).color; ctx.fillRect(0, 0, 1, 1);
  const front = [...ctx.getImageData(0, 0, 1, 1).data];
  const lum = (c) => {
    const [r, g, b] = c.slice(0, 3).map((v) => {
      v /= 255;
      return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const [a, b] = [lum(front), lum(back)].sort((x, y) => y - x);
  return (a + 0.05) / (b + 0.05);
}"""


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    found = make_scene(live)
    _, mission_token = start(found.worker, "M-1")
    asked(found.worker, mission_token, "T-2", "Which prices?")
    _, task_token = start(found.worker, "T-3")
    reported(found.worker, task_token, "T-3", "done", "Finished")
    return found


def themed(browser: Browser, live: LiveClient, scene: Scene, theme: str) -> Page:
    context = browser.new_context(base_url=live.url, viewport={"width": 1280, "height": 900})
    token = scene.owner.cookie.removeprefix("mp_session=")
    context.add_cookies([{"name": "mp_session", "value": token, "url": live.url}])
    context.add_init_script(f"localStorage.setItem('manypens.theme', '{theme}')")
    return context.new_page()


def contrast(page: Page, selector: str) -> float:
    found = page.locator(selector).first
    expect(found).to_be_visible()
    ratio: float = found.evaluate(CONTRAST)
    return ratio


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_labels_of_status_and_state_are_readable(
    browser: Browser, live: LiveClient, scene: Scene, theme: str
) -> None:
    page = themed(browser, live, scene, theme)
    page.goto(f"/projects/m/{scene.mission['id']}")
    label = '[data-testid="mission-task"] .projects-status-needs_input .projects-status-label'
    assert contrast(page, label) >= 4.5
    assert contrast(page, '[data-testid="run-state"].active') >= 4.5
    page.goto(f"/projects/t/{scene.tasks['T-3']['id']}")
    assert contrast(page, ".projects-tone-ok") >= 4.5
    page.context.close()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_run_silent_after_done_stands_out_readably(
    browser: Browser, live: LiveClient, theme: str
) -> None:
    """The note on a task whose run reported done and stopped polling is in the ink of what needs a
    person, not in the grey of the other details, and readable on its card."""
    scene = make_scene(live)
    run_id, token = start(scene.worker, "T-3")
    reported(scene.worker, token, "T-3", "done", "Finished")
    rewind(scene, run_id, last_seen=pickup.DONE_SILENT_AFTER.total_seconds())
    page = themed(browser, live, scene, theme)
    page.goto(f"/projects/p/{scene.project}")
    note = page.get_by_test_id("check-detail")
    expect(note).to_have_class(re.compile(r"\bprojects-silent\b"))
    assert contrast(page, '[data-testid="check-detail"]') >= 4.5
    ink = page.evaluate(
        """() => { const probe = document.createElement("span");
          probe.className = "projects-tone-needs"; document.body.append(probe);
          const color = getComputedStyle(probe).color; probe.remove(); return color; }"""
    )
    assert note.evaluate("el => getComputedStyle(el).color") == ink
    page.context.close()
