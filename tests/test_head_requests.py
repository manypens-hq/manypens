"""HEAD on the API, on OAuth, and on the well-known paths answers like GET, without the body.

A HEAD request to /api or a path under /api/ gets the status and the headers a GET request to the
same path gets: the health check its status, a route of the API its JSON headers, a path the API
does not know 404. It never gets the page of the web client (index.html), which answers HEAD only
outside the API; neither does GET on /api itself. Under /oauth/ and /.well-known/ HEAD gets what GET
gets as well, with OAuth on and off: the metadata, the error of the authorization endpoint, 404 or
405, and the consent page of the web client where GET gets it. For the rate limit of the API a HEAD
request counts as the GET it stands for, also where GET is exempt (the images of a board).
"""

from __future__ import annotations

import os
import socket
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from oauth_site import open_site
from sqlalchemy.orm import Session as DbSession

from manypens.core import security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.models import Account
from manypens.main import create_app

PASSWORD = "a-long-password"
OWNER = "ada@example.test"
SAME_HEADERS = ("content-type", "content-length", "cache-control")


def signed_in(clean_db: str, tmp_path: Path, **given: object) -> Iterator[tuple[TestClient, str]]:
    engine = make_engine(clean_db)
    try:
        with DbSession(engine) as db, db.begin():
            db.add(
                Account(
                    email=OWNER,
                    name="Ada",
                    password_hash=security.hash_password(PASSWORD),
                    is_admin=True,
                )
            )
    finally:
        engine.dispose()
    settings = Settings(
        **{
            "database_url": clean_db,
            "secret_key": os.environ.get("MP_SECRET_KEY", "x" * 32),
            "base_url": "http://testserver",
            "data_dir": tmp_path / "data",
            "smtp_host": "",
            **given,
        }
    )
    with TestClient(create_app(settings, announce_setup_key=False)) as client:
        token = client.get("/api/session").json()["csrfToken"]
        r = client.post(
            "/api/auth/login",
            json={"email": OWNER, "password": PASSWORD},
            headers={"X-CSRF-Token": token},
        )
        assert r.status_code == 200, r.text
        client.headers["X-CSRF-Token"] = r.json()["csrfToken"]
        ws = client.post("/api/workspaces", json={"name": "Team"}).json()["id"]
        board = client.post(f"/api/workspaces/{ws}/boards", json={"name": "Plan"}).json()["id"]
        yield client, board


@pytest.fixture
def site(clean_db: str, tmp_path: Path) -> Iterator[tuple[TestClient, str]]:
    yield from signed_in(clean_db, tmp_path)


def paths(board: str) -> list[str]:
    return [
        "/api/health",
        "/api/session",
        f"/api/boards/{board}",
        f"/api/boards/{uuid.uuid4()}",  # a board that does not exist: 404 from the route
        f"/api/boards/{board}/images/{'a' * 64}",  # an image that does not exist
        "/api/nothing-here",  # a path the API does not know
        "/api/auth/logout",  # a path the API knows only for POST
        "/api/workspaces/",  # with a trailing slash
        "/api",  # the API itself
        "/api/",
        "/api//",
    ]


def assert_head_like_get(client: TestClient, path: str) -> None:
    get, head = client.get(path), client.head(path)
    assert head.status_code == get.status_code, path
    assert {name: head.headers.get(name) for name in SAME_HEADERS} == {
        name: get.headers.get(name) for name in SAME_HEADERS
    }, path
    assert head.content == b"", path


def test_head_on_the_api_answers_like_get_without_the_body(site: tuple[TestClient, str]) -> None:
    client, board = site
    for path in paths(board):
        assert_head_like_get(client, path)
        assert not client.head(path).headers.get("content-type", "").startswith("text/html"), path


def test_the_api_itself_is_not_a_page_of_the_web_client(site: tuple[TestClient, str]) -> None:
    client, _ = site
    for path in ("/api", "/api/", "/api//"):
        for method in ("GET", "HEAD"):
            r = client.request(method, path)
            assert r.status_code == 404, (method, path)
            assert r.headers["content-type"] == "application/json", (method, path)
        assert client.get(path).json() == {"detail": {"code": "not_found"}}, path


OAUTH_PATHS = (
    "/oauth/authorize",  # 400 without its parameters while OAuth is on, 404 while it is off
    "/oauth/token",  # POST only: 405 for GET while OAuth is on
    "/oauth/register",
    "/oauth/revoke",
    "/oauth/consent/a-handle",  # the consent page of the web client
    "/oauth/nothing-here",
    "/.well-known/oauth-authorization-server",
    "/.well-known/oauth-protected-resource",
    "/.well-known/oauth-protected-resource/mcp",
    "/.well-known/nothing-here",
)


@pytest.mark.parametrize("oauth", [True, False], ids=["oauth-on", "oauth-off"])
def test_head_on_oauth_and_the_well_known_paths_answers_like_get(
    clean_db: str, oauth: bool
) -> None:
    with open_site(clean_db, oauth=oauth) as site:
        client = site.anonymous()
        for path in OAUTH_PATHS:
            assert_head_like_get(client, path)
        # GET itself is unchanged: the metadata as JSON while OAuth is on, never the web client
        # except on the consent page
        for path in OAUTH_PATHS:
            html = client.get(path).headers.get("content-type", "").startswith("text/html")
            page = path.startswith("/oauth/consent/") or path == "/oauth/nothing-here"
            authorize_error = oauth and path == "/oauth/authorize"
            assert html == (page or authorize_error), path


def test_head_on_a_page_of_the_web_client_is_unchanged(site: tuple[TestClient, str]) -> None:
    client, _ = site
    get, head = client.get("/settings"), client.head("/settings")
    assert (head.status_code, head.headers["content-type"]) == (
        get.status_code,
        get.headers["content-type"],
    )
    assert get.headers["content-type"].startswith("text/html")
    assert head.content == b""


def test_head_counts_toward_the_rate_limit_as_get_does(clean_db: str, tmp_path: Path) -> None:
    for client, board in signed_in(clean_db, tmp_path, api_rate_limit=5):
        image = f"/api/boards/{board}/images/{'a' * 64}"
        # exempt for GET, so for HEAD as well
        assert {client.head(image).status_code for _ in range(12)} == {404}
        counted = [client.head("/api/workspaces").status_code for _ in range(6)]
        assert counted[-1] == 429, counted


def test_head_on_the_health_check_says_when_the_database_cannot_be_reached(tmp_path: Path) -> None:
    with socket.socket() as s:  # a port where nothing listens
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    settings = Settings(
        database_url=f"postgresql+psycopg://manypens:pw@127.0.0.1:{port}/manypens",
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        data_dir=tmp_path / "data",
        smtp_host="",
    )
    head = TestClient(create_app(settings, announce_setup_key=False)).head("/api/health")
    assert (head.status_code, head.headers["content-type"], head.content) == (
        503,
        "application/json",
        b"",
    )
