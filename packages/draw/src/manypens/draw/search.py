"""ManyPens Draw in the shared search of the platform (manypens.core.search): the boards of a
workspace by their names, and the texts on them, the labels of shapes and arrows and the text
elements, one document per element with its position.

The documents of a board form one group (the ID of the board): every event about a board
(draw.board.created, renamed, content_changed, deleted) replaces the group with the board as it is
now in the database, or drops it. Every member of the workspace sees every board, and so does every
access key of it: the documents have no scopes.

A hit opens the board in the web interface at the element (`/draw/b/<id>?element=<element id>`);
over MCP its ref names the board, the element, and its position, as draw_read_board shows them.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Iterator, Mapping
from typing import ClassVar

from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from manypens.core.events import Event
from manypens.core.search import Changes, Document, SearchSource

from .models import Board, BoardUpdate

# The page of a board below the path of the whiteboard (manypens.draw.tool.BOARD_PAGE)
BOARD_PATH = "/draw/b"
# The longest title of an element: the start of its text
TITLE_MAX = 80
# Shapes and arrows with a label of their own
LABELED = ("rectangle", "ellipse", "diamond", "arrow")
# The events after which the documents of a board are read again (or dropped)
BOARD_EVENTS = frozenset(
    {"draw.board.created", "draw.board.renamed", "draw.board.content_changed", "draw.board.deleted"}
)


def _title(text: str) -> str:
    """The title of an element: the first line of its text that is not empty, shortened."""
    for line in text.splitlines():
        if line.strip():
            flat = " ".join(line.split())
            return flat if len(flat) <= TITLE_MAX else flat[: TITLE_MAX - 1] + "…"
    return ""


def _number(value: object) -> int | float:
    """A coordinate as the board format gives it: whole numbers without a fraction."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value if isinstance(value, int | float) else 0


def elements_of(db: DbSession, board_id: uuid.UUID) -> list[dict]:
    """The valid elements of a board that can carry a text, as the database holds them (the format
    of the export, with what the search keeps). The board is put together and checked in a worker
    process (manypens.draw.mcp_jobs): for a large board that takes seconds, which in the thread of
    the index would hold the GIL, and with it the realtime channel of every board."""
    from . import mcp_jobs

    state = list(
        db.scalars(
            select(BoardUpdate.data)
            .where(BoardUpdate.board_id == board_id)
            .order_by(BoardUpdate.id)
        )
    )
    return mcp_jobs.wait(mcp_jobs.texts_job, state, kind="search")


def board_documents(db: DbSession, board: Board) -> Iterator[Document]:
    """The documents of a board: the board by its name, and each element with a text."""
    board_id = str(board.id)
    board_ref = {"id": board_id, "name": board.name}
    yield Document(
        key=board_id,
        kind="board",
        title=board.name,
        group=board_id,
        ref={"board": board_ref},
        path=f"{BOARD_PATH}/{board_id}",
    )
    for el in elements_of(db, board.id):
        if el["type"] == "text":
            kind, text = "text", el.get("text") or ""
        elif el["type"] in LABELED:
            kind, text = "label", (el.get("label") or {}).get("text") or ""
        else:
            continue
        if not text.strip():
            continue
        yield Document(
            key=f"{board_id}/{el['id']}",
            kind=kind,
            title=_title(text),
            text=text,
            context=board.name,
            group=board_id,
            ref={
                "board": board_ref,
                "element": {"id": el["id"], "type": el["type"]},
                "x": _number(el.get("x")),
                "y": _number(el.get("y")),
            },
            path=f"{BOARD_PATH}/{board_id}?element={el['id']}",
        )


class DrawSearch(SearchSource):
    """The search source of ManyPens Draw (Tool.search)."""

    version = 1
    kinds: ClassVar[Mapping[str, Mapping[str, str]]] = {
        "board": {"en": "Board", "de": "Board"},
        "label": {"en": "Label", "de": "Beschriftung"},
        "text": {"en": "Text", "de": "Text"},
    }

    def documents(self, db: DbSession, workspace_id: uuid.UUID) -> Iterable[Document]:
        boards = db.scalars(
            select(Board).where(Board.workspace_id == workspace_id).order_by(Board.created_at)
        ).all()
        for board in boards:
            yield from board_documents(db, board)

    def changed(self, db: DbSession, event: Event) -> Changes | None:
        if event.name not in BOARD_EVENTS:
            return None
        workspace_id = uuid.UUID(event.data["workspace_id"])
        board_id = event.data["board"]["id"]
        board = None if event.name == "draw.board.deleted" else db.get(Board, uuid.UUID(board_id))
        if board is None or board.workspace_id != workspace_id:
            return Changes(workspace_id, groups=[board_id])
        return Changes(workspace_id, documents=list(board_documents(db, board)), groups=[board_id])
