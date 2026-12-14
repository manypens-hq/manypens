"""The shared parts of the shell (web/src/dialog.tsx, menu.tsx, tabs.tsx, avatar.tsx) as a tool
uses them: taken from the module of the shell at runtime (globalThis.ManyPens.modules), rendered
into a page of the shell, and used with the keyboard and by what screen readers are told (roles,
names, aria-current, inert).

- Dialog: the focus starts inside and stays inside (Tab and Shift+Tab go around), the rest of the
  page is inert, Escape, Cancel, and a click next to it close it, and the focus returns to the
  button that opened it. A dialog that is not dismissible closes only with its own button.
- Confirmation: the focus starts on Cancel, the step is a red button, a failed step keeps the
  dialog open and says why.
- Menu: opened from its button with the keyboard, the arrow keys, Home, and End move over the
  entries that can be chosen, Escape closes it on its button, a chosen entry gives the focus back
  to the button.
- Tabs: links with their addresses, the current view marked as the page, a plain click handled by
  the page.
- Avatar: people round, agents square, each named with its kind.
"""

import pytest
from playwright.sync_api import Browser, Page, expect

pytestmark = pytest.mark.e2e

# A small page of a tool built with the parts of the shell, without a build step: React and the
# parts come from the shell, as for a tool without a bundler.
HARNESS = """
() => {
  const { react: React, "react-dom/client": client, "@manypens/shell": shell } = globalThis.ManyPens.modules;
  const h = React.createElement;
  window.__events = [];
  window.__failNext = true;
  function Probe() {
    const [open, setOpen] = React.useState(null);
    const [inner, setInner] = React.useState(false);
    const close = () => setOpen(null);
    return h("div", { className: "page" },
      h("button", { type: "button", "data-testid": "open-form", onClick: () => setOpen("form") }, "Open form"),
      h("button", { type: "button", "data-testid": "open-key", onClick: () => setOpen("key") }, "Open key"),
      h("button", { type: "button", "data-testid": "open-confirm", onClick: () => setOpen("confirm") }, "Open confirm"),
      h("button", { type: "button", "data-testid": "open-menus", onClick: () => setOpen("menus") }, "Open menus"),
      h(shell.Menu, {
        testId: "menu",
        label: "More actions for Checkout flow",
        items: [
          { id: "rename", label: "Rename" },
          { id: "copy", label: "Copy", disabled: true },
          { id: "export", label: "Export" },
          "separator",
          { id: "delete", label: "Delete", danger: true },
        ],
        onSelect: (id) => window.__events.push("select:" + id),
      }),
      h(shell.Menu, { testId: "plain-menu", items: [{ id: "one", label: "One" }], onSelect: () => {} }),
      h(shell.Menu, {
        testId: "idle-menu",
        label: "Nothing to do",
        items: [{ id: "none", label: "Nothing", disabled: true }],
        onSelect: () => {},
      }),
      h(shell.Tabs, {
        testId: "tabs",
        label: "Views of the project",
        current: "/probe/overview",
        items: [
          { href: "/probe/overview", label: "Overview" },
          { href: "/probe/board", label: "Board" },
          { href: "/probe/backlog", label: "Backlog" },
        ],
        onNavigate: (href) => window.__events.push("navigate:" + href),
      }),
      h(shell.Avatar, { name: "Jana Meyer", kind: "person" }),
      h(shell.Avatar, { name: "Planner", kind: "agent" }),
      open === "form" && h(shell.Dialog, {
        title: "Create key",
        onClose: close,
        testId: "form",
        actions: [
          h("button", { key: "c", type: "button", className: "secondary", onClick: close }, "Cancel"),
          h("button", { key: "s", type: "button", onClick: close }, "Create key"),
        ],
      }, h("label", { htmlFor: "probe-name" }, "Name"), h("input", { id: "probe-name" }),
        h("button", { type: "button", "data-testid": "open-inner", onClick: () => setInner(true) }, "Remove"),
        inner && h(shell.ConfirmDialog, {
          title: "Remove the name?",
          confirmLabel: "Remove",
          testId: "inner",
          onConfirm: () => window.__events.push("inner"),
          onClose: () => setInner(false),
        })),
      open === "key" && h(shell.Dialog, {
        title: "New access key",
        onClose: close,
        dismissible: false,
        testId: "key",
        actions: h("button", { type: "button", className: "secondary", onClick: close }, "Done"),
      }, h("p", null, "mp_probe")),
      open === "menus" && h(shell.Dialog, {
        title: "Board actions",
        onClose: close,
        actions: h("button", { type: "button", className: "secondary", onClick: close }, "Close"),
      },
        h(shell.Menu, {
          testId: "dialog-menu",
          label: "Nothing here",
          items: [{ id: "none", label: "Nothing", disabled: true }],
          onSelect: () => {},
        }),
        h("input", { id: "after-menu", "aria-label": "Note" })),
      open === "confirm" && h(shell.ConfirmDialog, {
        title: "Revoke key Planner?",
        message: "Agents that use it lose access at once. This cannot be undone.",
        confirmLabel: "Revoke",
        danger: true,
        testId: "confirm",
        onConfirm: async () => {
          if (window.__failNext) { window.__failNext = false; throw new Error("offline"); }
          window.__events.push("revoked");
        },
        onClose: close,
      }),
    );
  }
  const element = document.createElement("div");
  element.id = "probe";
  document.body.appendChild(element);
  client.createRoot(element).render(h(Probe));
}
"""


@pytest.fixture
def probe(browser: Browser, app_url: str) -> Page:
    page = browser.new_context(viewport={"width": 1000, "height": 800}).new_page()
    page.goto(f"{app_url}/login")
    page.locator("#root h1").first.wait_for()
    page.evaluate(HARNESS)
    page.get_by_test_id("open-form").wait_for()
    yield page
    page.context.close()


def focused_test_id(page: Page) -> str | None:
    return page.evaluate("document.activeElement && document.activeElement.dataset.testid || null")


def focused_text(page: Page) -> str:
    return page.evaluate("(e => (e ? e.textContent || e.id : ''))(document.activeElement)")


def test_a_dialog_keeps_the_focus_and_returns_it_to_its_button(probe: Page):
    page = probe
    page.get_by_test_id("open-form").focus()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name="Create key")
    expect(dialog).to_be_visible()
    assert dialog.get_attribute("aria-modal") == "true"
    # The focus starts on the first control and goes around inside: name, Remove, Cancel, Create key, name again
    expect(page.locator("#probe-name")).to_be_focused()
    page.keyboard.press("Tab")
    assert focused_text(page) == "Remove"
    page.keyboard.press("Tab")
    assert focused_text(page) == "Cancel"
    page.keyboard.press("Tab")
    assert focused_text(page) == "Create key"
    page.keyboard.press("Tab")
    expect(page.locator("#probe-name")).to_be_focused()
    page.keyboard.press("Shift+Tab")
    assert focused_text(page) == "Create key"
    # Everything else is inert: no click, no focus, nothing for a screen reader
    assert page.get_by_test_id("open-form").evaluate("e => e.closest('[inert]') !== null")
    assert page.locator("#root").evaluate("e => e.inert")
    # Escape closes it, the focus is back on the button that opened it, and nothing is inert anymore
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    assert focused_test_id(page) == "open-form"
    assert page.evaluate("document.querySelectorAll('[inert]').length") == 0
    # Cancel closes it as well
    page.keyboard.press("Enter")
    page.get_by_role("button", name="Cancel").click()
    expect(dialog).to_have_count(0)
    assert focused_test_id(page) == "open-form"
    # And a click next to it
    page.get_by_test_id("open-form").click()
    expect(dialog).to_be_visible()
    page.mouse.click(5, 5)
    expect(dialog).to_have_count(0)


def test_a_dialog_that_is_not_dismissible_closes_only_with_its_own_button(probe: Page):
    page = probe
    page.get_by_test_id("open-key").click()
    dialog = page.get_by_role("dialog", name="New access key")
    expect(dialog).to_be_visible()
    page.keyboard.press("Escape")
    page.mouse.click(5, 5)
    expect(dialog).to_be_visible()
    # The only control has the focus still, and Tab keeps it there
    assert focused_text(page) == "Done"
    page.keyboard.press("Tab")
    assert focused_text(page) == "Done"
    page.keyboard.press("Enter")
    expect(dialog).to_have_count(0)
    assert focused_test_id(page) == "open-key"


def test_a_confirmation_starts_on_cancel_and_says_why_a_step_failed(probe: Page):
    page = probe
    page.get_by_test_id("open-confirm").click()
    dialog = page.get_by_role("dialog", name="Revoke key Planner?")
    expect(dialog).to_contain_text("This cannot be undone.")
    assert focused_text(page) == "Cancel"
    revoke = dialog.get_by_role("button", name="Revoke")
    danger = page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--danger').trim()")
    red = tuple(int(danger[i : i + 2], 16) for i in (1, 3, 5))
    assert revoke.evaluate("e => getComputedStyle(e).backgroundColor") == "rgb({}, {}, {})".format(*red)
    # The step fails: the dialog stays and names the problem
    revoke.click()
    expect(dialog.get_by_role("alert")).to_be_visible()
    expect(dialog).to_be_visible()
    # The second try works: the dialog closes and the focus returns
    revoke.click()
    expect(dialog).to_have_count(0)
    assert page.evaluate("window.__events") == ["revoked"]
    assert focused_test_id(page) == "open-confirm"
    # Cancel does nothing else
    page.keyboard.press("Enter")
    expect(dialog).to_be_visible()
    page.keyboard.press("Enter")  # on Cancel
    expect(dialog).to_have_count(0)
    assert page.evaluate("window.__events") == ["revoked"]


def test_a_menu_works_with_the_keyboard(probe: Page):
    page = probe
    button = page.get_by_role("button", name="More actions for Checkout flow")
    expect(button).to_have_attribute("aria-haspopup", "menu")
    expect(button).to_have_attribute("aria-expanded", "false")
    # A "···" button without a label of the caller has the name of the shell
    expect(page.get_by_role("button", name="More actions", exact=True)).to_have_count(1)
    button.focus()
    page.keyboard.press("Enter")
    menu = page.get_by_role("menu", name="More actions for Checkout flow")
    expect(menu).to_be_visible()
    expect(button).to_have_attribute("aria-expanded", "true")
    assert focused_text(page) == "Rename"
    # The arrow keys skip the entry that cannot be chosen and go around; Home and End jump
    page.keyboard.press("ArrowDown")
    assert focused_text(page) == "Export"
    page.keyboard.press("ArrowDown")
    assert focused_text(page) == "Delete"
    page.keyboard.press("ArrowDown")
    assert focused_text(page) == "Rename"
    page.keyboard.press("End")
    assert focused_text(page) == "Delete"
    page.keyboard.press("Home")
    assert focused_text(page) == "Rename"
    # Escape closes it and puts the focus back on its button
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    assert focused_test_id(page) == "menu"
    # Arrow Up opens it on the last entry; Enter chooses, the focus goes back to the button
    page.keyboard.press("ArrowUp")
    assert focused_text(page) == "Delete"
    page.keyboard.press("ArrowUp")
    page.keyboard.press("Enter")
    expect(menu).to_have_count(0)
    assert page.evaluate("window.__events") == ["select:export"]
    assert focused_test_id(page) == "menu"
    # The disabled entry is announced as such; a click elsewhere closes the menu
    button.click()
    expect(menu.get_by_role("menuitem", name="Copy")).to_be_disabled()
    expect(menu.get_by_role("menuitem")).to_have_count(4)
    page.mouse.click(5, 5)
    expect(menu).to_have_count(0)


def test_tabs_are_links_to_the_views_with_the_current_one_marked(probe: Page):
    page = probe
    nav = page.get_by_role("navigation", name="Views of the project")
    links = nav.get_by_role("link")
    expect(links).to_have_text(["Overview", "Board", "Backlog"])
    expect(nav.get_by_role("link", name="Overview")).to_have_attribute("aria-current", "page")
    expect(nav.get_by_role("link", name="Board")).not_to_have_attribute("aria-current", "page")
    expect(nav.get_by_role("link", name="Board")).to_have_attribute("href", "/probe/board")
    address = page.url
    nav.get_by_role("link", name="Board").focus()
    page.keyboard.press("Enter")
    assert page.evaluate("window.__events") == ["navigate:/probe/board"]
    assert page.url == address  # the page handled it, the browser did not load anything
    # The current view is not opened again
    nav.get_by_role("link", name="Overview").click()
    assert page.evaluate("window.__events") == ["navigate:/probe/board"]


def test_avatars_show_people_round_and_agents_square_and_name_their_kind(probe: Page):
    page = probe
    person = page.get_by_role("img", name="Jana Meyer, person")
    agent = page.get_by_role("img", name="Planner, agent")
    expect(person).to_have_attribute("data-initials", "JM")
    expect(agent).to_have_attribute("data-initials", "PL")
    assert person.evaluate("e => getComputedStyle(e).borderRadius") == "50%"
    assert agent.evaluate("e => getComputedStyle(e).borderRadius") == "8px"
    # The initials of an agent in the monospace font (Firefox names the family without quotes)
    assert agent.evaluate("e => getComputedStyle(e).fontFamily").replace('"', "").startswith("Geist Mono,")


def test_a_dialog_opened_inside_another_keeps_its_own_focus(probe: Page):
    page = probe
    page.get_by_test_id("open-form").click()
    page.get_by_test_id("open-inner").click()
    inner = page.get_by_role("dialog", name="Remove the name?")
    expect(inner).to_be_visible()
    # Tab goes around inside the inner dialog, not stuck and not into the outer one
    assert focused_text(page) == "Cancel"
    page.keyboard.press("Tab")
    assert focused_text(page) == "Remove"
    page.keyboard.press("Tab")
    assert focused_text(page) == "Cancel"
    page.keyboard.press("Shift+Tab")
    assert focused_text(page) == "Remove"
    # Escape closes only the inner one, and the focus returns to its button in the outer one
    page.keyboard.press("Escape")
    expect(inner).to_have_count(0)
    expect(page.get_by_role("dialog", name="Create key")).to_be_visible()
    assert focused_test_id(page) == "open-inner"
    page.keyboard.press("Tab")
    assert focused_text(page) == "Cancel"


def test_a_menu_without_an_entry_to_choose_still_closes_with_escape(probe: Page):
    page = probe
    button = page.get_by_role("button", name="Nothing to do")
    button.click()
    menu = page.get_by_role("menu", name="Nothing to do")
    expect(menu).to_be_visible()
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    assert focused_test_id(page) == "idle-menu"
    # Also when it was opened with Arrow Up, toward its last entry
    page.keyboard.press("ArrowUp")
    expect(menu).to_be_visible()
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    assert focused_test_id(page) == "idle-menu"


def test_tab_leaves_an_open_menu_to_the_control_after_its_button(probe: Page):
    page = probe
    page.get_by_test_id("menu").focus()
    page.keyboard.press("Enter")
    assert focused_text(page) == "Rename"
    page.keyboard.press("Tab")
    expect(page.get_by_role("menu")).to_have_count(0)
    assert focused_test_id(page) == "plain-menu"


def test_tab_leaves_a_menu_in_a_dialog_to_the_next_control_of_the_dialog(probe: Page):
    page = probe
    page.get_by_test_id("open-menus").click()
    expect(page.get_by_role("dialog", name="Board actions")).to_be_visible()
    assert focused_test_id(page) == "dialog-menu"
    page.keyboard.press("Enter")
    expect(page.get_by_role("menu", name="Nothing here")).to_be_visible()
    page.keyboard.press("Tab")
    expect(page.get_by_role("menu")).to_have_count(0)
    expect(page.locator("#after-menu")).to_be_focused()
