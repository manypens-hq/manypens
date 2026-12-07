"""The built web interface (settings.web_dist): served when it is complete; a missing or incomplete one (no
directory, no assets/, or no index.html) does not stop the start, the log names what is missing, and only the API is
served."""

import logging

import pytest
from fastapi.testclient import TestClient

from manypens.core.config import Settings
from manypens.main import create_app


def build(directory, *, index: bool = True, assets: bool = True):
    directory.mkdir()
    if index:
        (directory / "index.html").write_text("<title>ManyPens</title>")
    if assets:
        (directory / "assets").mkdir()
        (directory / "assets" / "app.js").write_text("console.log(1)")
    return directory


def client(web_dist) -> TestClient:
    return TestClient(create_app(Settings(web_dist=web_dist), announce_setup_key=False))


def test_a_complete_web_interface_is_served(tmp_path, caplog):
    with caplog.at_level(logging.WARNING, logger="manypens"):
        c = client(build(tmp_path / "static"))
    assert not [r for r in caplog.records if "web interface" in r.getMessage()]
    assert c.get("/").text == "<title>ManyPens</title>"
    assert c.get("/boards/some-board").text == "<title>ManyPens</title>"
    assert c.get("/assets/app.js").text == "console.log(1)"


@pytest.mark.parametrize(("parts", "missing"), [({"assets": False}, "assets/"), ({"index": False}, "index.html")])
def test_an_incomplete_web_interface_is_named_in_the_log_and_not_served(tmp_path, caplog, parts, missing):
    static = build(tmp_path / "static", **parts)
    with caplog.at_level(logging.WARNING, logger="manypens"):
        c = client(static)  # no exception
    (message,) = [r.getMessage() for r in caplog.records if "web interface" in r.getMessage()]
    assert f"The web interface in {static} is incomplete (missing: {missing})" in message
    assert "only the API is served" in message
    assert c.get("/").status_code == 404
    assert c.get("/assets/app.js").status_code == 404
    api = c.get("/api/no-such-thing")  # the API still answers (as JSON)
    assert api.status_code == 404 and api.headers["content-type"] == "application/json"


def test_a_missing_web_interface_is_named_in_the_log(tmp_path, caplog):
    static = tmp_path / "static"  # not there
    with caplog.at_level(logging.WARNING, logger="manypens"):
        c = client(static)
    (record,) = [r for r in caplog.records if "web interface" in r.getMessage()]
    assert record.getMessage() == f"The web interface is missing (no directory {static}); only the API is served"
    assert record.levelno == logging.WARNING
    assert c.get("/").status_code == 404
    api = c.get("/api/no-such-thing")
    assert api.status_code == 404 and api.headers["content-type"] == "application/json"
