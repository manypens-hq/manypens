"""ManyPens Projects as a tool of the platform.

The entry point `tool.projects` of the group `manypens.extensions` (pyproject.toml) names `tool`.
Loading it imports only the models (its tables); everything else is imported when an application
starts.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from manypens.extensions import Interface, Parts, Tool

from . import models
from .events import EVENT_TYPES
from .search import ProjectsSearch

if TYPE_CHECKING:
    from fastapi import FastAPI

NAME = "projects"

# The pages of the tool: the web interface in web/projects/, built into static/ of this package by
# web/vite.projects.config.mjs. The shell lists it in its navigation with the icon it draws for
# Projects (a board of columns) and loads the bundle for every page under /projects. Next to the
# entry it shows how many questions of the workspace wait for the signed-in member (none for a
# viewer, who cannot answer): the shell asks count_path for it, with the ID of the workspace in
# place of {workspace}.
# Its place in the navigation comes after ManyPens Draw (10), which stays the start page.
INTERFACE = Interface(
    path="/projects",
    title={"en": "Projects", "de": "Projects"},
    entry="static/projects.js",
    css=("static/projects.css",),
    icon="kanban",
    count_path="/api/projects/workspaces/{workspace}/open-questions",
    order=20,
)


def start(app: FastAPI) -> Parts:
    """The tool in an application: the routes of its projects, missions, tasks,
    accesses, answers, messages, and quiet hours (under /api/projects), its projects in the
    answers of the platform, and its MCP tools."""
    from . import (
        access_api,
        api,
        content,
        demo,
        mcp_tools,
        messages_api,
        quiet,
        quiet_api,
        reports_api,
    )

    # Read the default time zone of the quiet hours now, so that a server setting that names none
    # is logged once at the start rather than at the first poll.
    quiet.default_timezone()

    return Parts(
        routers=(
            api.router,
            access_api.router,
            reports_api.router,
            messages_api.router,
            quiet_api.router,
        ),
        content=content.WorkspaceProjects(),
        instructions=mcp_tools.INSTRUCTIONS,
        mcp=lambda server: mcp_tools.register(app, server),
        demo=demo.ProjectsDemo(),
    )


tool = Tool(
    name=NAME,
    # The version of the tool interface it is built for (manypens.extensions.TOOL_INTERFACE):
    # written out, because a tool names the version it was written for, not the one it finds.
    tool_interface=2,
    files=Path(__file__).parent,
    start=start,
    models=models,
    migrations="migrations",
    interface=INTERFACE,
    event_types=EVENT_TYPES,
    search=ProjectsSearch(),
)
