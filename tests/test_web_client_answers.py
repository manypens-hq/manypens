"""How the server answers for the web client (the shell, settings.web_dist) and next to it.

- HEAD on a page of the web client and on its files answers like GET, without the body (link
  checkers, monitors), not 405.
- A path of a realtime channel (/ws, /ws/...) without a WebSocket upgrade answers 426 with a code,
  not with a page of the web client, and names the protocol to upgrade to (Upgrade: websocket,
  Connection: upgrade; RFC 9110, 7.8 and 15.5.22).
- index.html and the other files at the top of the build keep their names from one version to the
  next: the browser checks for a newer one first (Cache-Control: no-cache). The files under
  /assets are named by their content (Vite): the browser keeps them for a year. The bundles of
  the tools (/assets/tools/...) keep their names and stay no-cache.
- A path no file can have (a NUL, a name longer than the file system allows) answers 404 like a
  missing file, not 500 with a traceback in the log.
- /api/health names the reason in the log when the database cannot be reached, without its
  password.
"""

from __future__ import annotations

import logging
import socket
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from manypens.core.config import Settings
from manypens.main import create_app

SECRET_KEY = "k" * 10 + "Random-1234567890-abcdefghijklmnop"
INDEX = "<!doctype html><title>ManyPens</title>"
BUNDLE = "assets/index-Dz8mQ1aB.js"  # named by its content, as Vite names it
IMMUTABLE = "public, max-age=31536000, immutable"


def settings(tmp_path: Path, **given: object) -> Settings:
    values = {"secret_key": SECRET_KEY, "data_dir": tmp_path / "data", "database_url": "sqlite://"}
    return Settings(**(values | given))


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    dist = tmp_path / "static"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(INDEX)
    (dist / BUNDLE).write_text("console.log(1)")
    (dist / "favicon.svg").write_text("<svg/>")
    app = create_app(settings(tmp_path, web_dist=dist), announce_setup_key=False)
    return TestClient(app)


@pytest.mark.parametrize(
    "path", ["/", "/draw", "/draw/w/1f0c", "/settings", "/favicon.svg", f"/{BUNDLE}"]
)
def test_head_answers_like_get_without_the_body(client: TestClient, path: str) -> None:
    got = client.get(path)
    head = client.head(path)
    assert got.status_code == 200
    assert got.content
    assert head.status_code == 200, head.text
    assert head.content == b""
    for name in ("content-type", "content-length", "cache-control", "etag"):
        assert head.headers.get(name) == got.headers.get(name), name


def test_a_missing_file_stays_404_for_head(client: TestClient) -> None:
    assert client.head("/no-such-file.png").status_code == 404
    assert client.head("/assets/index-missing.js").status_code == 404


@pytest.mark.parametrize(
    "path", ["/ws/boards/0f6b2c64-8a0e-4c39-9a52-4f1f1b9d2b77", "/ws/boards", "/ws/", "/ws"]
)
@pytest.mark.parametrize("method", ["GET", "HEAD", "POST"])
def test_a_channel_without_upgrade_is_no_page(client: TestClient, path: str, method: str) -> None:
    r = client.request(method, path)
    assert r.status_code == 426, (r.status_code, r.text[:100])
    assert r.headers["upgrade"] == "websocket"
    assert r.headers["connection"] == "upgrade"
    assert "text/html" not in r.headers["content-type"]
    if method != "HEAD":
        assert r.json() == {"detail": {"code": "websocket_required"}}


@pytest.mark.parametrize(
    "path",
    [
        "/%00/evil",
        "/draw%00",
        "/favicon.svg%00.png",
        "/" + "a" * 300,
        "//" + "a" * 300,
        "/draw/w/" + "a" * 300,
        "/" + "a" * 300 + ".js",
        "/assets/" + "a" * 300 + ".js",
        "/assets/%00.js",
        "/" + "/".join(["a" * 200] * 25),  # each name allowed, the path too long as a whole
        "/" + "/".join(["a" * 100] * 11),  # too long as a whole on every system (over 1024 bytes)
    ],
)
@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_a_path_no_file_can_have_is_not_found(
    client: TestClient, caplog: pytest.LogCaptureFixture, path: str, method: str
) -> None:
    with caplog.at_level(logging.ERROR):
        got = client.request(method, "http://testserver" + path)
    assert got.status_code == 404, got.text
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR], caplog.text


def test_the_pages_are_checked_again_and_the_hashed_files_kept(client: TestClient) -> None:
    for path in ("/", "/draw/w/1f0c", "/index.html", "/favicon.svg"):
        r = client.get(path)
        assert (r.status_code, r.headers["cache-control"]) == (200, "no-cache"), path
    assert client.get("/").text == INDEX
    bundle = client.get(f"/{BUNDLE}")
    assert (bundle.status_code, bundle.headers["cache-control"]) == (200, IMMUTABLE)
    # The bundles of the tools keep their names: checked again as before
    tools = client.get("/api/tools").json()["tools"]
    assert tools, "the whiteboard brings a web interface"
    for tool in tools:
        r = client.get(tool["entry"])
        assert (r.status_code, r.headers["cache-control"]) == (200, "no-cache"), tool["entry"]


def test_the_health_check_names_the_reason_in_the_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with socket.socket() as s:  # a port where nothing listens
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"postgresql+psycopg://manypens:pw-not-in-the-log@127.0.0.1:{port}/manypens"
    app = create_app(settings(tmp_path, database_url=url), announce_setup_key=False)
    with caplog.at_level(logging.WARNING, logger="manypens"):
        r = TestClient(app).get("/api/health")
    assert r.status_code == 503
    assert r.json() == {"status": "error", "database": "unreachable"}
    (line,) = [rec.getMessage() for rec in caplog.records if "Health check" in rec.getMessage()]
    assert line.startswith("Health check: the database is unreachable (OperationalError: "), line
    assert str(port) in line
    assert "pw-not-in-the-log" not in caplog.text
    assert "\n" not in line
