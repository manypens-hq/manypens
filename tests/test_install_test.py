"""Tests for the helpers of scripts/install_test.py; the script itself is checked by running it
(scripts/test.sh install)."""

from __future__ import annotations

import signal
import subprocess
import sys
import time
from pathlib import Path

import install_test
import pytest
import yaml

from manypens.core import config


@pytest.mark.parametrize(
    ("platform", "xdg"),
    [
        ("linux", None),
        ("linux", "/srv/xdg"),
        ("linux", "relative/xdg"),
        ("freebsd", "/srv/xdg"),
        ("darwin", None),
        ("darwin", "/srv/xdg"),
    ],
)
def test_the_expected_data_directory_is_the_one_of_the_package(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, platform: str, xdg: str | None
) -> None:
    """The test writes the default data directory down on its own; it has to agree with the
    package on every platform the test runs on."""
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setenv("HOME", str(tmp_path))
    if xdg is None:
        monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    else:
        monkeypatch.setenv("XDG_DATA_HOME", xdg)
    expected = install_test.default_data_dir(platform, tmp_path, Path(xdg) if xdg else None)
    assert expected == config.default_data_dir()


def test_local_references_of_index_html() -> None:
    html = """<!doctype html><html><head>
    <link rel="icon" href="/favicon.ico" sizes="32x32" />
    <link rel="manifest" href="/manifest.webmanifest" />
    <script src="/theme.js"></script>
    <script type="module" crossorigin src="/assets/index-AbC.js"></script>
    <link rel="stylesheet" crossorigin href="/assets/index-XyZ.css">
    <link rel="preconnect" href="https://example.org">
    <link rel="dns-prefetch" href="//cdn.example.org">
    <script src="/theme.js"></script>
    </head><body><div id="root"></div></body></html>"""
    assert install_test.local_references(html) == [
        "/favicon.ico",
        "/manifest.webmanifest",
        "/theme.js",
        "/assets/index-AbC.js",
        "/assets/index-XyZ.css",
    ]


def test_setup_key_from_the_log() -> None:
    log = (
        "2026-11-30T10:00:00+0000 INFO:     manypens: Data directory: /data\n"
        "Setup key (one-time, for the first admin account): abcd-EFGH-1234\n"
        "2026-11-30T10:00:01+0000 INFO:     manypens: Setup key created, setup at /setup\n"
    )
    assert install_test.setup_key(log) == "abcd-EFGH-1234"
    assert install_test.setup_key("Setup key created, setup at /setup\n") is None


def test_error_lines_of_the_log() -> None:
    log = (
        "2026-11-30T10:00:00+0000 INFO:     manypens: Setup key created, setup at /setup\n"
        '2026-11-30T10:00:01+0000 INFO:     127.0.0.1:1 - "GET /api/errors HTTP/1.1" 200 OK\n'
        "2026-11-30T10:00:02+0000 WARNING:  manypens: an error that is only a warning\n"
        "2026-11-30T10:00:03+0000 ERROR:    uvicorn.error: Exception in ASGI application\n"
        "Traceback (most recent call last):\n"
        '  File "app.py", line 1, in <module>\n'
        "2026-11-30T10:00:04+0000 CRITICAL: manypens: gone\n"
    )
    assert install_test.error_lines(log) == [
        "2026-11-30T10:00:03+0000 ERROR:    uvicorn.error: Exception in ASGI application",
        "Traceback (most recent call last):",
        "2026-11-30T10:00:04+0000 CRITICAL: manypens: gone",
    ]


ROOT = Path(__file__).resolve().parents[1]
# What the jobs of the installation test do before it, at most: install uv, Node.js, the
# dependencies, and Chromium (with its libraries on Linux). About two minutes in the continuous
# integration.
TOOLS_BEFORE_THE_TEST_S = 300


@pytest.mark.parametrize("job", ["install", "install-macos"])
def test_the_time_limit_of_the_test_ends_it_before_its_job_ends(job: str) -> None:
    workflow = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    )
    job_limit_s = workflow["jobs"][job]["timeout-minutes"] * 60
    assert job_limit_s >= install_test.TIME_LIMIT + TOOLS_BEFORE_THE_TEST_S


def test_a_step_that_hangs_ends_with_the_time_limit_and_the_cleanup(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A command that would run for 20 s, with a time limit of its own of 900 s, ends after the
    time limit of the whole test (1 s): the command is ended, the temporary directory is gone,
    and the test fails with a message that names the step."""
    started: dict[str, Path] = {}

    def hanging(python_version: str, wheel: Path | None, tmp: Path) -> None:
        started["tmp"] = tmp
        with install_test.step("A step that hangs"):
            install_test.run(["sleep", "20"], cwd=tmp, timeout=900, what="sleep")

    monkeypatch.setattr(install_test, "install_test", hanging)
    handlers = {s: signal.getsignal(s) for s in (*install_test.STOP_SIGNALS, signal.SIGALRM)}
    start = time.monotonic()
    try:
        code = install_test.main(["--time-limit", "1"])
    finally:
        for s, handler in handlers.items():
            signal.signal(s, handler)
    took = time.monotonic() - start
    err = capsys.readouterr().err
    assert code == 1
    assert took < 15, took
    assert (
        "FAILED: the time limit of 1 s for the whole test is up, in the step: A step that hangs"
        in err
    )
    assert not started["tmp"].exists()
    left = subprocess.run(["pgrep", "-x", "-f", "sleep 20"], capture_output=True, check=False)
    assert left.returncode == 1, left.stdout
    assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)


def test_the_time_limit_has_to_be_positive(capsys: pytest.CaptureFixture[str]) -> None:
    assert install_test.main(["--time-limit", "0"]) == 2
    assert "--time-limit must be more than 0 seconds" in capsys.readouterr().err


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_the_tests_and_the_installation_test_expect_the_same_data_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, platform: str
) -> None:
    """Both write the default data directory out on their own, so that neither takes it from the
    package it checks (the test above compares the installation test with the package); they
    have to agree with each other."""
    from conftest import platform_data_dir

    monkeypatch.setattr(sys, "platform", platform)
    assert platform_data_dir(tmp_path) == install_test.default_data_dir(platform, tmp_path, None)
