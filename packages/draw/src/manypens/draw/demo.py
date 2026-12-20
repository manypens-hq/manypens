"""The part of the whiteboard in the demo workspace (manypens.core.demo,
manypens.core.registry.Demo).

The saved state is a copy of the folders and boards of the workspace (draw_demo_folders,
draw_demo_boards) with the content of every board as one Yjs update and the images it shows
(draw_demo_images, which the removal of unused images keeps, manypens.draw.unused).

A reset puts the state back under the same IDs, so that the address of a board stays valid: the
folders of the workspace are replaced by those of the state; a board of the state keeps its row and
its read links and gets back its name, folder, and content (its updates, images, and preview are
replaced); a board the state does not have is deleted; a board of the state that was deleted comes
back. Meanwhile the hub holds the boards of the workspace (`Hub.holding`): no change reaches them,
and the editors open on them load the board again afterward.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import AsyncIterator
from typing import Any

from pycrdt import Doc
from sqlalchemy import delete, insert, select, update
from sqlalchemy.orm import Session as DbSession

from manypens.core.models import utcnow

from .models import (
    Board,
    BoardImage,
    BoardPreview,
    BoardUpdate,
    DemoBoard,
    DemoFolder,
    DemoImage,
    Folder,
)


def _merged(db: DbSession, board_id: uuid.UUID) -> bytes:
    """The content of a board as one Yjs update, from its stored updates. Every change of an editor
    or an agent is stored when it is applied (manypens.draw.realtime), so they hold the board as it
    is."""
    doc = Doc()
    for data in db.scalars(
        select(BoardUpdate.data).where(BoardUpdate.board_id == board_id).order_by(BoardUpdate.id)
    ):
        doc.apply_update(data)
    return doc.get_update()


class DrawDemo:
    def __init__(self, app: Any) -> None:
        self.app = app

    def forget(self, db: DbSession, workspace_id: uuid.UUID) -> None:
        saved = select(DemoBoard.id).where(DemoBoard.workspace_id == workspace_id)
        db.execute(delete(DemoImage).where(DemoImage.board_id.in_(saved)))
        db.execute(delete(DemoBoard).where(DemoBoard.workspace_id == workspace_id))
        db.execute(delete(DemoFolder).where(DemoFolder.workspace_id == workspace_id))

    def save(self, db: DbSession, workspace_id: uuid.UUID) -> None:
        self.forget(db, workspace_id)
        for folder in db.scalars(select(Folder).where(Folder.workspace_id == workspace_id)):
            db.execute(
                insert(DemoFolder).values(id=folder.id, workspace_id=workspace_id, name=folder.name)
            )
        boards = db.scalars(select(Board).where(Board.workspace_id == workspace_id)).all()
        for board in boards:
            db.execute(
                insert(DemoBoard).values(
                    id=board.id,
                    workspace_id=workspace_id,
                    name=board.name,
                    folder_id=board.folder_id,
                    data=_merged(db, board.id),
                )
            )
            for image_id in db.scalars(
                select(BoardImage.image_id).where(BoardImage.board_id == board.id)
            ):
                db.execute(insert(DemoImage).values(board_id=board.id, image_id=image_id))

    def restore(self, db: DbSession, workspace_id: uuid.UUID) -> None:
        saved = db.scalars(select(DemoBoard).where(DemoBoard.workspace_id == workspace_id)).all()
        saved_ids = [board.id for board in saved]
        # The boards the state does not have go with everything of theirs (ON DELETE CASCADE)
        db.execute(
            delete(Board).where(Board.workspace_id == workspace_id, Board.id.not_in(saved_ids))
        )
        # The folders are replaced as a whole: names are unique in a workspace, and one renamed
        # meanwhile could hold the name of another one of the state. The boards lose their folder
        # with them (ON DELETE SET NULL) and get it back below.
        db.execute(delete(Folder).where(Folder.workspace_id == workspace_id))
        for folder in db.scalars(select(DemoFolder).where(DemoFolder.workspace_id == workspace_id)):
            db.execute(
                insert(Folder).values(id=folder.id, workspace_id=workspace_id, name=folder.name)
            )
        if saved_ids:
            for table in (BoardUpdate, BoardImage, BoardPreview):
                db.execute(delete(table).where(table.board_id.in_(saved_ids)))
        present = set(
            db.scalars(
                select(Board.id).where(Board.workspace_id == workspace_id, Board.id.in_(saved_ids))
            )
        )
        now = utcnow()
        for board in saved:
            values = {"name": board.name, "folder_id": board.folder_id, "updated_at": now}
            if board.id in present:
                db.execute(update(Board).where(Board.id == board.id).values(**values))
            else:
                db.execute(
                    insert(Board).values(
                        id=board.id, workspace_id=workspace_id, created_by=None, **values
                    )
                )
            db.execute(insert(BoardUpdate).values(board_id=board.id, data=board.data))
            for image_id in db.scalars(
                select(DemoImage.image_id).where(DemoImage.board_id == board.id)
            ):
                db.execute(insert(BoardImage).values(board_id=board.id, image_id=image_id))

    @contextlib.asynccontextmanager
    async def holding(self, workspace_id: uuid.UUID) -> AsyncIterator[None]:
        async with self.app.state.hub.holding(workspace_id):
            yield
