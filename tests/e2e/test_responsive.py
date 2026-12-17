"""The pages of the shell and of the drawing tool on narrow, low and touch screens: nothing makes the page scroll
sideways, the heads of the pages keep the title clear of their action, menus and dialogs stay inside the window,
targets for a finger have room for it, and menus and scrollbars take their colours from the theme.

One instance serves the whole module; every test opens its own browser context. Requests to the API are limited per
account and minute (300 by default), and the tests of the module open many pages: so each group of tests signs in as
an owner of its own, which keeps every owner far below the limit, and go() fails at once with a clear message when a
page meets the limit all the same.
"""

import re
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page, Response, expect
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from conftest import (
    ADMIN_PASSWORD,
    Instance,
    _instance,
    api_client,
    api_create_accounts,
    api_create_workspace,
    api_set_language,
    browser_login,
)

# Phones and tablets are emulated with touch, which Playwright offers in Chromium only
pytestmark = [pytest.mark.e2e, pytest.mark.only_browser("chromium")]

WORKSPACE = "Product design and research team workspace"
# The owners per language and group of tests. Each owner of LANGUAGES, DETAIL_OWNERS and TARGET_OWNERS has a
# workspace with a long name and one board in it; each of HEAD_OWNERS a board with a very long name.
# the pages of the shell and the board, at both phone widths
LANGUAGES = {"en": "Olga", "de": "Otto"}
# the menus of the board head, the dialogs, the colours of the theme, and the sidebar
DETAIL_OWNERS = {"en": "Dora", "de": "Dirk"}
# the sizes of the targets for a finger
TARGET_OWNERS = {"en": "Tilda"}
# the folded head of a board with a long name and the grips of the bars
HEAD_OWNERS = {"en": "Hanna", "de": "Hugo"}
WORKSPACE_OWNERS = [*LANGUAGES.values(), *DETAIL_OWNERS.values(), *TARGET_OWNERS.values()]
GERMAN = [owners["de"] for owners in (LANGUAGES, DETAIL_OWNERS, HEAD_OWNERS)]


LONG_BOARD = "Quarterly planning of the product roadmap and the research of the design team"


class Team:
    def __init__(
        self,
        instance: Instance,
        emails: dict[str, str],
        workspaces: dict[str, str],
        boards: dict[str, str],
        long_boards: dict[str, str],
        long_links: dict[str, str],
    ):
        self.instance = instance
        self.url = instance.url
        self.emails = emails
        self.workspaces = workspaces
        self.boards = boards
        # per owner of HEAD_OWNERS a board with a name far longer than the head of a phone, and the token of a read
        # link to it
        self.long_boards = long_boards
        self.long_links = long_links


@pytest.fixture(scope="module")
def team(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Team]:
    """Per owner of WORKSPACE_OWNERS a workspace with a long name and one board in it, shared by a read link; per owner
    of HEAD_OWNERS a board with a very long name, shared by a read link as well."""
    started = _instance(Path(tmp_path_factory.mktemp("responsive")))
    instance = next(started)
    try:
        emails = api_create_accounts(instance, [*WORKSPACE_OWNERS, *HEAD_OWNERS.values()])
        for name in GERMAN:
            api_set_language(instance.url, emails[name], "de")
        workspaces, boards, long_boards, long_links = {}, {}, {}, {}
        for name, email in emails.items():
            workspaces[name] = api_create_workspace(instance.url, WORKSPACE, email)
            c = api_client(instance.url)
            try:
                c.post("/api/auth/login", json={"email": email, "password": ADMIN_PASSWORD}).raise_for_status()
                csrf = {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}
                if name in HEAD_OWNERS.values():
                    long_boards[name] = c.post(
                        f"/api/workspaces/{workspaces[name]}/boards",
                        json={"name": LONG_BOARD},
                        headers=csrf,
                    ).json()["id"]
                    link = c.post(f"/api/boards/{long_boards[name]}/read-links", headers=csrf)
                    link.raise_for_status()
                    long_links[name] = link.json()["token"]
                    continue
                boards[name] = c.post(
                    f"/api/workspaces/{workspaces[name]}/boards",
                    json={"name": "Quarterly planning of the roadmap"},
                    headers=csrf,
                ).json()["id"]
                # a read link: the head of the board then names them on its share button, which makes it wider
                c.post(f"/api/boards/{boards[name]}/read-links", headers=csrf).raise_for_status()
            finally:
                c.close()
        yield Team(instance, emails, workspaces, boards, long_boards, long_links)
    finally:
        started.close()


PHONE = {"is_mobile": True, "has_touch": True, "device_scale_factor": 1}


def open_page(
    browser: Browser,
    team: Team,
    lang: str,
    width: int,
    height: int = 800,
    touch: bool = True,
    theme: str = "light",
    owners: dict[str, str] = LANGUAGES,
) -> Page:
    options = PHONE if touch else {"device_scale_factor": 1}
    context = browser.new_context(viewport={"width": width, "height": height}, **options)
    # the scheme chosen in the settings of this browser
    context.add_init_script(f"localStorage.setItem('manypens.theme', '{theme}')")
    page = context.new_page()
    browser_login(page, team.url, team.emails[owners[lang]])
    expect(page.locator("html")).to_have_attribute("data-theme", theme)
    return page


def pages(team: Team, lang: str) -> list[str]:
    name = LANGUAGES[lang]
    ws, board = team.workspaces[name], team.boards[name]
    return [
        "/draw",
        f"/draw/w/{ws}",
        f"/draw/b/{board}",
        f"/w/{ws}/members",
        f"/w/{ws}/keys",
        f"/w/{ws}/log",
        "/settings",
    ]


def go(page: Page, url: str) -> None:
    """Opens a page and waits for its head. A page whose requests the API refused for the limit per account (429,
    "Too many attempts") never shows one: the test fails at once with that reason instead of after the timeout."""
    limited: list[str] = []

    def note(response: Response) -> None:
        if response.status == 429:
            limited.append(response.url)

    page.on("response", note)
    try:
        page.goto(url)
        page.wait_for_load_state("load")
        head = page.locator("main h1, [data-testid=board-head]").first
        deadline = time.monotonic() + 30  # as long as Playwright waits by default
        while not limited:
            try:
                head.wait_for(timeout=250)
                break
            except PlaywrightTimeoutError:
                if time.monotonic() > deadline:
                    pytest.fail(f"{url}: the page shows no head after 30 s")
    finally:
        page.remove_listener("response", note)
    if limited:
        pytest.fail(
            f"{url}: the API answered 429 (Too many attempts) to {limited[0]}: the account reached the limit of "
            "requests per minute; give the tests that sign in as it an owner of their own"
        )
    page.wait_for_timeout(200)  # fonts and the measured rows of the board head settle


SIDEWAYS = "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"

# The boxes of the parts of a head that must not lie on each other: the title block and each action
HEAD_OVERLAPS = r"""
() => {
  const found = [];
  for (const head of document.querySelectorAll('.page-head, .section-head, .board-head')) {
    const parts = [...head.querySelectorAll(':scope > *, :scope .page-actions > *')]
      .filter((el) => !el.classList.contains('page-actions'))
      .filter((el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; });
    for (let i = 0; i < parts.length; i++) {
      for (let j = i + 1; j < parts.length; j++) {
        if (parts[i].contains(parts[j]) || parts[j].contains(parts[i])) continue;
        const a = parts[i].getBoundingClientRect(), b = parts[j].getBoundingClientRect();
        const x = Math.min(a.right, b.right) - Math.max(a.left, b.left);
        const y = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
        if (x > 1 && y > 1) found.push(`${parts[i].className} / ${parts[j].className}`);
      }
    }
  }
  return found;
}
"""


@pytest.mark.parametrize("lang", ["en", "de"])
@pytest.mark.parametrize("width", [320, 390])
def test_no_page_scrolls_sideways_and_no_head_overlaps(browser: Browser, team: Team, width: int, lang: str):
    page = open_page(browser, team, lang, width)
    for url in pages(team, lang):
        go(page, team.url + url)
        assert page.evaluate(SIDEWAYS) <= 1, url
        assert page.evaluate(HEAD_OVERLAPS) == [], url
    page.context.close()


@pytest.mark.parametrize("width", [320, 390])
def test_the_pages_without_an_account_do_not_scroll_sideways(browser: Browser, team: Team, width: int):
    page = browser.new_context(viewport={"width": width, "height": 640}, **PHONE).new_page()
    for url in ("/login", "/forgot", "/register?token=unknown", "/reset?token=unknown"):
        page.goto(team.url + url)
        page.locator("main h1").first.wait_for()
        assert page.evaluate(SIDEWAYS) <= 1, url
    page.context.close()


def box(page: Page, selector: str) -> dict:
    found = page.locator(selector).first.bounding_box()
    assert found is not None, selector
    return found


@pytest.mark.parametrize("lang", ["en", "de"])
@pytest.mark.parametrize("width", [320, 390])
def test_on_a_narrow_page_the_action_lies_below_the_title_at_the_right_edge(
    browser: Browser, team: Team, width: int, lang: str
):
    """Where the title has no room beside it, the action takes a row of its own below the title: at the right edge and
    as wide as its content, not across the page and not over the title."""
    page = open_page(browser, team, lang, width)
    name = LANGUAGES[lang]
    for url, action in (
        ("/draw", "create-workspace-open"),
        (f"/draw/w/{team.workspaces[name]}", "create-board-open"),
    ):
        go(page, team.url + url)
        head = box(page, ".page-head.with-action")
        title = box(page, ".page-head.with-action h1")
        button = box(page, f"[data-testid={action}]")
        assert button["y"] >= title["y"] + title["height"] - 0.5, url
        assert button["x"] + button["width"] == pytest.approx(head["x"] + head["width"], abs=1), url
        assert button["width"] < head["width"] * 0.75, url
    page.context.close()


def test_on_a_wide_page_the_action_stays_beside_the_title(browser: Browser, team: Team):
    page = open_page(browser, team, "de", 1280, touch=False, owners=DETAIL_OWNERS)
    go(page, team.url + "/draw")
    head = box(page, ".page-head.with-action")
    title = box(page, ".page-head.with-action h1")
    button = box(page, "[data-testid=create-workspace-open]")
    assert button["y"] < title["y"] + title["height"]
    assert button["x"] >= title["x"] + title["width"]
    assert button["x"] + button["width"] == pytest.approx(head["x"] + head["width"], abs=1)
    page.context.close()


INSIDE = """
(el) => { const r = el.getBoundingClientRect();
  return r.left >= -0.5 && r.top >= -0.5 && r.right <= innerWidth + 0.5 && r.bottom <= innerHeight + 0.5; }
"""


@pytest.mark.parametrize(
    ("width", "height", "lang"),
    [(320, 640, "de"), (360, 740, "de"), (768, 1024, "en"), (768, 1024, "de")],
)
def test_the_menus_of_the_board_head_open_inside_the_window(
    browser: Browser, team: Team, width: int, height: int, lang: str
):
    """Each menu of the head of a board can be reached and opens inside the window, in German, where the head is
    widest, as in English."""
    page = open_page(browser, team, lang, width, height, owners=DETAIL_OWNERS)
    go(page, f"{team.url}/draw/b/{team.boards[DETAIL_OWNERS[lang]]}")
    assert page.evaluate(SIDEWAYS) <= 1
    head = page.get_by_test_id("board-head")
    assert head.evaluate(INSIDE)
    buttons = head.locator(".menubar .menu-button")
    # on a phone the menus are folded into one button (its entries: the tests of the folded head below)
    assert buttons.count() >= (1 if width <= 720 else 3)
    for i in range(buttons.count()):
        button = buttons.nth(i)
        button.scroll_into_view_if_needed()
        assert button.evaluate(INSIDE), button.text_content()
        button.tap()
        menu = page.locator(".menu-list").first
        expect(menu).to_be_visible()
        assert menu.evaluate(INSIDE), button.text_content()
        page.keyboard.press("Escape")
        expect(page.locator(".menu-list")).to_have_count(0)
    page.context.close()


# The name of a board in its head: how wide it is shown, and whether it ends in an ellipsis
NAME_SHOWN = """
(el) => ({ width: el.getBoundingClientRect().width, cut: el.scrollWidth > el.clientWidth + 1,
           ellipsis: getComputedStyle(el).textOverflow === "ellipsis" && getComputedStyle(el).whiteSpace === "nowrap" })
"""
LOCALES = Path(__file__).resolve().parents[2] / "web" / "draw" / "locales"
MENU_KEYS = ["file.menu", "edit.menu", "arrange.menu", "help.menu"]


def menu_names(lang: str) -> list[str]:
    """The names of the menus of the head in a language, as its locale file of the drawing tool has them."""
    text = (LOCALES / f"{lang}.ts").read_text(encoding="utf-8")
    return [re.search(rf'"{re.escape(key)}": "([^"]+)"', text).group(1) for key in MENU_KEYS]  # type: ignore[union-attr]


def check_folded_head(page: Page, width: int, groups: list[str]) -> None:
    """The head of a board on a phone: inside the window, the long name at least 6rem wide and cut off with an
    ellipsis, its full text a hint on a tap, and the menus folded into one button that reaches every one of them."""
    assert page.evaluate(SIDEWAYS) <= 1
    head = page.get_by_test_id("board-head")
    assert head.evaluate(INSIDE)
    assert page.evaluate(HEAD_OVERLAPS) == []
    name = head.get_by_test_id("board-name")
    expect(name).to_have_text(LONG_BOARD)
    shown = name.evaluate(NAME_SHOWN)
    assert shown["width"] >= 96, (width, shown)
    assert shown["cut"] and shown["ellipsis"]
    # the whole name as a hint, on a tap as well
    expect(name).to_have_attribute("data-tip", LONG_BOARD)
    name.tap()
    expect(page.locator(".tip.shown")).to_have_text(LONG_BOARD)
    # one button for the menus, at the end of the head and large enough for a finger
    for menu in ("menu-file", "menu-edit", "menu-arrange", "menu-help"):
        expect(page.get_by_test_id(menu)).to_have_count(0)
    more = head.get_by_test_id("menu-more")
    found = more.bounding_box()
    assert found["width"] >= 44 and found["height"] >= 44
    assert found["x"] + found["width"] == pytest.approx(head.bounding_box()["x"] + head.bounding_box()["width"], abs=8)
    more.tap()
    menu = page.get_by_role("menu")
    expect(menu).to_be_visible()
    assert menu.evaluate(INSIDE)
    # every menu is a part of the list under its name, and each of its entries can be scrolled into reach
    expect(menu.get_by_role("group")).to_have_count(len(groups))
    for i, label in enumerate(groups):
        group = menu.get_by_role("group").nth(i)
        expect(group).to_have_accessible_name(label)
        entries = group.get_by_role("menuitem")
        assert entries.count() >= 1
        for j in range(entries.count()):
            entries.nth(j).scroll_into_view_if_needed()
            assert entries.nth(j).evaluate(INSIDE), (label, j)
    # an entry does what it does in the row of menus: the last one opens the keyboard shortcuts
    menu.get_by_role("menuitem").last.tap()
    expect(page.get_by_role("dialog")).to_be_visible()
    expect(page.get_by_role("menu")).to_have_count(0)


@pytest.mark.parametrize("lang", ["en", "de"])
@pytest.mark.parametrize("width", [320, 390])
def test_on_a_phone_the_board_name_stays_readable_and_the_menus_fold_into_one(
    browser: Browser, team: Team, width: int, lang: str
):
    page = open_page(browser, team, lang, width, owners=HEAD_OWNERS)
    go(page, f"{team.url}/draw/b/{team.long_boards[HEAD_OWNERS[lang]]}")
    check_folded_head(page, width, menu_names(lang))
    page.context.close()


@pytest.mark.parametrize("width", [320, 390])
def test_on_a_phone_a_viewer_finds_the_role_and_the_menus_in_the_folded_head(browser: Browser, team: Team, width: int):
    """A guest of a read link (without an account, so in English): the role is the first line of the folded menu
    and its description, and there are only the menus a viewer has."""
    context = browser.new_context(viewport={"width": width, "height": 800}, **PHONE)
    page = context.new_page()
    page.goto(f"{team.url}/draw/r#{team.long_links[HEAD_OWNERS['en']]}")
    page.get_by_test_id("board-head").wait_for()
    page.wait_for_timeout(200)
    role = "Read link · View only"
    expect(page.get_by_test_id("board-role")).to_have_count(0)
    more = page.get_by_test_id("menu-more")
    expect(more).to_have_attribute("aria-description", role)
    more.tap()
    expect(page.locator(".menu-list .menu-note")).to_have_text(role)
    page.keyboard.press("Escape")
    check_folded_head(page, width, ["File", "Help"])
    context.close()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_on_a_tablet_the_grips_of_the_bars_take_a_finger(browser: Browser, team: Team, theme: str):
    """With a coarse pointer every grip is a target of at least 44 px each way that is hit at its edges as well; the
    stroke in it keeps its size."""
    page = open_page(browser, team, "en", 1024, 768, theme=theme, owners=HEAD_OWNERS)
    go(page, f"{team.url}/draw/b/{team.long_boards[HEAD_OWNERS['en']]}")
    for bar in ("toolbar", "viewbar", "participants"):
        grip = page.get_by_test_id(f"{bar}-grip")
        found = grip.bounding_box()
        assert found["width"] >= 44 and found["height"] >= 44, (bar, found)
        # the grip takes a finger anywhere in its box: points 4 px inside each edge (the corners are rounded)
        missed = grip.evaluate(
            """(el) => { const r = el.getBoundingClientRect(), found = [];
                for (const x of [r.left + 4, (r.left + r.right) / 2, r.right - 4])
                  for (const y of [r.top + 4, (r.top + r.bottom) / 2, r.bottom - 4])
                    if (document.elementFromPoint(x, y) !== el) found.push([x - r.left, y - r.top]);
                return found; }"""
        )
        assert missed == [], (bar, missed)
        stroke = grip.evaluate("(el) => { const s = getComputedStyle(el, '::before'); return [s.width, s.height]; }")
        assert stroke in (["4px", "20px"], ["24px", "4px"]), (bar, stroke)
    # the grip lies beside the tools, not on them
    tool = page.get_by_test_id("tool-select").bounding_box()
    grip = page.get_by_test_id("toolbar-grip").bounding_box()
    assert grip["x"] + grip["width"] <= tool["x"] + 0.5
    page.context.close()


def test_with_a_mouse_the_grips_keep_their_size(browser: Browser, team: Team):
    page = open_page(browser, team, "en", 1280, 800, touch=False, owners=HEAD_OWNERS)
    go(page, f"{team.url}/draw/b/{team.long_boards[HEAD_OWNERS['en']]}")
    assert page.get_by_test_id("toolbar-grip").bounding_box()["width"] == pytest.approx(12, abs=0.5)
    assert page.get_by_test_id("viewbar-grip").bounding_box()["height"] == pytest.approx(12, abs=0.5)
    assert page.get_by_test_id("participants-grip").bounding_box()["width"] == pytest.approx(12, abs=0.5)
    page.context.close()


OVERLAPS_IN = r"""
(selector) => {
  const els = [...document.querySelectorAll(selector)].filter((el) => {
    const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; });
  const found = [];
  for (let i = 0; i < els.length; i++) for (let j = i + 1; j < els.length; j++) {
    if (els[i].contains(els[j]) || els[j].contains(els[i])) continue;
    const a = els[i].getBoundingClientRect(), b = els[j].getBoundingClientRect();
    if (Math.min(a.right, b.right) - Math.max(a.left, b.left) > 1 &&
        Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1)
      found.push(`${els[i].textContent.trim().slice(0, 20)} / ${els[j].textContent.trim().slice(0, 20)}`);
  }
  return found;
}
"""
SIDEBAR_PARTS = "[data-testid=sidebar] :is(.side-mark, .switcher-button, .side-entry, .side-fold, .side-account)"


@pytest.mark.parametrize(
    ("width", "height", "drawer"),
    [(844, 390, False), (640, 360, True), (640, 400, True)],
    ids=["rail-phone-across", "drawer-phone-across", "drawer-zoomed"],
)
def test_in_a_low_window_the_parts_of_the_sidebar_do_not_lie_on_each_other(
    browser: Browser, team: Team, width: int, height: int, drawer: bool
):
    """A low window has less room than the sidebar needs: it scrolls instead of pressing its parts together, and the
    account at its end can still be reached."""
    page = open_page(browser, team, "de", width, height, owners=DETAIL_OWNERS)
    go(page, f"{team.url}/w/{team.workspaces[DETAIL_OWNERS['de']]}/members")
    if drawer:
        page.get_by_test_id("sidebar-open").tap()
    sidebar = page.get_by_test_id("sidebar")
    expect(sidebar).to_be_visible()
    assert page.evaluate(OVERLAPS_IN, SIDEBAR_PARTS) == []
    account = sidebar.locator(".side-account")
    account.scroll_into_view_if_needed()
    assert account.evaluate(INSIDE)
    page.context.close()


TOO_SMALL = r"""
() => [...document.querySelectorAll(
    'main :is(button, select, a.page-action, input:not([type=checkbox], [type=radio], [type=file])), '
    + '[data-testid=sidebar] :is(a, button), .side-topbar :is(a, button)')]
  .filter((el) => !el.closest('.editor') && !el.closest('[hidden], .visually-hidden'))
  .filter((el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; })
  .filter((el) => { const r = el.getBoundingClientRect(); return r.height < 43.5 || r.width < 43.5; })
  .map((el) => `${(el.getAttribute('aria-label') || el.textContent).trim().slice(0, 30)} `
    + `${Math.round(el.getBoundingClientRect().width)}x${Math.round(el.getBoundingClientRect().height)}`)
"""


@pytest.mark.parametrize(("width", "height"), [(390, 844), (1024, 768), (844, 390)])
def test_targets_for_a_finger_are_at_least_44_pixels(browser: Browser, team: Team, width: int, height: int):
    page = open_page(browser, team, "en", width, height, owners=TARGET_OWNERS)
    ws = team.workspaces[TARGET_OWNERS["en"]]
    for url in (
        "/draw",
        f"/draw/w/{ws}",
        f"/w/{ws}/members",
        f"/w/{ws}/keys",
        f"/w/{ws}/log",
        "/settings",
    ):
        go(page, team.url + url)
        assert page.evaluate(TOO_SMALL) == [], url
    page.context.close()


def test_with_a_mouse_the_targets_keep_their_size(browser: Browser, team: Team):
    """The larger targets are for fingers only: with a mouse the buttons of the pages keep their height."""
    page = open_page(browser, team, "en", 390, touch=False, owners=TARGET_OWNERS)
    go(page, team.url + "/draw")
    assert box(page, "[data-testid=create-workspace-open]")["height"] < 43.5
    page.context.close()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_in_the_shortcuts_dialog_only_the_body_scrolls(browser: Browser, team: Team, theme: str):
    """In a low window the head of the dialog stays where it is while its body scrolls, inside the rounded box, and the
    scrollbar has room of its own beside the content."""
    page = open_page(browser, team, "en", 1280, 520, touch=False, theme=theme, owners=DETAIL_OWNERS)
    go(page, f"{team.url}/draw/b/{team.boards[DETAIL_OWNERS['en']]}")
    page.keyboard.press("?")
    dialog = page.get_by_test_id("shortcut-help")
    expect(dialog).to_be_visible()
    page.wait_for_timeout(400)  # the dialog has settled after its opening animation
    assert dialog.evaluate(INSIDE)
    assert dialog.evaluate("d => getComputedStyle(d).overflow") == "hidden"
    body = dialog.locator(".dialog-body")
    assert body.evaluate("b => getComputedStyle(b).overflowY") == "auto"
    assert body.evaluate("b => b.scrollHeight > b.clientHeight + 10")
    head = dialog.locator(".dialog-head")
    before = head.bounding_box()
    body.evaluate("b => { b.scrollTop = b.scrollHeight; }")
    page.wait_for_timeout(100)
    assert body.evaluate("b => b.scrollTop") > 0
    after = head.bounding_box()
    assert after["y"] == pytest.approx(before["y"], abs=0.5)
    assert after["height"] == pytest.approx(before["height"], abs=0.5)
    assert head.evaluate(INSIDE)
    # the content ends before the scrollbar, which sits in the room the body keeps for it
    assert body.evaluate("b => getComputedStyle(b).scrollbarGutter") == "stable"
    widest = body.evaluate(
        "b => Math.max(...[...b.querySelectorAll('table')].map((t) => t.getBoundingClientRect().right))"
    )
    inner = body.evaluate("b => b.getBoundingClientRect().left + b.clientLeft + b.clientWidth")
    assert widest <= inner + 0.5
    page.context.close()


def css_color(page: Page, value: str) -> str:
    """A colour as the browser writes it in computed styles."""
    return page.evaluate(
        "v => { const s = document.createElement('span'); s.style.color = v; document.body.append(s);"
        " const c = getComputedStyle(s).color; s.remove(); return c; }",
        value,
    )


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_scrollbars_are_thin_and_take_the_colours_of_the_theme(browser: Browser, team: Team, theme: str):
    page = open_page(browser, team, "en", 1280, touch=False, theme=theme, owners=DETAIL_OWNERS)
    go(page, f"{team.url}/w/{team.workspaces[DETAIL_OWNERS['en']]}/members")
    root = page.evaluate(
        "() => { const s = getComputedStyle(document.documentElement);"
        " return [s.scrollbarWidth, s.scrollbarColor, s.scrollbarGutter]; }"
    )
    thumb = css_color(page, "var(--line-hover)")
    assert root[0] == "thin"
    assert root[1].startswith(thumb)
    # the page does not move sideways when a scrollbar appears
    assert root[2] == "stable"
    page.context.close()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_entries_of_the_workspace_switcher_use_the_colours_of_the_menus(browser: Browser, team: Team, theme: str):
    """ "All workspaces" is an entry like the others: the tint of the menus under the pointer, and the line above it
    is the thin line of the theme, not a dark border."""
    page = open_page(browser, team, "en", 1440, touch=False, theme=theme, owners=DETAIL_OWNERS)
    go(page, team.url + "/draw")
    page.get_by_test_id("workspace-switcher").click()
    entry = page.get_by_test_id("workspace-all")
    expect(entry).to_be_visible()
    entry.hover()
    hover = css_color(page, "var(--island-hover)")
    expect(entry).to_have_css("background-color", hover)
    assert entry.evaluate("e => getComputedStyle(e).borderTopWidth") == "0px"
    line = entry.evaluate("e => { const s = getComputedStyle(e, '::before'); return [s.height, s.backgroundColor]; }")
    assert line == ["1px", css_color(page, "var(--line)")]
    choice = page.get_by_test_id("workspace-choice").first
    choice.hover()
    expect(choice).to_have_css("background-color", hover)
    page.context.close()


@pytest.mark.parametrize(
    "width,height,touch", [(1440, 900, False), (1280, 800, False), (1024, 768, True), (820, 1180, True)]
)
def test_the_accounts_table_of_the_administration_fits_its_columns(
    browser: Browser, team: Team, width: int, height: int, touch: bool
):
    """No cell of the list of accounts is narrower than what it shows: the state of an account and long addresses
    stay inside their column, and an address keeps room to be read. Where the seven columns would not
    leave it that room (a tablet), each account is a block of its own as on a phone."""
    options = {"is_mobile": True, "has_touch": True} if touch else {}
    page = browser.new_context(viewport={"width": width, "height": height}, **options).new_page()
    page.goto(team.url + "/login")
    page.locator("#email").fill("admin@example.test")
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()
    page.wait_for_url(re.compile(r"^(?!.*/login)"))
    page.goto(team.url + "/admin")
    page.get_by_test_id("account-row").first.wait_for()
    cut = page.evaluate(
        "() => [...document.querySelectorAll('[data-testid=account-list] td:not(:last-child)')]"
        ".filter((td) => td.scrollWidth > td.clientWidth + 1).map((td) => td.textContent.trim())"
    )
    assert cut == []
    # the address keeps room to be read: wider than a few letters, whatever the width of the window
    widths = page.evaluate(
        "() => [...document.querySelectorAll('[data-testid=account-row] td:nth-child(2)')]"
        ".map((td) => td.getBoundingClientRect().width)"
    )
    assert widths and min(widths) >= 160, widths
    # the actions at the end of a row end at the edge of the text, inside the card
    card = box(page, "[data-testid=accounts]")
    for action in page.get_by_test_id("account-row").locator("button").all():
        right = action.bounding_box()
        assert right["x"] + right["width"] <= card["x"] + card["width"] + 0.5
    page.context.close()


def test_the_page_head_overlap_check_sees_an_overlap(browser: Browser, team: Team):
    """The check above finds a title that lies under its action."""
    page = open_page(browser, team, "en", 390, owners=DETAIL_OWNERS)
    go(page, team.url + "/draw")
    # the action moved onto the title, as it lay before the head made room for it
    page.locator(".page-head.with-action > :not(.page-head-text)").evaluate(
        "el => { const t = el.parentElement.querySelector('h1').getBoundingClientRect();"
        " const a = el.getBoundingClientRect();"
        " el.style.transition = 'none'; el.style.transform = `translateY(${t.top - a.top}px)`; }"
    )
    assert page.evaluate(HEAD_OVERLAPS) != []
    page.context.close()


def test_a_page_the_api_limit_refused_fails_at_once_with_the_reason(browser: Browser, team: Team):
    """go() reports an answer 429 of the API as such: here the session of the page is refused as at the limit."""
    page = open_page(browser, team, "en", 390, owners=DETAIL_OWNERS)
    page.route(
        "**/api/session",
        lambda route: route.fulfill(status=429, json={"detail": "Too many requests"}, headers={"Retry-After": "60"}),
    )
    started = time.monotonic()
    with pytest.raises(pytest.fail.Exception, match=r"429 \(Too many attempts\)"):
        go(page, team.url + "/draw")
    assert time.monotonic() - started < 10
    page.context.close()
