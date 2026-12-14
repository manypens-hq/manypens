"""What an agent does through MCP shows up in the open board without a reload; the agent is listed as a participant
with its name and pointer and disappears after the configured idle time; undo only takes back the own changes of
the person; owners see the activity log, editors and viewers do not."""

import os
import time

import httpx
import pytest
from editor_helpers import BOARD_NAME, create_board, drag, open_board, to_screen, tool
from multi_helpers import local, wait_local
from playwright.sync_api import Browser, expect

from conftest import browser_login
from mcp_client import Agent, text_of

pytestmark = pytest.mark.e2e
IDLE_S = 4  # idle time configured for the test (30 s by default)


@pytest.fixture
def instance(monkeypatch, request):
    monkeypatch.setenv("MP_AGENT_IDLE_SECONDS", str(IDLE_S))
    return request.getfixturevalue("fresh_instance")


def key_for(setup, role: str = "editor", name: str = "Planner") -> str:
    c = setup.client("Anna")
    try:
        r = c.post(
            f"/api/workspaces/{setup.workspace_id}/keys",
            json={"name": name, "role": role, "expiresInDays": 30},
            headers={"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]},
        )
        r.raise_for_status()
        return r.json()["key"]
    finally:
        c.close()


def ok(res):
    assert not res.is_error, text_of(res)
    return res.structured_content


def test_agent_creates_updates_deletes_live(browser: Browser, instance):
    setup = create_board(instance, ("Anna", "Ben", "Carla"), roles={"Carla": "viewer"})
    bid = setup.board_id
    anna = open_board(browser, setup, "Anna")
    agent = Agent(setup.url, key_for(setup))

    # A labeled rectangle, an ellipse, an arrow bound to both
    start = time.monotonic()
    rect, ell, arrow = ok(
        agent.call(
            "draw_create_elements",
            {
                "board_id": bid,
                "elements": [
                    {
                        "id": "r",
                        "type": "rectangle",
                        "x": 200,
                        "y": 150,
                        "width": 180,
                        "height": 80,
                        "label": "Agent start",
                    },
                    {"id": "e", "type": "ellipse", "x": 600, "y": 160, "width": 160, "height": 70},
                    {"type": "arrow", "startBinding": {"elementId": "r"}, "endBinding": {"elementId": "e"}},
                ],
            },
        )
    )["ids"]
    wait_local(anna, lambda s: {rect, ell, arrow} <= set(s), timeout=2.0)
    assert time.monotonic() - start < 2.0
    els = local(anna)
    assert els[arrow]["startBinding"]["elementId"] == rect and els[arrow]["endBinding"]["elementId"] == ell
    assert els[rect]["label"]["text"] == "Agent start"
    participant = anna.locator('[data-testid="participant"][data-name="Planner"]')
    expect(participant).to_be_visible(timeout=2000)
    expect(participant).to_have_attribute("data-agent", "true")
    expect(participant).to_contain_text("Planner (agent)")
    # The agent is a rounded square with the initial "P" of its name, not "PA" from "Planner (agent)"; the opened
    # list names it with its mark
    expect(participant.locator(".dot.agent")).to_have_text("P")
    anna.get_by_test_id("participants-toggle").click()
    expect(anna.get_by_test_id("participants-list")).to_contain_text("Planner (agent)")
    anna.keyboard.press("Escape")
    pointer = anna.locator('[data-testid="remote-pointer"][data-name="Planner (agent)"]')
    expect(pointer).to_be_visible()
    # The pointer is at the element edited last (the arrow between the shapes)
    box = pointer.bounding_box()
    px, py = to_screen(anna, bid, els[arrow]["x"] + els[arrow]["width"] / 2, els[arrow]["y"] + els[arrow]["height"] / 2)
    assert abs(box["x"] - px) < 30 and abs(box["y"] - py) < 30, (box, px, py)

    # A new label, position, and stroke color; the arrow follows
    old_arrow = dict(els[arrow])
    ok(
        agent.call(
            "draw_update_elements",
            {
                "board_id": bid,
                "elements": [{"id": rect, "label": "Changed", "x": 200, "y": 420, "style": {"strokeColor": "#e03131"}}],
            },
        )
    )
    wait_local(
        anna,
        lambda s: (
            s[rect]["y"] == 420
            and s[rect]["label"]["text"] == "Changed"
            and s[rect]["style"]["strokeColor"] == "#e03131"
        ),
        timeout=2.0,
    )
    wait_local(
        anna, lambda s: s[arrow]["y"] != old_arrow["y"] or s[arrow]["height"] != old_arrow["height"], timeout=2.0
    )
    assert local(anna)[arrow]["startBinding"]["elementId"] == rect

    # Anna creates something herself; the agent deletes the ellipse; Anna's undo does not bring it back
    anna.keyboard.press("Escape")
    tool(anna, "rectangle")
    drag(anna, to_screen(anna, bid, 900, 450), to_screen(anna, bid, 1000, 530))
    anna.keyboard.press("Escape")
    wait_local(anna, lambda s: len(s) == 4)
    ok(agent.call("draw_delete_elements", {"board_id": bid, "ids": [ell]}))
    wait_local(anna, lambda s: ell not in s, timeout=2.0)
    data = ok(agent.call("draw_read_board", {"board_id": bid}))
    assert ell not in {e["id"] for e in data["board"]["elements"]}
    anna.keyboard.press("Control+z")
    wait_local(anna, lambda s: len(s) == 2)  # only Anna's rectangle is taken back
    assert ell not in local(anna) and rect in local(anna)
    anna.reload()
    anna.get_by_test_id("board-canvas").wait_for()
    wait_local(anna, lambda s: rect in s and ell not in s)

    # After the idle time the pointer and the participant entry disappear
    expect(anna.locator('[data-testid="participant"][data-name="Planner"]')).to_be_visible()
    expect(anna.locator('[data-testid="participant"][data-name="Planner"]')).to_have_count(
        0, timeout=(IDLE_S + 4) * 1000
    )
    expect(anna.locator('[data-testid="remote-pointer"][data-name="Planner (agent)"]')).to_have_count(0)

    # Invalid data: rejected, the board is unchanged
    before = local(anna)
    res = agent.call(
        "draw_create_elements",
        {
            "board_id": bid,
            "elements": [{"type": "rectangle", "x": 0, "y": 0, "width": 10, "height": 10, "style": {"opacity": 7}}],
        },
    )
    assert res.is_error and "opacity" in text_of(res)
    # A valid change afterward arrives after anything the refused one could have changed; it is the only change
    (added,) = ok(
        agent.call(
            "draw_create_elements",
            {"board_id": bid, "elements": [{"type": "rectangle", "x": 0, "y": 0, "width": 10, "height": 10}]},
        )
    )["ids"]
    wait_local(anna, lambda s: added in s)
    assert {k: v for k, v in local(anna).items() if k != added} == before
    anna.context.close()


def test_action_log_visible_to_owner_only(browser: Browser, instance):
    setup = create_board(instance, ("Anna", "Ben", "Carla"), roles={"Carla": "viewer"})
    bid = setup.board_id
    agent = Agent(setup.url, key_for(setup))
    reader = Agent(setup.url, key_for(setup, "viewer", "Reader"))
    ok(agent.call("draw_list_boards"))
    ok(agent.call("draw_read_board", {"board_id": bid}))
    ids = ok(
        agent.call(
            "draw_create_elements",
            {"board_id": bid, "elements": [{"type": "rectangle", "x": 0, "y": 0, "width": 100, "height": 50}]},
        )
    )["ids"]
    assert reader.call("draw_delete_elements", {"board_id": bid, "ids": ids}).is_error
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    anna = ctx.new_page()
    browser_login(anna, setup.url, setup.emails["Anna"])
    anna.goto(f"{setup.url}/w/{setup.workspace_id}/log")
    log = anna.get_by_test_id("agent-log")
    expect(log.get_by_test_id("log-row")).to_have_count(4)
    denied = log.locator('[data-testid="log-row"][data-result="denied"]')
    expect(denied).to_contain_text("Reader")
    expect(denied).to_contain_text("draw_delete_elements")
    expect(denied).to_contain_text(BOARD_NAME)
    log.get_by_test_id("log-filter-key").select_option(
        label=next(
            o
            for o in log.get_by_test_id("log-filter-key").locator("option").all_inner_texts()
            if o.startswith("Reader")
        )
    )
    expect(log.get_by_test_id("log-row")).to_have_count(1)
    ctx.close()
    for name in ("Ben", "Carla"):
        ctx = browser.new_context()
        page = ctx.new_page()
        browser_login(page, setup.url, setup.emails[name])
        page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
        expect(page.get_by_test_id("workspace-link-members")).to_be_visible()
        expect(page.get_by_test_id("workspace-link-log")).to_have_count(0)
        page.goto(f"{setup.url}/w/{setup.workspace_id}/log")
        expect(page.get_by_test_id("agent-log").get_by_role("alert")).to_be_visible()
        expect(page.get_by_test_id("log-row")).to_have_count(0)
        c = httpx.Client(base_url=setup.url, cookies={k["name"]: k["value"] for k in ctx.cookies()})
        assert c.get(f"/api/workspaces/{setup.workspace_id}/agent-log").status_code == 403
        c.close()
        ctx.close()
    assert os.environ.get("MP_AGENT_IDLE_SECONDS") == str(IDLE_S)
