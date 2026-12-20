"""The body of a request is limited before any route reads it (manypens.core.bodylimit).

FastAPI reads and parses the whole body of a route before the checks of CSRF, session, and role.
Without a limit a client without an account had any body read: as JSON into memory, as multipart
into a temporary file. Here:

- a large body to the routes a client without an account reaches is refused with 413 before it
  is read, and the memory of the process does not grow with it;
- the largest legitimate body of every route with a body still passes (the list follows the
  route table: a new route with a body fails `test_every_route_with_a_body_is_covered` until it
  is added here);
- the image upload reads its body only after the check of the role, and at most the quota plus
  the room of the form: an account that may not upload has nothing read or written to a
  temporary file.

The bodies go to the application directly (ASGI), so that the test sees how much of a body the
application read.
"""

from __future__ import annotations

import asyncio
import contextlib
import http.client
import io
import json
import logging
import os
import socket
import subprocess
import time
import tracemalloc
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from PIL import Image as PILImage
from starlette import datastructures
from test_serve_shutdown import Site, site  # noqa: F401  (site: fixture)

from manypens.core import auth, bodylimit
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.draw import images
from manypens.main import create_app
from manypens.projects import bodies
from manypens.projects.models import (
    ANSWER_TEXT_MAX,
    BRANCH_MAX,
    MESSAGE_TEXT_MAX,
    MISSION_GOAL_MAX,
    PR_URL_MAX,
    PROJECT_DESCRIPTION_MAX,
    PROJECT_NAME_MAX,
    TASK_DESCRIPTION_MAX,
    TIMEZONE_MAX,
    TITLE_MAX,
    WORKER_NOTES_MAX,
)

MIB = 1024 * 1024
ADMIN = "admin@example.test"
VIEWER = "viewer@example.test"
PASSWORD = "a-long-password"


# The applications of a test: their lifespan does not run (TestClient outside `with`), so nothing
# closes the connections of their database pools; closed after the test (with 4 workers on
# PostgreSQL, pools left open used up the connections of the cluster: "too many clients already").
_made: list[FastAPI] = []


def make(db_url: str) -> FastAPI:
    settings = Settings(
        database_url=db_url,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        smtp_host="",
    )
    app = create_app(settings, announce_setup_key=False)
    _made.append(app)
    return app


@pytest.fixture(autouse=True)
def _close_the_pools() -> Iterator[None]:
    yield
    while _made:
        _made.pop().state.engine.dispose()


@dataclass
class Answer:
    status: int = 0
    body: bytes = b""
    read: int = 0  # bytes of the request body the application received
    headers: dict[str, str] = field(default_factory=dict)

    def json(self) -> Any:
        return json.loads(self.body)


def call(
    app: FastAPI,
    method: str,
    path: str,
    chunks: list[bytes] | tuple[bytes, ...],
    headers: dict[str, str] | None = None,
    content_length: bool = True,
) -> Answer:
    """One request straight to the application, its body in `chunks` (with Content-Length or
    without, as chunked); counts what the application received of it."""
    answer = Answer()
    total = sum(len(c) for c in chunks)
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    raw.append((b"host", b"testserver"))
    if content_length:
        raw.append((b"content-length", str(total).encode()))
    else:
        raw.append((b"transfer-encoding", b"chunked"))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": raw,
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }
    position = 0

    async def receive() -> dict:
        nonlocal position
        if position >= len(chunks):
            await asyncio.sleep(3600)  # the client is still there and sends nothing more
        chunk = chunks[position]
        position += 1
        answer.read += len(chunk)
        return {"type": "http.request", "body": chunk, "more_body": position < len(chunks)}

    async def send(message: dict) -> None:
        if message["type"] == "http.response.start":
            answer.status = message["status"]
            answer.headers = {k.decode().lower(): v.decode() for k, v in message.get("headers", [])}
        elif message["type"] == "http.response.body":
            answer.body += message.get("body", b"")

    asyncio.run(asyncio.wait_for(app(scope, receive, send), 30))
    return answer


def json_chunks(size: int) -> list[bytes]:
    """A JSON body of `size` bytes in blocks of 1 MiB (the same block again and again, so that
    the test itself allocates almost nothing)."""
    block = b" " * MIB
    count, rest = divmod(size - 2, MIB)
    return [b"{", *([block] * count), b" " * rest + b"}"]


# The routes a client without an account reaches, with their body
OPEN_ROUTES = [
    "/api/auth/login",
    "/api/auth/password-reset/request",
    "/api/auth/password-reset/check",
    "/api/auth/password-reset",
    "/api/read-links/open",
    "/api/setup",
    "/api/invitations/check",
    "/api/auth/register",
]


@pytest.mark.parametrize("content_length", [True, False], ids=["with Content-Length", "chunked"])
@pytest.mark.parametrize("path", OPEN_ROUTES)
def test_a_large_body_is_refused_before_it_is_read(
    clean_db: str, path: str, content_length: bool
) -> None:
    app = make(clean_db)
    call(
        app, "POST", path, [b"{}"], {"Content-Type": "application/json"}
    )  # the first call sets the app up
    chunks = json_chunks(64 * MIB)
    tracemalloc.start()
    try:
        answer = call(
            app, "POST", path, chunks, {"Content-Type": "application/json"}, content_length
        )
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert answer.status == 413, answer.body[:300]
    assert answer.json() == {"detail": {"code": "body_too_large", "limit": bodylimit.BODY_BYTES}}
    assert answer.headers.get("connection") == "close"
    if content_length:
        assert answer.read == 0  # announced too large: nothing read
    else:
        assert answer.read <= bodylimit.BODY_BYTES + MIB  # the block that went over, no more
    assert peak < 8 * MIB, peak  # was about 3 times the body (192 MiB for 64 MiB)


def escaped(length: int) -> str:
    """A text of `length` characters as JSON writes it at its longest: every character a pair
    of escapes (a character outside the BMP is 12 bytes in JSON and counts as one character)."""
    return "\U0001f600" * length


def largest_bodies(ids: dict[str, str]) -> dict[tuple[str, str], dict]:
    """The largest legitimate body of every route with a body (the lengths of the fields in
    manypens.core.security)."""
    email = "a" * 242 + "@example.test"  # 254 characters
    token, name, password, short = escaped(512), escaped(200), escaped(1024), escaped(40)
    ws, board, account, image = ids["ws"], ids["board"], ids["account"], "a" * 64
    folder = ids["folder"]
    handle = ids.get("handle", "h" * 43)  # a pending OAuth request
    agent, key = ids.get("agent", "{agent_id}"), ids.get("key", "{key_id}")
    # Instructions of an agent at their largest (16 KiB in UTF-8), every character escaped in JSON
    instructions = "\u00e9" * (8 * 1024)
    color = escaped(20)
    return {
        ("POST", "/api/setup"): {
            "setupKey": token,
            "email": email,
            "name": name,
            "password": password,
            "language": "de",
        },
        ("POST", "/api/auth/login"): {"email": email, "password": password},
        ("PATCH", "/api/account"): {"language": "de"},
        ("POST", "/api/auth/password-reset/request"): {"email": email},
        ("POST", "/api/auth/password-reset/check"): {"token": token},
        ("POST", "/api/auth/password-reset"): {"token": token, "password": password},
        ("POST", "/api/invitations/check"): {"token": token},
        ("POST", "/api/auth/register"): {"token": token, "name": name, "password": password},
        ("POST", "/api/admin/invitations"): {"email": email, "language": "de"},
        ("PATCH", f"/api/admin/accounts/{account}"): {"disabled": True},
        ("PUT", "/api/admin/demo"): {"workspaceId": ws, "resetMinutes": 1440},
        ("POST", "/api/demo/enter"): {"language": "de"},
        ("POST", "/api/workspaces"): {"name": name},
        ("PATCH", f"/api/workspaces/{ws}"): {"name": name},
        ("POST", f"/api/workspaces/{ws}/members"): {"email": email, "role": "viewer"},
        ("PATCH", f"/api/workspaces/{ws}/members/{account}"): {"role": "viewer"},
        ("POST", f"/api/workspaces/{ws}/keys"): {"name": name, "role": short, "expiresInDays": 365},
        ("POST", f"/api/workspaces/{ws}/agents"): {
            "handle": short,
            "name": name,
            "role": short,
            "color": color,
            "instructions": instructions,
            "mayManageAgents": False,
            "mcpManaged": False,
        },
        ("PATCH", f"/api/workspaces/{ws}/agents/{agent}"): {
            "name": name,
            "color": color,
            "role": short,
            "instructions": instructions,
            "mayManageAgents": False,
            "mcpManaged": False,
            "disabled": False,
        },
        ("PUT", f"/api/workspaces/{ws}/keys/{key}/agents"): {
            "all": False,
            "agents": [str(uuid.UUID(int=n)) for n in range(500)],
        },
        ("POST", f"/api/workspaces/{ws}/boards"): {"name": name},
        ("PATCH", f"/api/boards/{board}"): {"name": name},
        ("POST", f"/api/boards/{board}/copy"): {"name": name},
        ("POST", f"/api/boards/{board}/images/{image}/copy"): {"sourceBoardId": board},
        ("POST", f"/api/workspaces/{ws}/folders"): {"name": name},
        ("PATCH", f"/api/folders/{folder}"): {"name": name},
        ("PUT", f"/api/boards/{board}/folder"): {"folderId": folder},
        ("POST", f"/api/boards/{board}/read-links"): {
            "expiresAt": "2030-12-31T23:59:59.999+14:00",
            "password": password,
        },
        ("PUT", f"/api/workspaces/{ws}/read-link-settings"): {"agents": True},
        ("PUT", f"/api/workspaces/{ws}/suggestion-settings"): {"enabled": True},
        ("PUT", f"/api/boards/{board}/suggestion-mode"): {"enabled": None},
        ("POST", "/api/read-links/open"): {"token": token, "password": password},
        ("POST", f"/api/oauth/requests/{handle}/approve"): {"workspaceId": ws, "role": short},
        # ManyPens Projects (the lengths of the fields in manypens.projects.models)
        ("POST", f"/api/projects/tasks/{ids['task']}/move"): {"projectId": str(uuid.uuid4())},
        ("POST", f"/api/projects/{ids['project']}/access"): {
            "agentId": str(uuid.uuid4()),
            "role": "manager",
        },
        ("PATCH", f"/api/projects/access/{ids['access']}"): {
            "mayPlan": True,
            "mayAnswer": True,
            "mayClose": True,
        },
        ("POST", f"/api/projects/access/{ids['access']}/releases"): {
            "missionId": str(uuid.uuid4()),
            "taskId": str(uuid.uuid4()),
            "ref": escaped(40),
        },
        ("PUT", f"/api/projects/workspaces/{ws}/quiet-hours"): {
            "timezone": escaped(TIMEZONE_MAX),
            "start": "23:00",
            "end": "07:00",
        },
    }


def largest_projects_bodies(ids: dict[str, str]) -> dict[tuple[str, str], tuple[int, dict]]:
    """The routes of ManyPens Projects that read their JSON body themselves (long texts, long
    lists of tasks), with their limit and their largest legitimate body."""
    project, task, mission = ids["project"], ids["task"], ids["mission"]
    tasks = [str(uuid.uuid4()) for _ in range(1000)]
    name, description = escaped(PROJECT_NAME_MAX), escaped(PROJECT_DESCRIPTION_MAX)
    title, notes = escaped(TITLE_MAX), escaped(WORKER_NOTES_MAX)
    branch, pr = escaped(BRANCH_MAX), escaped(PR_URL_MAX)
    message = {"text": escaped(MESSAGE_TEXT_MAX)}
    return {
        ("POST", f"/api/projects/workspaces/{ids['ws']}"): (
            bodies.PROJECT_BODY_BYTES,
            {"name": name, "description": description},
        ),
        ("PATCH", f"/api/projects/{project}"): (
            bodies.PROJECT_BODY_BYTES,
            {"name": name, "description": description},
        ),
        ("POST", f"/api/projects/{project}/tasks"): (
            bodies.TASK_BODY_BYTES,
            {
                "title": title,
                "description": escaped(TASK_DESCRIPTION_MAX),
                "missionId": str(uuid.uuid4()),
            },
        ),
        ("PATCH", f"/api/projects/tasks/{task}"): (
            bodies.TASK_BODY_BYTES,
            {
                "title": title,
                "description": escaped(TASK_DESCRIPTION_MAX),
                "workerNotes": notes,
                "missionId": str(uuid.uuid4()),
                "state": "open",
                "branch": branch,
                "pr": pr,
            },
        ),
        ("POST", f"/api/projects/{project}/assignment"): (
            bodies.ASSIGNMENT_BODY_BYTES,
            {"taskIds": tasks, "missionId": str(uuid.uuid4())},
        ),
        ("POST", f"/api/projects/{project}/missions"): (
            bodies.MISSION_BODY_BYTES,
            {"title": title, "goal": escaped(MISSION_GOAL_MAX), "taskIds": tasks},
        ),
        ("PATCH", f"/api/projects/missions/{mission}"): (
            bodies.MISSION_BODY_BYTES,
            {
                "title": title,
                "goal": escaped(MISSION_GOAL_MAX),
                "workerNotes": notes,
                "state": "open",
                "branch": branch,
                "pr": pr,
            },
        ),
        ("POST", f"/api/projects/questions/{ids['question']}/answer"): (
            bodies.TEXT_BODY_BYTES,
            {"option": 2, "text": escaped(ANSWER_TEXT_MAX)},
        ),
        ("POST", f"/api/projects/missions/{mission}/messages"): (bodies.TEXT_BODY_BYTES, message),
        ("POST", f"/api/projects/tasks/{task}/messages"): (bodies.TEXT_BODY_BYTES, message),
    }


# The placeholders of the paths in the route table
PLACEHOLDERS = {
    "ws": "{workspace_id}",
    "board": "{board_id}",
    "folder": "{folder_id}",
    "account": "{account_id}",
    "agent": "{agent_id}",
    "key": "{key_id}",
    "handle": "{handle}",
    "project": "{project_id:uuid}",
    "task": "{task_id}",
    "mission": "{mission_id}",
    "access": "{access_id}",
    "question": "{question_id}",
}

# Routes that read their body themselves, after their checks, with their own limit
# (bodylimit.allow)
READ_THEMSELVES = {
    ("POST", "/api/boards/{board_id}/import"),
    ("POST", "/api/workspaces/{workspace_id}/boards/import"),
    ("POST", "/api/boards/{board_id}/images"),
    *largest_projects_bodies(PLACEHOLDERS),
}

# Routes with a changing method that take no body
WITHOUT_BODY = {("POST", "/api/projects/runs/{run_id}/end")}


def api_routes(routes: Any) -> list[APIRoute]:
    """Every APIRoute, also those of included routers (FastAPI keeps them as _IncludedRouter)."""
    out: list[APIRoute] = []
    for route in routes:
        if isinstance(route, APIRoute):
            out.append(route)
        elif hasattr(route, "original_router"):
            out.extend(api_routes(route.original_router.routes))
    return out


def has_body(dependant: Any) -> bool:
    """Whether FastAPI reads a body for the route: a body parameter of the route or of one of its
    dependencies."""
    return bool(dependant.body_params) or any(has_body(d) for d in dependant.dependencies)


def test_every_route_with_a_body_is_covered(clean_db: str) -> None:
    app = make(clean_db)
    covered = {
        (method, path.replace("a" * 64, "{image_id}"))
        for method, path in largest_bodies(PLACEHOLDERS)
    }
    with_body = {
        (method, route.path)
        for route in api_routes(app.routes)
        if has_body(route.dependant)
        for method in route.methods
    }
    assert with_body == covered
    assert (
        not READ_THEMSELVES & with_body
    )  # these read the body themselves: FastAPI reads nothing for them
    # Every route of a tool that changes something takes a body that is covered here, or none
    of_tools = {
        (method, route.path)
        for route in api_routes(app.routes)
        if route.path.startswith("/api/projects/")
        for method in route.methods & {"POST", "PUT", "PATCH"}
    }
    assert of_tools - with_body == {
        route for route in READ_THEMSELVES | WITHOUT_BODY if route[1].startswith("/api/projects/")
    }


def test_the_largest_legitimate_body_of_every_route_passes(clean_db: str) -> None:
    """Without a session these bodies are refused afterwards (CSRF, session); here it only
    matters that they are read in full: FastAPI parses the body before it runs the checks."""
    app = make(clean_db)
    ids = {name: str(uuid.uuid4()) for name in PLACEHOLDERS if name != "handle"}
    largest = 0
    largest_agent = 0
    agent_routes = {
        ("POST", f"/api/workspaces/{ids['ws']}/agents"),
        ("PATCH", f"/api/workspaces/{ids['ws']}/agents/{ids['agent']}"),
    }
    for (method, path), body in largest_bodies(ids).items():
        content = json.dumps(
            body
        ).encode()  # ensure_ascii: every character outside ASCII as escapes
        if (method, path) in agent_routes:
            largest_agent = max(largest_agent, len(content))
        else:
            largest = max(largest, len(content))
        answer = call(app, method, path, [content], {"Content-Type": "application/json"})
        assert answer.status != 413, (method, path, answer.body[:300])
        assert answer.read == len(content), (method, path)
    assert 20_000 < largest < bodylimit.BODY_BYTES / 2  # the setup: 24 KB, far below the limit
    # The two routes that take the instructions of an agent (16 KiB in UTF-8, up to three times
    # that in JSON) come closer to the limit: they keep at least 8 KiB of room below it.
    assert 48 * 1024 < largest_agent < bodylimit.BODY_BYTES - 8 * 1024


# --- The image upload: the role first, then at most the quota plus the room of the form -------


def client(app: FastAPI) -> TestClient:
    c = TestClient(app)

    def add_csrf(request: Any) -> None:
        if request.method != "GET":
            request.headers["X-CSRF-Token"] = c.get("/api/session").json()["csrfToken"]

    c.get("/api/session")
    c.event_hooks["request"] = [add_csrf]
    return c


def signed_in(app: FastAPI, email: str) -> TestClient:
    c = client(app)
    r = c.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return c


@dataclass
class Board:
    app: FastAPI
    board: str
    admin: TestClient
    viewer: TestClient


@pytest.fixture
def board(clean_db: str) -> Board:
    app = make(clean_db)
    engine = make_engine(clean_db)
    try:
        key = auth.ensure_setup_key(engine)
    finally:
        engine.dispose()
    r = client(app).post(
        "/api/setup", json={"setupKey": key, "email": ADMIN, "name": "Ada", "password": PASSWORD}
    )
    assert r.status_code == 200, r.text
    admin = signed_in(app, ADMIN)
    link = admin.post("/api/admin/invitations", json={"email": VIEWER}).json()["link"]
    token = link.split("#token=")[1]
    r = client(app).post(
        "/api/auth/register", json={"token": token, "name": "Vic", "password": PASSWORD}
    )
    assert r.status_code == 200, r.text
    ws = admin.post("/api/workspaces", json={"name": "Team"}).json()["id"]
    board_id = admin.post(f"/api/workspaces/{ws}/boards", json={"name": "Plan"}).json()["id"]
    r = admin.post(f"/api/workspaces/{ws}/members", json={"email": VIEWER, "role": "viewer"})
    assert r.status_code == 201, r.text
    return Board(app, board_id, admin, signed_in(app, VIEWER))


def form(size: int, boundary: str = "b0undary") -> tuple[list[bytes], dict[str, str]]:
    """A multipart form with the part `file` of `size` bytes (not an image), in blocks of 1 MiB."""
    head = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="x.png"\r\n'
        "Content-Type: image/png\r\n\r\n"
    ).encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    block = b"\x00" * MIB
    count, rest = divmod(size, MIB)
    return [head, *([block] * count), b"\x00" * rest, tail], {
        "Content-Type": f"multipart/form-data; boundary={boundary}"
    }


def headers_of(c: TestClient) -> dict[str, str]:
    cookie = "; ".join(f"{k}={v}" for k, v in c.cookies.items())
    return {
        "Cookie": cookie,
        "X-CSRF-Token": c.get("/api/session").json()["csrfToken"],
        "Origin": "http://testserver",
    }


# --- The routes of Projects that read their body themselves --------------------------------------


def test_a_projects_route_reads_its_largest_body_and_refuses_one_above_its_limit(
    board: Board,
) -> None:
    """Each of these routes reads its body after the session and the CSRF token, up to its own
    limit, at least twice its largest legitimate body (a description of 20,000 characters is
    240 KB). The ids are of nothing, so a body read in full and valid ends in 404."""
    ids = {name: str(uuid.uuid4()) for name in PLACEHOLDERS}
    for (method, path), (limit, body) in largest_projects_bodies(ids).items():
        content = json.dumps(body).encode()
        assert bodylimit.BODY_BYTES / 2 < len(content) < limit / 2, (method, path, len(content))
        headers = {"Content-Type": "application/json"}
        for size, status in [(len(content), 404), (limit, 404), (limit + 1, 413)]:
            padded = content + b" " * (size - len(content))  # spaces after the JSON: still valid
            r = board.admin.request(method, path, content=padded, headers=headers)
            assert r.status_code == status, (method, path, size, r.text[:300])
        assert r.json() == {"detail": {"code": "body_too_large", "limit": limit}}
        r = board.admin.request(method, path, content=b"{", headers=headers)
        assert r.status_code == 422, (method, path, r.text[:300])
        assert r.json()["detail"]["code"] == "validation_error"
        # A valid body that is not declared as JSON is refused as FastAPI refuses it; a type of
        # JSON with a suffix or a parameter is JSON
        for content_type in ("text/plain", "application/x-www-form-urlencoded", None):
            declared = {"Content-Type": content_type} if content_type else {}
            r = board.admin.request(method, path, content=content, headers=declared)
            assert r.status_code == 422, (method, path, content_type, r.text[:300])
            assert r.json()["detail"] == {"code": "validation_error", "fields": ["body"]}
        for content_type in ("application/json; charset=utf-8", "application/merge-patch+json"):
            r = board.admin.request(
                method, path, content=content, headers={"Content-Type": content_type}
            )
            assert r.status_code == 404, (method, path, content_type, r.text[:300])


@pytest.mark.parametrize("content_length", [True, False], ids=["with Content-Length", "chunked"])
def test_a_projects_route_reads_nothing_without_a_session(
    clean_db: str, content_length: bool
) -> None:
    app = make(clean_db)
    ids = {name: str(uuid.uuid4()) for name in PLACEHOLDERS}
    for (method, path), (limit, _) in largest_projects_bodies(ids).items():
        answer = call(
            app,
            method,
            path,
            json_chunks(limit + MIB),
            {"Content-Type": "application/json"},
            content_length,
        )
        assert answer.status in (401, 403), (method, path, answer.body[:300])
        assert answer.read == 0, (method, path)


@pytest.mark.parametrize("who", ["viewer", "without an account"])
def test_an_upload_that_is_not_allowed_reads_nothing(
    board: Board, who: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    spooled: list[object] = []
    original = datastructures.UploadFile.__init__

    def note(self: Any, *args: Any, **kwargs: Any) -> None:
        spooled.append(self)
        original(self, *args, **kwargs)

    monkeypatch.setattr(datastructures.UploadFile, "__init__", note)
    chunks, content_type = form(32 * MIB)
    sender = board.viewer if who == "viewer" else client(board.app)  # a session without an account
    answer = call(
        board.app,
        "POST",
        f"/api/boards/{board.board}/images",
        chunks,
        {**content_type, **headers_of(sender)},
        content_length=False,
    )
    assert answer.status == (403 if who == "viewer" else 401), answer.body[:300]
    assert answer.read == 0
    assert spooled == []  # no part of a form, so no temporary file


def test_an_upload_larger_than_the_quota_and_the_form_is_refused_while_it_arrives(
    board: Board,
) -> None:
    chunks, content_type = form(64 * MIB)
    answer = call(
        board.app,
        "POST",
        f"/api/boards/{board.board}/images",
        chunks,
        {**content_type, **headers_of(board.admin)},
        content_length=False,
    )
    assert answer.status == 413, answer.body[:300]
    assert answer.json()["detail"]["code"] == "image_too_large"
    assert answer.read <= images.MAX_BYTES + images.FORM_BYTES + MIB


@pytest.mark.parametrize(
    ("size", "status", "code"),
    [
        (images.MAX_BYTES, 422, "image_invalid"),  # read in full: not an image
        (images.MAX_BYTES + 1, 413, "image_too_large"),
    ],
)
def test_an_upload_up_to_the_quota_is_read(board: Board, size: int, status: int, code: str) -> None:
    chunks, content_type = form(size)
    answer = call(
        board.app,
        "POST",
        f"/api/boards/{board.board}/images",
        chunks,
        {**content_type, **headers_of(board.admin)},
    )
    assert (answer.status, answer.json()["detail"]["code"]) == (status, code), answer.body[:300]
    assert answer.read == sum(len(c) for c in chunks)


def test_an_upload_without_the_part_file_names_the_field(board: Board) -> None:
    r = board.admin.post(
        f"/api/boards/{board.board}/images", files={"other": ("x.png", b"123", "image/png")}
    )
    assert r.status_code == 422
    assert r.json() == {"detail": {"code": "validation_error", "fields": ["file"]}}


# --- A request whose route answers without reading its body ---------------------------------------


def get_with_body(
    app: FastAPI, path: str, announced: int | None, sent: int, headers: dict[str, str] | None = None
) -> tuple[Answer, list[BaseException]]:
    """GET `path` with a body: `announced` bytes in Content-Length (None: chunked), `sent` of them
    sent, as a client that then waits; the answer and what the application raised (in the test, as
    the server would log it). Like uvicorn, receive() gives http.disconnect once the response is
    complete."""
    answer = Answer()
    complete = asyncio.Event()
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    raw.append((b"host", b"testserver"))
    if announced is None:
        raw.append((b"transfer-encoding", b"chunked"))
    else:
        raw.append((b"content-length", str(announced).encode()))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": raw,
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }
    chunks = [b"x" * 8192] * (sent // 8192) + ([b"x" * (sent % 8192)] if sent % 8192 else [])
    position = 0

    async def receive() -> dict:
        nonlocal position
        if position >= len(chunks):
            await complete.wait()  # the client sends nothing more and waits for the answer
            return {"type": "http.disconnect"}
        position += 1
        answer.read += len(chunks[position - 1])
        return {"type": "http.request", "body": chunks[position - 1], "more_body": True}

    async def send(message: dict) -> None:
        if message["type"] == "http.response.start":
            answer.status = message["status"]
            answer.headers = {k.decode().lower(): v.decode() for k, v in message.get("headers", [])}
        elif message["type"] == "http.response.body":
            answer.body += message.get("body", b"")
            if not message.get("more_body", False):
                complete.set()

    raised: list[BaseException] = []
    try:
        asyncio.run(asyncio.wait_for(app(scope, receive, send), 30))
    except Exception as exc:  # uvicorn would log it as "Exception in ASGI application"
        raised.append(exc)
    return answer, raised


@pytest.mark.parametrize(
    ("announced", "sent"),
    [(70_000, 0), (70_000, 70_000), (None, 70_000)],
    ids=["announced, not sent", "announced and sent", "chunked"],
)
def test_a_page_a_file_and_json_answer_as_without_the_body(
    board: Board, caplog: pytest.LogCaptureFixture, announced: int | None, sent: int
) -> None:
    """A GET with a body above the limit that its route does not read: a page of the web client, a
    file of the build, an image (file responses, which listen for the end of the connection
    through receive()), JSON. Nothing is raised or logged as an error (before, every such request
    left a traceback of 7 KB in the log). With the body only announced, each answers as without
    it, and also with more than the limit sent: the body is passed over (before, a file response
    then took the client for gone and ended without its body)."""
    png = io.BytesIO()
    PILImage.new("RGB", (4, 3), (200, 30, 30)).save(png, format="PNG")
    r = board.admin.post(
        f"/api/boards/{board.board}/images",
        files={"file": ("red.png", png.getvalue(), "image/png")},
    )
    assert r.status_code == 201, r.text
    image = f"/api/boards/{board.board}/images/{r.json()['imageId']}"
    paths = ["/", "/draw/b/abc", "/api/health", "/api/session"]
    built = Path(bodylimit.__file__).resolve().parents[1] / "static"
    if (built / "favicon.svg").is_file():
        paths.append("/favicon.svg")
    assets = sorted((built / "assets").glob("*.js")) if (built / "assets").is_dir() else []
    if assets:
        paths.append(f"/assets/{assets[0].name}")
    cookie = {"Cookie": headers_of(board.admin)["Cookie"]}
    checked = 0
    for path, headers in [*[(p, {}) for p in paths], (image, cookie)]:
        expected = board.admin.get(path) if headers else client(board.app).get(path)
        caplog.clear()
        answer, raised = get_with_body(board.app, path, announced, sent, headers)
        assert raised == [], (path, raised)
        assert answer.read <= bodylimit.BODY_BYTES + 8192, (path, answer.read)
        assert answer.status == expected.status_code, (path, answer.status, answer.body[:300])
        # the rest of the body is not read after the answer: the connection ends with it
        assert answer.headers.get("connection") == "close", (path, answer.headers)
        if path != "/api/session":  # the session answer has a new CSRF token each time
            assert answer.body == expected.content, path
        errors = [rec for rec in caplog.records if rec.levelno >= logging.ERROR]
        assert errors == [], (path, [rec.getMessage() for rec in errors])
        checked += 1
    assert checked >= 5


# --- The same against `manypens serve` (uvicorn and its log) ------------------------------------


def over_http(
    port: int,
    method: str,
    path: str,
    headers: dict[str, str],
    announced: int | None,
    sent: int,
) -> tuple[int, dict[str, str], bytes]:
    """One request on a connection of its own: `announced` bytes of body in Content-Length (None:
    chunked, -1: no body at all), `sent` of them sent; the answer."""
    head = [f"{method} {path} HTTP/1.1", f"Host: 127.0.0.1:{port}"]
    head += [f"{k}: {v}" for k, v in headers.items()]
    if announced is None:
        head.append("Transfer-Encoding: chunked")
    elif announced >= 0:
        head.append(f"Content-Length: {announced}")
    body = b"x" * sent
    if announced is None:
        wire = b"".join(
            f"{len(body[i : i + 8192]):x}\r\n".encode() + body[i : i + 8192] + b"\r\n"
            for i in range(0, sent, 8192)
        )
    else:
        wire = body
    with socket.create_connection(("127.0.0.1", port), timeout=20) as sock:
        try:
            sock.sendall(("\r\n".join(head) + "\r\n\r\n").encode() + wire)
            response = http.client.HTTPResponse(sock, method=method)
            response.begin()
        except ConnectionError:  # the server closed the connection: no answer
            return 0, {}, b""
        found = {k.lower(): v for k, v in response.getheaders()}
        try:
            content = response.read()
        except (http.client.IncompleteRead, ConnectionError):  # the answer ended before its body
            content = b""
        return response.status, found, content


def test_against_the_server_every_kind_of_answer_is_as_without_the_body(
    site: tuple[Site, subprocess.Popen],  # noqa: F811
) -> None:
    """A request with a body above the limit that its route does not read, to `manypens serve`:
    pages and files (FileResponse: the page of the web client, a page of a board, the favicon, a
    file of the build, an image), JSON, HEAD, the 404 of a missing file. Announced only, and sent
    (with Content-Length, and chunked). (The only streams, those of agents on /mcp, read their body
    themselves, with the limit of the key: not such a route.) Each answers as without the body,
    and the log of the server has no ERROR and no traceback (before, a file response with the body
    sent ended without its body: "ASGI callable returned without completing response")."""
    site_, _ = site
    port = site_.port
    cookie = {"Cookie": site_.cookie}
    csrf = httpx.get(f"{site_.url}/api/session", headers=cookie).json()["csrfToken"]
    png = io.BytesIO()
    PILImage.new("RGB", (4, 3), (200, 30, 30)).save(png, format="PNG")
    r = httpx.post(
        f"{site_.url}/api/boards/{site_.board}/images",
        files={"file": ("red.png", png.getvalue(), "image/png")},
        headers={**cookie, "X-CSRF-Token": csrf, "Origin": site_.url},
    )
    assert r.status_code == 201, r.text
    built = Path(bodylimit.__file__).resolve().parents[1] / "static"
    asset = sorted((built / "assets").glob("*.js"))[0].name
    requests = [
        ("GET", "/", {}),
        ("GET", f"/draw/b/{site_.board}", {}),
        ("GET", "/favicon.svg", {}),
        ("GET", f"/assets/{asset}", {}),
        ("GET", f"/api/boards/{site_.board}/images/{r.json()['imageId']}", cookie),
        ("GET", "/api/health", {}),
        ("GET", "/missing.txt", {}),
        ("HEAD", "/", {}),
        ("HEAD", "/favicon.svg", {}),
    ]
    log = site_.tmp / "serve.log"
    different = []
    for announced, sent in [(70_000, 0), (200_000, 200_000), (None, 200_000)]:
        for method, path, headers in requests:
            expected = over_http(port, method, path, headers, -1, 0)
            answer = over_http(port, method, path, headers, announced, sent)
            same = (answer[0], answer[1].get("content-type"), answer[2]) == (
                expected[0],
                expected[1].get("content-type"),
                expected[2],
            )
            if not same:
                different.append((method, path, announced, sent, answer[0], len(answer[2])))
    httpx.get(f"{site_.url}/api/health")  # the log has every line of the requests before
    text = log.read_text(errors="replace")
    for bad in ("ERROR", "Traceback", "Exception in ASGI application"):
        assert bad not in text, text[-3000:]
    assert different == []


def rest_is_read(
    port: int, method: str, path: str, headers: dict[str, str], chunked: bool
) -> tuple[int, dict[str, str], bytes, bool]:
    """A request with a body far above the limit (a Content-Length of 1 GB, or chunked) of which
    200 KB are sent before the answer; the answer, and whether the server still reads the rest of
    the body after it: it keeps the connection open and takes what the client sends on it for
    REST_S, instead of closing it once the answer is complete."""
    head = [f"{method} {path} HTTP/1.1", f"Host: 127.0.0.1:{port}"]
    head += [f"{k}: {v}" for k, v in headers.items()]
    head.append("Transfer-Encoding: chunked" if chunked else "Content-Length: 1000000000")

    def part(size: int) -> bytes:
        return f"{size:x}\r\n".encode() + b"x" * size + b"\r\n" if chunked else b"x" * size

    with socket.create_connection(("127.0.0.1", port), timeout=20) as sock:
        sock.sendall(("\r\n".join(head) + "\r\n\r\n").encode() + part(8192) * 25)
        response = http.client.HTTPResponse(sock, method=method)
        response.begin()
        found = {k.lower(): v for k, v in response.getheaders()}
        content = response.read()
        deadline = time.monotonic() + REST_S
        sock.settimeout(0.2)
        try:
            while time.monotonic() < deadline:
                sock.sendall(part(65536))
                with contextlib.suppress(TimeoutError):
                    if sock.recv(1) == b"":  # the server closed the connection
                        return response.status, found, content, False
        except ConnectionError:  # the server closed the connection, and the client noticed it so
            return response.status, found, content, False
        return response.status, found, content, True


# How long a client goes on sending the body after the answer, to see whether the server reads it
REST_S = 3.0


def test_against_the_server_the_rest_of_a_body_passed_over_is_not_read_after_the_answer(
    site: tuple[Site, subprocess.Popen],  # noqa: F811
) -> None:
    """A body above the limit that its route does not read: once the answer is complete (a page, a
    file, an image, JSON, HEAD), the server closes the connection instead of reading the rest of
    the body, of any size, up to its end. The answers are as without the body, and the log has no
    ERROR."""
    site_, _ = site
    port = site_.port
    cookie = {"Cookie": site_.cookie}
    csrf = httpx.get(f"{site_.url}/api/session", headers=cookie).json()["csrfToken"]
    png = io.BytesIO()
    PILImage.new("RGB", (4, 3), (200, 30, 30)).save(png, format="PNG")
    r = httpx.post(
        f"{site_.url}/api/boards/{site_.board}/images",
        files={"file": ("red.png", png.getvalue(), "image/png")},
        headers={**cookie, "X-CSRF-Token": csrf, "Origin": site_.url},
    )
    assert r.status_code == 201, r.text
    requests = [
        ("GET", "/", {}),
        ("GET", "/favicon.svg", {}),
        ("GET", f"/api/boards/{site_.board}/images/{r.json()['imageId']}", cookie),
        ("GET", "/api/health", {}),
        ("HEAD", "/", {}),
    ]
    log = site_.tmp / "serve.log"
    read_on = []
    for chunked in (False, True):
        for method, path, headers in requests:
            expected = over_http(port, method, path, headers, -1, 0)
            status, found, content, read = rest_is_read(port, method, path, headers, chunked)
            assert (status, found.get("content-type")) == (
                expected[0],
                expected[1].get("content-type"),
            ), (method, path)
            if path != "/api/health":  # its answer has no fixed body (the version is fixed)
                assert content == expected[2], (method, path)
            assert found.get("connection") == "close", (method, path, found)
            if read:
                read_on.append((method, path, chunked))
    assert read_on == []
    # A body within the limit keeps the connection for the next request
    assert "connection" not in over_http(port, "GET", "/api/health", {}, 1000, 1000)[1]
    httpx.get(f"{site_.url}/api/health")  # the log has every line of the requests before
    text = log.read_text(errors="replace")
    for bad in ("ERROR", "Traceback", "Exception in ASGI application"):
        assert bad not in text, text[-3000:]
