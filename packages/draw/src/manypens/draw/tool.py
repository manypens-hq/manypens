"""ManyPens Draw as a tool of the platform (manypens.core.registry).

The entry point `tool.draw` of the group manypens.extensions (pyproject.toml) names `tool`. Loading
it imports only the models (its tables) and its search source; the rest of the whiteboard is
imported when an application starts or the search index reads a board.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from manypens.core.registry import Interface, Parts, Tool

from . import models
from .events import EVENT_TYPES
from .search import DrawSearch

if TYPE_CHECKING:
    from fastapi import FastAPI

# The editor loads the images of a board one by one; they do not count toward the request limit
# (otherwise a board with many images would lock out its viewers).
IMAGES = r"^/api/boards/[^/]+/images/[0-9a-f]{64}$"

# The pages of the whiteboard (web/draw, built into static/ here by web/vite.draw.config.mjs): under
# /draw, a read link (/draw/r#<token>) also without an account.
INTERFACE = Interface(
    path="/draw",
    title={"en": "Draw", "de": "Draw"},
    entry="static/draw.js",
    css=("static/draw.css",),
    public=("/r",),
    icon="pen",
    # The first tool in the navigation, and so the start page of the shell
    order=10,
)

# The page of a board below the path of the whiteboard: <path>/b/<id>, the address the web
# interface opens for a board (resolveDrawRoute in web/draw/App.tsx).
BOARD_PAGE = "/b"


def board_url(base_url: str, board_id: object, tab_id: str | None = None) -> str:
    """The address of the page of a board in the browser: the base URL without a trailing slash,
    the path of the whiteboard, and the page of the board; with `tab_id`, opened at that tab."""
    url = f"{base_url.rstrip('/')}{INTERFACE.path}{BOARD_PAGE}/{board_id}"
    return f"{url}?tab={tab_id}" if tab_id else url


def read_link_url(base_url: str, token: str, tab_id: str | None = None) -> str:
    """The address of a read link: the page for read links with the token in the fragment, which a
    browser does not send to the server; with `tab_id`, the tab the board opens at (the link still
    shows the whole board)."""
    return f"{base_url.rstrip('/')}{INTERFACE.path}/r#{read_link_fragment(token, tab_id)}"


def read_link_fragment(token: str, tab_id: str | None = None) -> str:
    """The fragment of the address of a read link: the token, and the tab to open at if given
    (`<token>&tab=<tab id>`, as the page for read links reads it, readLinkFragment in
    web/draw/readlinks.tsx)."""
    return f"{token}&tab={tab_id}" if tab_id else token


def start(app: FastAPI) -> Parts:
    """The whiteboard in an application: its routes, the board channel with its hub (app.state.hub),
    its boards in the answers of the platform, the board tools of the MCP server, and the former
    addresses of its pages, which lead to those under its path."""
    from fastapi import APIRouter

    from . import (
        boardio,
        boards,
        contentevents,
        copying,
        demo,
        folders,
        images,
        mcp_jobs,
        mcp_tools,
        pages,
        previews,
        readlinks,
        realtime,
        suggestions,
        unused,
    )

    hub = realtime.Hub(app.state.sessionmaker)
    hub.agent_idle_s = app.state.settings.agent_idle_seconds
    app.state.hub = hub
    # The event draw.board.content_changed, at most once per board within a few seconds
    app.state.draw_changes = contentevents.ContentChanges(app)
    hub.on_content_changed = app.state.draw_changes.changed
    return Parts(
        routers=(
            boards.router,
            copying.router,
            folders.router,
            images.router,
            boardio.router,
            readlinks.router,
            suggestions.router,
            previews.router,
            pages.former_addresses(INTERFACE.path),
            # No routes, only the lifespan of the worker processes of the MCP tools: FastAPI
            # runs the lifespan of an included router within that of the application, so the
            # workers end when the application stops.
            APIRouter(lifespan=mcp_jobs.running),
            # The removal of images no board shows, at the start and then every hour
            APIRouter(lifespan=unused.running),
            # The queue of the board previews; their drawing runs in the workers above
            APIRouter(lifespan=previews.running),
            # The changes of boards not reported yet are reported when the application stops
            APIRouter(lifespan=contentevents.running),
        ),
        channels=(realtime.router,),
        events=hub,
        content=boards.WorkspaceBoards(),
        instructions=mcp_tools.INSTRUCTIONS,
        mcp=lambda server: mcp_tools.register(app, server),
        demo=demo.DrawDemo(app),
    )


tool = Tool(
    name="draw",
    # The version of the tool interface it is built for (manypens.extensions.TOOL_INTERFACE):
    # written out, because a tool names the version it was written for, not the one it finds.
    tool_interface=2,
    files=Path(__file__).parent,
    start=start,
    models=models,
    migrations="migrations",
    interface=INTERFACE,
    exempt=(IMAGES,),
    event_types=EVENT_TYPES,
    search=DrawSearch(),
)
