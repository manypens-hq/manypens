"""The interface is English until someone signs in, whatever language the browser asks for. A signed-in account
chooses between English and German in the settings; the choice is stored with the account and applies at once, after
a reload and after signing in again. In either language no interface text of the other language is left."""

import re

import pytest
from playwright.sync_api import Browser, Page, expect
from select_helpers import choose

from board_tools import write_elements
from conftest import (
    ADMIN_PASSWORD,
    api_client,
    api_create_accounts,
    browser_setup_admin,
    interface_texts,
    invitation_token,
    unique_email,
    wait_for_mail,
)

pytestmark = pytest.mark.e2e
ADMIN = "admin@example.test"
RECT = {
    "id": "00000000-0000-4000-8000-000000000001",
    "type": "rectangle",
    "x": 100,
    "y": 100,
    "width": 160,
    "height": 100,
    "angle": 0,
    "z": 1,
    "groupIds": [],
    "seed": 3,
    "label": {"text": "Sketch"},
    "style": {
        "strokeColor": "#1e1e1e",
        "fill": {"color": None, "pattern": "hachure"},
        "strokeWidth": 2,
        "strokeStyle": "solid",
        "opacity": 1,
    },
}


def dictionaries() -> dict[str, dict[str, str]]:
    """The texts of both languages from web/src/locales and web/draw/locales (key -> text)."""
    texts = {lang: interface_texts(lang) for lang in ("de", "en")}
    assert len(texts["en"]) > 300 and texts["en"].keys() == texts["de"].keys()
    return texts


def foreign_fragments(lang: str) -> set[str]:
    """Pieces of text that exist only in the other language: in `lang` they must not appear anywhere on the page."""
    d = dictionaries()
    other = "en" if lang == "de" else "de"
    own_texts = list(d[lang].values())
    out = set()
    for text in d[other].values():
        for frag in re.split(r"\{\w+\}", text):
            frag = frag.strip(" ·:,.")
            if len(frag) >= 3 and re.search(r"[^\W\d_]{3,}", frag) and not any(frag in own for own in own_texts):
                out.add(frag)
    return out


def page_texts(page: Page) -> str:
    """Visible text plus the labels for assistive technology (aria-label, aria-description, title, placeholder,
    alt), the hints that appear on hover or focus (data-tip with the shortcut in data-key) and the options."""
    return page.evaluate("""() => {
        const attributes = ['aria-label', 'aria-description', 'title', 'placeholder', 'alt', 'data-tip', 'data-key'];
        const parts = [document.body.innerText];
        for (const el of document.querySelectorAll(attributes.map((a) => `[${a}]`).join(',')))
            for (const a of attributes)
                if (el.getAttribute(a)) parts.push(el.getAttribute(a));
        for (const o of document.querySelectorAll('option')) parts.push(o.textContent);
        return parts.join('\\n');
    }""")


def assert_only(page: Page, lang: str, where: str) -> None:
    expect(page.locator("html")).to_have_attribute("lang", lang)
    text = page_texts(page)
    found = sorted(f for f in foreign_fragments(lang) if f in text)
    assert not found, f"{where}: text of the other language on the page: {found}"


@pytest.fixture
def instance(fresh_instance):
    """An admin set up without naming a language, a workspace with one more member, and a board with one labeled
    rectangle."""
    c = api_client(fresh_instance.url)
    try:
        r = c.post(
            "/api/setup",
            json={
                "setupKey": fresh_instance.setup_key,
                "email": ADMIN,
                "name": "Ada Admin",
                "password": ADMIN_PASSWORD,
            },
        )
        r.raise_for_status()
        assert r.json()["account"]["language"] == "en"
        emails = api_create_accounts(fresh_instance, ["Ben"])
        ws = c.post("/api/workspaces", json={"name": "Team A"}).json()["id"]
        c.post(f"/api/workspaces/{ws}/members", json={"email": emails["Ben"], "role": "viewer"}).raise_for_status()
        board = c.post(f"/api/workspaces/{ws}/boards", json={"name": "Sketch"}).json()["id"]
        write_elements(c, board, [RECT])
    finally:
        c.close()
    return fresh_instance, ws, board


def login(page: Page, url: str) -> None:
    page.goto(f"{url}/login")
    page.locator("#email").fill(ADMIN)
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()
    page.get_by_test_id("nav-settings").wait_for()


def tour(page: Page, url: str, ws: str, board: str, lang: str) -> None:
    """Visit every area of the interface and check in each state that only `lang` is visible."""
    page.goto(f"{url}/")
    page.get_by_role("heading", level=1).wait_for()
    assert_only(page, lang, "home")
    page.goto(f"{url}/draw/w/{ws}")
    page.get_by_test_id("workspace-pages").wait_for()
    assert_only(page, lang, "workspace")
    page.goto(f"{url}/w/{ws}/members")
    page.get_by_test_id("member-row").first.wait_for()
    assert_only(page, lang, "members")
    # an error message: adding a member who has no account
    page.get_by_test_id("add-member-open").click()
    form = page.get_by_test_id("add-member")
    form.locator("input[type=email]").fill("nobody@example.test")
    form.locator("button[type=submit]").click()
    page.get_by_test_id("form-error").wait_for()
    assert_only(page, lang, "error message")
    form.get_by_role("button").first.click()
    for view in ("keys", "log"):
        page.goto(f"{url}/w/{ws}/{view}")
        page.locator(".table-card").wait_for()
        assert_only(page, lang, view)
    page.goto(f"{url}/draw/b/{board}")
    expect(page.get_by_test_id("board-sync")).to_have_attribute("data-synced", "true", timeout=10000)
    assert_only(page, lang, "editor")
    for menu in ("menu-edit", "menu-arrange", "menu-help"):
        page.get_by_test_id(menu).click()
        page.locator("[role=menu]").wait_for()
        assert_only(page, lang, f"editor, {menu}")
        page.keyboard.press("Escape")
    box = page.get_by_test_id("board-canvas").bounding_box()
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)  # an empty spot
    page.get_by_test_id("board-canvas").focus()
    page.keyboard.press("ControlOrMeta+a")
    page.locator(".style-panel").wait_for()
    assert_only(page, lang, "editor, style panel")
    page.keyboard.press("?")
    page.get_by_test_id("shortcut-help").wait_for()
    assert_only(page, lang, "shortcut overview")
    page.keyboard.press("Escape")
    page.goto(f"{url}/settings")
    page.get_by_test_id("settings").wait_for()
    assert_only(page, lang, "settings")
    page.goto(f"{url}/admin")
    page.get_by_test_id("invitation-list").wait_for()
    assert_only(page, lang, "administration")


def choose_language(page: Page, url: str, lang: str) -> None:
    page.goto(f"{url}/settings")
    choose(page.get_by_test_id("settings-language"), lang)
    expect(page.locator("html")).to_have_attribute("lang", lang)


def reload_settings(page: Page) -> None:
    page.reload()
    page.get_by_test_id("settings").wait_for()


def logout(page: Page) -> None:
    page.get_by_test_id("logout").click()
    page.locator("input[type=password]").wait_for()


def test_first_visit_is_english_and_the_chosen_language_stays_without_text_of_the_other(browser: Browser, instance):
    inst, ws, board = instance
    page = browser.new_context(locale="de-DE", viewport={"width": 1280, "height": 900}).new_page()
    page.goto(f"{inst.url}/")
    page.locator("input[type=password]").wait_for()
    assert_only(page, "en", "first visit with a German browser")
    login(page, inst.url)
    tour(page, inst.url, ws, board, "en")

    choose_language(page, inst.url, "de")
    expect(page.get_by_test_id("nav-settings")).to_have_text(dictionaries()["de"]["app.settings"])  # without a reload
    assert_only(page, "de", "settings right after switching")
    reload_settings(page)
    assert_only(page, "de", "settings after a reload")
    tour(page, inst.url, ws, board, "de")

    # signed out the interface is English again; the choice comes back with the account
    logout(page)
    assert_only(page, "en", "sign-in page after signing out")
    login(page, inst.url)
    assert_only(page, "de", "after signing in again")

    choose_language(page, inst.url, "en")
    expect(page.get_by_test_id("nav-settings")).to_have_text("Settings")
    reload_settings(page)
    assert_only(page, "en", "settings after a reload")
    tour(page, inst.url, ws, board, "en")
    logout(page)
    login(page, inst.url)
    assert_only(page, "en", "after signing in again")


@pytest.mark.parametrize("locale", ["en-US", "de-DE", "fr-FR"])
def test_before_sign_in_the_interface_is_english_in_every_browser_language(browser: Browser, instance, locale):
    inst, _, _ = instance
    page = browser.new_context(locale=locale).new_page()
    page.goto(f"{inst.url}/login")
    page.locator("input[type=password]").wait_for()
    expect(page.locator("button[type=submit]")).to_have_text("Sign in")
    assert_only(page, "en", f"sign-in page ({locale})")
    # wrong credentials: the error message is English as well
    page.locator("input[type=email]").fill(ADMIN)
    page.locator("input[type=password]").fill("wrong-password")
    page.locator("button[type=submit]").click()
    page.get_by_test_id("form-error").wait_for()
    assert_only(page, "en", f"sign-in error ({locale})")
    page.goto(f"{inst.url}/register")
    page.get_by_test_id("register-invite-only").wait_for()
    assert_only(page, "en", f"registration without an invitation ({locale})")
    page.goto(f"{inst.url}/setup")
    page.get_by_test_id("setup-closed").wait_for()
    assert_only(page, "en", f"setup already completed ({locale})")


def test_forms_before_sign_in_name_their_submit_buttons_in_english(page: Page, fresh_instance):
    """Every form that can be reached without being signed in names its submit button in English: setup, signing
    in, requesting a link for a new password, setting the new password and accepting an invitation."""
    url = fresh_instance.url
    admin, invited = unique_email("admin"), unique_email("zoe")
    submit = page.locator("button[type=submit]")
    page.goto(f"{url}/setup")
    expect(submit).to_have_text("Create admin account")
    browser_setup_admin(page, fresh_instance, email=admin)
    page.get_by_test_id("invite-open").click()
    page.locator("#invite-email").fill(invited)
    page.get_by_test_id("invite-form").locator("button[type=submit]").click()
    page.get_by_test_id("invite-sent").wait_for()

    page.get_by_test_id("logout").click()
    expect(page).to_have_url(f"{url}/login")
    expect(submit).to_have_text("Sign in")
    page.get_by_test_id("forgot-link").click()
    expect(page).to_have_url(f"{url}/forgot")
    expect(submit).to_have_text("Request link")
    page.locator("#email").fill(admin)
    submit.click()
    page.get_by_test_id("forgot-sent").wait_for()

    reset_link = re.search(r"http://\S+/reset#token=[A-Za-z0-9_-]+", wait_for_mail(admin))
    assert reset_link, "no link in the mail for the new password"
    page.goto(reset_link.group(0))
    expect(submit).to_have_text("Save password")
    page.goto(f"{url}/register#token={invitation_token(wait_for_mail(invited))}")
    expect(page.locator("#email")).to_have_value(invited)
    expect(submit).to_have_text("Create account")
