"""The message of the quota policy in the browser.

A quota policy of a package (the stand-in `quota.tight` of tests/providers/standin) may give its
own message for a limit it sets; the server sends it as `message` next to the code of the error
answer. The interface shows that message wherever such an answer arrives: an image upload in the
editor, an import into a board, an import as a new board on the page of the workspace, too many
failed sign-ins, and too many requests while the shell loads. Without a message of the policy the
interface keeps its own translated text (with the built-in policy: here for the shell,
tests/e2e/test_upload_checks.py, test_import_export.py, test_login_throttle.py).
"""

import io
import os
import re
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest
from editor_helpers import by_type, create_board, open_board, tool
from multi_helpers import wait_local
from PIL import Image as PilImage
from playwright.sync_api import Browser, Page, expect

from conftest import ADMIN_PASSWORD, Instance, _instance, api_create_accounts, browser_setup_admin
from tool_site import STANDIN, STANDIN_ENTRY_POINTS, distribution

pytestmark = pytest.mark.e2e

ROOT = Path(__file__).resolve().parents[2]
# About 11 kB, above the import limit of the stand-in
EXAMPLE = ROOT / "schema" / "examples" / "example-board.json"
# The messages of the stand-in policy (tests/providers/standin/quota.py)
IMAGES = "Images on this plan are at most 2 kB."
IMPORTS = "Imports on this plan are at most 5 kB."
SIGN_IN = "This plan allows three failed sign-ins, then a pause."
API_REQUESTS = "This plan allows a few requests an hour."
# Requests to the API per account; an hour, so that the limit stays reached while the test runs
REQUESTS = 40
HOUR = {"MP_API_RATE_WINDOW_SECONDS": "3600"}
# The message line of the editor ends with its close button
CLOSE = "\N{MULTIPLICATION SIGN}"


def standin(tmp_path: Path, **extra: str) -> dict[str, str]:
    """The environment of an instance with the quota policy of the stand-in package; everything
    else built in (mail goes to the test mailbox, as with fresh_instance)."""
    site = distribution(tmp_path / "site", "manypens-standin", STANDIN_ENTRY_POINTS, [STANDIN])
    return {
        "PYTHONPATH": os.pathsep.join(p for p in (str(site), os.environ.get("PYTHONPATH")) if p),
        "MP_DATA_DIR": str(tmp_path / "data"),
        "MP_QUOTA": "tight",
        "STANDIN_QUOTAS": str(tmp_path / "quotas.jsonl"),
        **extra,
    }


@pytest.fixture
def tight(tmp_path: Path) -> Iterator[Instance]:
    yield from _instance(tmp_path, standin(tmp_path))


@pytest.fixture
def few_requests(tmp_path: Path) -> Iterator[Instance]:
    """The stand-in policy, with a limit for the requests to the API and a message for it."""
    yield from _instance(tmp_path, standin(tmp_path, STANDIN_API_REQUESTS=str(REQUESTS), **HOUR))


@pytest.fixture
def few_requests_built_in(tmp_path: Path) -> Iterator[Instance]:
    """The built-in policy with the same limit (from the settings), without a message."""
    env = {"MP_DATA_DIR": str(tmp_path / "data"), "MP_API_RATE_LIMIT": str(REQUESTS), **HOUR}
    yield from _instance(tmp_path, env)


def png(size: int) -> bytes:
    pixels = np.random.default_rng(size).integers(0, 256, (size, size, 3), dtype=np.uint8)
    out = io.BytesIO()
    PilImage.fromarray(pixels, "RGB").save(out, "PNG")
    return out.getvalue()


def upload(page: Page, name: str, data: bytes) -> None:
    tool(page, "image")
    files = [{"name": name, "mimeType": "image/png", "buffer": data}]
    page.get_by_test_id("image-input").set_input_files(files=files)


def test_the_editor_and_the_workspace_show_the_message_of_the_policy(browser: Browser, tight: Instance):
    setup = create_board(tight, ("Anna",))
    page = open_board(browser, setup)
    message = page.get_by_test_id("editor-message")

    # An image below the limit of the policy is accepted, one above it is refused with the
    # message of the policy
    small, large = png(8), png(40)
    assert len(small) < 2000 < len(large)
    upload(page, "small.png", small)
    wait_local(page, lambda els: len(els) == 1)
    upload(page, "large.png", large)
    expect(message).to_have_text(IMAGES + CLOSE)
    assert len(by_type(setup.elements(), "image")) == 1

    # An import into the board above the limit of the policy
    assert EXAMPLE.stat().st_size > 5000
    page.get_by_test_id("json-input").set_input_files(str(EXAMPLE))
    expect(message).to_have_text(IMPORTS + CLOSE)
    assert len(setup.elements()) == 1

    # An import as a new board on the page of the workspace
    page.goto(f"{setup.url}/draw/w/{setup.workspace_id}")
    page.get_by_test_id("import-board-input").set_input_files(str(EXAMPLE))
    expect(page.get_by_test_id("action-error")).to_have_text(IMPORTS)
    page.context.close()


def test_the_sign_in_page_shows_the_message_of_the_policy(page: Page, tight: Instance):
    email = api_create_accounts(tight, ["Anna"])["Anna"]
    page.goto(f"{tight.url}/login")
    for _ in range(3):  # the limit of the stand-in policy
        page.locator("#email").fill(email)
        page.locator("#password").fill("not-the-password")
        page.locator("button[type=submit]").click()
        expect(page.get_by_test_id("form-error")).to_have_text("Email or password is wrong.")
        page.locator("#password").fill("")  # the next error is a new text in the same place
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()
    expect(page.get_by_test_id("form-error")).to_have_text(SIGN_IN)


def use_up_the_requests(page: Page, instance: Instance) -> None:
    """Signs the first account in and sends requests in its session until the API refuses them."""
    browser_setup_admin(page, instance)
    for _ in range(REQUESTS + 1):
        if page.request.get(f"{instance.url}/api/session").status == 429:
            return
    pytest.fail("the API did not refuse the requests")


def test_the_shell_shows_the_message_of_the_policy_when_it_cannot_load(page: Page, few_requests: Instance):
    use_up_the_requests(page, few_requests)
    page.goto(f"{few_requests.url}/draw")
    expect(page.get_by_test_id("load-error")).to_have_text(API_REQUESTS)


def test_without_a_message_the_shell_tells_how_long_to_wait(page: Page, few_requests_built_in: Instance):
    use_up_the_requests(page, few_requests_built_in)
    page.goto(f"{few_requests_built_in.url}/draw")
    # The window is an hour: the wait is named in whole minutes
    waiting = re.compile(r"Too many attempts\. Please try again in [0-9]+ minutes\.")
    expect(page.get_by_test_id("load-error")).to_have_text(waiting)
