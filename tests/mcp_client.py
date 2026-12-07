"""MCP test client: connects like an agent over Streamable HTTP with `Authorization: Bearer <key>` and calls tools.
Synchronous, for pytest.

    from mcp_client import Agent
    agent = Agent("http://127.0.0.1:8100", key)
    agent.tools()                     # names of the tools
    agent.call("draw_list_boards")         # result (is_error, structured_content, content)
    agent.prompts(), agent.prompt("draw_guide"), agent.instructions()

`mode="legacy"` forces the flow with initialize (clients up to protocol 2025-11-25); otherwise the client
negotiates the flow.
Also usable from the command line: python tests/mcp_client.py <URL> <key> <tool> [JSON arguments]
"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


def _run_sync(coro_factory):
    """Runs the coroutine in its own thread (Playwright already holds an event loop in the main thread)."""
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(coro_factory())).result()


class Agent:
    def __init__(self, base_url: str, key: str | None, mode: str = "auto") -> None:
        self.url = base_url.rstrip("/") + "/mcp"
        self.key = key
        self.mode = mode

    async def _run(self, fn):
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        async with httpx2.AsyncClient(headers=headers, timeout=httpx2.Timeout(30.0, read=120.0)) as http:
            async with Client(streamable_http_client(self.url, http_client=http), mode=self.mode) as client:
                return await fn(client)

    def tools(self) -> list[str]:
        async def fn(client):
            return [t.name for t in (await client.list_tools()).tools]

        return _run_sync(lambda: self._run(fn))

    def tool_list(self):
        async def fn(client):
            return (await client.list_tools()).tools

        return _run_sync(lambda: self._run(fn))

    def prompts(self):
        async def fn(client):
            return (await client.list_prompts()).prompts

        return _run_sync(lambda: self._run(fn))

    def prompt(self, name: str, args: dict[str, str] | None = None):
        async def fn(client):
            return await client.get_prompt(name, args or {})

        return _run_sync(lambda: self._run(fn))

    def instructions(self) -> str | None:
        async def fn(client):
            return client.instructions

        return _run_sync(lambda: self._run(fn))

    def call(self, tool: str, args: dict[str, Any] | None = None):
        async def fn(client):
            return await client.call_tool(tool, args or {})

        return _run_sync(lambda: self._run(fn))


def text_of(result) -> str:
    return "\n".join(getattr(c, "text", "") for c in result.content if getattr(c, "type", "") == "text")


def image_of(result) -> bytes | None:
    import base64

    for c in result.content:
        if getattr(c, "type", "") == "image":
            return base64.b64decode(c.data)
    return None


if __name__ == "__main__":
    url, key, tool = sys.argv[1:4]
    args = json.loads(sys.argv[4]) if len(sys.argv) > 4 else {}
    res = Agent(url, key).call(tool, args)
    print(json.dumps({"is_error": res.is_error, "text": text_of(res), "structured": res.structured_content},
                     ensure_ascii=False, indent=2))
