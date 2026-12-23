"""Agents in the pages of a workspace: the members list people and agents together; owners and editors add an agent
and change it on its page (details, instructions with their versions and what each changed, disabling), only owners
set its switches and choose the agents of a key; viewers see the agents but not their pages. The action log and the
participants of a board show the agent with the key it works through. The pages keep their layout in the light and
the dark scheme at the width of a desktop, a small laptop, and a phone."""

import pytest
from editor_helpers import create_board, open_board
from playwright.sync_api import Browser, Page, expect
from select_helpers import choose

from conftest import api_set_language, browser_login, interface_texts
from mcp_client import Agent, text_of

pytestmark = pytest.mark.e2e


def open_page(browser: Browser, setup, name: str, path: str, width: int = 1280, theme: str = "light") -> Page:
    """A page of the workspace (members, keys, log, or below the members) in the browser of the member `name`."""
    ctx = browser.new_context(viewport={"width": width, "height": 900}, color_scheme=theme)
    page = ctx.new_page()
    browser_login(page, setup.url, setup.emails[name])
    page.evaluate(f"localStorage.setItem('manypens.theme', '{theme}')")
    page.goto(f"{setup.url}/w/{setup.workspace_id}/{path}")
    expect(page.get_by_test_id("workspace-page")).to_be_visible()
    return page


def api(setup, name: str = "Anna"):
    """A signed-in API client of the member `name`, with the CSRF token in its headers."""
    c = setup.client(name)
    c.headers["X-CSRF-Token"] = c.get("/api/session").json()["csrfToken"]
    return c


def new_agent(setup, handle: str, role: str = "editor", by: str = "Anna", **more) -> dict:
    c = api(setup, by)
    try:
        r = c.post(
            f"/api/workspaces/{setup.workspace_id}/agents",
            json={"handle": handle, "name": handle.capitalize(), "role": role, **more},
        )
        r.raise_for_status()
        return r.json()
    finally:
        c.close()


def new_key(setup, name: str = "Desktop", agents: list[str] = ()) -> tuple[str, str]:
    """A key of the owner Anna that may act as `agents`: its plain text and its ID."""
    c = api(setup)
    try:
        r = c.post(
            f"/api/workspaces/{setup.workspace_id}/keys",
            json={"name": name, "role": "editor", "expiresInDays": 30},
        )
        r.raise_for_status()
        key = r.json()
        if agents:
            c.put(
                f"/api/workspaces/{setup.workspace_id}/keys/{key['id']}/agents",
                json={"agents": list(agents)},
            ).raise_for_status()
        return key["key"], key["id"]
    finally:
        c.close()


def ok(res):
    assert not res.is_error, text_of(res)
    return res.structured_content


def test_the_owner_adds_an_agent_and_changes_it_on_its_page(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Ben"))
    anna = open_page(browser, setup, "Anna", "members")
    members = anna.get_by_test_id("members")
    expect(members.get_by_role("heading", level=1)).to_have_text("Members")
    expect(members.locator(".page-lead")).to_have_text("2 members")
    expect(members.get_by_test_id("agent-row")).to_have_count(0)

    # The dialog suggests a handle from the name until the handle is edited
    members.get_by_test_id("add-agent-open").click()
    form = anna.get_by_test_id("add-agent")
    expect(form).to_have_accessible_name("Add agent")
    expect(form.locator("#agent-new-name")).to_be_focused()
    form.locator("#agent-new-name").fill("Research Bot")
    expect(form.locator("#agent-new-handle")).to_have_value("research-bot")
    form.locator("#agent-new-handle").fill("Tom!")
    form.locator("button[type=submit]").click()
    expect(form.get_by_test_id("form-error")).to_have_text(interface_texts("en")["error.handle_invalid"])
    form.locator("#agent-new-handle").fill("tom")
    choose(form.locator("#agent-new-role"), "viewer")
    form.locator("button[type=submit]").click()

    # The page of the new agent
    page = anna.get_by_test_id("agent-page")
    expect(page.get_by_role("heading", level=1)).to_have_text("Research Bot")
    expect(page.get_by_test_id("agent-handle")).to_have_text("@tom")
    assert anna.url.startswith(f"{setup.url}/w/{setup.workspace_id}/members/")
    expect(anna).to_have_title("Research Bot · Team A · ManyPens")
    expect(anna.get_by_test_id("nav-members")).to_have_attribute("aria-current", "page")
    expect(page.locator("#agent-handle-field")).to_have_attribute("readonly", "")
    # A new agent starts with an empty first version of its instructions
    expect(page.get_by_test_id("agent-version")).to_have_count(1)
    expect(page.get_by_test_id("diff-none")).to_have_text("This version has no text.")
    expect(page.get_by_test_id("agent-instructions")).to_contain_text("No instructions yet.")

    # Name, role, and color
    page.locator("#agent-name").fill("Tom")
    choose(page.locator("#agent-role"), "editor")
    page.get_by_test_id("agent-colors").get_by_role("radio", name="#2f9e44").check()
    page.get_by_test_id("agent-save-details").click()
    expect(page.get_by_test_id("agent-saved")).to_have_text("The details are saved.")
    expect(page.get_by_role("heading", level=1)).to_have_text("Tom")
    expect(page.get_by_test_id("agent-save-details")).to_be_disabled()

    # Two more versions of the instructions, and what the last one changed
    text = page.get_by_test_id("agent-text")
    text.fill("# Role\nYou plan.\nBe brief.")
    expect(page.get_by_test_id("agent-text-size")).to_have_text("0.0 of 16 KiB")
    page.get_by_test_id("agent-save-text").click()
    expect(page.get_by_test_id("agent-saved")).to_have_text("The instructions are saved as a new version.")
    expect(page.get_by_test_id("agent-version")).to_have_count(2)
    expect(page.get_by_test_id("agent-version-view")).to_contain_text("Version 2 against version 1")
    expect(page.get_by_test_id("diff-summary")).to_have_text("3 lines added")
    text.fill("# Role\nYou plan and review.\nBe brief.")
    page.get_by_test_id("agent-save-text").click()
    expect(page.get_by_test_id("agent-version")).to_have_count(3)
    expect(page.get_by_test_id("agent-instructions")).to_contain_text("Version 3, by Anna")
    view = page.get_by_test_id("agent-version-view")
    expect(view).to_have_attribute("data-version", "3")
    expect(view).to_contain_text("Version 3 against version 2")
    expect(page.get_by_test_id("diff-summary")).to_have_text("1 line added · 1 line removed")
    expect(view.locator('.diff-line[data-kind="removed"]')).to_have_text(["−removed:You plan."])
    expect(view.locator('.diff-line[data-kind="added"]')).to_have_text(["+added:You plan and review."])
    page.locator('[data-testid="agent-version"][data-version="2"]').click()
    expect(view).to_have_attribute("data-version", "2")
    expect(view.locator('.diff-line[data-kind="added"]')).to_have_count(3)
    # Too long for the server: the page says so before it sends
    text.fill("x" * (16 * 1024 + 1))
    expect(page.get_by_test_id("agent-save-text")).to_be_disabled()
    expect(text).to_have_attribute("aria-invalid", "true")
    page.get_by_test_id("agent-text-reset").click()
    expect(text).to_have_value("# Role\nYou plan and review.\nBe brief.")

    # The switches of the owner
    switch = page.get_by_test_id("agent-mcp-managed")
    expect(switch).to_have_accessible_name("May be changed over MCP")
    expect(switch).not_to_be_checked()
    switch.check()
    expect(page.get_by_test_id("agent-saved")).to_have_text("The switch is saved.")
    anna.reload()
    expect(anna.get_by_test_id("agent-mcp-managed")).to_be_checked()
    expect(anna.get_by_test_id("agent-may-manage")).not_to_be_checked()

    # Disabling asks first; the agent stays in the list as disabled and is enabled again
    anna.get_by_test_id("agent-disable").click()
    question = anna.get_by_test_id("agent-disable-confirm")
    expect(question).to_have_accessible_name("Disable Tom?")
    question.get_by_role("button", name="Disable agent").click()
    expect(anna.get_by_test_id("agent-disabled")).to_have_text("disabled")
    anna.get_by_test_id("agent-back").click()
    row = anna.get_by_test_id("agent-row")
    expect(row).to_have_attribute("data-disabled", "true")
    expect(row).to_contain_text("Agent · disabled")
    expect(anna.locator(".page-lead")).to_have_text("2 members")
    row.get_by_test_id("agent-open").click()
    anna.get_by_test_id("agent-enable").click()
    expect(anna.get_by_test_id("agent-saved")).to_have_text("The agent is enabled again.")
    anna.get_by_test_id("agent-back").click()
    expect(anna.locator(".page-lead")).to_have_text("2 members · 1 agent")
    row = anna.get_by_test_id("agent-row")
    expect(row).to_contain_text("Tom")
    expect(row.get_by_test_id("agent-row-handle")).to_have_text("@tom")
    expect(row).to_contain_text("Editor")

    # In German
    api_set_language(setup.url, setup.emails["Anna"], "de")
    anna.reload()
    de = interface_texts("de")
    expect(anna.get_by_test_id("add-agent-open")).to_contain_text(de["agents.addTitle"])
    expect(anna.get_by_test_id("agent-row")).to_contain_text(de["members.kind.agent"])
    anna.get_by_test_id("agent-open").click()
    expect(anna.get_by_test_id("agent-switches")).to_contain_text(de["agent.mcpManaged"])
    expect(anna.get_by_test_id("agent-version-view")).to_contain_text(
        de["agent.compare"].replace("{version}", "3").replace("{previous}", "2")
    )
    anna.context.close()


@pytest.mark.parametrize("width", [1280, 390])
def test_a_long_name_of_an_author_wraps_on_the_page_of_an_agent(browser: Browser, fresh_instance, width: int):
    long_name = "N" * 50
    setup = create_board(fresh_instance, (long_name,))
    agent = new_agent(setup, "tom", by=long_name, instructions="Plan the work.")
    page = open_page(browser, setup, long_name, f"members/{agent['id']}", width)
    entry = page.get_by_test_id("agent-version")
    expect(entry).to_contain_text(long_name)
    layout = entry.evaluate(
        """entry => {
          const range = document.createRange();
          range.selectNodeContents(entry);
          const list = entry.closest('.version-list');
          return { right: entry.getBoundingClientRect().right, list: [list.scrollWidth, list.clientWidth],
            lines: Array.from(range.getClientRects(), (r) => r.right) };
        }"""
    )
    assert max(layout["lines"]) <= layout["right"], layout
    # The list does not scroll sideways
    assert layout["list"][0] <= layout["list"][1], layout
    # Neither does the page: the sentence above the instructions, which names the author too, wraps as well
    expect(page.get_by_test_id("agent-instructions").locator(".section-lead")).to_contain_text(long_name)
    root = page.evaluate("[document.documentElement.scrollWidth, document.documentElement.clientWidth]")
    assert root[0] <= root[1], root
    page.context.close()


def test_editors_change_agents_but_not_their_switches_and_viewers_only_see_them(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna", "Ben", "Carla"), roles={"Carla": "viewer"})
    tom = new_agent(setup, "tom", instructions="Plan the work.", mayManageAgents=True)

    ben = open_page(browser, setup, "Ben", "members")
    expect(ben.get_by_test_id("add-member-open")).to_have_count(0)
    expect(ben.get_by_test_id("add-agent-open")).to_be_visible()
    ben.get_by_test_id("agent-open").click()
    page = ben.get_by_test_id("agent-page")
    expect(page.get_by_test_id("agent-switches")).to_contain_text(
        "Only owners change these switches; you see how they are set."
    )
    expect(page.get_by_test_id("agent-may-manage")).to_be_disabled()
    expect(page.get_by_test_id("agent-may-manage")).to_be_checked()
    expect(page.get_by_test_id("agent-mcp-managed")).to_be_disabled()
    page.get_by_test_id("agent-text").fill("Plan the work.\nAsk before you delete.")
    page.get_by_test_id("agent-save-text").click()
    expect(page.get_by_test_id("agent-instructions")).to_contain_text("Version 2, by Ben")
    # Editors create agents too
    ben.get_by_test_id("agent-back").click()
    ben.get_by_test_id("add-agent-open").click()
    form = ben.get_by_test_id("add-agent")
    form.locator("#agent-new-name").fill("Tom")
    form.locator("button[type=submit]").click()
    expect(form.get_by_test_id("form-error")).to_have_text(interface_texts("en")["error.handle_taken"])
    form.locator("#agent-new-handle").fill("tom-2")
    form.locator("button[type=submit]").click()
    expect(ben.get_by_test_id("agent-handle")).to_have_text("@tom-2")
    ben.context.close()

    carla = open_page(browser, setup, "Carla", "members")
    expect(carla.get_by_test_id("add-agent-open")).to_have_count(0)
    expect(carla.get_by_test_id("agent-row")).to_have_count(2)
    expect(carla.get_by_test_id("agent-open")).to_have_count(0)
    expect(carla.get_by_test_id("agent-row").first).to_contain_text("Tom")
    # By its address the page shows the answer of the server and nothing of the agent
    carla.goto(f"{setup.url}/w/{setup.workspace_id}/members/{tom['id']}")
    expect(carla.get_by_test_id("agent-error")).to_have_text(interface_texts("en")["error.forbidden"])
    expect(carla.get_by_test_id("agent-text")).to_have_count(0)
    expect(carla.get_by_test_id("agent-back")).to_be_visible()
    carla.context.close()


def test_the_owner_chooses_the_agents_of_a_key_and_the_log_and_the_board_show_the_agent(
    browser: Browser, fresh_instance
):
    setup = create_board(fresh_instance, ("Anna", "Ben"))
    tom = new_agent(setup, "tom")
    new_agent(setup, "max", "viewer")
    key, _ = new_key(setup, "Desktop")
    anna = open_page(browser, setup, "Anna", "keys")
    row = anna.get_by_test_id("key-row")
    expect(row.get_by_test_id("key-agents-text")).to_have_text("none")
    edit = row.get_by_test_id("key-agents-edit")
    expect(edit).to_have_accessible_name("Choose the agents of Desktop")
    edit.click()
    dialog = anna.get_by_test_id("key-agents-dialog")
    expect(dialog).to_have_accessible_name("Agents for Desktop")
    expect(dialog.get_by_test_id("key-agent-choice")).to_have_text(["Max@max", "Tom@tom"])
    dialog.get_by_test_id("key-agent-choice").filter(has_text="Tom").locator("input").check()
    dialog.get_by_role("button", name="Save").click()
    expect(dialog).to_have_count(0)
    expect(row.get_by_test_id("key-agents-text")).to_have_text("Tom")
    row.get_by_test_id("key-agents-edit").click()
    anna.get_by_test_id("key-agents-all").check()
    anna.get_by_test_id("key-agents-dialog").get_by_role("button", name="Save").click()
    expect(row.get_by_test_id("key-agents-text")).to_have_text("all, Tom")

    # The agent works in the open board: the participants name it with the key, and its color
    board = open_board(browser, setup, "Ben")
    agent = Agent(setup.url, key)
    token = ok(agent.call("agent_start", {"agent": "tom"}))["agent_token"]
    ok(
        agent.call(
            "draw_create_elements",
            {
                "board_id": setup.board_id,
                "agent_token": token,
                "elements": [{"type": "rectangle", "x": 100, "y": 100, "width": 120, "height": 80}],
            },
        )
    )
    participant = board.locator('[data-testid="participant"][data-name="Tom"]')
    expect(participant).to_be_visible()
    expect(participant).to_contain_text("Tom (agent via Desktop)")
    board.context.close()

    # The log names the agent with the key it acted through, and filters by agent
    anna.goto(f"{setup.url}/w/{setup.workspace_id}/log")
    entry = anna.locator('[data-testid="log-row"][data-action="draw_create_elements"]')
    expect(entry.get_by_test_id("log-actor")).to_have_attribute("data-actor", "agent")
    expect(entry.locator(".who-name")).to_have_text("Tom")
    expect(entry.get_by_test_id("log-actor-detail")).to_have_text(f"via Desktop {key[:9]}…")
    choose(anna.get_by_test_id("log-filter-agent"), tom["id"])
    expect(anna.get_by_test_id("log-row")).to_have_count(1)
    expect(anna.get_by_test_id("log-row")).to_have_attribute("data-action", "draw_create_elements")
    anna.context.close()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_pages_of_agents_fit_every_width_in_both_schemes(browser: Browser, fresh_instance, theme: str):
    """Nothing runs out of the page sideways; the members, the page of an agent with its comparison, and the keys show
    their parts at the width of a desktop, a small laptop, and a phone, in the light and the dark scheme."""
    setup = create_board(fresh_instance, ("Anna",))
    tom = new_agent(setup, "tom", instructions="# Role\nYou plan.")
    c = api(setup)
    try:
        long_line = "You plan and review a rather long line of instructions that has no break of its own " * 3
        c.patch(
            f"/api/workspaces/{setup.workspace_id}/agents/{tom['id']}",
            json={"instructions": f"# Role\n{long_line}"},
        )
    finally:
        c.close()
    new_key(setup, "Desktop", [tom["id"]])
    page = open_page(browser, setup, "Anna", "members", width=1440, theme=theme)
    expect(page.locator("html")).to_have_attribute("data-theme", theme)
    for width in (1440, 1000, 390):
        page.set_viewport_size({"width": width, "height": 900})

        def fits(where: str, width: int = width) -> None:
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), f"{where} at {width}"

        page.goto(f"{setup.url}/w/{setup.workspace_id}/members")
        expect(page.get_by_test_id("agent-row")).to_be_visible()
        expect(page.get_by_test_id("add-agent-open")).to_be_in_viewport()
        fits("members")
        page.get_by_test_id("agent-open").click()
        expect(page.get_by_test_id("diff")).to_be_visible()
        for part in ("agent-details", "agent-switches", "agent-instructions", "agent-versions"):
            box = page.get_by_test_id(part).bounding_box()
            assert box and box["x"] >= 0 and box["x"] + box["width"] <= width, f"{part} at {width}"
        added = page.locator('.diff-line[data-kind="added"]').first
        removed = page.locator('.diff-line[data-kind="removed"]').first
        background = "e => getComputedStyle(e).backgroundColor"
        assert added.evaluate(background) != removed.evaluate(background)
        fits("agent")
        page.goto(f"{setup.url}/w/{setup.workspace_id}/keys")
        expect(page.get_by_test_id("key-agents-text")).to_have_text("Tom")
        expect(page.get_by_test_id("key-agents-edit")).to_be_visible()
        fits("keys")
    page.context.close()
