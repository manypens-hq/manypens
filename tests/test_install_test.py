"""Tests for the helpers of scripts/install_test.py; the script itself is checked by running it
(scripts/test.sh install)."""

from __future__ import annotations

import sys
from pathlib import Path

import install_test
import pytest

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
