"""The notes as a tool of the platform: the object of the entry point `tool.notes`."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from manypens.extensions import Interface, Parts, Tool

from . import models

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


tool = Tool(
    name="notes",
    tool_interface=1,
    files=Path(__file__).parent,
    start=start,
    models=models,
    migrations="migrations",
    # A bundle without a build: one ES module (web/index.js) that takes React from the shell.
    interface=Interface(
        path="/notes", title={"en": "Notes", "de": "Notizen"}, entry="web/index.js"
    ),
)
