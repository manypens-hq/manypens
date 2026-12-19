"""The limit of boards per workspace (quota draw.boards) in the browser.

A quota policy of a package (the stand-in `quota.tight` of tests/providers/standin with
STANDIN_BOARDS) sets the number of boards a workspace may have. On the page of the workspace,
creating a board, importing a file as a new board, and importing dropped files stop at it, with the
message of the policy;
without a message the interface shows its own text, in the language of the account.
"""

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from editor_helpers import create_board, drop_files
from playwright.sync_api import Page, expect

from conftest import Instance, _instance, api_set_language, browser_login, interface_texts
from tool_site import STANDIN, STANDIN_ENTRY_POINTS, distribution

pytestmark = pytest.mark.e2e

MESSAGE = "This plan has room for a few boards per workspace."
SMALL = b'{"format": "manypens-board/v1", "name": "Imported", "elements": []}'


def standin(tmp_path: Path, **extra: str) -> dict[str, str]:
    """An instance with the quota policy of the stand-in package and room for two boards per
    workspace; everything else built in."""
    site = distribution(tmp_path / "site", "manypens-standin", STANDIN_ENTRY_POINTS, [STANDIN])
    return {
        "PYTHONPATH": os.pathsep.join(p for p in (str(site), os.environ.get("PYTHONPATH")) if p),
        "MP_DATA_DIR": str(tmp_path / "data"),
        "MP_QUOTA": "tight",
        "STANDIN_QUOTAS": str(tmp_path / "quotas.jsonl"),
        "STANDIN_BOARDS": "2",
        **extra,
    }


@pytest.fixture
def two_boards(tmp_path: Path) -> Iterator[Instance]:
    yield from _instance(tmp_path, standin(tmp_path))


@pytest.fixture
def two_boards_without_message(tmp_path: Path) -> Iterator[Instance]:
    yield from _instance(tmp_path, standin(tmp_path, STANDIN_BOARDS_MESSAGE=""))


def workspace_page(page: Page, instance: Instance) -> tuple[str, str]:
    """Anna's workspace with one board, open in the browser; returns her email and the address."""
    setup = create_board(instance, ("Anna",))
    email = setup.emails["Anna"]
    browser_login(page, instance.url, email)
    address = f"{instance.url}/draw/w/{setup.workspace_id}"
    page.goto(address)
    expect(page.get_by_test_id("board-row")).to_have_count(1)
    return email, address


def create(page: Page, name: str) -> None:
    """Creates a board through its dialog; a refused one leaves the dialog open with its message."""
    page.get_by_test_id("create-board-open").click()
    page.locator("#board-name").fill(name)
    page.get_by_test_id("create-board").locator("button[type=submit]").click()


def close_dialog(page: Page) -> None:
    page.keyboard.press("Escape")
    expect(page.get_by_test_id("create-board")).to_have_count(0)


def import_file(page: Page) -> None:
    files = [{"name": "board.json", "mimeType": "application/json", "buffer": SMALL}]
    page.get_by_test_id("import-board-input").set_input_files(files=files)


def test_the_page_of_the_workspace_shows_the_message_of_the_policy(page: Page, two_boards: Instance):
    _, address = workspace_page(page, two_boards)
    create(page, "Second")
    expect(page.get_by_test_id("board-row")).to_have_count(2)
    create(page, "Third")
    expect(page.get_by_test_id("form-error")).to_have_text(MESSAGE)
    close_dialog(page)
    import_file(page)
    expect(page.get_by_test_id("action-error")).to_have_text(MESSAGE)
    page.goto(address)
    expect(page.get_by_test_id("board-row")).to_have_count(2)


def test_without_a_message_the_page_has_its_own_text_in_the_language_of_the_account(
    page: Page, two_boards_without_message: Instance
):
    instance = two_boards_without_message
    email, address = workspace_page(page, instance)
    create(page, "Second")
    expect(page.get_by_test_id("board-row")).to_have_count(2)
    en, de = interface_texts("en"), interface_texts("de")
    create(page, "Third")
    expect(page.get_by_test_id("form-error")).to_have_text(en["error.too_many_boards"])
    close_dialog(page)
    import_file(page)
    expect(page.get_by_test_id("action-error")).to_have_text(en["error.too_many_boards"])

    api_set_language(instance.url, email, "de")
    page.goto(address)
    expect(page.get_by_test_id("board-row")).to_have_count(2)
    create(page, "Dritte")
    expect(page.get_by_test_id("form-error")).to_have_text(de["error.too_many_boards"])
    close_dialog(page)
    import_file(page)
    expect(page.get_by_test_id("action-error")).to_have_text(de["error.too_many_boards"])
    assert de["error.too_many_boards"] != en["error.too_many_boards"]


def test_a_drop_of_several_files_stops_at_the_limit(page: Page, two_boards: Instance):
    """Dropped files are imported until the workspace has as many boards as it may have; the file that
    met the limit has the message of the policy, and the files after it are not sent at all."""
    _, address = workspace_page(page, two_boards)
    sent: list[str] = []
    page.on("request", lambda r: sent.append(r.url) if r.url.endswith("/boards/import") else None)
    names = ["one.json", "two.json", "three.json"]
    drop_files(page, [(name, "application/json", SMALL) for name in names])
    expect(page.get_by_test_id("drop-summary")).to_have_text("1 of 3 files imported.")
    failures = page.get_by_test_id("drop-failure")
    expect(failures).to_have_count(2)
    expect(failures.nth(0)).to_have_text(f"two.json: {MESSAGE}")
    expect(failures.nth(1)).to_have_text("three.json: Not sent: the workspace has as many boards as it may have.")
    expect(page.get_by_test_id("board-row")).to_have_count(2)
    assert len(sent) == 2
    expect(page).to_have_url(address)
