"""The board tools of the MCP server (manypens.core.mcp_server): draw_list_boards, draw_read_board,
draw_create_elements, draw_update_elements, draw_delete_elements, draw_render_png, and for boards
and images draw_create_board, draw_rename_board, draw_copy_board, draw_move_board,
draw_upload_image; draw_list_suggestions and draw_withdraw_suggestion for the suggestions of the
caller; the tab tools of manypens.draw.mcp_tabs; the read link tools of
manypens.draw.mcp_readlinks; and the drawing guide (manypens.draw.guide) as the tool draw_get_guide
and as the prompt draw_guide. Like every MCP
tool of a tool of the platform, their names start with the name of the tool (draw_). Writing
elements goes through `Hub.change` (one transaction, checked like every update of the realtime
channel) with the rules of the editor (`agent_edits`); where the suggestion mode is on for a
board, the change is stored as a suggestion instead (manypens.draw.suggestions). Boards and images
follow the rules of the web interface: the same permissions, name rules, image checks, and quotas.
Boards are not deleted over MCP.

The whiteboard adds them to the MCP server of the application with `register` (manypens.draw.tool);
`build` makes a server with these tools alone.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import re
import uuid
from typing import Annotated, Any, ClassVar, Literal

from fastapi import HTTPException
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp_types import CallToolResult, ImageContent, TextContent, ToolAnnotations
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession
from starlette.concurrency import run_in_threadpool

from manypens.core import events
from manypens.core.mcp_server import (
    REQUEST_BYTES,
    Denied,
    Tools,
    new_server,
    shown_id,
    tool_result,
)
from manypens.core.models import ACTOR_KEY, Account, ApiKey, utcnow
from manypens.core.permissions import Action, allowed
from manypens.core.quotas import Limit
from manypens.core.texts import Language, language_or_default
from manypens.core.values import kind_of
from manypens.core.workspaces import NAME_MAX, checked_name

from . import (
    agent_edits,
    boards,
    copying,
    diagram,
    folders,
    guide,
    images,
    mcp_jobs,
    mcp_readlinks,
    mcp_tabs,
    mermaid,
    suggestions,
    tabs,
    yupdate,
)
from .boardio import file_format
from .events import IMAGE_UPLOADED, SUGGESTION_CREATED, SUGGESTION_WITHDRAWN
from .limits import limits
from .models import Board, BoardImage, Folder, Image, Suggestion
from .summary import counted
from .tool import board_url

INSTRUCTIONS = (
    """ManyPens Draw is a whiteboard. This server gives access to the boards of one workspace:
the one the access key is bound to. A key with the viewer role can read (draw_list_boards,
draw_read_board, draw_render_png, draw_get_guide) but not change.
Coordinates are in board units (1 unit = 1 px at 100% zoom); x grows to the right, y grows downward.
Elements use the manypens-board format (see draw_read_board). To create an element, give its type
and what the type needs: x, y, width, height for rectangle, ellipse, diamond, and image (an image
also imageId); x, y, and text for text; points for line, arrow, and freehand (an arrow bound at both
ends needs none). draw_create_elements has the details. Other missing fields get the defaults of the
editor. Arrows with startBinding/endBinding ({"elementId": …}) attach to a rectangle, ellipse, or
diamond and follow it when it is moved. Your own references in "id" (e.g. "start") are valid within
one call.
A key with the editor role can also create boards (draw_create_board), rename and copy them
(draw_rename_board, draw_copy_board), move them into folders (draw_move_board), upload images to
show with image elements (draw_upload_image), and draw a Mermaid flowchart as a diagram that
ManyPens lays out (draw_create_mermaid). Boards cannot be deleted here.
When you have created, copied, or renamed a board, or drawn or changed elements, give the person the
link to the board once at the end of the change, not after every call: url from the last answer that
has one (draw_create_board, draw_copy_board, draw_rename_board, draw_move_board, draw_list_boards,
draw_read_board, draw_create_elements, draw_update_elements, draw_create_mermaid, draw_create_tab;
draw_render_png and draw_delete_elements return none).
When the person asks where a board is, take its url from draw_list_boards. Only if none of these
answers had a url, the server has no base_url set: then give the name of the board.
A board's url is for members of the workspace. A read link, for people without an account, comes
from draw_create_read_link, only where an owner allowed agents to manage read links in the settings
of the workspace, and with the editor role.

"""
    + guide.SHORT
)


class BoardTools(Tools):
    """The board tools, in the frame of manypens.core.mcp_server.Tools. The target of a call is its
    board."""

    # agent_edits.EditError: invalid element data; yupdate.Invalid: the check of the realtime
    # channel refused the change
    invalid = (agent_edits.EditError, yupdate.Invalid)
    target_argument = "board_id"
    # Read links need the editor role, also to list them: whoever holds one views the board.
    cannot: ClassVar[dict[str, str]] = {
        mcp_readlinks.CREATE: "manage read links (read links need the editor role)",
        mcp_readlinks.LIST: "list read links (read links need the editor role, also to list them)",
        mcp_readlinks.REVOKE: "manage read links (read links need the editor role)",
    }
    check_after_error = (
        "Read the board with draw_read_board to see whether it was saved before you try again."
    )

    @property
    def hub(self):
        """The realtime hub of the whiteboard (manypens.draw.realtime.Hub, set up by
        manypens.draw.tool)."""
        return self.app.state.hub

    def find_target(self, key: dict, board_id: str) -> tuple[uuid.UUID, str, set[str]]:
        return self._board(key, board_id)

    def _board(self, key: dict, board_id: str) -> tuple[uuid.UUID, str, set[str]]:
        """Board of the bound workspace: ID, name, image IDs. Boards of other workspaces and unknown
        ones: not found."""
        try:
            bid = uuid.UUID(str(board_id))
        except ValueError:
            raise Denied("not_found", f"Board {shown_id(board_id)} not found") from None
        with self.sessionmaker() as db:
            board = db.get(Board, bid)
            if board is None or board.workspace_id != key["workspace_id"]:
                raise Denied("not_found", f"Board {shown_id(board_id)} not found")
            images = set(
                db.scalars(select(BoardImage.image_id).where(BoardImage.board_id == bid)).all()
            )
            return bid, board.name, images

    def language(self, key: dict) -> Language:
        """The language of the account of the key (whoever created the access key or connected the
        client): the server names the first tab of a board in it (manypens.draw.tabs.first_name).
        English without such an account. Thread pool."""
        with self.sessionmaker() as db:
            row = db.get(ApiKey, key["id"])
            account = db.get(Account, row.created_by) if row and row.created_by else None
            return language_or_default(account.language if account else None)

    def presence(self, key: dict, board, focus) -> None:
        """The agent of the key (or the agent the key acts as) appears in the board, with its
        pointer at `focus` (None: where it was)."""
        pointer = {"x": focus[0], "y": focus[1]} if focus else None
        agent = key.get("agent")
        if agent is None:
            self.hub.agent_active(board[0], str(key["id"]), key["name"], pointer)
        else:  # a key acting as an agent shows the agent
            self.hub.agent_active(
                board[0],
                str(key["id"]),
                agent["name"],
                pointer,
                str(agent["id"]),
                via=key["name"],
                color=agent.get("color", ""),
            )

    def link(self, board_id: uuid.UUID | str, tab_id: str | None = None) -> str | None:
        """The address of the page of a board in the browser, for the answers of the board tools;
        None if no base URL is configured. It comes from the configuration alone, never from the
        request: its Host, Origin, and forwarded headers are whatever the client sends, and a link
        built from them could lead the person elsewhere. The address of host and port that stands in
        for a missing base URL is a guess and gives no link either."""
        settings = self.app.state.settings
        return board_url(settings.base_url, board_id, tab_id) if settings.base_url_given else None

    # --- Tools ------------------------------------------------------------------------------------

    async def list_boards(self, ctx: Context, folder: str | None = None) -> CallToolResult:
        async def work(key, _):
            def query() -> tuple[list[dict], list[dict], dict | None]:
                with self.sessionmaker() as db:
                    workspace = key["workspace_id"]
                    found = folders.folders_of(db, workspace)
                    by_id = {f.id: f for f in found}
                    chosen = None if folder is None else _chosen_folder(found, folder)
                    query = select(Board).where(Board.workspace_id == workspace)
                    if chosen is not None:
                        query = query.where(
                            Board.folder_id.is_(None)
                            if chosen["id"] is None
                            else Board.folder_id == uuid.UUID(chosen["id"])
                        )
                    rows = db.scalars(query.order_by(Board.name, Board.created_at)).all()
                    counts = folders.board_counts(db, workspace)
                    listed = [
                        {
                            "id": str(b.id),
                            "name": b.name,
                            "updatedAt": b.updated_at.isoformat(),
                            "folder": folders.folder_ref(by_id.get(b.folder_id)),
                        }
                        for b in rows
                    ]
                    all_folders = [
                        {"id": str(f.id), "name": f.name, "boards": counts.get(f.id, 0)}
                        for f in found
                    ]
                    return listed, all_folders, chosen

            boards, all_folders, chosen = await run_in_threadpool(query)
            for b in boards:
                b.update(_url(self.link(b["id"])))
            lines = [
                f"- {b['name']} (id {b['id']}, changed {b['updatedAt']}"
                + (f", folder {b['folder']['name']}" if b["folder"] and chosen is None else "")
                + ")"
                + (f": {b['url']}" if "url" in b else "")
                for b in boards
            ] or ["(no boards)"]
            if chosen is None:
                where = "in the workspace"
            elif chosen["id"] is None:
                where = "in no folder"
            else:
                where = f'in the folder "{chosen["name"]}"'
            text = f"{counted(len(boards), 'board')} {where}:\n" + "\n".join(lines)
            if all_folders and chosen is None:
                text += "\nFolders: " + ", ".join(
                    f"{f['name']} ({counted(f['boards'], 'board')})" for f in all_folders
                )
            if any("url" not in b for b in boards):
                text += "\n" + NO_LINKS
            structured: dict[str, Any] = {"boards": boards, "folders": all_folders}
            if chosen is not None:
                structured["folder"] = chosen if chosen["id"] is not None else None
            return tool_result(text, structured), []

        return await self.run(ctx, "draw_list_boards", Action.VIEW, None, work)

    async def get_guide(self, ctx: Context) -> CallToolResult:
        """The drawing guide, the same text as the prompt draw_guide. Like every call in the frame:
        the key is checked and the call recorded; no target, no quota."""

        async def work(_key, _):
            return CallToolResult(content=[TextContent(type="text", text=guide.guide())]), []

        return await self.run(ctx, guide.TOOL, Action.VIEW, None, work)

    async def read_board(
        self, ctx: Context, board_id: str, tab_id: str | None = None
    ) -> CallToolResult:
        async def work(key, board):
            # In the event loop only the state of the board (Hub.snapshot), taken when the job's
            # turn has come; reading, checking, and the JSON of the elements in a worker process
            try:
                status, read = await mcp_jobs.read(
                    key["parties"],
                    mcp_jobs.read_job,
                    board[1],
                    tab_id,
                    snapshot=lambda: self.hub.snapshot(board[0]),
                )
            except mcp_jobs.Busy as exc:
                raise Denied("rate_limited", str(exc)) from None
            except mcp_jobs.TimedOut:
                raise Denied(
                    "error",
                    f"Reading the board took longer than {mcp_jobs.JOB_TIMEOUT_S:g} s and was "
                    "stopped; nothing changed. Try again later.",
                ) from None
            if status != "ok":
                raise Denied("not_found", NO_TAB)
            board_tabs, tab, elements, text, board_json = read
            language = await run_in_threadpool(self.language, key)
            board_tabs = tabs.localized(board_tabs, language)
            tab = tabs.find(board_tabs, tab.id)
            doc = {"format": file_format(elements), "name": board[1], "elements": elements}
            shown: dict[str, list[str]] = {}  # per image the image elements that show it
            for e in elements:
                if e["type"] == "image":
                    shown.setdefault(e["imageId"], []).append(e["id"])
            images = await run_in_threadpool(self._image_refs, board[0], shown)
            self.presence(key, board, None)
            url = self.link(board[0], tab_id and tab.id)
            listed = [t.json() for t in board_tabs]
            structured = {
                "board": doc,
                "tab": tab.json(),
                "tabs": listed,
                "images": images,
                "summary": text,
            } | _url(url)
            where = _where("the board", board[1], url)
            return tool_result(
                f"{text}\n\n{tabs_line(board_tabs, tab)}\n{where}\n\n"
                f"{'Board' if len(board_tabs) == 1 else 'Tab'} as {doc['format']}:\n{board_json}",
                structured,
            ), []

        return await self.run(ctx, "draw_read_board", Action.VIEW, board_id, work)

    def _image_refs(self, board_id: uuid.UUID, shown: dict[str, list[str]]) -> dict:
        """The images the elements of the board show and that belong to the board (uploaded to it or
        copied into it): type, size, and the image elements that show each. Nothing about an image
        of another board, even if an element names its ID. An agent sees an image by rendering its
        element (draw_render_png with element_ids); the address of an image in the web client needs
        a browser session and would be no use to it."""
        if not shown:
            return {}
        with self.sessionmaker() as db:
            rows = db.scalars(
                select(Image)
                .join(BoardImage, BoardImage.image_id == Image.id)
                .where(BoardImage.board_id == board_id, Image.id.in_(shown))
            ).all()
            return {
                i.id: {
                    "mimeType": i.mime_type,
                    "width": i.width,
                    "height": i.height,
                    "elementIds": shown[i.id],
                }
                for i in rows
            }

    def _mode_on(self, key: dict, board_id: uuid.UUID) -> bool:
        with self.sessionmaker() as db:
            return suggestions.mode_on(db, key["workspace_id"], board_id)

    async def _change(self, key: dict, board, tool: str, note: str | None, fn, direct=False):
        """Make the change `fn(doc)` of elements on the board, or, where the suggestion mode is on
        for it, store it as a suggestion instead (manypens.draw.suggestions): checked the same way
        on a copy of the board, which stays as it is. Result: the result of `fn` and the
        suggestion (a dict: id, status, counts), None for a change that was made, or {} for one
        that would change nothing (nothing is stored then). `direct`: always made (a board the
        call created itself has no content to protect)."""
        if direct or not await run_in_threadpool(self._mode_on, key, board[0]):
            return await self.hub.change(board[0], fn, self.storing), None
        state = await self.hub.snapshot(board[0])
        result, changes = await run_in_threadpool(suggestions.compute, state, fn)
        if not changes:
            return result, {}

        limits = await run_in_threadpool(suggestions.limits_of, self.app, key)

        def keep() -> dict:
            with self.sessionmaker() as db, db.begin():
                try:
                    row = suggestions.store(db, key, board[0], tool, note, changes, limits)
                except suggestions.TooMany as exc:
                    raise Denied("denied", exc.message) from None
                return {
                    "id": str(row.id),
                    "status": row.status,
                    "counts": suggestions.counts(changes),
                    "ref": suggestions.event_ref(row),
                    "workspace_id": str(row.workspace_id),
                }

        made = await run_in_threadpool(keep)
        self.hub.suggestions_changed(board[0])
        self.app.state.events.emitter("draw").emit(
            SUGGESTION_CREATED,
            actor=self._actor(key),
            workspace_id=made.pop("workspace_id"),
            board=events.ref(board[0], board[1]),
            suggestion=made.pop("ref"),
        )
        self.remark(f"suggestion {made['id']}")
        return result, made

    async def _edit(
        self,
        ctx,
        tool: str,
        board_id: str,
        fn,
        elements: list | None = None,
        linked: bool = False,
        tab_id: str | None = None,
        note: str | None = None,
    ) -> CallToolResult:
        """A change of elements as one call; `linked`: the answer names the address of the board
        (after creating and changing, where the person may want to look; not after deleting).
        Where the suggestion mode is on, the change becomes a suggestion (`_change`)."""

        async def work(key, board):
            if elements is not None:
                _within_call(elements)
            res: agent_edits.Result
            res, suggested = await self._change(
                key, board, tool, note, lambda doc: fn(doc, board[2])
            )
            self.presence(key, board, res.focus)
            data: dict[str, Any] = {"ids": res.ids, "applied": suggested is None}
            if res.refs:
                data["refs"] = res.refs
            if res.details:
                data["elements"] = res.details
            if res.hints:
                data["hints"] = res.hints
            verb = {
                "draw_create_elements": "created",
                "draw_update_elements": "changed",
                "draw_delete_elements": "deleted",
            }[tool]
            if suggested is None:
                text = f"{counted(len(res.ids), 'element')} {verb}: " + ", ".join(res.ids)
            else:
                data["suggestion"] = suggested or None
                text = _suggested(suggested, f"{counted(len(res.ids), 'element')} to be {verb}")
                text += ": " + ", ".join(res.ids)
            if res.refs:
                text += "\nReferences: " + ", ".join(f"{k} → {v}" for k, v in res.refs.items())
            if res.details:
                names = {v: k for k, v in res.refs.items()}
                text += ("\nStored:\n" if suggested is None else "\nSuggested:\n") + "\n".join(
                    _describe(d, names.get(d["id"])) for d in res.details
                )
            if res.hints:
                text += "\nHints:\n" + "\n".join(f"- {h}" for h in res.hints)
            if linked:
                url = self.link(board[0], tab_id)
                data |= _url(url)
                text += "\n" + _where("the board", board[1], url)
            if suggested:
                text += "\n" + SUGGESTION_NOTE
            return tool_result(text, data), res.ids

        return await self.run(ctx, tool, Action.EDIT_CONTENT, board_id, work)

    async def create_elements(
        self,
        ctx: Context,
        board_id: str,
        elements: list[dict[str, Any]],
        tab_id: str | None = None,
        note: str | None = None,
    ) -> CallToolResult:
        return await self._edit(
            ctx,
            "draw_create_elements",
            board_id,
            lambda doc, images: agent_edits.create(doc, elements, images, tab_id),
            elements,
            linked=True,
            tab_id=tab_id,
            note=note,
        )

    async def update_elements(
        self,
        ctx: Context,
        board_id: str,
        elements: list[dict[str, Any]],
        tab_id: str | None = None,
        note: str | None = None,
    ) -> CallToolResult:
        return await self._edit(
            ctx,
            "draw_update_elements",
            board_id,
            lambda doc, images: agent_edits.update(doc, elements, images, tab_id),
            elements,
            linked=True,
            tab_id=tab_id,
            note=note,
        )

    async def delete_elements(
        self,
        ctx: Context,
        board_id: str,
        ids: list[str],
        tab_id: str | None = None,
        note: str | None = None,
    ) -> CallToolResult:
        return await self._edit(
            ctx,
            "draw_delete_elements",
            board_id,
            lambda doc, images: agent_edits.delete(doc, ids, tab_id),
            note=note,
        )

    # --- Suggestions ------------------------------------------------------------------------------

    def _own(self, key: dict):
        """The suggestions of the caller: those of the agent it acts as, or of its key when it acts
        as none."""
        agent = key.get("agent")
        if agent is not None:
            return Suggestion.agent_id == agent["id"]
        return (Suggestion.key_id == key["id"]) & Suggestion.agent_id.is_(None)

    async def list_suggestions(
        self, ctx: Context, board_id: str | None, status: str
    ) -> CallToolResult:
        async def work(key, board):
            def query() -> list[tuple[Suggestion, str]]:
                with self.sessionmaker() as db:
                    q = (
                        select(Suggestion, Board.name)
                        .join(Board, Board.id == Suggestion.board_id)
                        .where(Suggestion.workspace_id == key["workspace_id"], self._own(key))
                    )
                    if board is not None:
                        q = q.where(Suggestion.board_id == board[0])
                    if status != "all":
                        q = q.where(Suggestion.status == status)
                    rows = db.execute(
                        q.order_by(Suggestion.created_at.desc(), Suggestion.id).limit(
                            LISTED_SUGGESTIONS
                        )
                    ).all()
                    db.expunge_all()
                    return [(r[0], r[1]) for r in rows]

            rows = await run_in_threadpool(query)
            stale: dict[uuid.UUID, list[str]] = {}
            for board_of in {r.board_id for r, _ in rows if r.status == suggestions.OPEN}:
                states, tab_ids = await self.hub.read(
                    board_of, lambda doc: (suggestions.states(doc), suggestions.tab_ids(doc))
                )
                for r, _ in rows:
                    if r.board_id == board_of and r.status == suggestions.OPEN:
                        stale[r.id] = suggestions.stale_ids(states, r.changes, tab_ids)
            listed = []
            for r, name in rows:
                item = suggestions.suggestion_json(r, with_changes=False)
                item["board"] = {"id": str(r.board_id), "name": name}
                item["ids"] = [c["id"] for c in r.changes]
                if r.status == suggestions.OPEN:
                    item["stale"] = bool(stale.get(r.id))
                listed.append(item)
            if not listed:
                text = "No suggestions of yours" + (" on this board." if board else ".")
            else:
                lines = []
                for item in listed:
                    c = item["counts"]
                    mark = (
                        " (stale: the board changed since; it can only be rejected)"
                        if item.get("stale")
                        else ""
                    )
                    lines.append(
                        f'- {item["id"]} on "{item["board"]["name"]}": {item["status"]}{mark}, '
                        f"{c['create']} to create, {c['update']} to change, {c['delete']} to "
                        f"delete, made {item['createdAt']}"
                        + (f", note: {item['note']}" if item["note"] else "")
                    )
                text = f"{counted(len(listed), 'suggestion')}, newest first:\n" + "\n".join(lines)
            return tool_result(text, {"suggestions": listed}), [i["id"] for i in listed]

        return await self.run(ctx, "draw_list_suggestions", Action.VIEW, board_id, work)

    async def withdraw_suggestion(self, ctx: Context, suggestion_id: str) -> CallToolResult:
        async def work(key, _):
            try:
                sid = uuid.UUID(str(suggestion_id))
            except ValueError:
                missing = f"Suggestion {shown_id(suggestion_id)} not found"
                raise Denied("not_found", missing) from None

            def withdraw() -> tuple[dict, dict, str, uuid.UUID]:
                with self.sessionmaker() as db, db.begin():
                    row = db.scalars(
                        select(Suggestion)
                        .where(
                            Suggestion.id == sid,
                            Suggestion.workspace_id == key["workspace_id"],
                            self._own(key),
                        )
                        .with_for_update()
                    ).first()
                    if row is None:
                        raise Denied("not_found", f"Suggestion {shown_id(suggestion_id)} not found")
                    if row.status != suggestions.OPEN:
                        raise Denied(
                            "invalid",
                            f"Suggestion {sid} is {row.status} already; only an open "
                            "suggestion can be withdrawn.",
                        )
                    row.status = suggestions.WITHDRAWN
                    row.decided_at = utcnow()
                    board = db.get(Board, row.board_id)
                    db.flush()
                    return (
                        suggestions.suggestion_json(row, with_changes=False),
                        suggestions.event_ref(row),
                        board.name if board else "",
                        row.board_id,
                    )

            item, ref, board_name, board_id = await run_in_threadpool(withdraw)
            self.hub.suggestions_changed(board_id)
            self.app.state.events.emitter("draw").emit(
                SUGGESTION_WITHDRAWN,
                actor=self._actor(key),
                workspace_id=str(key["workspace_id"]),
                board=events.ref(board_id, board_name),
                suggestion=ref,
            )
            text = f'Suggestion {item["id"]} on "{board_name}" withdrawn; the board is unchanged.'
            return (
                tool_result(text, {"suggestion": item}),
                [item["id"]],
                (board_id, board_name),
            )

        return await self.run(ctx, "draw_withdraw_suggestion", Action.EDIT_CONTENT, None, work)

    async def render_png(
        self,
        ctx: Context,
        board_id: str,
        area: dict[str, float] | None,
        element_ids: list[str] | None,
        scale: float,
        tab_id: str | None = None,
    ) -> CallToolResult:
        async def work(key, board):
            # As for reading: in the event loop only the state of the board, taken when the read
            # job's turn has come; the PNG job uses the same state
            taken: list[list[bytes]] = []

            async def snapshot() -> list[bytes]:
                taken.append(await self.hub.snapshot(board[0]))
                return taken[0]

            try:
                wanted = await mcp_jobs.read(
                    key["parties"], mcp_jobs.image_ids_job, snapshot=snapshot
                )
                state = taken[0]
                files = await run_in_threadpool(self._image_files, board[0], wanted)
                status, result = await mcp_jobs.render(
                    key["parties"],
                    mcp_jobs.render_job,
                    state,
                    files,
                    area,
                    element_ids,
                    scale,
                    tab_id,
                )
            except mcp_jobs.Busy as exc:
                raise Denied("rate_limited", str(exc)) from None
            except mcp_jobs.TimedOut:
                raise Denied(
                    "error",
                    f"The PNG took longer than {mcp_jobs.JOB_TIMEOUT_S:g} s and was stopped. "
                    "Render a smaller area or use a lower scale.",
                ) from None
            if status == "missing":
                raise Denied("not_found", NO_TAB)
            if status != "ok":
                raise Denied("invalid", result)
            png, info = result
            self.presence(key, board, None)
            content = [
                ImageContent(type="image", data=png, mime_type="image/png"),
                TextContent(type="text", text=info["text"]),
            ]
            return CallToolResult(content=content), list(element_ids or [])

        return await self.run(ctx, "draw_render_png", Action.VIEW, board_id, work)

    # --- Boards and images ------------------------------------------------------------------------

    def _actor(self, key: dict) -> dict:
        return events.actor(ACTOR_KEY, key["id"], key["name"])

    def _quota(self, name: str, built_in: int, key: dict) -> Limit:
        """A limit of the quota policy for the workspace of the key (an access key is no account:
        none)."""
        return self.app.state.quotas.limit(name, built_in, workspace_id=key["workspace_id"])

    def request_bytes(self, key: dict) -> int:
        """Room for draw_upload_image with an image up to the image quota of the workspace of the
        key: its base64 text, a quarter of that for what a client may add to it (line breaks,
        characters escaped in the JSON, the data: prefix), and 64 KiB for the rest of the request.
        An image a little above the quota still reaches the tool, which answers with its limit. The
        elements of draw_create_elements and draw_update_elements keep their own limit
        (ELEMENTS_BYTES), which the tool checks and names in its error.

        Only a key that may upload gets this room: a key without the right to change content
        (viewer) keeps the limit of every request (REQUEST_BYTES), and the quota policy is not asked
        for it."""
        if not allowed(key["role"], Action.EDIT_CONTENT):
            return REQUEST_BYTES
        encoded = 4 * math.ceil(self._quota(images.QUOTA, images.MAX_BYTES, key).value / 3)
        return encoded + encoded // 4 + 64 * 1024

    def _boards_limit(self, key: dict) -> Limit:
        """The quota draw.boards for the workspace of the key (an access key is no account:
        none)."""
        return boards.boards_limit(self.app, key["workspace_id"], None)

    @staticmethod
    def _too_many_boards(limit: Limit) -> Denied:
        return Denied(
            "invalid",
            limit.message
            or (
                f"The workspace has {counted(limit.value, 'board')}, the most it may have; no "
                "board was created. Nothing changed."
            ),
        )

    def _make_room(self, db: DbSession, key: dict, limit: Limit) -> None:
        """In the transaction that creates the board: room for one more under the lock of the
        workspace (boards.make_room), a clear tool error otherwise."""
        try:
            boards.make_room(db, key["workspace_id"], limit)
        except boards.TooManyBoards as exc:
            raise self._too_many_boards(exc.limit) from None

    async def create_board(self, ctx: Context, name: str) -> CallToolResult:
        async def work(key, _):
            clean = _board_name(name)

            def create() -> Board:
                limit = self._boards_limit(key)
                with self.sessionmaker() as db:
                    board = Board(workspace_id=key["workspace_id"], name=clean, created_by=None)
                    self._make_room(db, key, limit)
                    db.add(board)
                    db.commit()
                    db.refresh(board)
                    db.expunge(board)
                boards.created(self.app, self._actor(key), board)
                return board

            board = await run_in_threadpool(create)
            url = self.link(board.id)
            text = (
                f'Board "{board.name}" created (id {board.id}). It is empty; add elements with '
                f"draw_create_elements. {_where('the board', board.name, url)}"
            )
            structured = {"id": str(board.id), "name": board.name} | _url(url)
            return tool_result(text, structured), [str(board.id)], (board.id, board.name)

        return await self.run(ctx, "draw_create_board", Action.EDIT_CONTENT, None, work)

    async def rename_board(self, ctx: Context, board_id: str, name: str) -> CallToolResult:
        async def work(key, board):
            # The rule of names is checked here, outside the transaction; whether the name passes as
            # the current one is decided under the lock of the board (see rename)
            given = name.strip() if isinstance(name, str) else None
            try:
                clean, refusal = _board_name(name), None
            except Denied as exc:
                clean, refusal = given or "", exc

            def rename() -> str | None:
                """The name before, if it changed (renaming to the same name changes nothing). The
                current name, as it is stored when the board is locked, passes even if the rule of
                names became stricter after it was given; every other name has to follow the
                rule."""
                with self.sessionmaker() as db:
                    row = db.get(Board, board[0], with_for_update=True)
                    if row is None or row.workspace_id != key["workspace_id"]:  # deleted meanwhile
                        raise Denied("not_found", f"Board {shown_id(board_id)} not found")
                    before = row.name
                    if before == given:
                        return None
                    if refusal is not None:
                        raise refusal
                    if before == clean:
                        return None
                    self.storing()
                    row.name = clean
                    row.updated_at = utcnow()
                    db.commit()
                    db.refresh(row)
                    db.expunge(row)
                boards.renamed(self.app, self._actor(key), row, before)
                return before

            before = await run_in_threadpool(rename)
            if before is None:
                text = f'Board {board[0]} is already named "{clean}"; nothing changed.'
            else:
                text = f'Board {board[0]} renamed from "{before}" to "{clean}".'
            url = self.link(board[0])
            text += " " + _where("the board", clean, url)
            structured = {"id": str(board[0]), "name": clean, "changed": before is not None} | _url(
                url
            )
            return tool_result(text, structured), [], (board[0], clean)

        return await self.run(ctx, "draw_rename_board", Action.EDIT_CONTENT, board_id, work)

    async def copy_board(self, ctx: Context, board_id: str, name: str) -> CallToolResult:
        async def work(key, board):
            clean = _board_name(name)
            try:
                copied = await copying.copy_board(
                    self.app,
                    source=board[0],
                    source_images=board[2],
                    workspace_id=key["workspace_id"],
                    name=clean,
                    parties=key["parties"],
                    actor=self._actor(key),
                    account_id=None,
                    storing=self.storing,
                )
            except boards.TooManyBoards as exc:
                raise self._too_many_boards(exc.limit) from None
            except copying.TooLargeToCopy as exc:
                what = "without its images" if exc.what == "document" else "with its images"
                raise Denied(
                    "invalid",
                    exc.limit.message
                    or (
                        f"The board is too large to copy: as a file {what} it takes "
                        f"{_mb(exc.size)}, at most {_mb(exc.limit.value)} are allowed (as for an "
                        "import). Nothing changed."
                    ),
                ) from None
            except mcp_jobs.Busy as exc:
                raise Denied("rate_limited", str(exc)) from None
            except mcp_jobs.TimedOut:
                raise Denied(
                    "error",
                    f"Copying the board took longer than {mcp_jobs.JOB_TIMEOUT_S:g} s and was "
                    "stopped; nothing changed. Try again later.",
                ) from None
            new = copied.board
            count = copied.elements
            text = (
                f'Board "{board[1]}" copied to the new board "{new.name}" (id {new.id}): '
                f"{counted(count, 'element')}, {counted(copied.images, 'image')}."
            )
            if copied.skipped:
                skipped = counted(copied.skipped, "invalid element was", "invalid elements were")
                text += f" {skipped} left out, as in an export."
            text += " The copy has new element ids; read it with draw_read_board."
            url = self.link(new.id)
            text += " " + _where("the copy", new.name, url)
            structured = {
                "id": str(new.id),
                "name": new.name,
                "source": {"id": str(board[0]), "name": board[1]},
                "elements": count,
                "images": copied.images,
                "skipped": copied.skipped,
            } | _url(url)
            return tool_result(text, structured), [str(new.id)]

        return await self.run(ctx, "draw_copy_board", Action.EDIT_CONTENT, board_id, work)

    async def move_board(self, ctx: Context, board_id: str, folder: str) -> CallToolResult:
        async def work(key, board):
            given = folder.strip() if isinstance(folder, str) else ""
            clean = _folder_name(given) if given else ""

            def store() -> tuple[dict | None, bool, bool, str]:
                """The folder the board is in now ({id, name}, None for none), whether it moved,
                whether the folder was created, and the name of the board."""
                workspace = key["workspace_id"]
                with self.sessionmaker() as db:
                    row = db.get(Board, board[0], with_for_update=True)
                    if row is None or row.workspace_id != workspace:  # deleted meanwhile
                        raise Denied("not_found", f"Board {shown_id(board_id)} not found")
                    target, made = None, False
                    if clean:
                        target = _folder_by_id(db, workspace, clean)
                        if target is None and _is_id(clean):
                            raise Denied(
                                "not_found",
                                f"The workspace has no folder with the id {clean}; give the name "
                                "of a folder to create one. Nothing changed.",
                            )
                        target = target or folders.named(db, workspace, clean)
                        if target is None:
                            self.storing()
                            try:
                                target = folders.add_folder(db, workspace, clean, None)
                                made = True
                            except folders.TooManyFolders:
                                raise Denied(
                                    "invalid",
                                    f"The workspace has {folders.MAX_FOLDERS} folders, the most it "
                                    "may have; no folder was created and the board was not moved. "
                                    "Nothing changed.",
                                ) from None
                            except folders.FolderExists as exc:  # created at the same moment
                                target = exc.folder
                        try:
                            target = folders.held(db, workspace, target.id)
                        except folders.FolderMissing:  # deleted meanwhile
                            raise Denied(
                                "not_found",
                                f'The folder "{clean}" was deleted just now; the board was not '
                                "moved. Nothing changed.",
                            ) from None
                    before = folders.move(db, row, target)
                    now = folders.folder_ref(target)
                    was = None if before is False else folders.folder_ref(before)
                    name, ref = row.name, events.ref(row.id, row.name)
                    if made or before is not False:
                        self.storing()
                        db.commit()
                actor = self._actor(key)
                if made:
                    folders.created_ref(self.app, actor, workspace, now)
                if before is not False:
                    folders.moved(self.app, actor, workspace, ref, now, was)
                return now, before is not False, made, name

            target, changed, made, name = await run_in_threadpool(store)
            where = "no folder" if target is None else f'the folder "{target["name"]}"'
            if not changed:
                text = f'Board "{name}" is in {where} already; nothing changed.'
            else:
                text = f'Board "{name}" moved into {where}'
                text += " (created now)." if made else "."
            url = self.link(board[0])
            text += " " + _where("the board", name, url)
            structured = {
                "id": str(board[0]),
                "name": name,
                "folder": None if target is None else {**target, "created": made},
                "changed": changed,
            } | _url(url)
            return tool_result(text, structured), [], (board[0], name)

        return await self.run(ctx, "draw_move_board", Action.EDIT_CONTENT, board_id, work)

    async def upload_image(
        self, ctx: Context, board_id: str, data: str, mime_type: str | None
    ) -> CallToolResult:
        async def work(key, board):
            declared, encoded = _declared_type(data, mime_type)
            limit = await run_in_threadpool(self._quota, images.QUOTA, images.MAX_BYTES, key)
            too_large = limit.message or (
                f"The image is larger than {_mb(limit.value)}, the most an image may "
                "have. Nothing changed."
            )
            if (
                len(encoded) > 4 * math.ceil(limit.value / 3) + 4
            ):  # longer than the base64 of the limit
                raise Denied("invalid", too_large)
            try:
                raw = base64.b64decode(encoded, validate=True)
            except (binascii.Error, ValueError):
                raise Denied("invalid", "data is not valid base64. Nothing changed.") from None
            if len(raw) > limit.value:
                raise Denied("invalid", too_large)
            try:
                content, mime, width, height = await images.reencode_limited(raw)
            except images.ImageTooLarge:
                raise Denied(
                    "invalid",
                    "The image stays too large for the board format even after it was "
                    "compressed again. Use a smaller image. Nothing changed.",
                ) from None
            except images.ImageInvalid:
                raise Denied(
                    "invalid",
                    "The data is not a PNG, JPEG, or WebP image, or it is damaged, or larger than "
                    f"{images.MAX_PIXELS // 1_000_000} million pixels or {limits().image_side} "
                    "pixels per side. Nothing changed.",
                ) from None
            if declared is not None and declared != mime:
                # Both are among the allowed types (_declared_type refuses any other): no value of
                # the call is quoted
                raise Denied(
                    "invalid",
                    f"The data is an image of the type {mime}, not {declared}. Nothing changed.",
                )

            def keep() -> str:
                image_id = hashlib.sha256(content).hexdigest()
                with self.sessionmaker() as db:
                    row = db.get(Board, board[0])
                    if row is None or row.workspace_id != key["workspace_id"]:  # deleted meanwhile
                        raise Denied("not_found", f"Board {shown_id(board_id)} not found")
                    self.storing()
                    images.add_to_board(db, board[0], image_id, mime, width, height, len(content))
                    self.app.state.images.save(images.file_name(image_id, mime), content)
                    db.commit()
                self.app.state.events.emitter("draw").emit(
                    IMAGE_UPLOADED,
                    actor=self._actor(key),
                    workspace_id=str(key["workspace_id"]),
                    board_id=str(board[0]),
                    image={
                        "id": image_id,
                        "mime_type": mime,
                        "size": len(content),
                        "width": width,
                        "height": height,
                    },
                )
                return image_id

            image_id = await run_in_threadpool(keep)
            text = (
                f"Image uploaded to the board: imageId {image_id}, {mime}, "
                # the multiplication sign of the text
                f"{width} × {height} px. Show it with "  # noqa: RUF001
                f'draw_create_elements: {{"type": "image", "imageId": "{image_id}", "x": …, '
                '"y": …, "width": '
                f'{width}, "height": {height}}} (scale width and height alike to keep its '
                "proportions)."
            )
            structured = {
                "imageId": image_id,
                "mimeType": mime,
                "width": width,
                "height": height,
                "size": len(content),
            }
            return tool_result(text, structured), [image_id]

        return await self.run(ctx, "draw_upload_image", Action.EDIT_CONTENT, board_id, work)

    # --- Diagrams from Mermaid --------------------------------------------------------------------

    async def create_mermaid(
        self,
        ctx: Context,
        mermaid: str,
        board_id: str | None,
        name: str | None,
        x: float | None,
        y: float | None,
        tab_id: str | None = None,
        note: str | None = None,
    ) -> CallToolResult:
        if (board_id is None) == (name is None):
            return await self.run(
                ctx, "draw_create_mermaid", Action.EDIT_CONTENT, None, _refuse(MERMAID_TARGET)
            )
        if name is not None and (x is not None or y is not None or tab_id is not None):
            return await self.run(
                ctx, "draw_create_mermaid", Action.EDIT_CONTENT, None, _refuse(MERMAID_PLACE)
            )
        if (x is None) != (y is None):
            return await self.run(
                ctx, "draw_create_mermaid", Action.EDIT_CONTENT, board_id, _refuse(MERMAID_XY)
            )

        async def work(key, board):
            clean = _board_name(name) if name is not None else None
            try:
                drawn = await mcp_jobs.read(key["parties"], mcp_jobs.mermaid_job, mermaid)
            except mcp_jobs.Busy as exc:
                raise Denied("rate_limited", str(exc)) from None
            except mcp_jobs.TimedOut:
                raise Denied(
                    "error",
                    f"Drawing the diagram took longer than {mcp_jobs.JOB_TIMEOUT_S:g} s and was "
                    "stopped; nothing changed. Draw it in smaller parts.",
                ) from None
            if "error" in drawn:
                where = f"line {drawn['error']['line']}: " if drawn["error"]["line"] else ""
                raise Denied(
                    "invalid",
                    f"The Mermaid diagram cannot be drawn, nothing changed: {where}"
                    f"{drawn['error']['reason']}.",
                )
            created_board = None
            if board is None:
                created_board = await run_in_threadpool(self._new_board, key, clean)
                board = (created_board.id, created_board.name, set())
            place: list[tuple[float, float]] = []

            def draw(doc, images):
                tab = agent_edits.chosen_tab(doc, tab_id)
                if x is not None and y is not None:
                    at = (x, y)
                else:
                    on_tab = [el for el in agent_edits.current(doc).values() if el["tab"] == tab.id]
                    at = diagram.free_place(on_tab)
                place.append(at)
                return agent_edits.create(doc, diagram.moved(drawn["specs"], *at), images, tab.id)

            res: agent_edits.Result
            res, suggested = await self._change(
                key,
                board,
                "draw_create_mermaid",
                note,
                lambda doc: draw(doc, board[2]),
                direct=created_board is not None,
            )
            self.presence(key, board, res.focus)
            at = place[-1]
            nodes = {k: res.refs.get(ref, ref) for k, ref in drawn["nodes"].items()}
            frames = {k: res.refs.get(ref, ref) for k, ref in drawn["frames"].items()}
            box = {"x": at[0], "y": at[1], "width": drawn["width"], "height": drawn["height"]}
            url = self.link(board[0], tab_id)
            data: dict[str, Any] = {
                "board": {
                    "id": str(board[0]),
                    "name": board[1],
                    "created": created_board is not None,
                },
                "ids": res.ids,
                "nodes": nodes,
                "edges": drawn["edges"],
                "box": box,
                "applied": suggested is None,
            }
            if suggested is not None:
                data["suggestion"] = suggested or None
            if frames:
                data["subgraphs"] = frames
            hints = drawn["hints"] + res.hints
            if hints:
                data["hints"] = hints
            data |= _url(url)
            made = "on the new board" if created_board is not None else "on the board"
            text = "" if suggested is None else _suggested(suggested, "a diagram") + "\n"
            drawn_or = "drawn" if suggested is None else "suggested"
            text += (
                f'Diagram {drawn_or} {made} "{board[1]}" (id {board[0]}): '
                f"{counted(len(nodes), 'node')}, {counted(drawn['edges'], 'arrow')}"
                + (f", {counted(len(frames), 'subgraph')}" if frames else "")
                + f", {counted(len(res.ids), 'element')} in all, in the area x {box['x']:g}, "
                f"y {box['y']:g}, {box['width']:g} x {box['height']:g}.\n"
                "Nodes (Mermaid id → element id): "
                + ", ".join(f"{k} → {v}" for k, v in nodes.items())
            )
            if frames:
                text += "\nSubgraphs (frames): " + ", ".join(
                    f"{k} → {v}" for k, v in frames.items()
                )
            if hints:
                text += "\nHints:\n" + "\n".join(f"- {h}" for h in hints)
            text += (
                "\nThe shapes and arrows are ordinary elements: change them with "
                "draw_update_elements. Look at the result with draw_render_png."
            )
            text += "\n" + _where("the board", board[1], url)
            if suggested:
                text += "\n" + SUGGESTION_NOTE
            if created_board is not None:
                return tool_result(text, data), res.ids, (board[0], board[1])
            return tool_result(text, data), res.ids

        return await self.run(ctx, "draw_create_mermaid", Action.EDIT_CONTENT, board_id, work)

    def _new_board(self, key: dict, name: str) -> Board:
        """A new empty board of the workspace of the key, within its limit of boards."""
        limit = self._boards_limit(key)
        with self.sessionmaker() as db:
            board = Board(workspace_id=key["workspace_id"], name=name, created_by=None)
            self._make_room(db, key, limit)
            self.storing()
            db.add(board)
            db.commit()
            db.refresh(board)
            db.expunge(board)
        boards.created(self.app, self._actor(key), board)
        return board

    def _image_files(self, board_id: uuid.UUID, wanted: set[str]) -> dict:
        """The images of the board for a PNG: per imageId its file (from the built-in store) or its
        content (from another image store, manypens.core.images) and its type; an image the store
        does not have is left out."""
        return images.board_image_files(self.sessionmaker, self.app.state.images, board_id, wanted)


# Without a configured base URL the answers name no address: the text says so, how the server gets
# links, and where a person finds a board.
SETTING = "MP_BASE_URL or base_url in manypens.toml"
NO_LINK = (
    "There is no link to {what}: the server has no base_url set ("
    + SETTING
    + " gives links). People find it "
    'by its name "{name}" in the list of boards of the workspace.'
)
NO_LINKS = (
    "There are no links to the boards: the server has no base_url set ("
    + SETTING
    + " gives links). People "
    "find a board by its name in the list of boards of the workspace."
)


MERMAID_TARGET = (
    "Give either board_id (draw into an existing board) or name (draw on a new board), not both "
    "and not neither. Nothing changed."
)
MERMAID_PLACE = (
    "x and y place the diagram on an existing board (board_id), and so does tab_id; a new board "
    "starts at 0, 0 on its only tab. Nothing changed."
)
MERMAID_XY = (
    "Give x and y together, or neither (then the diagram goes below what is on the board). "
    "Nothing changed."
)


# The suggestions draw_list_suggestions lists at most, newest first
LISTED_SUGGESTIONS = 100


def _suggested(suggested: dict, what: str) -> str:
    """The first line of the answer to a change that became a suggestion (or would change
    nothing)."""
    if not suggested:
        return (
            f"The suggestion mode is on for this board, and {what} would change nothing on it: no "
            "suggestion stored"
        )
    c = suggested["counts"]
    return (
        f"Suggestion {suggested['id']} stored, not applied (the suggestion mode is on for this "
        "board; a person accepts or rejects it in the editor; elements on the board: "
        f"{c['create']} created, {c['update']} changed, {c['delete']} deleted): {what}"
    )


# The end of the answer to a change that became a suggestion
SUGGESTION_NOTE = (
    "The elements of a suggestion are not on the board until it is accepted, so later calls "
    "cannot refer to them: suggest what belongs together in one call. draw_list_suggestions lists "
    "your suggestions, draw_withdraw_suggestion withdraws one."
)


def _note(note: str | None) -> str | None:
    """The note of a suggestion as one line without surrounding spaces; None for an empty one."""
    if note is None:
        return None
    return " ".join(note.split()) or None


def _refuse(message: str):
    """The work of a call refused for its arguments, in the frame of the tools (checked key and
    role, recorded)."""

    async def work(_key, _board):
        raise Denied("invalid", message)

    return work


def _where(what: str, name: str, url: str | None) -> str:
    """One sentence for the text of an answer: where a person opens the board (`what`: "the board",
    "the copy")."""
    if url is None:
        return NO_LINK.format(what=what, name=name)
    return f"{what.capitalize()} in the browser: {url}"


def _url(url: str | None) -> dict[str, str]:
    """The field url of a structured answer: only with an address, never null or empty."""
    return {} if url is None else {"url": url}


def _chosen_folder(found: list[Folder], wanted: str) -> dict:
    """The folder that the argument folder of draw_list_boards names, by its ID or its name
    (regardless of case): {id, name}; {id: None, name: None} for "" (the boards in no folder).
    Unknown: not found."""
    wanted = wanted.strip()
    if not wanted:
        return {"id": None, "name": None}
    for f in found:
        if str(f.id) == wanted.lower():
            return {"id": str(f.id), "name": f.name}
    for f in found:
        if f.name.casefold() == wanted.casefold():
            return {"id": str(f.id), "name": f.name}
    names = ", ".join(f'"{f.name}"' for f in found) or "none"
    raise Denied(
        "not_found",
        f'The workspace has no folder "{wanted}" (its folders: {names}). Give "" for the boards '
        "in no folder.",
    )


def _is_id(given: str) -> bool:
    """Whether `given` is written as an ID (a UUID) rather than as a name."""
    try:
        uuid.UUID(given)
    except ValueError:
        return False
    return True


def _folder_by_id(db: DbSession, workspace_id: uuid.UUID, given: str) -> Folder | None:
    """The folder of the workspace whose ID is `given`, if `given` is one."""
    try:
        folder_id = uuid.UUID(given)
    except ValueError:
        return None
    found = db.get(Folder, folder_id)
    return found if found is not None and found.workspace_id == workspace_id else None


def _folder_name(name: str) -> str:
    """The name of a folder by the rules of board names (_board_name), with the refusal in words
    about a folder."""
    try:
        return _board_name(name)
    except Denied as exc:
        raise Denied(exc.result, exc.message.replace("a board", "a folder")) from None


def _board_name(name: str) -> str:
    """The name of a board by the rules of the web interface
    (manypens.core.workspaces.checked_name): without leading and trailing spaces, 1 to NAME_MAX
    characters, no control characters (including the line and paragraph separators and the controls
    that embed, override, or isolate a direction of the text)."""
    try:
        return checked_name(name if isinstance(name, str) else "")
    except HTTPException as exc:
        if getattr(exc, "detail", None) == {"code": "name_control_characters"}:
            raise Denied(
                "invalid",
                "The name of a board is one line of text without control characters (such as line "
                "breaks, tabs, NUL, or controls that change the direction of the text). Nothing "
                "changed.",
            ) from None
        raise Denied(
            "invalid",
            f"The name of a board has 1 to {NAME_MAX} characters (without leading and trailing "
            "spaces). Nothing changed.",
        ) from None


# The most element data one call of draw_create_elements or draw_update_elements takes, as compact
# JSON: the 4 MiB the MCP endpoint accepts at least for a request. The endpoint takes larger
# requests for images (BoardTools.request_bytes); elements stay within this, so that one call holds
# a board for a bounded time (a stroke of 20,000 freehand points takes about 10 s to store).
ELEMENTS_BYTES = REQUEST_BYTES


def _within_call(elements: list) -> None:
    size = len(json.dumps(elements, separators=(",", ":"), ensure_ascii=False).encode())
    if size > ELEMENTS_BYTES:
        raise Denied(
            "invalid",
            f"The elements of one call are at most {ELEMENTS_BYTES:,} bytes "
            f"({ELEMENTS_BYTES / 2**20:g} MiB) as JSON, these have {size:,}. Nothing changed. Send "
            "them in several calls.",
        )


def _mb(size: int) -> str:
    return f"{size / 1_000_000:g} MB"


def _range(limit) -> str:
    """A range of the format as the descriptions write it: the two limits with an en dash between
    them."""
    return f"{limit.min:g}–{limit.max:g}"  # noqa: RUF001 (the en dash of the text)


def _declared_type(data: str, mime_type: str | None) -> tuple[str | None, str]:
    """The type the caller names (mime_type, or the type of a data: URL) and the base64 text without
    the data: prefix and without white space. The content decides the type; a named type that
    differs from it is refused."""
    declared = mime_type or None
    if data.startswith("data:"):
        head, comma, data = data.partition(",")
        match = re.fullmatch(r"data:([a-z/+.-]+);base64", head.strip().lower())
        if not comma or match is None:
            raise Denied(
                "invalid",
                "data is a data: URL without base64 content; give the base64 text alone or "
                "data:<type>;base64,<base64>. Nothing changed.",
            )
        if declared is not None and declared != match.group(1):
            raise Denied(
                "invalid", "mime_type and the type of the data: URL differ. Nothing changed."
            )
        declared = match.group(1)
    if declared is not None and declared not in images.EXTENSIONS:
        # The type given is not quoted (only its kind): the message is stored in the action log, and
        # a value given in the wrong place may be a secret
        raise Denied(
            "invalid",
            f"The type of the image is not allowed (got {kind_of(declared)}): an image is "
            "image/png, image/jpeg, or image/webp. Nothing changed.",
        )
    return declared, "".join(data.split())


def _describe(d: dict, ref: str | None) -> str:
    """One line per element: type, stored position and size, changed fields."""
    head = f"- {d['id']}" + (f" ({ref})" if ref else "") + f": {d['type']}"
    if d.get("deleted"):
        return head + ", deleted (empty text)"
    # the multiplication sign of the text
    line = f"{head} at x {d['x']:g}, y {d['y']:g}, {d['width']:g} × {d['height']:g}"  # noqa: RUF001
    if "changed" in d:
        line += "; changed: " + (", ".join(d["changed"]) or "nothing")
    if d.get("followed"):
        line += " (bound arrow, follows the shape)"
    return line


# What the descriptions of the tools that answer with the address of a board say about it
# (BoardTools.link).
URL_FIELD = (
    "url is the address of the board in the browser, there only if the server has a base_url set "
    "(MP_BASE_URL). It opens the board for signed-in members of the workspace; it is not a read "
    "link for people without an account. Read links come from draw_create_read_link, where the "
    "workspace allows agents to manage them."
)
# What the descriptions of the tools that change elements say about the suggestion mode
SUGGEST_MODE = (
    "Where the suggestion mode is on for the board (a setting of the workspace or of the board), "
    "the change is not made but stored as a suggestion that a person accepts or rejects in the "
    "editor: the answer then has applied false and suggestion {id, status, counts}; otherwise "
    "applied is true. Give a short note to say what the change is for."
)
NoteArg = Annotated[
    str | None,
    Field(
        description="A short note for the person who decides on the change, if it becomes a "
        f"suggestion: at most {suggestions.NOTE_MAX} characters, one line.",
        max_length=suggestions.NOTE_MAX,
    ),
]
TELL_LINK = (
    "Tell the person the link (or the name of the board if there is no url) once at the end of a "
    "change, not after every call."
)

BoardId = Annotated[
    str, Field(description="ID of the board (a UUID, as returned by draw_list_boards).")
]
NO_TAB = "Tab not found in this board (draw_list_tabs lists its tabs)."


def tab_id_field(what: str) -> Any:
    """The optional argument tab_id of a tool that works on one tab of a board."""
    return Field(
        description=f"ID of the tab {what} (main or a UUID, as draw_list_tabs and draw_read_board "
        "return it). Without it: the first tab. A board has one or more tabs (pages); a board "
        "without tabs of its own has one, main.",
    )


def tabs_line(board_tabs: list, tab) -> str:
    """The tabs of a board in one line of text, the one shown named."""
    if len(board_tabs) == 1:
        return f'The board has one tab: "{tab.name}" (id {tab.id}).'
    listed = ", ".join(f'"{t.name}" (id {t.id})' for t in board_tabs)
    return f'Tab "{tab.name}" (id {tab.id}) of {len(board_tabs)} tabs: {listed}.'


BoardName = Annotated[
    str,
    Field(
        description=(
            f"Name of the board: 1 to {NAME_MAX} characters after leading and trailing spaces are "
            "removed (they are), one line without control characters. Names need not be unique."
        )
    ),
]

ElementList = Annotated[
    list[dict[str, Any]],
    Field(
        description=(
            "Elements in the manypens-board format, at least one. Required: type "
            "(rectangle, ellipse, diamond, line, "
            "arrow, freehand, text, image) and, depending on the type, x, y, width, height, "
            "or points, or text. points are "
            "relative to x, y: for line and arrow each point is [x, y], for freehand [x, y] or "
            "[x, y, pressure 0–1] "  # noqa: RUF001 (the en dash of the text)
            "(pressure 0.5 if left out). After storing, x, y of a line, arrow, or freehand "
            "element is the top left corner of its points (the response gives the stored "
            "position). An arrow with startBinding and endBinding needs no points and runs from "
            "shape to shape; with one binding it needs points. A text element is sized from its "
            "text unless width and height are given. Optional: id (a UUID or your own reference, "
            "valid only in this call), style {strokeColor '#rrggbb', fill {color '#rrggbb' or "
            "null, pattern solid|hachure|cross-hatch|dots} (drawn only for rectangle, ellipse, "
            "diamond; without effect for line and freehand), strokeWidth 1|2|4, strokeStyle "
            f"solid|dashed|dotted, opacity {_range(limits().opacity)} (applies to the whole "
            "element and blends with what lies beneath it; for strong colors use opacity 1 and a "
            f"lighter color)}}, fontSize {_range(limits().font_size)} for text (default "
            f"{agent_edits.TEXT_FONT_SIZE}), label (a string or {{text, fontSize, color}}) for "
            "shapes and arrows (drawn in its color '#rrggbb' if given, otherwise in "
            "strokeColor; in a rectangle, ellipse, or diamond it wraps at spaces to the inside of "
            "the shape, which keeps its size; on an arrow it sits centered on the line and "
            "covers its middle: label the arrow instead of adding a separate text, and leave at "
            "least 120 units between shapes for an arrow with a label, see draw_get_guide), "
            "startBinding/endBinding {elementId, anchor [0..1, 0..1]} for arrows, angle, z, "
            f"groupIds, seed. One call takes at most {ELEMENTS_BYTES:,} bytes "
            f"({ELEMENTS_BYTES / 2**20:g} MiB) of elements as JSON; send more in several calls."
        )
    ),
]
UpdateList = Annotated[
    list[dict[str, Any]],
    Field(
        description=(
            "Per element its id (the UUID; your own references are valid only while "
            "creating) and the fields to change, "
            'for example {"id": …, "x": 100, "label": "New", "style": {"strokeColor": '
            '"#e03131"}}. Fields not '
            "given keep their value; style is changed partially; type cannot be changed. "
            'label null or "" removes the '
            "label; a label is replaced as a whole (give its color again to keep it, "
            "color null for the stroke color); "
            f'text "" deletes a text element; fontSize {_range(limits().font_size)} '
            "changes the text size. x, y "
            "of a line, arrow, or "
            "freehand element is the top left corner of its points (as in draw_read_board). "
            "Bound arrows follow a moved "
            "shape; an arrow that is moved without its shape loses the binding. One call "
            "takes at most "
            f"{ELEMENTS_BYTES:,} bytes ({ELEMENTS_BYTES / 2**20:g} MiB) of elements as JSON."
        )
    ),
]


def build(app) -> MCPServer:
    """An MCP server with the board tools alone (the application puts its server together from every
    tool, manypens.core.registry)."""
    tools = BoardTools(app)
    tools.tool = "draw"
    server = new_server(app, tools, INSTRUCTIONS)
    add_tools(server, tools)
    add_prompts(server)
    return server


def register(app, server) -> BoardTools:
    """Add the board tools and the drawing guide (tool and prompt) to the MCP server of the
    application; the frame of the tools."""
    tools = BoardTools(app)
    add_tools(server, tools)
    add_prompts(server)
    return tools


def add_prompts(server) -> None:
    """The prompt draw_guide (manypens.draw.guide) on `server`: the guide for people, whose MCP
    client offers them the prompts of a server. Agents read the same text with the tool
    draw_get_guide (add_tools)."""

    @server.prompt(name=guide.NAME, title="Drawing guide", description=guide.DESCRIPTION)
    def draw_guide() -> str:
        return guide.guide()


def add_tools(server, tools: BoardTools) -> None:
    """The board tools on `server` (an MCP server, or the view of it a tool gets from the
    registry)."""
    read_only = ToolAnnotations(read_only_hint=True, destructive_hint=False)

    # First in the list: the tool an agent should call before it draws
    @server.tool(
        name=guide.TOOL,
        description=guide.TOOL_DESCRIPTION,
        annotations=ToolAnnotations(
            read_only_hint=True, destructive_hint=False, idempotent_hint=True
        ),
        structured_output=False,
    )
    async def get_guide(ctx: Context) -> CallToolResult:
        return await tools.get_guide(ctx)

    @server.tool(
        name="draw_list_boards",
        description="List the boards of the workspace the access key is bound to, or those of one "
        "folder (folder). Returns for every board its id, name, time of the last change "
        "(updatedAt, ISO 8601), its folder ({id, name}, or null for none), and address in the "
        "browser (url), sorted by name, and the folders of the workspace with their number of "
        "boards, as text and as structured content {boards: [{id, name, updatedAt, folder, url}], "
        "folders: [{id, name, boards}]}; with folder also folder, the folder listed (null for "
        "no folder). " + URL_FIELD + " Use an id as board_id of the other tools.",
        annotations=read_only,
        structured_output=False,
    )
    async def list_boards(
        ctx: Context,
        folder: Annotated[
            str | None,
            Field(
                description="Only the boards of this folder, by its name (regardless of case) or "
                'its id; "" for the boards in no folder. Without it: every board.'
            ),
        ] = None,
    ) -> CallToolResult:
        return await tools.list_boards(ctx, folder)

    @server.tool(
        name="draw_read_board",
        description="Read a board. Returns a short description as text (number of elements per "
        "type, texts of labeled shapes, text elements, and labeled arrows, arrow connections "
        "between shapes; truncated for large boards), followed by the complete tab read as "
        "manypens-board JSON (v1, or v2 once a label has a color). Structured content: "
        "{board: {format, name, elements}, tab: {id, name}, tabs: [{id, name}], images: {imageId: "
        "{mimeType, width, height, elementIds}}, summary, url}. A board has one or more tabs "
        "(pages); this reads one of them (tab_id, by default the first) and lists them all. "
        + URL_FIELD
        + " Images are given as references, not as data: to see one, render its image elements "
        "(elementIds) with draw_render_png and element_ids. Fails if the board does not exist in "
        "the workspace of the access key.",
        annotations=read_only,
        structured_output=False,
    )
    async def read_board(
        board_id: BoardId,
        ctx: Context,
        tab_id: Annotated[str | None, tab_id_field("to read")] = None,
    ) -> CallToolResult:
        return await tools.read_board(ctx, board_id, tab_id)

    @server.tool(
        name="draw_create_elements",
        description="Create elements on a board, as one change that everyone viewing the board "
        "sees at once. Returns the new ids in the order of the input, per element its type and "
        "stored position (x, "
        "y, width, height), hints about input that has no effect, and the address of the "
        "board. Structured "
        "content: {ids, elements, refs (your own reference → new id), hints, url}; refs and "
        "hints only if "
        "there are any. " + URL_FIELD + " " + TELL_LINK + " If one element "
        "is invalid, nothing is created and the error names the place, e.g. "
        "$.elements[0].points[0]. Needs "
        "an access key with the editor role. Before you draw for the first time, read the "
        "drawing guide "
        "with draw_get_guide: it shows how to lay out a clear diagram with these elements. The "
        "elements go on one tab of the board (tab_id, by default the first); arrows bind only to "
        "shapes on the same tab. " + SUGGEST_MODE,
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False),
        structured_output=False,
    )
    async def create_elements(
        board_id: BoardId,
        elements: ElementList,
        ctx: Context,
        tab_id: Annotated[str | None, tab_id_field("to draw on")] = None,
        note: NoteArg = None,
    ) -> CallToolResult:
        return await tools.create_elements(ctx, board_id, elements, tab_id, _note(note))

    @server.tool(
        name="draw_update_elements",
        description="Change existing elements (text, position, size, style, bindings), as one "
        "change. Returns per element its type, stored position, and the fields whose value "
        "changed, also for bound "
        'arrows that moved along (marked followed: true). A text element deleted by text "" '
        "comes back as "
        "{id, type, deleted: true}, without position. Structured content: {ids (in the order "
        "of the "
        "input), elements, hints (only if there are any), url}. "
        + URL_FIELD
        + " "
        + TELL_LINK
        + " If one entry is invalid or its id does not exist in the board, nothing is changed and "
        "the error names the place. Elements are found by their id on any tab; with tab_id only "
        "elements on that tab may be changed. Needs an access key with the editor role. "
        + SUGGEST_MODE,
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=True
        ),
        structured_output=False,
    )
    async def update_elements(
        board_id: BoardId,
        elements: UpdateList,
        ctx: Context,
        tab_id: Annotated[
            str | None,
            Field(
                description="ID of a tab: only elements on it may be changed. Without it: "
                "elements on any tab."
            ),
        ] = None,
        note: NoteArg = None,
    ) -> CallToolResult:
        return await tools.update_elements(ctx, board_id, elements, tab_id, _note(note))

    @server.tool(
        name="draw_delete_elements",
        description="Delete elements. Arrows bound to a deleted element stay but lose that "
        "binding. Returns the deleted ids, each once, as text and as structured content {ids}. If "
        "one id does not exist in the board, nothing is deleted. Elements are found by their id "
        "on any tab; with tab_id only elements on that tab may be deleted. Needs an access key "
        "with the editor role. " + SUGGEST_MODE,
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True),
        structured_output=False,
    )
    async def delete_elements(
        board_id: BoardId,
        ids: Annotated[
            list[str], Field(description="IDs (UUIDs) of the elements to delete, at least one.")
        ],
        ctx: Context,
        tab_id: Annotated[
            str | None,
            Field(
                description="ID of a tab: only elements on it may be deleted. Without it: "
                "elements on any tab."
            ),
        ] = None,
        note: NoteArg = None,
    ) -> CallToolResult:
        return await tools.delete_elements(ctx, board_id, ids, tab_id, _note(note))

    @server.tool(
        name="draw_create_mermaid",
        description="Draw a Mermaid flowchart as a diagram: ManyPens lays it out itself and "
        "creates ordinary, editable elements in one change. Prefer it over draw_create_elements "
        "for flowcharts, processes, and other graphs of steps and arrows: you compute no "
        f"positions. It reads the {mermaid.SYNTAX}: flowchart or graph with the direction TD, "
        "TB, BT, LR, or RL. Every node becomes a shape with its label: A[text] and A(text) a "
        "rectangle, A{text} a diamond, A((text)) an ellipse; every other shape, also "
        "A@{ shape: ... }, is drawn as the closest of these (a rectangle unless it is a decision "
        "or a circle). Every edge becomes an arrow bound at both ends with its label (A -->|yes| "
        "B or A -- yes --> B; dotted edges dashed, thick ones wider, --- without a head, ~~~ not "
        "drawn), every subgraph a dashed frame with its title around its nodes. Sizes and gaps "
        "follow the drawing guide. style, classDef, class, linkStyle, and click are accepted but "
        "not applied (named in hints); other diagram types (sequenceDiagram, classDiagram, ...) "
        "and invalid text are refused with the line and the reason, and nothing changes. Draw on "
        "a new board (name; counted against the limit of boards like draw_create_board) or into an "
        "existing one (board_id, on its tab tab_id, by default the first): at x, y (the top left "
        "of the diagram) or, without them, 120 below what is on the tab. Returns as text and as "
        "structured content {board {id, name, "
        "created}, ids, nodes (Mermaid id → element id), subgraphs (Mermaid id → frame id, if "
        "any), edges (number of arrows), box, hints, url}: box is {x, y, width, height}. "
        + URL_FIELD
        + " "
        + TELL_LINK
        + " Look at the result with draw_render_png and change it with draw_update_elements. "
        f"At most {mermaid.MAX_NODES} nodes and subgraphs and {mermaid.MAX_EDGES} edges; one "
        f"edge spans at most {mermaid.MAX_LENGTH} ranks, and the edges together pass at most "
        f"{diagram.MAX_BENDS:,} ranks. Needs an access key with the editor role. " + SUGGEST_MODE,
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=False
        ),
        structured_output=False,
    )
    async def create_mermaid(
        mermaid: Annotated[
            str,
            Field(
                description="The Mermaid text, starting with flowchart or graph and a direction, "
                'e.g. "flowchart LR\\n  A[Order] --> B{Paid?}\\n  B -->|yes| C[Ship]".',
            ),
        ],
        ctx: Context,
        board_id: Annotated[
            str | None,
            Field(
                description="ID of an existing board to draw into (a UUID, as returned by "
                "draw_list_boards). Not together with name."
            ),
        ] = None,
        name: Annotated[
            str | None,
            Field(
                description=f"Name of a new board to draw on: 1 to {NAME_MAX} characters, one "
                "line. Not together with board_id."
            ),
        ] = None,
        x: Annotated[
            float | None,
            Field(
                strict=True, description="Left edge of the diagram on an existing board; with y."
            ),
        ] = None,
        y: Annotated[
            float | None,
            Field(strict=True, description="Top edge of the diagram on an existing board; with x."),
        ] = None,
        tab_id: Annotated[str | None, tab_id_field("of an existing board to draw on")] = None,
        note: NoteArg = None,
    ) -> CallToolResult:
        return await tools.create_mermaid(ctx, mermaid, board_id, name, x, y, tab_id, _note(note))

    @server.tool(
        name="draw_render_png",
        description="Render one tab of a board (tab_id, by default the first) or a part of it as a "
        "PNG image: the whole tab (default), a "
        "rectangle in board coordinates (area), or the region of certain elements including their "
        "labels (element_ids). The whole board and the region of elements get a margin of 40 "
        "board units; every element that intersects the region is drawn. Returns the image and "
        "one line of text with the size in pixels, the region in board units, the scale used, and "
        "the number of elements drawn. Fails if area and element_ids are both given, if an "
        "element does not exist on the tab, or if the whole of an empty tab is asked for. Several "
        "calls of "
        "the same access key at the same time run one after another (at most "
        f"{mcp_jobs.RENDER_QUEUE_PER_KEY} per key at once: one rendering, the others waiting; one "
        f"more is refused). A call that gets no free renderer within {mcp_jobs.RENDER_WAIT_S:g} s "
        "is refused; try again later.",
        annotations=read_only,
        structured_output=False,
    )
    async def render_png(
        board_id: BoardId,
        ctx: Context,
        area: Annotated[
            # Numbers only, as in the elements: a number given as a text is refused.
            dict[str, Annotated[float, Field(strict=True)]] | None,
            Field(
                description="Region {x, y, width, height} in board coordinates; width and height "
                "greater than 0. Not together with element_ids."
            ),
        ] = None,
        element_ids: Annotated[
            list[str] | None,
            Field(
                description="Render only the region of these elements (their IDs). Not together "
                "with area."
            ),
        ] = None,
        scale: Annotated[
            float,
            Field(
                strict=True,
                ge=0.1,
                le=4,
                description=(
                    "The scale in pixels per board unit, 1 = 100%. Large regions are limited to "
                    "8192 px per edge and 32 million pixels in total; the response then says that "
                    "the image was scaled down."
                ),
            ),
        ] = 1.0,
        tab_id: Annotated[str | None, tab_id_field("to render")] = None,
    ) -> CallToolResult:
        return await tools.render_png(ctx, board_id, area, element_ids, scale, tab_id)

    @server.tool(
        name="draw_create_board",
        description="Create an empty board in the workspace the access key is bound to. Returns "
        "its id, name, and address in the browser as text and as structured content {id, name, "
        "url}; use the id as board_id of the other tools. "
        + URL_FIELD
        + " "
        + TELL_LINK
        + " Every call creates a new board, also for a name that exists already. The workspace may "
        "have a limit of boards; at that limit no board is created. Needs an access key with the "
        "editor role.",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=False
        ),
        structured_output=False,
    )
    async def create_board(name: BoardName, ctx: Context) -> CallToolResult:
        return await tools.create_board(ctx, name)

    @server.tool(
        name="draw_rename_board",
        description="Rename a board. Returns its id, the name it has now, and its address in the "
        "browser as text and as structured content {id, name, changed, url}; changed is false if "
        "the board had that name already (then nothing is stored). "
        + URL_FIELD
        + " "
        + TELL_LINK
        + " Fails if the board does not exist in the workspace of the access key. Needs an access "
        "key with the editor role.",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=True
        ),
        structured_output=False,
    )
    async def rename_board(board_id: BoardId, name: BoardName, ctx: Context) -> CallToolResult:
        return await tools.rename_board(ctx, board_id, name)

    @server.tool(
        name="draw_copy_board",
        description="Copy a board into a new board of the same workspace, with a name of its own: "
        "every element (with new ids; groups and arrow bindings kept), the tabs of the board, and "
        "the images they show. "
        "The copy is independent: later changes to one board do not reach the other, and the "
        "images stay available in the copy if the original is deleted. Elements that are invalid "
        "in the original are left out, as in an export, and counted. Returns as text and as "
        "structured content {id, name, source {id, name}, elements, images, skipped, url}; id, "
        "name, and url are those of the copy. "
        + URL_FIELD
        + " "
        + TELL_LINK
        + " A board counts like the import of a file: a board too large to import is refused, and "
        "so is a copy in a workspace at its limit of boards. Needs an access key with the editor "
        "role.",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=False
        ),
        structured_output=False,
    )
    async def copy_board(
        board_id: Annotated[
            str,
            Field(
                description=("ID of the board to copy (a UUID, as returned by draw_list_boards).")
            ),
        ],
        name: BoardName,
        ctx: Context,
    ) -> CallToolResult:
        return await tools.copy_board(ctx, board_id, name)

    @server.tool(
        name="draw_move_board",
        description="Move a board into a folder of its workspace, by the name of the folder "
        "(regardless of case) or its id; a folder that does not exist yet is created with that "
        'name (one level, no folders in folders). folder "" takes the board out of its folder. '
        "A board is in at most one folder; the board itself does not change. Returns as text and "
        "as structured content {id, name, folder: {id, name, created} or null, changed, url}; "
        "changed is false if the board was in that folder already. "
        + URL_FIELD
        + " "
        + TELL_LINK
        + " Fails if the board does not exist in the workspace of the access key. Needs an access "
        "key with the editor role.",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=True
        ),
        structured_output=False,
    )
    async def move_board(
        board_id: BoardId,
        folder: Annotated[
            str,
            Field(
                description="The folder: its name (1 to 100 characters, one line) or its id; "
                '"" for no folder. A missing folder is created by its name; an unknown id is '
                "refused."
            ),
        ],
        ctx: Context,
    ) -> CallToolResult:
        return await tools.move_board(ctx, board_id, folder)

    @server.tool(
        name="draw_upload_image",
        description="Upload an image to a board, so that image elements can show it. PNG, JPEG, "
        f"and WebP up to {images.MAX_BYTES // 1_000_000} MB (the workspace may have another "
        f"limit), at most {images.MAX_PIXELS // 1_000_000} million pixels; the type is taken from "
        "the content, and the image is stored again without its metadata (EXIF, location). "
        "Returns the imageId with type and size in pixels, as text and as structured content "
        "{imageId, mimeType, width, height, size}; then create an element {type: image, "
        "imageId, x, y, width, height} with draw_create_elements. The same image uploaded again "
        "gets the same imageId. Needs an access key with the editor role.",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=True
        ),
        structured_output=False,
    )
    async def upload_image(
        board_id: BoardId,
        data: Annotated[
            str,
            Field(
                description=(
                    "The image file as base64 text, or as a data: URL (data:image/png;base64,...)."
                )
            ),
        ],
        ctx: Context,
        mime_type: Annotated[
            Literal["image/png", "image/jpeg", "image/webp"] | None,
            Field(
                description=(
                    "The type you expect: image/png, image/jpeg, or image/webp. Optional; if "
                    "given, the content has to be of this type."
                )
            ),
        ] = None,
    ) -> CallToolResult:
        return await tools.upload_image(ctx, board_id, data, mime_type)

    mcp_tabs.add_tools(server, tools, BoardId)
    mcp_readlinks.add_tools(server, tools, BoardId)

    @server.tool(
        name="draw_list_suggestions",
        description="List your own suggestions (those of the agent you act as, or of your access "
        "key when it acts as none): changes of elements stored, not applied, because the "
        "suggestion mode was on for their board. Without board_id those of every board, newest "
        f"first, at most {LISTED_SUGGESTIONS}. Each has id, board {{id, name}}, status (open, "
        "accepted, rejected, withdrawn), counts {create, update, delete}, ids (the elements it "
        "touches), note, createdAt, decidedAt, and for an open one stale: true when the board "
        "changed since, so that it can only be rejected. Structured content {suggestions}.",
        annotations=read_only,
        structured_output=False,
    )
    async def list_suggestions(
        ctx: Context,
        board_id: Annotated[
            str | None, Field(description="Only the suggestions on this board (its ID).")
        ] = None,
        status: Annotated[
            Literal["open", "accepted", "rejected", "withdrawn", "all"],
            Field(description="Only suggestions with this status (default open)."),
        ] = "open",
    ) -> CallToolResult:
        return await tools.list_suggestions(ctx, board_id, status)

    @server.tool(
        name="draw_withdraw_suggestion",
        description="Withdraw one of your own open suggestions (draw_list_suggestions): nobody can "
        "accept it any more, and the board stays as it is. Make a new one if the change is still "
        "wanted. Structured content {suggestion}. Needs an access key with the editor role.",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=True
        ),
        structured_output=False,
    )
    async def withdraw_suggestion(
        suggestion_id: Annotated[
            str, Field(description="ID of the suggestion, as draw_list_suggestions names it.")
        ],
        ctx: Context,
    ) -> CallToolResult:
        return await tools.withdraw_suggestion(ctx, suggestion_id)
