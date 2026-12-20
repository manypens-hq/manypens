"""ManyPens Draw in the shared search of the platform (manypens.core.search): the boards of a
workspace by their names, and the texts on them, the labels of shapes and arrows and the text
elements, one document per element with its position, on every tab of the board. A hit names the
folder its board is in in its context, and, on a board with several tabs, the tab of the element;
the names of folders and tabs are not searched themselves.

The documents of a board form one group (the ID of the board): every event about a board
(draw.board.created, renamed, moved, content_changed, deleted) replaces the group with the board as
it is now in the database, or drops it. A folder that gets another name or is deleted replaces the
groups of the boards that were in it. Every member of the workspace sees every board, and so does
every access key of it: the documents have no scopes.

A hit opens the board in the web interface at the element (`/draw/b/<id>?element=<element id>`),
on its tab; over MCP its ref names the board, the element, and its position, as draw_read_board
shows them, and on a board with several tabs the tab ({id, name}, the tab_id of the board tools).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable, Iterator, Mapping
from typing import ClassVar

from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from manypens.core.events import Event
from manypens.core.models import SearchDocument
from manypens.core.search import Changes, Document, RebuildStopped, SearchSource

from . import mcp_jobs
from .models import Board, BoardUpdate, Folder

log = logging.getLogger("manypens")

# The page of a board below the path of the whiteboard (manypens.draw.tool.BOARD_PAGE)
BOARD_PATH = "/draw/b"
# The longest title of an element: the start of its text
TITLE_MAX = 80
# The largest stored state of a board (bytes) whose texts the index reads in its own thread; a
# larger board is read in a worker process (manypens.draw.mcp_jobs). Checking the elements costs
# about a millisecond each: a board of this size (some dozens of elements) takes up to about 20
# ms, and an instance with small boards starts no worker process for the search.
IN_THREAD_BYTES = 16 * 1024
# Shapes and arrows with a label of their own
LABELED = ("rectangle", "ellipse", "diamond", "arrow")
# The events after which the documents of a board are read again (or dropped)
BOARD_EVENTS = frozenset(
    {
        "draw.board.created",
        "draw.board.renamed",
        "draw.board.moved",
        "draw.board.content_changed",
        "draw.board.deleted",
    }
)
# The events after which the documents of the boards in a folder are read again
FOLDER_EVENTS = frozenset({"draw.folder.renamed", "draw.folder.deleted"})
# The name of the whiteboard in the index (the name of the tool)
APP = "draw"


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


def elements_of(db: DbSession, board_id: uuid.UUID, *, in_rebuild: bool = False) -> list[dict]:
    """The valid elements of a board that can carry a text, as the database holds them (the format
    of the export, with what the search keeps). A large board is put together and checked in a
    worker process (manypens.draw.mcp_jobs): that takes seconds, which in the thread of the index
    would hold the GIL, and with it the realtime channel of every board. After the end of the
    workers, a large board changed last is read in the thread of the index; in a rebuild, the end
    ends the rebuild instead (RebuildStopped), which the next start does again."""
    state = list(
        db.scalars(
            select(BoardUpdate.data)
            .where(BoardUpdate.board_id == board_id)
            .order_by(BoardUpdate.id)
        )
    )
    if sum(len(update) for update in state) <= IN_THREAD_BYTES:
        return mcp_jobs.texts_job(state)
    try:
        return mcp_jobs.wait(mcp_jobs.texts_job, state, kind="search", after_end=not in_rebuild)
    except mcp_jobs.WorkersEnded:
        raise RebuildStopped("draw") from None


def board_documents(
    db: DbSession, board: Board, *, unreadable_by_name: bool = False
) -> Iterator[Document]:
    """The documents of a board: the board by its name, and each element with a text. The board
    names the folder it is in as its context, an element the folder, the board, and on a board with
    several tabs its tab. A board whose
    texts cannot be read raises, unless `unreadable_by_name`: then it gives its name only."""
    board_id = str(board.id)
    folder = None if board.folder_id is None else db.get(Folder, board.folder_id)
    board_ref = {
        "id": board_id,
        "name": board.name,
        "folder": None if folder is None else {"id": str(folder.id), "name": folder.name},
    }
    yield Document(
        key=board_id,
        kind="board",
        title=board.name,
        context="" if folder is None else folder.name,
        group=board_id,
        ref={"board": board_ref},
        path=f"{BOARD_PATH}/{board_id}",
    )
    try:
        elements = elements_of(db, board.id, in_rebuild=unreadable_by_name)
    except (mcp_jobs.UnreadableBoard, mcp_jobs.TimedOut):
        if not unreadable_by_name:
            raise
        # In a rebuild, a board that cannot be read (its stored state is damaged, or reading it
        # took too long) is found by its name only, and the other boards are indexed all the same.
        # Other errors (a worker process ended, the database fails) end the rebuild: it is done
        # again later, and not noted as done with boards left out.
        log.warning(
            "The texts of the board %s could not be read for the search", board_id, exc_info=True
        )
        elements = []
    for el in elements:
        if el["type"] == "text":
            kind, text = "text", el.get("text") or ""
        elif el["type"] in LABELED:
            kind, text = "label", (el.get("label") or {}).get("text") or ""
        else:
            continue
        if not text.strip():
            continue
        context = board.name if folder is None else f"{folder.name} / {board.name}"
        ref = {
            "board": board_ref,
            "element": {"id": el["id"], "type": el["type"]},
            "x": _number(el.get("x")),
            "y": _number(el.get("y")),
        }
        if "tab" in el:  # only on a board with several tabs (mcp_jobs.texts_job)
            context += f" / {el['tab']['name']}"
            ref["tab"] = el["tab"]
        yield Document(
            key=f"{board_id}/{el['id']}",
            kind=kind,
            title=_title(text),
            text=text,
            context=context,
            group=board_id,
            ref=ref,
            path=f"{BOARD_PATH}/{board_id}?element={el['id']}",
        )


class DrawSearch(SearchSource):
    """The search source of ManyPens Draw (Tool.search)."""

    version = 2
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
            yield from board_documents(db, board, unreadable_by_name=True)

    def changed(self, db: DbSession, event: Event) -> Changes | None:
        if event.name in FOLDER_EVENTS:
            return self._folder_changed(db, event)
        if event.name not in BOARD_EVENTS:
            return None
        workspace_id = uuid.UUID(event.data["workspace_id"])
        board_id = event.data["board"]["id"]
        board = None if event.name == "draw.board.deleted" else db.get(Board, uuid.UUID(board_id))
        if board is None or board.workspace_id != workspace_id:
            return Changes(workspace_id, groups=[board_id])
        return Changes(workspace_id, documents=list(board_documents(db, board)), groups=[board_id])

    def _folder_changed(self, db: DbSession, event: Event) -> Changes:
        """The boards of a folder that got another name or was deleted, read again. A deleted
        folder holds no board anymore: the boards that were in it are those whose document in the
        index still names it."""
        workspace_id = uuid.UUID(event.data["workspace_id"])
        folder_id = event.data["folder"]["id"]
        if event.name == "draw.folder.renamed":
            board_ids = list(
                db.scalars(
                    select(Board.id).where(
                        Board.workspace_id == workspace_id, Board.folder_id == uuid.UUID(folder_id)
                    )
                )
            )
        else:
            stored = db.execute(
                select(SearchDocument.key, SearchDocument.ref).where(
                    SearchDocument.app == APP,
                    SearchDocument.workspace_id == workspace_id,
                    SearchDocument.kind == "board",
                )
            )
            board_ids = [uuid.UUID(key) for key, ref in stored if _folder_id(ref) == folder_id]
        groups = [str(board_id) for board_id in board_ids]
        documents = [
            document
            for board_id in board_ids
            if (board := db.get(Board, board_id)) is not None and board.workspace_id == workspace_id
            for document in board_documents(db, board)
        ]
        return Changes(workspace_id, documents=documents, groups=groups)


def _folder_id(ref: object) -> str | None:
    """The ID of the folder the ref of a board document names, None for none."""
    board = ref.get("board") if isinstance(ref, dict) else None
    folder = board.get("folder") if isinstance(board, dict) else None
    return folder.get("id") if isinstance(folder, dict) else None
