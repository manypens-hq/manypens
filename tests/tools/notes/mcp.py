"""The MCP tool of the notes: notes_read_note, in the frame of the platform (same access key, same
permissions, every call in the action log with the note as its target)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from mcp.server.mcpserver import Context
from mcp_types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field

from manypens.extensions import Action, Denied, Tools

from .models import Note

INSTRUCTIONS = (
    "Notes: notes_read_note gives the title and the text of a note of the same workspace."
)


class NoteTools(Tools):
    target_argument = "note_id"

    def find_target(self, key: dict[str, Any], note_id: str) -> tuple[uuid.UUID, str, str]:
        try:
            nid = uuid.UUID(str(note_id))
        except ValueError:
            raise Denied("not_found", f"Note {note_id} not found") from None
        with self.sessionmaker() as db:
            note = db.get(Note, nid)
            if note is None or note.workspace_id != key["workspace_id"]:
                raise Denied("not_found", f"Note {note_id} not found")
            return nid, note.title, note.text

    async def read_note(self, ctx: Context, note_id: str) -> CallToolResult:
        async def work(
            key: dict[str, Any], note: tuple[uuid.UUID, str, str]
        ) -> tuple[CallToolResult, list[str]]:
            data = {"id": str(note[0]), "title": note[1], "text": note[2]}
            text = TextContent(type="text", text=f"{note[1]}\n\n{note[2]}")
            return CallToolResult(content=[text], structured_content=data), []

        return await self.run(ctx, "notes_read_note", Action.VIEW, note_id, work)


def register(app: Any, server: Any) -> NoteTools:
    tools = NoteTools(app)

    @server.tool(
        name="notes_read_note",
        description="Read a note of the workspace the access key is bound to: its title and text.",
        annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False),
        structured_output=False,
    )
    async def read_note(
        note_id: Annotated[str, Field(description="ID of the note (a UUID).")], ctx: Context
    ) -> CallToolResult:
        return await tools.read_note(ctx, note_id)

    return tools
