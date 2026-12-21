"""The MCP tool of the shared search (manypens.core.search): `search` finds what the tools hold in
the workspace of the access key, as far as the key, and the agent it acts as, may see it.

Its name is `search` alone, which no MCP tool of a tool can take (theirs are `<tool>_...`); its
entries in the action log name the platform (`core`) as their tool, without a target. The registry
adds it to the MCP server of the application after the MCP tools of the agents
(Registry.mcp_server).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any

from mcp.server.mcpserver import Context
from mcp_types import CallToolResult, ToolAnnotations
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from . import search
from .mcp_server import Denied, Tools, tool_result
from .models import CORE_TOOL
from .permissions import Action

NAME = "search"

INSTRUCTIONS = """Search: the tool search finds what the tools of this workspace hold (its \
description names the tools and the kinds of what they hold), as far as this connection and its \
agent may see it. Use it to find where something is before you read or change it: every hit \
names its tool, its kind, its title, an excerpt, and a ref with the IDs that the MCP tools of its \
tool take."""


def description(sources: Mapping[str, search.SearchSource]) -> str:
    """The description of the tool, with the tools that have a search source and their kinds."""
    apps = "; ".join(f"{name}: {', '.join(source.kinds)}" for name, source in sources.items())
    return (
        "Search the workspace across its tools: every word of query (1 to 200 characters) has to "
        "begin a word of the title or the text of a hit; case and accents do not matter. app "
        "(optional) limits the search to one tool, kind to one kind of hits of it "
        f"({apps or 'no tool is searchable'}); limit (1 to 50, default 20) is the most hits. "
        "Finds only what this connection, and the agent it acts as, may see. Returns the hits, the "
        "best first, grouped by tool as text and as structured content {query, hits: [{app, kind, "
        "title, excerpt, context, ref, url}]}: ref holds the IDs the MCP tools of the app take; "
        "url, the address of the hit in the browser, only if the server has a base_url set."
    )


class SearchTools(Tools):
    """The MCP tool of the search, in the frame of manypens.core.mcp_server.Tools; it has no
    target."""

    tool = CORE_TOOL

    def url(self, path: str) -> str | None:
        """The address of a hit in the browser, from the configured base URL alone (as the links of
        the board tools); None without one."""
        settings = self.app.state.settings
        if not path or not settings.base_url_given:
            return None
        return f"{settings.base_url.rstrip('/')}{path}"

    async def search(
        self, ctx: Context, query: str, app: str | None, kind: str | None, limit: int
    ) -> CallToolResult:
        async def work(key, _):
            if not search.words(query):
                raise Denied(
                    "invalid", "The query has no word of letters or digits; nothing was searched."
                )
            index: search.SearchIndex = self.app.state.search
            if app is not None and app not in index.sources:
                known = ", ".join(sorted(index.sources)) or "none"
                raise Denied("invalid", f"The tool {app} cannot be searched (searchable: {known}).")
            if kind is not None:
                # A kind that no searched tool has would find nothing: the call is refused with
                # the kinds of each tool instead of answering "No hits".
                searched = [app] if app is not None else sorted(index.sources)
                if not any(kind in index.sources[name].kinds for name in searched):
                    kinds = "; ".join(
                        f"{name}: {', '.join(index.sources[name].kinds)}" for name in searched
                    )
                    where = f"of the tool {app}" if app is not None else "of a searchable tool"
                    raise Denied(
                        "invalid",
                        f"{kind} is no kind {where}, nothing was searched (kinds: {kinds}).",
                    )
            agent = key.get("agent")
            viewer = search.Viewer(
                workspace_id=key["workspace_id"],
                role=key["role"],
                key_id=key["id"],
                agent_id=agent["id"] if agent else None,
            )

            def find() -> list[search.Hit]:
                with self.sessionmaker() as db:
                    return index.search(db, viewer, query, app=app, kind=kind, limit=limit)

            hits = await run_in_threadpool(find)
            out = []
            for hit in hits:
                entry: dict[str, Any] = hit.as_json()
                del entry["path"]
                if (url := self.url(hit.path)) is not None:
                    entry["url"] = url
                out.append(entry)
            return tool_result(_text(query, out), {"query": query, "hits": out}), []

        return await self.run(ctx, NAME, Action.VIEW, None, work)


def _text(query: str, hits: list[dict[str, Any]]) -> str:
    """The hits as text, grouped by tool, one line each."""
    if not hits:
        return f'No hits for "{query}".'
    lines = [f'{len(hits)} hit{"" if len(hits) == 1 else "s"} for "{query}", the best first:']
    apps: dict[str, list[dict[str, Any]]] = {}
    for hit in hits:
        apps.setdefault(hit["app"], []).append(hit)
    for app, found in apps.items():
        lines.append(f"{app}:")
        for hit in found:
            line = f'- {hit["kind"]} "{hit["title"]}"'
            if hit["context"]:
                line += f" in {hit['context']}"
            if hit["excerpt"] and hit["excerpt"] != hit["title"]:
                line += f": {hit['excerpt']}"
            ref = ", ".join(f"{k} {_short(v)}" for k, v in hit["ref"].items())
            if ref:
                line += f" ({ref})"
            if "url" in hit:
                line += f" {hit['url']}"
            lines.append(line)
    return "\n".join(lines)


def _short(value: Any) -> str:
    """A value of a ref in the text answer: the ID of an object that has one, else the value."""
    if isinstance(value, dict):
        return str(value.get("id", value))
    return str(value)


def register(app, server, sources: Mapping[str, search.SearchSource]) -> SearchTools:
    """Add the MCP tool of the search to the MCP server of the application (through the view of it
    the registry gives, which checks its name), described with the search sources of the installed
    tools; the frame of the tool."""
    tools = SearchTools(app)

    @server.tool(
        name=NAME,
        description=description(sources),
        annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False),
        structured_output=False,
    )
    async def search_tool(
        ctx: Context,
        query: Annotated[str, Field(min_length=1, max_length=search.QUERY_MAX)],
        app: Annotated[str | None, Field(max_length=40)] = None,
        kind: Annotated[str | None, Field(max_length=search.KIND_MAX)] = None,
        limit: Annotated[int, Field(strict=True, ge=1, le=search.LIMIT_MAX)] = search.LIMIT_DEFAULT,
    ) -> CallToolResult:
        return await tools.search(ctx, query, app, kind, limit)

    return tools
