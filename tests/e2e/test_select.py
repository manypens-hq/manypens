"""The choice of one value of the shell (web/src/select.tsx) on the pages of the platform: no page uses the select
element of the browser any more; the choice is a combobox with a listbox that works with the keyboard as the
select-only combobox of WAI-ARIA describes it (arrow keys, Home and End, typing, Enter and Space, Escape and the
focus), by finger, and with the mouse, with the look of the menus of the shell, and its values reach the server."""

import re
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from editor_helpers import BOARD_NAME, create_board
from playwright.sync_api import Browser, Locator, Page, expect
from select_helpers import expect_value, listbox, options

from conftest import ADMIN_PASSWORD, Instance, _instance, api_client, browser_login, interface_texts

pytestmark = pytest.mark.e2e

# A target a fingertip hits safely; half a pixel less, for sizes the browser rounds
FINGER = 43.5
PHONE = {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True, "device_scale_factor": 1}
DESKTOP = {"viewport": {"width": 1280, "height": 800}}


class Team:
    def __init__(self, instance: Instance):
        self.instance = instance
        self.url = instance.url
        setup = create_board(instance, ("Anna", "Ben", "Carla"), roles={"Carla": "viewer"})
        self.emails = setup.emails
        self.workspace = setup.workspace_id
        self.board = setup.board_id


class Teams:
    """The teams on the one instance of the module, each made on first use. Requests to the API are limited per
    account and minute (300 by default), and the tests of the module open many pages: each browser and each group of
    tests has a team of its own, so that no account comes near the limit, also when the browsers run the module one
    after the other on the same instance."""

    def __init__(self, instance: Instance):
        self.instance = instance
        self.made: dict[tuple[str, str], Team] = {}

    def get(self, browser_name: str, group: str) -> Team:
        if (browser_name, group) not in self.made:
            self.made[browser_name, group] = Team(self.instance)
        return self.made[browser_name, group]


@pytest.fixture(scope="module")
def teams(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Teams]:
    started = _instance(Path(tmp_path_factory.mktemp("select")))
    try:
        yield Teams(next(started))
    finally:
        started.close()


@pytest.fixture
def team(teams: Teams, browser_name: str) -> Team:
    """Anna owns the workspace "Team A" with one board; Ben is an editor there, Carla a viewer."""
    return teams.get(browser_name, "choices")


@pytest.fixture
def pages_team(teams: Teams, browser_name: str) -> Team:
    """A team like that of `team`, for the tests that go through the pages of the platform."""
    return teams.get(browser_name, "pages")


def signed_in(
    browser: Browser, team: Team, name: str = "Anna", device: dict | None = None, theme: str = "light"
) -> Page:
    context = browser.new_context(**(device or DESKTOP))
    context.add_init_script(f"localStorage.setItem('manypens.theme', '{theme}')")
    page = context.new_page()
    if name == "admin":
        page.goto(team.url + "/login")
        page.locator("#email").fill("admin@example.test")
        page.locator("#password").fill(ADMIN_PASSWORD)
        page.locator("button[type=submit]").click()
        page.wait_for_url(re.compile(r"^(?!.*/login)"))
    else:
        browser_login(page, team.url, team.emails[name])
    return page


def role_on_server(team: Team, name: str) -> str:
    c = api_client(team.url)
    try:
        c.post("/api/auth/login", json={"email": team.emails["Anna"], "password": ADMIN_PASSWORD}).raise_for_status()
        members = c.get(f"/api/workspaces/{team.workspace}").json()["members"]
    finally:
        c.close()
    (role,) = [m["role"] for m in members if m["email"] == team.emails[name]]
    return role


def wait_for_role(team: Team, name: str, role: str) -> None:
    """Waits up to 5 s until the server has `role` for `name`."""
    end = time.monotonic() + 5
    while (found := role_on_server(team, name)) != role and time.monotonic() < end:
        time.sleep(0.1)
    assert found == role


def member_role(page: Page, team: Team, name: str) -> Locator:
    return page.get_by_test_id("member-row").filter(has_text=team.emails[name]).get_by_role("combobox")


def active_option(select: Locator) -> Locator:
    """The entry the keyboard is on: the active descendant of the combobox."""
    active = select.get_attribute("aria-activedescendant")
    assert active, "the list has no active entry"
    return select.page.locator(f"#{active}")


def expect_active(select: Locator, text: str) -> None:
    expect(select).to_have_attribute(
        "aria-activedescendant", options(select).filter(has_text=text).get_attribute("id") or ""
    )


# Pages of the platform signed in as the owner (and the administrator), with the dialogs that hold a choice
NATIVE_SELECTS = "document.querySelectorAll('select').length"


@pytest.mark.parametrize(
    ("path", "dialog", "choices"),
    [
        ("/draw", None, 0),
        ("/draw/w/{ws}", None, 1),
        ("/draw/b/{board}", None, 0),
        ("/w/{ws}/members", None, 3),
        ("/w/{ws}/members", "add-member-open", 4),
        ("/w/{ws}/keys", None, 0),
        ("/w/{ws}/keys", "create-key-open", 1),
        ("/w/{ws}/log", None, 2),
        ("/settings", None, 1),
    ],
)
def test_no_page_uses_the_select_element_of_the_browser(
    browser: Browser, pages_team: Team, path, dialog, choices
) -> None:
    team = pages_team
    page = signed_in(browser, team)
    page.goto(team.url + path.format(ws=team.workspace, board=team.board))
    page.locator("main h1, [data-testid=board-head]").first.wait_for()
    if dialog:
        page.get_by_test_id(dialog).click()
        page.get_by_role("dialog").wait_for()
    expect(page.get_by_role("combobox")).to_have_count(choices)
    assert page.evaluate(NATIVE_SELECTS) == 0
    page.context.close()


def test_no_select_element_on_the_pages_of_the_administrator_and_signed_out(browser: Browser, pages_team: Team) -> None:
    team = pages_team
    page = signed_in(browser, team, "admin")
    page.goto(team.url + "/admin")
    page.locator("main h1").first.wait_for()
    assert page.evaluate(NATIVE_SELECTS) == 0
    page.goto(team.url + "/settings")
    expect(page.get_by_role("combobox")).to_have_count(1)
    assert page.evaluate(NATIVE_SELECTS) == 0
    page.context.close()
    guest = browser.new_context().new_page()
    for path in ("/login", "/forgot"):
        guest.goto(team.url + path)
        guest.locator("h1").first.wait_for()
        assert guest.evaluate(NATIVE_SELECTS) == 0, path
    guest.context.close()


def test_the_keyboard_chooses_and_the_server_gets_the_value(browser: Browser, team: Team) -> None:
    page = signed_in(browser, team)
    page.goto(f"{team.url}/w/{team.workspace}/members")
    role = member_role(page, team, "Ben")
    expect(role).to_have_accessible_name("Role of Ben")
    expect(role).to_have_attribute("aria-haspopup", "listbox")
    expect(role).to_have_text("Editor")
    role.focus()
    # Arrow Down opens the list on the chosen entry; the focus stays on the combobox
    role.press("ArrowDown")
    expect(role).to_have_attribute("aria-expanded", "true")
    expect(listbox(role)).to_be_visible()
    expect(options(role)).to_have_text(["Owner", "Editor", "Viewer"])
    expect(options(role).filter(has_text="Editor")).to_have_attribute("aria-selected", "true")
    expect_active(role, "Editor")
    expect(role).to_be_focused()
    # Home and End go to the ends, the arrows between them, and they stop there
    role.press("Home")
    expect_active(role, "Owner")
    role.press("ArrowUp")
    expect_active(role, "Owner")
    role.press("End")
    expect_active(role, "Viewer")
    role.press("ArrowDown")
    expect_active(role, "Viewer")
    # Enter chooses: the list closes, the value changes, and the server has it
    role.press("Enter")
    expect(role).to_have_attribute("aria-expanded", "false")
    expect(listbox(role)).to_be_hidden()
    expect_value(role, "viewer")
    expect(role).to_have_text("Viewer")
    expect(role).to_be_focused()
    wait_for_role(team, "Ben", "viewer")
    # Space opens it as well, and Space on an entry chooses it
    role.press(" ")
    expect_active(role, "Viewer")
    role.press("ArrowUp")
    role.press(" ")
    expect_value(role, "editor")
    wait_for_role(team, "Ben", "editor")
    page.context.close()


def test_escape_closes_without_a_change_and_keeps_the_focus(browser: Browser, team: Team) -> None:
    page = signed_in(browser, team)
    page.goto(f"{team.url}/w/{team.workspace}/keys")
    page.get_by_test_id("create-key-open").click()
    dialog = page.get_by_test_id("create-key")
    role = dialog.locator("#key-role")
    expect(role).to_have_accessible_name("Role")
    # Reach the combobox the way a keyboard user does, so every browser shows its focus ring
    dialog.locator("#key-name").focus()
    page.keyboard.press("Tab")
    expect(role).to_be_focused()
    role.press("ArrowDown")
    role.press("ArrowDown")
    expect_active(role, "Viewer")
    # Escape closes only the list: the dialog stays, the value is the same, the focus is back on the combobox
    role.press("Escape")
    expect(role).to_have_attribute("aria-expanded", "false")
    expect(dialog).to_be_visible()
    expect_value(role, "editor")
    expect(role).to_be_focused()
    expect(role).to_have_css("outline-style", "solid")
    # Tab closes it as well, without a change, and moves on
    role.press("ArrowDown")
    role.press("ArrowDown")
    role.press("Tab")
    expect(role).to_have_attribute("aria-expanded", "false")
    expect_value(role, "editor")
    expect(dialog.locator("#key-days")).to_be_focused()
    # The next Escape closes the dialog
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    page.context.close()


def test_typing_jumps_to_the_entry_that_starts_with_the_letters(browser: Browser, team: Team) -> None:
    page = signed_in(browser, team)
    page.goto(f"{team.url}/draw/w/{team.workspace}")
    sort = page.get_by_test_id("board-sort")
    expect(sort).to_have_accessible_name("Sort boards")
    expect_value(sort, "changed")
    sort.focus()
    # Closed, a letter opens the list on the first entry with it
    sort.press("n")
    expect(sort).to_have_attribute("aria-expanded", "true")
    expect_active(sort, "Name")
    # Letters typed quickly form one word
    sort.press("e")
    expect_active(sort, "Newest first")
    # After a pause a new search starts; a letter typed again goes through the entries with it
    page.wait_for_timeout(800)
    sort.press("n")
    expect_active(sort, "Name")
    sort.press("n")
    expect_active(sort, "Newest first")
    sort.press("Enter")
    expect_value(sort, "created")
    page.context.close()

    # The settings: the first letter of the name of German and Enter switch the interface to German
    page = signed_in(browser, team, "Ben")
    page.goto(f"{team.url}/settings")
    language = page.get_by_test_id("settings-language")
    language.focus()
    german = interface_texts("en")["lang.de"]
    language.press(german[0].lower())
    expect_active(language, german)
    expect(active_option(language)).to_have_attribute("lang", "de")
    language.press("Enter")
    expect(page.locator("html")).to_have_attribute("lang", "de")
    expect_value(language, "de")
    page.context.close()


def test_the_mouse_chooses_and_a_click_elsewhere_closes(browser: Browser, team: Team) -> None:
    page = signed_in(browser, team)
    page.goto(f"{team.url}/w/{team.workspace}/log")
    target = page.get_by_test_id("log-filter-target")
    # The label shows a colon after its name
    expect(target).to_have_accessible_name("Target:")
    expect_value(target, "")
    target.click()
    expect(options(target)).to_have_text(["all", BOARD_NAME])
    page.get_by_role("heading", level=1).click()
    expect(target).to_have_attribute("aria-expanded", "false")
    expect_value(target, "")
    target.click()
    options(target).filter(has_text=BOARD_NAME).click()
    expect_value(target, team.board)
    expect(target).to_have_text(BOARD_NAME)
    expect(target).to_be_focused()
    # A click on the label opens the list of the choice it names
    page.locator("label[for=log-key]").click()
    expect(page.get_by_test_id("log-filter-key")).to_have_attribute("aria-expanded", "true")
    # and closes it again while it is open
    page.locator("label[for=log-key]").click()
    expect(page.get_by_test_id("log-filter-key")).to_have_attribute("aria-expanded", "false")
    page.context.close()


@pytest.mark.parametrize("size", [(390, 844), (568, 320)], ids=["upright", "across"])
def test_a_finger_gets_targets_of_44_px_and_the_list_stays_in_the_window(browser: Browser, team: Team, size) -> None:
    """Held across, the body of the dialog scrolls: the list lies over it and is not cut off by it."""
    width, height = size
    page = signed_in(browser, team, device={**PHONE, "viewport": {"width": width, "height": height}})
    page.goto(f"{team.url}/w/{team.workspace}/keys")
    page.get_by_test_id("create-key-open").tap()
    dialog = page.get_by_test_id("create-key")
    role = dialog.locator("#key-role")
    assert role.bounding_box()["height"] >= FINGER
    role.tap()
    entries = options(role)
    expect(entries).to_have_count(2)
    for entry in entries.all():
        box = entry.bounding_box()
        assert box["height"] >= FINGER, box
        assert 0 <= box["x"] and box["x"] + box["width"] <= width, box
        assert 0 <= box["y"] and box["y"] + box["height"] <= height, box
        # Nothing lies on the entry and the dialog does not cut it off: the entry is what a finger there hits
        hit = page.evaluate(
            "([x, y]) => document.elementFromPoint(x, y)?.closest('[role=option]')?.id ?? null",
            [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2],
        )
        assert hit == entry.get_attribute("id")
    entries.filter(has_text="Viewer").tap()
    expect_value(role, "viewer")
    expect(dialog).to_be_visible()
    page.context.close()


def test_a_list_near_the_bottom_opens_above_its_button(browser: Browser, team: Team) -> None:
    page = signed_in(browser, team, device={"viewport": {"width": 1280, "height": 360}})
    page.goto(f"{team.url}/settings")
    language = page.get_by_test_id("settings-language")
    language.scroll_into_view_if_needed()
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    button = language.bounding_box()
    language.click()
    box = listbox(language).bounding_box()
    assert box["y"] >= 0 and box["y"] + box["height"] <= 360, (button, box)
    if button["y"] + button["height"] + box["height"] > 360:
        assert box["y"] + box["height"] <= button["y"], (button, box)
    page.context.close()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_list_has_the_look_of_the_menus(browser: Browser, team: Team, theme: str) -> None:
    page = signed_in(browser, team, theme=theme)
    page.goto(f"{team.url}/draw/w/{team.workspace}")
    expect(page.locator("html")).to_have_attribute("data-theme", theme)
    page.get_by_test_id("board-menu").first.click()
    menu = page.locator(".action-menu-list")
    look = (
        "(el) => { const s = getComputedStyle(el);"
        " return [s.backgroundColor, s.borderTopColor, s.borderRadius, s.boxShadow]; }"
    )
    expected = menu.evaluate(look)
    page.keyboard.press("Escape")
    sort = page.get_by_test_id("board-sort")
    sort.click()
    assert listbox(sort).evaluate(look) == expected
    chosen, other = options(sort).filter(has_text="Last changed"), options(sort).filter(has_text="Name")
    expect(chosen).to_have_attribute("aria-selected", "true")
    expect(chosen.locator(".select-check")).to_be_visible()
    expect(other).to_have_attribute("aria-selected", "false")
    expect(other.locator(".select-check")).to_be_hidden()
    # The entry under the pointer is the active one and has the hover of the menu entries
    other.hover()
    expect(other).to_have_class("select-option active")
    hover = page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--island-hover')").strip()
    swatch = page.evaluate(
        "(c) => { const d = document.createElement('div'); d.style.color = c; document.body.append(d);"
        " const v = getComputedStyle(d).color; d.remove(); return v; }",
        hover,
    )
    assert other.evaluate("(el) => getComputedStyle(el).backgroundColor") == swatch
    page.context.close()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_choice_in_a_table_row_has_the_border_of_a_field(browser: Browser, team: Team, theme: str) -> None:
    """The calm actions of a table row have no border; the role in a row is a choice and keeps the one of a field."""
    page = signed_in(browser, team, theme=theme)
    page.goto(f"{team.url}/w/{team.workspace}/members")
    border = "(el) => [getComputedStyle(el).borderTopColor, getComputedStyle(el).backgroundColor]"
    in_row = member_role(page, team, "Carla").evaluate(border)
    page.get_by_test_id("add-member-open").click()
    in_dialog = page.locator("#member-role").evaluate(border)
    assert in_row == in_dialog
    assert "rgba(0, 0, 0, 0)" not in in_row
    page.context.close()


def expect_beside_its_button(select: Locator) -> None:
    """The open list lies 6 px below or above its button and overlaps it sideways."""
    b, found = select.bounding_box(), listbox(select).bounding_box()
    assert found["x"] < b["x"] + b["width"] and found["x"] + found["width"] > b["x"], (b, found)
    below = 5 <= found["y"] - (b["y"] + b["height"]) <= 7
    above = 5 <= b["y"] - (found["y"] + found["height"]) <= 7
    assert below or above, (b, found)


def test_the_list_stays_at_its_button_when_the_page_scrolls_or_resizes(browser: Browser, team: Team) -> None:
    page = signed_in(browser, team, device={"viewport": {"width": 1280, "height": 500}})
    page.goto(f"{team.url}/w/{team.workspace}/members")
    role = member_role(page, team, "Ben")
    role.click()
    expect(listbox(role)).to_be_visible()
    page.wait_for_timeout(300)  # the opening animation moves the list by a few pixels
    expect_beside_its_button(role)
    for event in ("resize", "resize", "scroll", "scroll"):
        page.evaluate("(name) => window.dispatchEvent(new Event(name))", event)
        page.wait_for_timeout(100)
        expect_beside_its_button(role)
    # Placed again while it still opens (its animation moves it): it ends at the same place
    page.keyboard.press("Escape")
    page.wait_for_timeout(100)
    role.click()
    page.evaluate("window.dispatchEvent(new Event('scroll'))")
    page.wait_for_timeout(300)
    expect_beside_its_button(role)
    page.context.close()

    # Opened while the dialog around it still opens (its animation transforms the dialog): once the dialog stands,
    # the list lies at its button
    page = signed_in(browser, team)
    page.goto(f"{team.url}/w/{team.workspace}/members")
    page.get_by_test_id("member-row").first.wait_for()
    page.wait_for_timeout(500)
    transform = page.evaluate(
        """async () => {
      document.querySelector('[data-testid=add-member-open]').click();
      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
      const button = document.getElementById('member-role');
      const transform = getComputedStyle(button.closest('.modal')).transform;
      button.click();
      return transform;
    }"""
    )
    assert transform != "none", "the dialog no longer opens with an animation; this part checks nothing then"
    page.wait_for_timeout(500)
    expect_beside_its_button(page.locator("#member-role"))
    page.context.close()

    # In a dialog whose body scrolls, opening the list scrolls the body to the active entry: the list stays put
    page = signed_in(browser, team, device={"viewport": {"width": 568, "height": 320}})
    page.goto(f"{team.url}/w/{team.workspace}/members")
    page.get_by_test_id("add-member-open").click()
    role = page.locator("#member-role")
    role.click()
    expect(listbox(role)).to_be_visible()
    page.wait_for_timeout(200)
    expect_beside_its_button(role)
    page.context.close()


def test_a_native_select_of_a_tool_keeps_the_look_of_its_place(browser: Browser, team: Team) -> None:
    """A tool that still renders a select element in a filter or in a field of a dialog gets the look of the shell
    there: no second border inside the filter, the full width of the field."""
    page = signed_in(browser, team)
    page.goto(f"{team.url}/w/{team.workspace}/log")
    page.get_by_test_id("agent-log").wait_for()
    look = page.evaluate(
        """() => {
      const filter = document.createElement('span');
      filter.className = 'filter-select';
      filter.innerHTML = '<label for="tool-filter">Status</label>'
        + '<select id="tool-filter"><option>all</option></select>';
      const form = document.createElement('form');
      form.className = 'modal-form';
      form.style.width = '400px';
      form.innerHTML = '<div class="field"><label for="tool-field">Project</label>'
        + '<select id="tool-field"><option>A</option></select></div>';
      const main = document.querySelector('main');
      main.append(filter, form);
      const a = getComputedStyle(filter.querySelector('select'));
      const b = form.querySelector('select');
      return [a.borderTopStyle, a.backgroundColor, b.getBoundingClientRect().width, form.getBoundingClientRect().width];
    }"""
    )
    border, background, field, form = look
    assert border == "none"
    assert background == "rgba(0, 0, 0, 0)"
    assert abs(field - form) <= 1, look
    page.context.close()


# The lines of the text of an entry as drawn, and the boxes of the entry, its check mark, and the list around it
ENTRY_LAYOUT = """entry => {
  const box = (r) => ({ left: r.left, right: r.right, top: r.top, bottom: r.bottom });
  const range = document.createRange();
  range.selectNodeContents(entry.querySelector('.select-option-label'));
  return {
    name: entry.textContent,
    lines: Array.from(range.getClientRects(), box),
    entry: box(entry.getBoundingClientRect()),
    check: box(entry.querySelector('.select-check').getBoundingClientRect()),
    list: box(entry.closest('[role=listbox]').getBoundingClientRect()),
  };
}"""


@pytest.mark.parametrize("side", ["below", "above"])
def test_long_entries_wrap_inside_the_window(browser: Browser, teams: Teams, browser_name: str, side: str) -> None:
    """An entry wider than the window of a phone wraps, a single long word as well, and can be read in full; short
    entries keep their height, and the list lies at its button on either side of it."""
    team = teams.get(browser_name, f"long entries {side}")
    words = "A board whose name goes on and on, so that it is much wider than the window of a phone held upright"
    one_word = "W" * 100
    c = api_client(team.url)
    try:
        c.post("/api/auth/login", json={"email": team.emails["Anna"], "password": ADMIN_PASSWORD}).raise_for_status()
        csrf = {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}
        for name in (words, one_word):
            made = c.post(f"/api/workspaces/{team.workspace}/boards", json={"name": name}, headers=csrf)
            made.raise_for_status()
    finally:
        c.close()
    page = signed_in(browser, team, device=PHONE)
    page.goto(f"{team.url}/w/{team.workspace}/log")
    target = page.get_by_test_id("log-filter-target")
    target.wait_for()
    if side == "above":
        # Content above the filters moves the button down, where the list has more room above it
        page.locator("main").evaluate("(el) => { el.style.paddingTop = '560px'; }")
    target.tap()
    expect(options(target)).to_have_text(["all", words, BOARD_NAME, one_word])
    found = listbox(target)
    page.wait_for_function(
        "(el) => el.getAnimations().every((a) => a.playState === 'finished')", arg=found.element_handle()
    )
    expect(found).to_have_class("select-list above" if side == "above" else "select-list")
    expect_beside_its_button(target)

    def expect_readable(entry: Locator) -> dict:
        layout = entry.evaluate(ENTRY_LAYOUT)
        box, around = layout["entry"], layout["list"]
        assert around["left"] >= 0 and around["right"] <= PHONE["viewport"]["width"], layout
        assert around["left"] <= box["left"] and box["right"] <= around["right"], layout
        assert box["left"] <= layout["check"]["left"] and layout["check"]["right"] <= box["right"], layout
        for line in layout["lines"]:
            assert layout["check"]["right"] <= line["left"] and line["right"] <= box["right"] + 0.5, layout
            # Room is left above the first and below the last line
            assert box["top"] + 4 <= line["top"] and line["bottom"] <= box["bottom"] - 4, layout
        return layout

    heights = {}
    for entry in options(target).all():
        layout = expect_readable(entry)
        long = layout["name"] in (words, one_word)
        assert (len(layout["lines"]) > 1) == long, layout
        heights[layout["name"]] = layout["entry"]["bottom"] - layout["entry"]["top"]
    assert heights["all"] == heights[BOARD_NAME] == pytest.approx(44, abs=0.5)

    # The keyboard reaches the long entry; chosen, it has its check mark and is still readable in full
    target.press("End")
    expect_active(target, one_word)
    target.press("Enter")
    expect(target).to_have_text(one_word)
    target.press("Enter")
    chosen = options(target).filter(has_text=one_word)
    expect(chosen.locator(".select-check")).to_be_visible()
    expect_readable(chosen)
    page.context.close()
