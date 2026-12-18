"""The tools in the sidebar of the shell: with a further tool (the notes of the tests, tests/tools/notes,
whose bundle is one ES module without a build) next to Draw and Projects, all tools are reachable from
the navigation, in the order of the tools and in the language of the account, with the keyboard and a
visible focus like the other links; the bundle of the notes loads through the registry and runs on the
React of the shell; switching between the tools keeps the page (no reload) and hands the workspace
over, the link of a tool leading to the workspace in it. With the tools of the installation alone the
sidebar lists Draw and Projects.
"""

import re
from collections.abc import Iterator

import pytest
from playwright.sync_api import Browser, Page, expect
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from conftest import (
    ADMIN_PASSWORD,
    Instance,
    _free_port,
    api_client,
    api_set_language,
    browser_setup_admin,
    cli_environment,
    interface_texts,
    start_serve,
    stop_serve,
)
from tool_site import NOTES, distribution

pytestmark = pytest.mark.e2e

SECRET_KEY = "k" * 10 + "Random-1234567890-abcdefghijklmnop"


@pytest.fixture
def with_notes(tmp_path) -> Iterator[Instance]:
    """`manypens serve` with the whiteboard, Projects, and the notes, on SQLite in its data directory."""
    site = distribution(tmp_path / "site", "manypens-notes", {"tool.notes": "notes.tool:tool"}, [NOTES])
    data = tmp_path / "data"
    env = {
        **cli_environment(tmp_path / "home"),
        "PYTHONPATH": str(site),
        "MP_SECRET_KEY": SECRET_KEY,
        "MP_SMTP_HOST": "",
    }
    port = _free_port()
    log = tmp_path / "serve.log"
    proc, url = start_serve(["--data-dir", str(data), "--port", str(port)], env, log, port)
    try:
        text = log.read_text()
        assert proc.poll() is None, text[-3000:]
        key = re.search(r"Setup key[^:]*: (\S+)", text).group(1)
        yield Instance(url=url, database_url=f"sqlite:///{data / 'manypens.sqlite3'}", setup_key=key, log=log)
    finally:
        stop_serve(proc)


def scripts(page: Page) -> list[str]:
    """Notes the addresses of the scripts the page loads from now on."""
    found: list[str] = []
    page.on("request", lambda r: found.append(r.url) if r.resource_type == "script" else None)
    return found


def outline(page: Page) -> dict:
    return page.evaluate("""() => {
        const e = document.activeElement, s = getComputedStyle(e);
        return { testid: e.dataset.testid, visible: e.matches(":focus-visible"),
                 outline: [s.outlineStyle, s.outlineWidth, s.outlineColor, s.outlineOffset].join(" ") };
    }""")


def notes_counts(page: Page, unmounted: int) -> dict:
    """How often the notes were mounted and unmounted (tests/tools/notes/web/index.js), once they were unmounted
    `unmounted` times or after 5 s. The shell unmounts a tool right after it leaves its page (a microtask)."""
    try:
        page.wait_for_function("n => window.__notes.unmounted >= n", arg=unmounted, timeout=5000)
    except PlaywrightTimeout:
        pass  # the counts as they are, for the assertion of the test
    return page.evaluate("window.__notes")


def tab_to(page: Page, testid: str) -> dict:
    for _ in range(12):
        page.keyboard.press("Tab")
        if page.evaluate("document.activeElement.dataset.testid") == testid:
            return outline(page)
    raise AssertionError(f"{testid} is not reached with the keyboard")


def test_the_switcher_reaches_every_tool(browser: Browser, with_notes):
    page = browser.new_context().new_page()
    browser_setup_admin(page, with_notes)
    switcher = page.get_by_test_id("tool-switcher")
    expect(switcher.get_by_role("link")).to_have_text(["Draw", "Projects", "Notes"])
    expect(page.get_by_test_id("tool-draw")).to_have_attribute("href", "/draw")
    expect(page.get_by_test_id("tool-projects")).to_have_attribute("href", "/projects")
    expect(page.get_by_test_id("tool-notes")).to_have_attribute("href", "/notes")
    expect(page.get_by_role("group", name="Pens")).to_be_visible()

    # The start page is that of the first tool
    page.goto(with_notes.url)
    expect(page).to_have_url(f"{with_notes.url}/draw")
    expect(page.get_by_test_id("home")).to_be_visible()
    expect(page.get_by_test_id("tool-draw")).to_have_attribute("aria-current", "page")
    page.get_by_test_id("create-workspace-open").click()
    page.locator("#ws-name").fill("Team")
    page.get_by_test_id("create-workspace").locator("button[type=submit]").click()
    expect(page).to_have_url(re.compile(r"/draw/w/[0-9a-f-]{36}$"))
    workspace = page.url.rsplit("/", 1)[1]

    # The links of the tools lead into the workspace
    expect(page.get_by_test_id("tool-notes")).to_have_attribute("href", f"/notes/w/{workspace}")
    expect(page.get_by_test_id("tool-draw")).to_have_attribute("href", f"/draw/w/{workspace}")
    expect(page.get_by_test_id("tool-projects")).to_have_attribute("href", f"/projects/w/{workspace}")

    # To the notes: the same page (no reload), only the bundle of the notes is loaded, on the React of the shell
    page.evaluate("window.__shell = 'kept'")
    loaded = scripts(page)
    page.get_by_test_id("tool-notes").click()
    expect(page).to_have_url(f"{with_notes.url}/notes/w/{workspace}")
    expect(page.get_by_test_id("notes")).to_be_visible()
    expect(page.get_by_test_id("tool-notes")).to_have_attribute("aria-current", "page")
    expect(page.get_by_test_id("tool-draw")).not_to_have_attribute("aria-current", "page")
    assert page.evaluate("window.__shell") == "kept"
    assert loaded == [f"{with_notes.url}/assets/tools/notes/index.js"]
    assert page.evaluate(
        "import('/assets/tools/notes/index.js').then(m => m.React === globalThis.ManyPens.modules.react)"
    )
    assert page.evaluate("window.__notes") == {"mounted": 1, "unmounted": 0}
    page.get_by_test_id("notes-count").click()
    expect(page.get_by_test_id("notes-count")).to_have_text("Count 1")  # a hook of the shared React
    expect(page.get_by_test_id("notes-workspace")).to_have_text(workspace)  # handed over by the shell
    # The notes ask for a head, but the shell has no top bar and hands over null instead of an element
    expect(page.get_by_test_id("notes-head")).to_have_text("none")
    expect(page.get_by_test_id("sidebar")).to_be_visible()
    expect(page.get_by_test_id("notes-path")).to_have_text(f"/w/{workspace}")
    expect(page).to_have_title("Notes · ManyPens")

    # Back to Draw, with the keyboard; the focus looks like that of the other links of the navigation
    page.get_by_test_id("header-logo").focus()
    notes_focus = tab_to(page, "tool-notes")
    draw_focus = tab_to(page, "nav-settings")
    assert notes_focus["visible"] and draw_focus["visible"], (notes_focus, draw_focus)
    assert notes_focus["outline"] == draw_focus["outline"] and "none" not in notes_focus["outline"]
    page.get_by_test_id("header-logo").focus()
    tab_to(page, "tool-draw")
    page.keyboard.press("Enter")
    expect(page).to_have_url(f"{with_notes.url}/draw/w/{workspace}")
    expect(page.get_by_test_id("workspace")).to_be_visible()
    expect(page.get_by_test_id("notes")).to_have_count(0)
    # The shell told the notes that their page was left (unmount), once
    assert notes_counts(page, 1) == {"mounted": 1, "unmounted": 1}
    assert page.evaluate("window.__shell") == "kept"
    assert loaded == [f"{with_notes.url}/assets/tools/notes/index.js"]  # Draw was loaded already
    page.go_back()
    expect(page.get_by_test_id("notes")).to_be_visible()
    expect(page.get_by_test_id("notes-count")).to_have_text("Count 0")  # a new page of the notes
    assert page.evaluate("window.__notes") == {"mounted": 2, "unmounted": 1}
    # To a page of the shell: the notes are unmounted again
    page.get_by_test_id("nav-settings").click()
    expect(page).to_have_url(f"{with_notes.url}/settings")
    assert notes_counts(page, 2) == {"mounted": 2, "unmounted": 2}
    page.context.close()


def test_the_switcher_follows_the_language_of_the_account(browser: Browser, with_notes):
    page = browser.new_context().new_page()
    browser_setup_admin(page, with_notes)
    api_set_language(with_notes.url, "admin@example.test", "de")
    page.goto(f"{with_notes.url}/notes")
    german = interface_texts("de")
    expect(page.get_by_role("group", name=german["nav.tools"]).get_by_role("link")).to_have_text(
        ["Draw", "Projects", "Notizen"]
    )
    expect(page.get_by_test_id("notes-language")).to_have_text("de")
    page.get_by_test_id("tool-draw").click()
    expect(page.get_by_role("heading", name=german["ws.listTitle"], level=1)).to_be_visible()  # Draw in German
    page.context.close()


def test_the_pages_of_a_tool_are_open_only_with_an_account(browser: Browser, with_notes):
    page = browser.new_context().new_page()
    browser_setup_admin(page, with_notes)
    page.get_by_test_id("logout").click()
    expect(page).to_have_url(f"{with_notes.url}/login")
    page.goto(f"{with_notes.url}/notes")
    expect(page).to_have_url(f"{with_notes.url}/login")
    expect(page.get_by_test_id("notes")).to_have_count(0)
    page.context.close()


def test_with_the_tools_of_the_installation_alone_the_sidebar_lists_them(browser: Browser, fresh_instance):
    page = browser.new_context().new_page()
    browser_setup_admin(page, fresh_instance)
    expect(page.get_by_test_id("nav-settings")).to_be_visible()
    expect(page.get_by_test_id("tool-switcher").get_by_role("link")).to_have_text(["Draw", "Projects"])
    page.get_by_test_id("tool-draw").click()
    expect(page).to_have_url(f"{fresh_instance.url}/draw")
    expect(page.get_by_test_id("home")).to_be_visible()
    expect(page.get_by_test_id("tool-draw")).to_have_attribute("aria-current", "page")
    # The mark leads to the start page, which is that of the tool
    page.get_by_test_id("nav-settings").click()
    page.get_by_test_id("header-logo").click()
    expect(page).to_have_url(f"{fresh_instance.url}/draw")
    page.context.close()


def test_the_sidebar_shows_what_waits_in_a_tool(browser: Browser, with_notes):
    """The count of a tool (its count address in the workspace of the page): a dot with the number, in the rail the
    dot alone, nothing at 0; another workspace never shows the count of the first."""
    page = browser.new_context(viewport={"width": 1440, "height": 900}).new_page()
    browser_setup_admin(page, with_notes)
    admin = api_client(with_notes.url)
    try:
        admin.post(
            "/api/auth/login", json={"email": "admin@example.test", "password": ADMIN_PASSWORD}
        ).raise_for_status()
        full = admin.post("/api/workspaces", json={"name": "Full"}).json()["id"]
        empty = admin.post("/api/workspaces", json={"name": "Empty"}).json()["id"]
        for title in ("One", "Two"):
            admin.post(f"/api/workspaces/{full}/notes", json={"title": title}).raise_for_status()
    finally:
        admin.close()
    notes = page.get_by_test_id("tool-notes")
    page.goto(f"{with_notes.url}/draw/w/{full}")
    count = notes.get_by_test_id("side-count")
    expect(count.locator(".side-count-number")).to_have_text("2")
    expect(notes).to_have_accessible_name(re.compile(r"Notes\s*2 waiting for you"))
    expect(page.get_by_test_id("tool-draw").get_by_test_id("side-count")).to_have_count(0)  # Draw counts nothing
    page.get_by_test_id("sidebar-fold").click()
    expect(count.locator(".side-count-dot")).to_be_visible()
    expect(count.locator(".side-count-number")).to_be_hidden()
    expect(notes).to_have_accessible_name("Notes, 2 waiting for you")  # the count is heard in the rail too
    page.get_by_test_id("sidebar-fold").click()
    page.goto(f"{with_notes.url}/draw/w/{empty}")
    expect(page.get_by_test_id("workspace-name")).to_have_text("Empty")
    expect(notes.get_by_test_id("side-count")).to_have_count(0)
    page.context.close()
