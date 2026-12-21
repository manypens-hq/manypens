"""Every provider of an application replaced by one of a package (tests/providers/standin), loaded
through its entry point and chosen in the configuration (MP_AUTH, MP_IMAGES, MP_QUOTA, MP_EVENTS):

- its own authentication: people sign in through it (a flow in the shape of single sign-on), and
  the password login is not there;
- its own image store: an upload lands there and not in the data directory, the board shows the
  image from it, and the MCP tools draw_read_board and draw_render_png work with it;
- its own quota policy: its limits apply, with its own messages;
- its own receivers of events: every event of the platform and of Draw arrives with its content,
  also behind a receiver that fails.
"""

from __future__ import annotations

import base64
import io
import json
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from conftest import ADMIN_PASSWORD, Instance, _instance
from mcp_client import Agent
from PIL import Image
from tool_site import STANDIN, STANDIN_ENTRY_POINTS, distribution, recorded

from manypens.core.events import CORE_EVENTS
from manypens.draw.events import EVENT_TYPES

ADMIN = "admin@example.test"


@dataclass
class Plugged:
    instance: Instance
    data_dir: Path
    vault: Path
    events: Path
    quotas: Path


@pytest.fixture
def plugged(tmp_path: Path) -> Iterator[Plugged]:
    site = distribution(tmp_path / "site", "manypens-standin", STANDIN_ENTRY_POINTS, [STANDIN])
    data_dir, vault, events = tmp_path / "data", tmp_path / "vault", tmp_path / "events.jsonl"
    quotas = tmp_path / "quotas.jsonl"
    env = {
        "PYTHONPATH": os.pathsep.join(p for p in (str(site), os.environ.get("PYTHONPATH")) if p),
        "MP_DATA_DIR": str(data_dir),
        "MP_SMTP_HOST": "",
        "MP_AUTH": "token",
        "MP_IMAGES": "vault",
        "MP_QUOTA": "tight",
        "MP_EVENTS": "broken,recorder",
        "STANDIN_VAULT": str(vault),
        "STANDIN_EVENTS": str(events),
        "STANDIN_QUOTAS": str(quotas),
    }
    for instance in _instance(tmp_path, env):
        yield Plugged(instance, data_dir, vault, events, quotas)


def client(url: str) -> httpx.Client:
    c = httpx.Client(base_url=url, timeout=30)

    def add_csrf(request: httpx.Request) -> None:
        if request.method != "GET":
            request.headers["X-CSRF-Token"] = c.get("/api/session").json()["csrfToken"]

    c.get("/api/session")
    c.event_hooks["request"] = [add_csrf]
    return c


def signed_in_by_token(url: str, email: str) -> httpx.Client:
    """Signs in through the stand-in authentication: start, the identity provider, the answer."""
    c = client(url)
    r = c.get("/api/auth/token/start", params={"email": email}, follow_redirects=True)
    assert r.status_code == 200, r.text  # the last redirect leads to the web client
    session = c.get("/api/session").json()
    assert session["account"] is not None, session
    assert session["account"]["email"] == email, session
    return c


def png(size: int, noise: bool = False) -> bytes:
    if noise:
        image = Image.frombytes("RGB", (size, size), os.urandom(size * size * 3))
    else:
        image = Image.new("RGB", (size, size), (255, 0, 0))
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def test_every_provider_can_be_replaced(plugged: Plugged) -> None:
    url = plugged.instance.url
    setup = client(url)
    r = setup.post(
        "/api/setup",
        json={
            "setupKey": plugged.instance.setup_key,
            "email": ADMIN,
            "name": "Ada Admin",
        },
    )
    assert r.status_code == 200, r.text  # without a password: the stand-in signs people in

    # Authentication: the password login is not there, the stand-in signs people in.
    password = client(url).post(
        "/api/auth/login", json={"email": ADMIN, "password": ADMIN_PASSWORD}
    )
    assert password.status_code == 404, password.text
    assert password.json() == {"detail": {"code": "not_found"}}
    wrong = client(url).get("/api/auth/token/callback", params={"email": ADMIN, "code": "0" * 64})
    assert wrong.status_code == 403
    admin = signed_in_by_token(url, ADMIN)
    link = admin.post("/api/admin/invitations", json={"email": "ben@example.test"}).json()["link"]
    token = link.split("#token=")[1]
    guest = client(url)
    r = guest.post("/api/auth/register", json={"token": token, "name": "Ben"})
    assert r.status_code == 200, r.text
    ben_account = r.json()["account"]["id"]
    ben = signed_in_by_token(url, "ben@example.test")

    # Workspace, member, roles, board
    ws = admin.post("/api/workspaces", json={"name": "Draft team"}).json()["id"]
    assert admin.patch(f"/api/workspaces/{ws}", json={"name": "Team"}).status_code == 200
    r = admin.post(
        f"/api/workspaces/{ws}/members", json={"email": "ben@example.test", "role": "editor"}
    )
    assert r.status_code == 201, r.text
    for role in ("viewer", "editor"):
        r = admin.patch(f"/api/workspaces/{ws}/members/{ben_account}", json={"role": role})
        assert r.status_code == 200, r.text
    board = ben.post(f"/api/workspaces/{ws}/boards", json={"name": "Draft"}).json()["id"]
    assert ben.patch(f"/api/boards/{board}", json={"name": "Plan"}).status_code == 200

    # Image store: the upload lands in the vault, not in the data directory, and comes back from it.
    small = png(40)
    r = ben.post(f"/api/boards/{board}/images", files={"file": ("red.png", small, "image/png")})
    assert r.status_code == 201, r.text
    image_id = r.json()["imageId"]
    assert [p.name for p in plugged.vault.iterdir()] == [f"{image_id}.png.bin"]
    assert not (plugged.data_dir / "images").exists()
    shown = ben.get(f"/api/boards/{board}/images/{image_id}")
    assert shown.status_code == 200
    assert shown.headers["content-type"] == "image/png"
    assert shown.content == (plugged.vault / f"{image_id}.png.bin").read_bytes()

    # Quota: an image above the limit of the policy is refused with its message.
    large = png(64, noise=True)
    assert len(large) > 2000
    r = ben.post(f"/api/boards/{board}/images", files={"file": ("noise.png", large, "image/png")})
    assert r.status_code == 413, r.text
    assert r.json()["detail"] == {
        "code": "image_too_large",
        "message": "Images on this plan are at most 2 kB.",
    }

    # An import above the limit of the policy is refused with its message; a small one is not.
    small_doc = {"format": "manypens-board/v1", "name": "Small", "elements": []}
    assert ben.post(f"/api/boards/{board}/import", json=small_doc).status_code == 200
    padded = json.dumps(small_doc) + " " * 5000
    r = ben.post(
        f"/api/boards/{board}/import",
        content=padded.encode(),
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == {
        "code": "import_invalid",
        "path": "$",
        "kind": "too_large",
        "field": "",
        "limit": 5000,
        "message": "Imports on this plan are at most 5 kB.",
    }

    # MCP with the image store: create an image element, read the board, draw it.
    key = admin.post(
        f"/api/workspaces/{ws}/keys", json={"name": "Agent", "role": "editor", "expiresInDays": 1}
    ).json()["key"]
    agent = Agent(url, key)
    element = {"type": "image", "imageId": image_id, "x": 0, "y": 0, "width": 100, "height": 100}
    created = agent.call("draw_create_elements", {"board_id": board, "elements": [element]})
    assert not created.is_error, created.content
    read = agent.call("draw_read_board", {"board_id": board})
    assert not read.is_error, read.content
    assert [el["imageId"] for el in read.structured_content["board"]["elements"]] == [image_id]
    drawn = agent.call(
        "draw_render_png",
        {"board_id": board, "area": {"x": 0, "y": 0, "width": 100, "height": 100}},
    )
    assert not drawn.is_error, drawn.content
    picture = Image.open(io.BytesIO(base64.b64decode(drawn.content[0].data))).convert("RGB")
    red, green, blue = picture.getpixel((picture.width // 2, picture.height // 2))
    assert red > 200, (red, green, blue)
    assert max(green, blue) < 60, (red, green, blue)
    # The fourth call within the minute is one too many, with the message of the policy.
    throttled = agent.call("draw_list_boards")
    assert throttled.is_error
    assert throttled.content[0].text == "This plan allows three tool calls a minute."

    # The suggestion mode: changes of agents wait as suggestions, which are withdrawn, accepted,
    # or rejected. Each helper has a key of its own, as the plan allows three calls a minute a key.
    r = admin.put(f"/api/workspaces/{ws}/suggestion-settings", json={"enabled": True})
    assert r.status_code == 200, r.text
    helpers = []
    for name in ("Helper", "Second helper"):
        made_key = admin.post(
            f"/api/workspaces/{ws}/keys", json={"name": name, "role": "editor", "expiresInDays": 1}
        ).json()["key"]
        helpers.append(Agent(url, made_key))
    box = {"type": "rectangle", "x": 200, "y": 0, "width": 100, "height": 60}
    suggested = []
    for helper in (helpers[0], helpers[0], helpers[1]):
        answer = helper.call("draw_create_elements", {"board_id": board, "elements": [box]})
        assert not answer.is_error, answer.content
        assert answer.structured_content["applied"] is False
        suggested.append(answer.structured_content["suggestion"]["id"])
    withdrawn = helpers[0].call("draw_withdraw_suggestion", {"suggestion_id": suggested[1]})
    assert not withdrawn.is_error, withdrawn.content
    accepted = admin.post(f"/api/boards/{board}/suggestions/{suggested[0]}/accept")
    assert accepted.status_code == 200, accepted.text
    rejected = admin.post(f"/api/boards/{board}/suggestions/{suggested[2]}/reject")
    assert rejected.status_code == 200, rejected.text

    # An agent of the workspace: created, renamed, new instructions, disabled
    made = admin.post(
        f"/api/workspaces/{ws}/agents",
        json={"handle": "writer", "name": "Writer", "role": "editor", "instructions": "Write."},
    )
    assert made.status_code == 201, made.text
    writer = made.json()["id"]
    for change in ({"name": "Author"}, {"instructions": "Write less."}, {"disabled": True}):
        r = admin.patch(f"/api/workspaces/{ws}/agents/{writer}", json=change)
        assert r.status_code == 200, r.text

    # A folder: created, renamed, the board moved into it, deleted
    folder = admin.post(f"/api/workspaces/{ws}/folders", json={"name": "Plans"})
    assert folder.status_code == 201, folder.text
    folder_id = folder.json()["id"]
    assert admin.patch(f"/api/folders/{folder_id}", json={"name": "Archive"}).status_code == 200
    moved = admin.put(f"/api/boards/{board}/folder", json={"folderId": folder_id})
    assert moved.status_code == 200, moved.text
    assert admin.delete(f"/api/folders/{folder_id}").json() == {"ok": True, "boards": 1}

    # Admin actions
    accounts = {a["email"]: a["id"] for a in admin.get("/api/admin/accounts").json()["accounts"]}
    # No reset link: there are no passwords with another authentication.
    r = admin.post(f"/api/admin/accounts/{accounts['ben@example.test']}/reset-link")
    assert (r.status_code, r.json()) == (409, {"detail": {"code": "password_sign_in_disabled"}})
    for disabled in (True, False):
        r = admin.patch(f"/api/admin/accounts/{ben_account}", json={"disabled": disabled})
        assert r.status_code == 200, r.text
    # The changed elements of the board are reported a few seconds after the change (once per
    # board within that time); only a board that still exists is reported, so the test waits for it
    recorded(
        plugged.events,
        lambda found: any(e["name"] == "draw.board.content_changed" for e in found),
        seconds=30,
    )
    # The board is deleted and Ben leaves the workspace
    assert admin.delete(f"/api/boards/{board}").status_code == 200
    assert admin.delete(f"/api/workspaces/{ws}/members/{ben_account}").status_code == 200
    # The workspace becomes the demo for a while: its state is saved, put back, and the demo ends
    demo = {"workspaceId": ws, "resetMinutes": 60}
    assert admin.put("/api/admin/demo", json=demo).status_code == 200
    assert admin.post("/api/admin/demo/seed").status_code == 200
    assert admin.post("/api/admin/demo/reset").status_code == 200
    assert admin.delete("/api/admin/demo").status_code == 200

    # Quota of the platform: after two invalid access keys from this address the next request
    # without a valid key waits, with the message of the policy.
    for _ in range(2):
        assert (
            httpx.post(f"{url}/mcp", headers={"Authorization": "Bearer mp_wrong"}).status_code
            == 401
        )
    throttled = httpx.post(f"{url}/mcp", headers={"Authorization": "Bearer mp_wrong"})
    assert throttled.status_code == 429
    assert throttled.json()["error_description"] == "This plan allows two wrong keys, then a pause."

    # Receivers: every event arrived at the recorder, behind the broken receiver; every event there
    # is with this authentication (no reset link: there are no passwords).
    every = {t.name for t in (*CORE_EVENTS, *EVENT_TYPES)}
    expected = every - {"core.account.reset_link_created"}
    # One thread delivers the events in order: once every name is there, the last one (the member
    # who left) is, and so is every event before it
    events = recorded(plugged.events, lambda found: {e["name"] for e in found} >= expected)
    names = {e["name"] for e in events}
    assert names == expected, names
    admin_actor = {"kind": "account", "id": accounts[ADMIN], "name": "Ada Admin"}
    ben_actor = {"kind": "account", "id": ben_account, "name": "Ben"}
    ben_ref = {"id": ben_account, "name": "Ben"}
    team = {"id": ws, "name": "Team"}

    def data(name: str) -> list[dict]:
        return [e["data"] for e in events if e["name"] == name]

    assert data("core.account.signed_in") == [
        {"actor": admin_actor, "method": "token"},
        {"actor": ben_actor, "method": "token"},
    ]
    assert data("core.workspace.renamed") == [
        {"actor": admin_actor, "workspace": team, "name_before": "Draft team"}
    ]
    assert data("core.member.added") == [
        {"actor": admin_actor, "workspace": team, "account": ben_ref, "role": "editor"}
    ]
    assert data("core.member.role_changed") == [
        {
            "actor": admin_actor,
            "workspace": team,
            "account": ben_ref,
            "role_before": "editor",
            "role": "viewer",
        },
        {
            "actor": admin_actor,
            "workspace": team,
            "account": ben_ref,
            "role_before": "viewer",
            "role": "editor",
        },
    ]
    assert data("draw.board.created") == [
        {"actor": ben_actor, "workspace_id": ws, "board": {"id": board, "name": "Draft"}}
    ]
    assert data("draw.board.renamed") == [
        {
            "actor": ben_actor,
            "workspace_id": ws,
            "board": {"id": board, "name": "Plan"},
            "name_before": "Draft",
        }
    ]
    # No actor: the report follows the changes of everyone within its time
    changed = data("draw.board.content_changed")
    assert changed, changed
    assert all(
        d == {"workspace_id": ws, "board": {"id": board, "name": "Plan"}} for d in changed
    ), changed
    stored = Image.open(io.BytesIO(shown.content))
    assert data("draw.image.uploaded") == [
        {
            "actor": ben_actor,
            "workspace_id": ws,
            "board_id": board,
            "image": {
                "id": image_id,
                "mime_type": "image/png",
                "size": len(shown.content),
                "width": stored.width,
                "height": stored.height,
            },
        }
    ]
    author = {"id": writer, "name": "Author"}
    assert data("core.agent.created") == [
        {
            "actor": admin_actor,
            "workspace": team,
            "agent": {"id": writer, "name": "Writer"},
            "role": "editor",
        }
    ]
    assert data("core.agent.updated") == [
        {"actor": admin_actor, "workspace": team, "agent": author, "changed": ["name"]}
    ]
    assert data("core.agent.instructions_changed") == [
        {"actor": admin_actor, "workspace": team, "agent": author, "version": 2}
    ]
    assert data("core.agent.disabled") == [
        {"actor": admin_actor, "workspace": team, "agent": author}
    ]
    keys = {k["name"]: k["id"] for k in admin.get(f"/api/workspaces/{ws}/keys").json()["keys"]}
    key_id = keys["Agent"]
    calls = data("core.mcp.called")
    assert [(c["action"], c["result"]) for c in calls] == [
        ("draw_create_elements", "ok"),
        ("draw_read_board", "ok"),
        ("draw_render_png", "ok"),
        ("draw_list_boards", "rate_limited"),
        ("draw_create_elements", "ok"),
        ("draw_create_elements", "ok"),
        ("draw_create_elements", "ok"),
        ("draw_withdraw_suggestion", "ok"),
    ]
    assert calls[3]["target"] is None
    for call in calls[:3]:
        assert call["actor"] == {"kind": "key", "id": key_id, "name": "Agent"}
        assert call["workspace_id"] == ws
        assert call["tool"] == "draw"
        assert call["target"] == {"id": board, "name": "Plan"}
    helper = {"kind": "key", "id": keys["Helper"], "name": "Helper"}
    second = {"kind": "key", "id": keys["Second helper"], "name": "Second helper"}
    assert [c["actor"] for c in calls[4:]] == [helper, helper, second, helper]
    plan = {"id": board, "name": "Plan"}
    one_new = {"create": 1, "update": 0, "delete": 0}

    def reported(actor: dict, number: int, author: dict) -> dict:
        author_ref = {"id": author["id"], "name": author["name"]}
        suggestion = {"id": suggested[number], "author": author_ref, "counts": one_new}
        return {"actor": actor, "workspace_id": ws, "board": plan, "suggestion": suggestion}

    assert data("draw.suggestion.created") == [
        reported(helper, 0, helper),
        reported(helper, 1, helper),
        reported(second, 2, second),
    ]
    assert data("draw.suggestion.withdrawn") == [reported(helper, 1, helper)]
    assert data("draw.suggestion.accepted") == [reported(admin_actor, 0, helper)]
    assert data("draw.suggestion.rejected") == [reported(admin_actor, 2, second)]
    assert data("core.account.reset_link_created") == []
    assert data("core.account.disabled") == [
        {"actor": admin_actor, "account": ben_ref, "revoked_keys": 0}
    ]
    assert data("core.account.enabled") == [{"actor": admin_actor, "account": ben_ref}]
    assert data("draw.board.deleted") == [
        {"actor": admin_actor, "workspace_id": ws, "board": {"id": board, "name": "Plan"}}
    ]
    assert data("core.member.removed") == [
        {"actor": admin_actor, "workspace": team, "account": ben_ref, "role_before": "editor"}
    ]
    # No secret in any event: neither the password, the link, the key, nor a session.
    text = plugged.events.read_text(encoding="utf-8")
    for secret in (ADMIN_PASSWORD, token, key, *admin.cookies.values()):
        assert secret not in text
    # The policy was asked for the limits of the platform once at the start, and for those of Draw
    # with the workspace and the account of each request.
    asked = [json.loads(line) for line in plugged.quotas.read_text(encoding="utf-8").splitlines()]
    platform = [
        (q["name"], q["workspace_id"], q["account_id"])
        for q in asked
        if q["name"].startswith("core.")
    ]
    assert platform == [
        ("core.login_failures", None, None),
        ("core.api_requests", None, None),
        ("core.guest_api_requests", None, None),
        ("core.guest_entries", None, None),
        ("core.mcp_calls", None, None),
        ("core.invalid_keys", None, None),
        ("core.reset_requests", None, None),
        ("core.oauth_registrations", None, None),
        ("core.oauth_token_requests", None, None),
    ]
    draw = [
        (q["name"], q["limit"], q["workspace_id"], q["account_id"])
        for q in asked
        if q["name"].startswith("draw.")
    ]
    assert draw == [
        ("draw.boards", 2**53 - 1, ws, ben_account),
        ("draw.image_bytes", 10_000_000, ws, ben_account),
        ("draw.image_bytes", 10_000_000, ws, ben_account),
        ("draw.import_bytes", 100_000_000, ws, ben_account),
        ("draw.import_document_bytes", 25_000_000, ws, ben_account),
        ("draw.import_bytes", 100_000_000, ws, ben_account),
        ("draw.import_document_bytes", 25_000_000, ws, ben_account),
        # Each of the three suggestions asks for the open suggestions a board and a key may have
        *[
            ("draw.open_suggestions_per_board", 50, ws, None),
            ("draw.open_suggestions_per_key", 200, ws, None),
        ]
        * 3,
    ]
    # The broken receiver failed on every event, in the log of the instance, and nothing else did.
    log = plugged.instance.log.read_text(errors="replace")
    assert log.count("The receiver Broken failed on the event") == len(events)
    # The admin log is there with any receivers.
    actions = [a["action"] for a in admin.get("/api/admin/actions").json()["actions"]]
    assert actions == [
        "core.demo.ended",
        "core.demo.seed_saved",
        "core.demo.set",
        "core.member.removed",
        "core.account.enabled",
        "core.account.disabled",
        "core.agent.disabled",
        "core.agent.instructions_changed",
        "core.agent.updated",
        "core.agent.created",
        "core.member.role_changed",
        "core.member.role_changed",
    ]
    for c in (setup, admin, guest, ben):
        c.close()
