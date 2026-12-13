"""Fixtures that the test suite takes from pytest plugins resolve without deprecation warnings."""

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
