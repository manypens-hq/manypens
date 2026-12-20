"""A copy of a board as a new board in the same workspace and folder: the valid elements of the
original with new ids (groups and bindings rewritten), and the same images, which the copy shows as
well (no new content). The copy counts like a new board (quota draw.boards) and like the import of
the board as a file (draw.import_document_bytes and draw.import_bytes); the event
draw.board.created names the original (copied_from).

Shared by the web interface (POST /api/boards/{id}/copy, here) and the MCP tool draw_copy_board
(manypens.draw.mcp_tools), which answer the same refusals in their own form."""

from __future__ import annotations

import json
import math
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from manypens.core import events
from manypens.core.auth import Db, require_csrf
from manypens.core.db import insert_ignore
from manypens.core.models import ACTOR_ACCOUNT
from manypens.core.permissions import Action
from manypens.core.quotas import Limit, exceeded
from manypens.core.workspaces import Me, NameIn, checked_name

from . import boardio, boards, folders, mcp_jobs
from .models import Board, BoardImage, BoardUpdate, Image

router = APIRouter(prefix="/api")


class TooLargeToCopy(Exception):
    """The board is larger than an import may be: as a file without its images (`what` "document")
    or with them ("whole"), `size` bytes against `limit`."""

    def __init__(self, what: str, size: int, limit: Limit) -> None:
        super().__init__(f"{size} bytes, at most {limit.value}")
        self.what = what
        self.size = size
        self.limit = limit


@dataclass(frozen=True)
class Copied:
    """The new board and what it took over: elements, images, and the elements left out (invalid
    ones, and image elements whose image does not belong to the original, as in an export)."""

    board: Board
    elements: int
    images: int
    skipped: int


def images_of(db: Session, board_id: uuid.UUID) -> set[str]:
    """The images that belong to a board."""
    return set(db.scalars(select(BoardImage.image_id).where(BoardImage.board_id == board_id)).all())


def _within_import_quotas(
    app: Any,
    workspace_id: uuid.UUID,
    account_id: uuid.UUID | None,
    document: int,
    shown: list[Image],
) -> None:
    """A copy counts like the import of the board as a file: the file without its images against the
    quota draw.import_document_bytes, the file with its images (embedded as base64) against
    draw.import_bytes."""
    settings = app.state.settings
    whole = document + sum(
        len(
            json.dumps(
                {i.id: {"mimeType": i.mime_type, "width": i.width, "height": i.height, "data": ""}},
                separators=(",", ":"),
            )
        )
        + 4 * math.ceil(i.size / 3)
        for i in shown
    )
    for what, quota, built_in, size in (
        ("document", boardio.DOCUMENT_QUOTA, settings.import_document_max_bytes, document),
        ("whole", boardio.IMPORT_QUOTA, settings.import_max_bytes, whole),
    ):
        limit = app.state.quotas.limit(
            quota, built_in, workspace_id=workspace_id, account_id=account_id
        )
        if size > limit.value:
            raise TooLargeToCopy(what, size, limit)


async def copy_board(
    app: Any,
    *,
    source: uuid.UUID,
    source_images: set[str],
    workspace_id: uuid.UUID,
    name: str,
    parties: list[str],
    actor: dict,
    account_id: uuid.UUID | None,
    storing: Callable[[], None] = lambda: None,
) -> Copied:
    """Copy the board `source` (with the images `source_images`) to a new board named `name`
    (already checked) in its workspace. `parties` share the computing time of the copy
    (manypens.draw.mcp_jobs.read), `actor` is the actor of the event, `account_id` the account that
    copies (None for an access key): the quotas are those of the workspace and that account, and the
    account is the creator of the new board. `storing` is called right before the copy is stored.

    Raises boards.TooManyBoards (before the copy is built, without a lock, and again in the
    transaction that stores it, under the lock of the workspace), TooLargeToCopy, mcp_jobs.Busy, and
    mcp_jobs.TimedOut; nothing is stored then."""
    sessionmaker = app.state.sessionmaker
    limit = await run_in_threadpool(boards.boards_limit, app, workspace_id, account_id)

    def room() -> None:
        with sessionmaker() as db:
            boards.check_room(db, workspace_id, limit)

    await run_in_threadpool(room)
    # As for an export: in the event loop only the state of the board, taken when the job's turn has
    # come; the copy is built and checked in a worker process
    copy = await mcp_jobs.read(
        parties,
        mcp_jobs.copy_job,
        name,
        source_images,
        snapshot=lambda: app.state.hub.snapshot(source),
    )

    def store() -> Board:
        with sessionmaker() as db:
            shown = list(db.scalars(select(Image).where(Image.id.in_(copy["images"]))).all())
            _within_import_quotas(app, workspace_id, account_id, copy["document"], shown)
            boards.make_room(db, workspace_id, limit)
            storing()
            # The copy goes into the folder of the original, if both still exist
            original = db.get(Board, source)
            folder_id = folders.still_held(
                db, workspace_id, None if original is None else original.folder_id
            )
            new = Board(
                workspace_id=workspace_id, name=name, created_by=account_id, folder_id=folder_id
            )
            db.add(new)
            db.flush()
            if copy["elements"] or copy["tabs"]:  # an empty board with the implicit tab needs none
                db.add(BoardUpdate(board_id=new.id, data=copy["update"]))
            for image in shown:  # the same images, shown by the copy as well (no new content)
                insert_ignore(db, BoardImage, board_id=new.id, image_id=image.id)
            db.commit()
            db.refresh(new)
            db.expunge(new)
        boards.created(app, actor, new, copied_from=source)
        return new

    new = await run_in_threadpool(store)
    return Copied(new, copy["elements"], len(copy["images"]), copy["skipped"])


# --- The web interface ----------------------------------------------------------------------------


def copy_busy() -> HTTPException:
    return HTTPException(
        status_code=503,
        detail={"code": "copy_busy"},
        headers={"Retry-After": str(boardio.BUSY_RETRY_AFTER_S)},
    )


@router.post("/boards/{board_id}/copy", status_code=201, dependencies=[Depends(require_csrf)])
async def copy(board_id: uuid.UUID, body: NameIn, request: Request, db: Db, me: Me) -> dict:
    """A copy of the board as a new board of the same workspace, named `name`; for whoever may
    change its content (editors and owners). The answer is the new board as in the list of boards,
    with the number of the elements and images it took over and of the elements left out. Refused
    with 409 too_many_boards at the quota draw.boards, 422 copy_too_large or copy_document_too_large
    where an import of the board as a file would be too large, and 503 copy_busy (one copy at a time
    per account, a few waiting) or copy_timeout; nothing is created then."""

    def check() -> tuple[Board, set[str], str]:
        board, _ = boards.board_for(db, me, board_id, Action.EDIT_CONTENT)
        return board, images_of(db, board.id), checked_name(body.name)

    board, source_images, name = await run_in_threadpool(check)
    try:
        copied = await copy_board(
            request.app,
            source=board.id,
            source_images=source_images,
            workspace_id=board.workspace_id,
            name=name,
            parties=[f"account:{me.id}"],
            actor=events.actor(ACTOR_ACCOUNT, me.id, me.name),
            account_id=me.id,
        )
    except boards.TooManyBoards as exc:
        raise boards.too_many_boards(exc.limit) from None
    except TooLargeToCopy as exc:
        code = "copy_document_too_large" if exc.what == "document" else "copy_too_large"
        raise exceeded(422, {"code": code, "limit": exc.limit.value}, exc.limit) from None
    except mcp_jobs.Busy:
        raise copy_busy() from None
    except mcp_jobs.TimedOut:
        raise HTTPException(status_code=503, detail={"code": "copy_timeout"}) from None
    return {
        **boards.board_json(copied.board),
        "elements": copied.elements,
        "images": copied.images,
        "skipped": copied.skipped,
    }
