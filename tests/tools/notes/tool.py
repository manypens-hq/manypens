"""The notes as a tool of the platform: the object of the entry point `tool.notes`."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from manypens.extensions import EventType, Interface, Parts, Tool

from . import models
from .search import ADDED, NotesSearch

if TYPE_CHECKING:
    from fastapi import FastAPI


def start(app: FastAPI) -> Parts:
    from . import api, mcp

    return Parts(
        routers=(api.router,),
        content=api.WorkspaceNotes(),
        instructions=mcp.INSTRUCTIONS,
        mcp=lambda server: mcp.register(app, server),
    )


# A note was added; note is {id, name}
NOTE_ADDED = EventType(ADDED, 1, ("actor", "workspace_id", "note"), "A member added a note.")


tool = Tool(
    name="notes",
    tool_interface=2,
    files=Path(__file__).parent,
    start=start,
    models=models,
    migrations="migrations",
    event_types=(NOTE_ADDED,),
    # Its notes are found in the search of a workspace (tests/tools/notes/search.py)
    search=NotesSearch(),
    # A bundle without a build: one ES module (web/index.js) that takes React from the shell.
    # In the navigation it shows a list and, as what waits in a workspace, the number of its
    # notes.
    interface=Interface(
        path="/notes",
        title={"en": "Notes", "de": "Notizen"},
        entry="web/index.js",
        icon="list",
        count_path="/api/workspaces/{workspace}/notes/count",
    ),
)
