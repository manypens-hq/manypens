"""Fixtures that the test suite takes from pytest plugins resolve without deprecation warnings."""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_base_url_is_none_without_option(base_url: str | None) -> None:
    """No base URL unless --base-url or the ini value base_url gives one."""
    assert base_url is None


def test_base_url_resolves_without_deprecation_warning() -> None:
    """A run that turns the deprecation warnings of pytest 10 into errors resolves base_url (the
    fixture of the browser tests). It fails if the fixture of pytest-playwright, a method of a
    plugin object, is used instead of the function in tests/conftest.py."""
    probe = f"{Path(__file__).relative_to(ROOT)}::test_base_url_is_none_without_option"
    r = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-W",
            "error::pytest.PytestRemovedIn10Warning",
            probe,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]


def test_tests_with_their_own_event_loop_run_after_a_browser_test_was_named() -> None:
    """A run that names a test with Playwright before one that calls asyncio.run() passes both:
    the tests without Playwright run first. In the other order, asyncio.run() would fail under the
    event loop that Playwright keeps registered as running until the end of the session."""
    probes = Path(__file__).with_name("event_loop_probes.py").relative_to(ROOT)
    env = {k: v for k, v in os.environ.items() if k != "MP_TEST_GROUP"}
    r = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            f"{probes}::test_with_playwright",
            f"{probes}::test_with_an_event_loop_of_its_own",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    assert "2 passed" in r.stdout, r.stdout[-3000:]
