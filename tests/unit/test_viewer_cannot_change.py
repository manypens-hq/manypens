"""A viewer cannot change anything over HTTP, and neither can an account without membership.

Every changing request goes directly to the server with a valid session and CSRF token. The list of requests is
tied to the route table of the application: when a changing endpoint is added,
test_every_changing_endpoint_is_covered fails until the endpoint is checked here or exempted with a reason.
"""

import io
import json
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from PIL import Image as PilImage
from pycrdt import Map
from test_realtime_clients import Client
from websockets.exceptions import ConnectionClosed

from board_tools import login, read_elements, write_elements
from conftest import ADMIN_PASSWORD, api_create_accounts, api_create_workspace
from manypens.main import app as manypens_app

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = json.loads((ROOT / "schema" / "examples" / "example-board.json").read_text(encoding="utf-8"))

# Changing endpoints that do not concern a board, a workspace, or another account (with the reason)
NOT_ABOUT_BOARDS = {
    ("POST", "/api/setup"): "setup, only with the setup key and only once",
    ("POST", "/api/auth/login"): "signing in",
    ("POST", "/api/auth/logout"): "ending the own session",
    ("PATCH", "/api/account"): "the own language",
    ("POST", "/api/workspaces"): "creating a workspace of one's own, which every account may do",
    ("POST", "/api/invitations/check"): "checking an invitation link, changes nothing",
    ("POST", "/api/auth/register"): "registration with an invitation",
    ("POST", "/api/auth/password-reset/request"): "the own forgotten password",
    ("POST", "/api/auth/password-reset/check"): "checking a reset link, changes nothing",
    ("POST", "/api/auth/password-reset"): "setting the own password again with a link",
    ("POST", "/api/read-links/open"): "opening a read link: changes nothing, only sets the cookie of the guest",
    ("POST", "/api/demo/enter"): "entering the demo workspace as a guest: 409 for a signed-in person, 404 without a "
                                 "demo (tests/test_demo_workspace.py)",
    ("POST", "/oauth/register"): "registering an OAuth client: no session, no workspace "
                                 "(tests/test_oauth_registration.py)",
    ("POST", "/oauth/token"): "the token endpoint of OAuth: no session, the client and its code or refresh token "
                              "(tests/test_oauth_tokens.py)",
    ("POST", "/oauth/revoke"): "the revocation endpoint of OAuth: a client revokes its own tokens "
                               "(tests/test_oauth_tokens.py)",
    ("POST", "/api/oauth/requests/{id}/approve"): "deciding an OAuth request of the own browser, with a role at most "
                                                  "the own and never owner (tests/test_oauth_authorize.py)",
    ("POST", "/api/oauth/requests/{id}/deny"): "refusing an OAuth request of the own browser "
                                               "(tests/test_oauth_authorize.py)",
    ("DELETE", "/api/oauth/connections/{id}"): "disconnecting an OAuth connection of one's own; another one answers "
                                               "404 (tests/test_oauth_revocation.py)",
    **{(m, path): "catch-all route: /api itself and unknown API paths answer 404"
       for m in ("POST", "PUT", "PATCH", "DELETE") for path in ("/api", "/api/{id}")},
    **{(m, path): "a realtime path without a WebSocket upgrade: answers 426, changes nothing"
       for m in ("POST", "PUT", "PATCH", "DELETE") for path in ("/ws", "/ws/{id}")},
}


def png() -> bytes:
    out = io.BytesIO()
    PilImage.new("RGB", (8, 8), (200, 30, 30)).save(out, "PNG")
    return out.getvalue()


def changing_requests(ws: str, board: str, other_board: str, image_id: str, anna_id: str,
                      link_id: str = "f" * 36, key_id: str = "9" * 36,
                      agent_id: str = "88888888-8888-4888-8888-888888888888",
                      folder_id: str = "77777777-7777-4777-8777-777777777777") -> list[tuple]:
    """(method, path, kind of content, content): every changing request against the board and the workspace."""
    doc = json.dumps({**EXAMPLE, "name": "Smuggled in"})
    return [
        ("POST", f"/api/workspaces/{ws}/boards", "json", {"name": "New"}),
        ("PATCH", f"/api/boards/{board}", "json", {"name": "Renamed"}),
        ("DELETE", f"/api/boards/{board}", None, None),
        ("POST", f"/api/boards/{board}/copy", "json", {"name": "Smuggled copy"}),
        ("POST", f"/api/boards/{board}/import", "text", doc),
        ("POST", f"/api/workspaces/{ws}/boards/import", "text", doc),
        ("POST", f"/api/workspaces/{ws}/boards/mermaid", "text", "flowchart TD\nA[Smuggled] --> B"),
        ("POST", f"/api/boards/{board}/images", "file", png()),
        ("POST", f"/api/boards/{board}/images/{image_id}/copy", "json", {"sourceBoardId": other_board}),
        ("PATCH", f"/api/workspaces/{ws}", "json", {"name": "Taken over"}),
        ("POST", f"/api/workspaces/{ws}/members", "json", {"email": "x@example.test", "role": "owner"}),
        ("PATCH", f"/api/workspaces/{ws}/members/{anna_id}", "json", {"role": "viewer"}),
        ("DELETE", f"/api/workspaces/{ws}/members/{anna_id}", None, None),
        ("POST", "/api/admin/invitations", "json", {"email": "y@example.test"}),
        ("PATCH", f"/api/admin/accounts/{anna_id}", "json", {"disabled": True}),
        ("POST", f"/api/admin/accounts/{anna_id}/reset-link", None, None),
        ("POST", f"/api/boards/{board}/read-links", None, None),
        ("DELETE", f"/api/boards/{board}/read-links/{link_id}", None, None),
        ("POST", f"/api/workspaces/{ws}/keys", "json", {"name": "Foreign", "role": "editor", "expiresInDays": 30}),
        ("DELETE", f"/api/workspaces/{ws}/keys/{key_id}", None, None),
        ("POST", f"/api/workspaces/{ws}/agents", "json", {"handle": "smuggled", "name": "Smuggled", "role": "editor"}),
        ("PATCH", f"/api/workspaces/{ws}/agents/{agent_id}", "json", {"name": "Renamed"}),
        ("PUT", f"/api/workspaces/{ws}/keys/{key_id}/agents", "json", {"all": True, "agents": []}),
        ("POST", f"/api/workspaces/{ws}/folders", "json", {"name": "Smuggled"}),
        ("PATCH", f"/api/folders/{folder_id}", "json", {"name": "Renamed"}),
        ("PUT", f"/api/boards/{board}/folder", "json", {"folderId": None}),
        ("DELETE", f"/api/folders/{folder_id}", None, None),
        ("PUT", f"/api/workspaces/{ws}/read-link-settings", "json", {"agents": True}),
        ("PUT", f"/api/workspaces/{ws}/suggestion-settings", "json", {"enabled": True}),
        ("PUT", f"/api/boards/{board}/suggestion-mode", "json", {"enabled": True}),
        # no suggestion has this ID: the permission is checked before the suggestion is looked up
        ("POST", f"/api/boards/{board}/suggestions/{UNKNOWN_SUGGESTION}/accept", None, None),
        ("POST", f"/api/boards/{board}/suggestions/{UNKNOWN_SUGGESTION}/reject", None, None),
        ("PUT", "/api/admin/demo", "json", {"workspaceId": ws, "resetMinutes": 60}),
        ("POST", "/api/admin/demo/seed", None, None),
        ("POST", "/api/admin/demo/reset", None, None),
        ("DELETE", "/api/admin/demo", None, None),
    ]


UNKNOWN_SUGGESTION = "0f0f0f0f-0f0f-4f0f-8f0f-0f0f0f0f0f0f"


def send(client, csrf: str, method: str, path: str, kind, body):
    headers = {"X-CSRF-Token": csrf}
    if kind == "json":
        return client.request(method, path, json=body, headers=headers)
    if kind == "text":
        return client.request(method, path, content=body, headers={**headers, "Content-Type": "application/json"})
    if kind == "file":
        return client.request(method, path, files={"file": ("image.png", body, "image/png")}, headers=headers)
    return client.request(method, path, headers=headers)


def template(path: str) -> str:
    """Path with ids -> path template of the route table (for the comparison)."""
    parts = path.split("/")
    for i, p in enumerate(parts):
        if len(p) in (36, 64) and parts[i - 1] in ("workspaces", "boards", "members", "accounts", "images",
                                                            "read-links", "keys", "agents", "folders",
                                                            "suggestions"):
            parts[i] = "{id}"
    return "/".join(parts)


def api_routes(routes) -> list[APIRoute]:
    """All APIRoutes, including those in included routers (FastAPI stores them as _IncludedRouter)."""
    out = []
    for r in routes:
        if isinstance(r, APIRoute):
            out.append(r)
        elif hasattr(r, "original_router"):
            out.extend(api_routes(r.original_router.routes))
    return out


def route_templates() -> set[tuple[str, str]]:
    out = set()
    for r in api_routes(manypens_app.routes):
        for m in r.methods & {"POST", "PATCH", "PUT", "DELETE"}:
            out.add((m, "/".join("{id}" if s.startswith("{") else s for s in r.path.split("/"))))
    return out


@pytest.fixture
def team(fresh_instance):
    emails = api_create_accounts(fresh_instance, ["Anna", "Carla", "Dora"])
    anna = login(fresh_instance.url, emails["Anna"], ADMIN_PASSWORD)
    csrf = {"X-CSRF-Token": anna.get("/api/session").json()["csrfToken"]}
    ws = api_create_workspace(fresh_instance.url, "Team A", emails["Anna"], {emails["Carla"]: "viewer"})
    board = anna.post(f"/api/workspaces/{ws}/boards", json={"name": "Sketch"}, headers=csrf).json()["id"]
    other = anna.post(f"/api/workspaces/{ws}/boards", json={"name": "Source"}, headers=csrf).json()["id"]
    write_elements(anna, board, EXAMPLE["elements"], EXAMPLE["images"])
    image_id = anna.post(f"/api/boards/{other}/images", files={"file": ("q.png", png(), "image/png")},
                         headers=csrf).json()["imageId"]
    anna_id = next(m["accountId"] for m in anna.get(f"/api/workspaces/{ws}").json()["members"]
                   if m["email"] == emails["Anna"])
    anna.post(f"/api/boards/{board}/read-links", headers=csrf).raise_for_status()  # a read link
    folder = anna.post(f"/api/workspaces/{ws}/folders", json={"name": "Plans"}, headers=csrf).json()["id"]
    anna.put(f"/api/boards/{board}/folder", json={"folderId": folder},
             headers=csrf).raise_for_status()  # the board in a folder
    anna.post(f"/api/workspaces/{ws}/keys", json={"name": "Build agent", "role": "editor", "expiresInDays": 30},
              headers=csrf).raise_for_status()  # an API key
    yield fresh_instance, emails, anna, ws, board, other, image_id, anna_id
    anna.close()


def snapshot(anna, ws: str, board: str, image_id: str) -> dict:
    w = anna.get(f"/api/workspaces/{ws}").json()
    return {"workspace": w, "board": anna.get(f"/api/boards/{board}").json(),
            "elements": read_elements(anna, board),
            "image": anna.get(f"/api/boards/{board}/images/{image_id}").status_code,
            "read_links": anna.get(f"/api/boards/{board}/read-links").json(),
            "read_link_settings": anna.get(f"/api/workspaces/{ws}/read-link-settings").json(),
            "suggestion_settings": anna.get(f"/api/workspaces/{ws}/suggestion-settings").json(),
            "suggestions": anna.get(f"/api/boards/{board}/suggestions").json(),
            "keys": anna.get(f"/api/workspaces/{ws}/keys").json(),
            "workspaces": anna.get("/api/workspaces").json()}


def test_every_changing_endpoint_is_covered():
    covered = {(m, template(p)) for m, p, _, _ in changing_requests("a" * 36, "b" * 36, "c" * 36, "d" * 64,
                                                                     "e" * 36)}
    exempt = {(m, p) for m, p in NOT_ABOUT_BOARDS}
    found = route_templates()
    # Cross-check: the route table is really read (otherwise the test would always pass)
    assert {("PATCH", "/api/boards/{id}"), ("POST", "/api/boards/{id}/import"),
            ("DELETE", "/api/workspaces/{id}/members/{id}"), ("PATCH", "/api/admin/accounts/{id}")} <= found
    # The routes of ManyPens Projects: tests/projects/test_reports.py sends each of them as a viewer
    # and as someone outside the workspace, tied to the route table in the same way
    projects = {(m, p) for m, p in found if p.startswith("/api/projects/")}
    missing = found - covered - exempt - projects
    assert not missing, f"changing endpoints without a negative test: {sorted(missing)}"


@pytest.mark.parametrize("who, expected", [("Carla", {403}), ("Dora", {403, 404})])
def test_viewer_and_non_member_change_nothing_over_http(team, who, expected):
    instance, emails, anna, ws, board, other, image_id, anna_id = team
    before = snapshot(anna, ws, board, image_id)
    assert before["image"] == 404 and len(before["elements"]) == len(EXAMPLE["elements"])
    user = login(instance.url, emails[who], ADMIN_PASSWORD)
    csrf = user.get("/api/session").json()["csrfToken"]
    if who == "Carla":  # she sees the board
        assert user.get(f"/api/boards/{board}").json()["role"] == "viewer"
    link_id = before["read_links"]["links"][0]["id"]
    key_id = before["keys"]["keys"][0]["id"]
    folder_id = before["workspace"]["folders"][0]["id"]
    for method, path, kind, body in changing_requests(ws, board, other, image_id, anna_id, link_id, key_id,
                                                      folder_id=folder_id):
        r = send(user, csrf, method, path, kind, body)
        assert r.status_code in expected, f"{who}: {method} {path} -> {r.status_code} {r.text[:200]}"
    after = snapshot(anna, ws, board, image_id)
    assert after == before, "the board, the workspace, or the members have changed"
    user.close()


def test_viewer_update_over_the_channel_is_not_stored(team):
    instance, emails, anna, ws, board, other, image_id, anna_id = team
    before = read_elements(anna, board)
    carla = login(instance.url, emails["Carla"], ADMIN_PASSWORD)
    client = Client(carla, board)
    client.connect()
    el = dict(EXAMPLE["elements"][0], id="carla-1")
    client.change(lambda els: els.__setitem__("carla-1", Map({k: v for k, v in el.items() if k != "style"})))
    with pytest.raises(ConnectionClosed) as closed:
        while True:
            client.ws.recv(timeout=5)
    assert closed.value.rcvd.code == 4403
    assert read_elements(anna, board) == before
    carla.close()


def test_without_csrf_token_nothing_changes_either(team):
    instance, emails, anna, ws, board, other, image_id, anna_id = team
    before = snapshot(anna, ws, board, image_id)
    link_id = before["read_links"]["links"][0]["id"]
    key_id = before["keys"]["keys"][0]["id"]
    folder_id = before["workspace"]["folders"][0]["id"]
    for method, path, kind, body in changing_requests(ws, board, other, image_id, anna_id, link_id, key_id,
                                                      folder_id=folder_id):
        assert send(anna, "wrong", method, path, kind, body).status_code == 403, path
    assert snapshot(anna, ws, board, image_id) == before
