"""Choosing in the choice of one value of the shell (web/src/select.tsx): a button with the role combobox that opens a
listbox. Playwright's select_option works only on a select element, so the tests choose as a person does: open the
list with a click and click the entry."""

from playwright.sync_api import Locator, expect


def listbox(select: Locator) -> Locator:
    """The list that `select` opens; its entries are there only while it is open."""
    return select.page.locator(f"#{select.get_attribute('aria-controls')}")


def options(select: Locator) -> Locator:
    """The entries of the list of `select`."""
    return listbox(select).get_by_role("option")


def choose(select: Locator, value: str | None = None, *, label: str | None = None) -> None:
    """Opens the list of `select` and clicks the entry with this value, or with this text; the list closes."""
    assert (value is None) != (label is None), "give a value or a label"
    select.click()
    found = listbox(select)
    entry = (
        found.locator(f'[role=option][data-value="{value}"]')
        if value is not None
        else found.get_by_role("option", name=label, exact=True)
    )
    entry.click()
    expect(select).to_have_attribute("aria-expanded", "false")


def option_texts(select: Locator) -> list[str]:
    """The texts of the entries of `select`, in their order; opens the list and closes it again with Escape."""
    select.click()
    entries = options(select)
    expect(entries.first).to_be_visible()
    texts = [t.strip() for t in entries.all_inner_texts()]
    select.press("Escape")
    expect(select).to_have_attribute("aria-expanded", "false")
    return texts


def expect_value(select: Locator, value: str) -> None:
    """The value `select` holds."""
    expect(select).to_have_attribute("data-value", value)


def expect_options(select: Locator, texts: list[str]) -> None:
    """The entries of `select` have these texts, in this order (retried until they do); opens the list and closes it
    again with Escape."""
    select.click()
    expect(options(select)).to_have_text(texts)
    select.press("Escape")
    expect(select).to_have_attribute("aria-expanded", "false")
