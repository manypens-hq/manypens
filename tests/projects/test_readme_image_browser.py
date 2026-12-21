"""The picture of ManyPens Projects in the README (docs/images/manypens-projects-board.png), made by
this module: the board view of a project whose coding agent "Builder" works in a mission, with tasks
in each column (not started, in progress, waits for an answer, reported done), taken as a PNG
in the light theme at twice the pixels of the screen.

The test makes the picture and checks that it has the size of the one in the repository. With
MP_WRITE_README_IMAGE=1 it writes the picture there instead, after a change to the look of
Projects:

    MP_WRITE_README_IMAGE=1 MP_TEST_BROWSERS=chromium scripts/test.sh e2e -- \\
        tests/projects/test_readme_image_browser.py

The pixels depend on the fonts and the version of the browser, so they are not compared.
"""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest
from PIL import Image
from playwright.sync_api import Browser, ViewportSize, expect

from manypens.core.models import Membership
from manypens.core.models import Workspace as CoreWorkspace
from projects.agents import act_as, connection
from projects.support import LiveClient, Person, sign_in
from projects.test_access import bind, start
from projects.test_reports import asked, reported
from projects.test_work_items import create_mission, create_project, create_task

# Chromium only: the picture shows the browser most people use
pytestmark = [pytest.mark.e2e, pytest.mark.only_browser("chromium")]

IMAGE = Path(__file__).resolve().parents[2] / "docs" / "images" / "manypens-projects-board.png"
# The window in CSS pixels; the PNG has twice as many in each direction
WINDOW: ViewportSize = {"width": 1280, "height": 720}
SCALE = 2
# The most this picture takes in the repository and on every page that shows the README
MAX_BYTES = 250_000


def make_project(live: LiveClient) -> tuple[Person, str]:
    """The person Maria, owner of the workspace "Product team" with the project "Website", the
    mission "Launch the new website" with four tasks, and a task of its own. The agent "Builder"
    works in the mission: one task in progress, one with a question, one reported done; the
    fourth task and the one without a mission are not started. Returns Maria and the project."""
    maria = sign_in(live, "Maria")
    with live.app.state.sessionmaker() as db:
        workspace = CoreWorkspace(name="Product team")
        db.add(workspace)
        db.flush()
        db.add(Membership(workspace_id=workspace.id, account_id=maria.id, role="owner"))
        db.commit()
        workspace_id = workspace.id
    project = create_project(maria, workspace_id, "Website")
    mission = create_mission(maria, project, "Launch the new website")
    in_mission = {"missionId": mission["id"]}
    start_page = create_task(maria, project, "Write the start page", **in_mission)
    prices = create_task(maria, project, "Write the price page", **in_mission)
    contact = create_task(maria, project, "Set up the contact form", **in_mission)
    create_task(maria, project, "Translate the pages into German", **in_mission)
    create_task(maria, project, "Check the pages on phones")
    maria.patch(f"/api/projects/tasks/{start_page['id']}", {"branch": "feat/start-page"})
    maria.patch(f"/api/projects/tasks/{contact['id']}", {"branch": "feat/contact-form"})

    builder = connection(live, maria, workspace_id, "editor")
    act_as(maria, builder, name="Builder")
    access = bind(maria, project, builder, "worker")
    released = maria.post(f"/api/projects/access/{access}/releases", in_mission)
    assert released.status_code in (200, 201), released.text
    _, token = start(builder, mission["ref"])
    reported(builder, token, start_page["ref"], "progress", "Hero section and navigation are done")
    asked(builder, token, prices["ref"], "Show monthly or yearly prices first?")
    reported(builder, token, contact["ref"], "done", "The form sends to the support inbox")
    return maria, project


def make_image(browser: Browser, live: LiveClient) -> bytes:
    """The picture as an optimized PNG with a palette."""
    maria, project = make_project(live)
    context = browser.new_context(base_url=live.url, viewport=WINDOW, device_scale_factor=SCALE)
    context.add_init_script("localStorage.setItem('manypens.theme', 'light')")
    token = maria.cookie.removeprefix("mp_session=")
    context.add_cookies([{"name": "mp_session", "value": token, "url": live.url}])
    page = context.new_page()
    try:
        page.goto(f"/projects/p/{project}/board")
        columns = page.get_by_test_id("board-column")
        expect(columns).to_have_count(4)
        for column in ("not_started", "in_progress", "waiting", "reported_done"):
            cards = page.locator(f'[data-testid="board-column"][data-column="{column}"]')
            expect(cards.get_by_test_id("board-card").first).to_be_visible()
        # the pointer rests outside the page, nothing is hovered
        page.mouse.move(0, WINDOW["height"] - 1)
        page.wait_for_timeout(300)
        shot = page.screenshot(animations="disabled", caret="hide")
    finally:
        context.close()
    picture = Image.open(io.BytesIO(shot)).convert("RGB").quantize(colors=256)
    out = io.BytesIO()
    picture.save(out, format="PNG", optimize=True)
    return out.getvalue()


def test_the_readme_image_of_projects_is_made_by_this_module(
    browser: Browser, live: LiveClient, tmp_path: Path
) -> None:
    target = IMAGE if os.environ.get("MP_WRITE_README_IMAGE") == "1" else tmp_path / IMAGE.name
    target.write_bytes(make_image(browser, live))
    with Image.open(target) as made, Image.open(IMAGE) as kept:
        assert made.size == (WINDOW["width"] * SCALE, WINDOW["height"] * SCALE)
        assert kept.size == made.size, f"{IMAGE.name} was not made by this module"
        assert made.mode == kept.mode == "P"
    assert target.stat().st_size <= MAX_BYTES
    assert IMAGE.stat().st_size <= MAX_BYTES
