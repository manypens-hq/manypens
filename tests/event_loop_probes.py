"""Two tests that run only in a pytest process of their own (tests/test_pytest_plugins.py): one
starts the synchronous API of Playwright, the other an event loop of its own with asyncio.run().
The file name does not start with "test_", so the test suite does not collect it."""

import asyncio

from playwright.sync_api import Playwright


def test_with_playwright(playwright: Playwright) -> None:
    assert playwright.chromium.name == "chromium"


def test_with_an_event_loop_of_its_own() -> None:
    assert asyncio.run(asyncio.sleep(0, result="ran")) == "ran"
