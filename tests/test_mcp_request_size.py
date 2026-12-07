"""The size of a request to the MCP server follows the image quota, with the built-in quota policy:

- an image just below its limit (10 MB) reaches draw_upload_image and is stored, also as base64
  text with line breaks, although its request is far larger than the 4 MiB the MCP SDK accepts
  on its own;
- an image just above the limit gets the error of the tool, which names the limit, and is in the
  action log;
- a request above the limit of the endpoint (derived from the image quota) gets HTTP 413 with a
  JSON-RPC error that names the limit, which an MCP client hands to the agent, whether the request
  declares its size or not; a request of exactly that size still reaches the tool;
- the elements of draw_create_elements and draw_update_elements keep their limit of 4 MiB per call,
  which the tool names in its error.

The limit of the endpoint for a key follows the quota policy (`BoardTools.request_bytes`); the
unit test at the end checks that with a policy of its own.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import math
import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from types import SimpleNamespace

import httpx
import pytest
from conftest import ADMIN_PASSWORD, _instance, api_client
from mcp.shared.exceptions import MCPError
from mcp_client import Agent, text_of
from PIL import Image

from manypens.core.mcp_server import REQUEST_BYTES, _read_body
from manypens.core.permissions import Role
from manypens.core.quotas import Limit, QuotaPolicy, Quotas
from manypens.draw import images
from manypens.draw.mcp_tools import BoardTools

HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@dataclass
class Site:
    url: str
    admin: httpx.Client
    ws: str
    board: str
    key: str
    viewer: str

    def log(self) -> list[dict]:
        r = self.admin.get(f"/api/workspaces/{self.ws}/agent-log")
        r.raise_for_status()
        return r.json()["actions"]

    def post(self, body: bytes | Iterator[bytes], key: str | None = None) -> httpx.Response:
        headers = {**HEADERS, "Authorization": f"Bearer {key or self.key}"}
        return httpx.post(f"{self.url}/mcp", content=body, headers=headers, timeout=120)


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    tmp = tmp_path_factory.mktemp("request-size")
    env = {"MP_DATA_DIR": str(tmp / "data"), "MP_SMTP_HOST": ""}
    for instance in _instance(tmp, env):
        admin = api_client(instance.url)
        setup = {
            "setupKey": instance.setup_key,
            "email": "admin@example.test",
            "name": "Ada Admin",
            "password": ADMIN_PASSWORD,
        }
        admin.post("/api/setup", json=setup).raise_for_status()
        ws = admin.post("/api/workspaces", json={"name": "Team"}).json()["id"]
        board = admin.post(f"/api/workspaces/{ws}/boards", json={"name": "Plan"}).json()["id"]
        body = {"name": "Editor agent", "role": "editor", "expiresInDays": 1}
        key = admin.post(f"/api/workspaces/{ws}/keys", json=body).json()["key"]
        body = {"name": "Viewer agent", "role": "viewer", "expiresInDays": 1}
        viewer = admin.post(f"/api/workspaces/{ws}/keys", json=body).json()["key"]
        yield Site(instance.url, admin, ws, board, key, viewer)
        admin.close()


def noise_png(size: int) -> bytes:
    """A PNG of random pixels: it hardly compresses, so its size is about 3 bytes per pixel."""
    image = Image.frombytes("RGB", (size, size), os.urandom(size * size * 3))
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def call(site: Site, tool: str, arguments: dict) -> bytes:
    body = {
        "jsonrpc": "2.0",
        "id": 7,
        "method": "tools/call",
        "params": {"name": tool, "arguments": arguments},
    }
    return json.dumps(body).encode()


def upload_of_size(site: Site, size: int) -> bytes:
    """A call of draw_upload_image whose request has exactly `size` bytes (base64 of zero bytes)."""
    empty = call(site, "draw_upload_image", {"board_id": site.board, "data": ""})
    return call(
        site, "draw_upload_image", {"board_id": site.board, "data": "A" * (size - len(empty))}
    )


def tool_text(response: httpx.Response) -> tuple[bool, str]:
    assert response.status_code == 200, response.text[:300]
    result = response.json()["result"]
    return result.get("isError", False), "".join(c["text"] for c in result["content"])


def test_an_image_just_below_the_limit_is_uploaded(site: Site) -> None:
    data = noise_png(1821)
    assert 9_900_000 < len(data) <= images.MAX_BYTES
    encoded = base64.encodebytes(data).decode("ascii").replace("\n", "\r\n")  # lines of 76
    body = call(site, "draw_upload_image", {"board_id": site.board, "data": encoded})
    assert len(body) > 3 * REQUEST_BYTES  # far more than the MCP SDK accepts on its own
    response = site.post(body)
    failed, text = tool_text(response)
    assert not failed, text
    stored = response.json()["result"]["structuredContent"]
    assert (stored["mimeType"], stored["width"], stored["height"]) == ("image/png", 1821, 1821)
    assert site.log()[0]["action"] == "draw_upload_image"
    assert site.log()[0]["result"] == "ok"


def test_an_image_just_above_the_limit_gets_the_error_of_the_tool(site: Site) -> None:
    data = noise_png(1830)
    assert images.MAX_BYTES < len(data) < 10_100_000
    agent = Agent(site.url, site.key)
    args = {"board_id": site.board, "data": base64.b64encode(data).decode("ascii")}
    result = agent.call("draw_upload_image", args)
    assert result.is_error
    message = "The image is larger than 10 MB, the most an image may have. Nothing changed."
    assert text_of(result) == message
    logged = site.log()[0]
    assert (logged["action"], logged["result"], logged["message"]) == (
        "draw_upload_image",
        "invalid",
        message,
    )


def test_a_request_above_the_limit_of_the_endpoint_gets_an_error_with_the_limit(
    site: Site,
) -> None:
    refused = site.post(upload_of_size(site, 30_000_000))
    assert refused.status_code == 413
    error = refused.json()
    limit = error["error"]["data"]["maxRequestBytes"]
    assert error["jsonrpc"] == "2.0"
    assert error["id"] is None
    assert error["error"]["code"] == -32600
    assert f"larger than {limit / 1_000_000:g} MB" in error["error"]["message"]
    assert "Nothing changed" in error["error"]["message"]
    # Room for the base64 text of an image of 10 MB, and not unbounded
    encoded = 4 * math.ceil(images.MAX_BYTES / 3)
    assert encoded < limit < 2 * encoded

    # A request of exactly the limit reaches the tool, one byte more does not, also without its
    # size declared
    failed, text = tool_text(site.post(upload_of_size(site, limit)))
    assert failed
    assert "larger than 10 MB" in text
    last = site.log()[0]["id"]
    assert site.post(upload_of_size(site, limit + 1)).status_code == 413
    body = upload_of_size(site, limit + 1)
    chunked = site.post(body[i : i + 65536] for i in range(0, len(body), 65536))
    assert chunked.status_code == 413
    assert chunked.json() == error

    # An MCP client hands the error to the agent as the error of its call
    agent = Agent(site.url, site.key)
    with pytest.raises(ExceptionGroup) as raised:
        agent.call("draw_upload_image", {"board_id": site.board, "data": "A" * limit})
    assert raised.group_contains(MCPError, match=f"larger than {limit / 1_000_000:g} MB", depth=2)
    # The refused requests reached no tool: the newest entry of the action log is the call of
    # exactly the limit
    assert site.log()[0]["id"] == last


def test_the_elements_of_a_call_keep_their_limit_of_4_mib(site: Site) -> None:
    """The room for images does not reach the elements: one call takes at most 4 MiB of them (as
    before, when the MCP SDK refused larger requests), and above it the tool says so."""
    text = "x" * 10_000

    def elements(count: int) -> list[dict]:
        return [{"type": "text", "x": 0, "y": 40 * i, "text": text} for i in range(count)]

    board = site.admin.post(f"/api/workspaces/{site.ws}/boards", json={"name": "Big"}).json()["id"]
    compact = len(json.dumps(elements(416), separators=(",", ":")))
    assert compact < REQUEST_BYTES < len(json.dumps(elements(418), separators=(",", ":")))
    failed, answer = tool_text(
        site.post(
            call(site, "draw_create_elements", {"board_id": board, "elements": elements(416)})
        )
    )
    assert not failed, answer[:300]
    assert answer.startswith("416 elements created")
    for tool, items in [
        ("draw_create_elements", elements(418)),
        ("draw_update_elements", [{"id": str(uuid.uuid4()), "text": text} for _ in range(418)]),
    ]:
        failed, answer = tool_text(
            site.post(call(site, tool, {"board_id": board, "elements": items}))
        )
        assert failed
        assert answer.startswith(
            f"The elements of one call are at most {REQUEST_BYTES:,} bytes (4 MiB) as JSON"
        ), answer
        assert "Nothing changed" in answer
        assert (site.log()[0]["action"], site.log()[0]["result"]) == (tool, "invalid")
    board_now = Agent(site.url, site.key).call("draw_read_board", {"board_id": board})
    assert len(board_now.structured_content["board"]["elements"]) == 416


def test_only_a_key_that_may_upload_gets_the_room_for_images(site: Site) -> None:
    """A viewer key cannot upload: its requests keep the limit of every request (4 MiB). The same
    request from an editor key reaches the tool."""
    body = upload_of_size(site, REQUEST_BYTES + 1)
    refused = site.post(body, site.viewer)
    assert refused.status_code == 413
    error = refused.json()["error"]
    assert error["data"] == {"maxRequestBytes": REQUEST_BYTES}
    assert f"larger than {REQUEST_BYTES / 1_000_000:g} MB" in error["message"]
    failed, text = tool_text(site.post(body))
    assert failed  # the tool answers: the data is no image
    assert "Nothing changed" in text
    assert site.log()[0]["action"] == "draw_upload_image"
    # Below the limit the viewer key reaches the tool, which refuses the upload for its role
    failed, text = tool_text(site.post(upload_of_size(site, REQUEST_BYTES), site.viewer))
    assert failed
    assert "viewer role" in text


async def _no_body() -> dict:
    raise AssertionError("the body was read")


def test_a_declared_size_above_the_limit_is_refused_without_reading_the_body() -> None:
    """By its Content-Length a request above the limit is refused before a byte of its body is
    read; the limit of the key is asked for once, and a request within it is read whole."""
    asked: list[int] = []

    async def larger() -> int:
        asked.append(1)
        return 2 * REQUEST_BYTES

    def scope(declared: int) -> dict:
        return {"headers": [(b"content-length", str(declared).encode())]}

    assert asyncio.run(_read_body(scope(2 * REQUEST_BYTES + 1), _no_body, larger)) is None
    assert asked == [1]

    asked.clear()
    chunks = [b"x" * (REQUEST_BYTES + 1)]

    async def receive() -> dict:
        return {"type": "http.request", "body": chunks.pop(), "more_body": False}

    messages = asyncio.run(_read_body(scope(REQUEST_BYTES + 1), receive, larger))
    assert messages is not None
    assert len(messages[0]["body"]) == REQUEST_BYTES + 1
    assert asked == [1]


class Fixed(QuotaPolicy):
    """A policy with one image limit for every workspace."""

    def __init__(self, image_bytes: int) -> None:
        self.image_bytes = image_bytes
        self.asked: list[tuple[str, str | None]] = []

    def limit(self, quota):
        self.asked.append((quota.name, quota.workspace_id))
        if quota.name == images.QUOTA:
            return Limit(self.image_bytes)
        return Limit(quota.limit)


def test_a_viewer_key_gets_no_room_and_the_policy_is_not_asked() -> None:
    policy = Fixed(50_000_000)
    tools = BoardTools(SimpleNamespace(state=SimpleNamespace(quotas=Quotas(policy))))
    assert tools.request_bytes({"workspace_id": uuid.uuid4(), "role": Role.VIEWER}) == REQUEST_BYTES
    assert policy.asked == []


@pytest.mark.parametrize("image_bytes", [0, 3000, images.MAX_BYTES, 50_000_000])
def test_the_room_of_a_request_follows_the_image_quota(image_bytes: int) -> None:
    policy = Fixed(image_bytes)
    tools = BoardTools(SimpleNamespace(state=SimpleNamespace(quotas=Quotas(policy))))
    workspace = uuid.uuid4()
    room = tools.request_bytes({"workspace_id": workspace, "role": Role.EDITOR})
    assert policy.asked == [(images.QUOTA, str(workspace))]
    encoded = 4 * math.ceil(image_bytes / 3)
    assert room >= encoded + encoded // 8 + 4096  # line breaks of base64 and the rest of the call
    assert room <= 2 * encoded + 128 * 1024
