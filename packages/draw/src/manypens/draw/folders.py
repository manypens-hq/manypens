"""Folders of boards: create, rename, and delete them over REST, and move a board into a folder.

A workspace holds at most MAX_FOLDERS folders, one level deep (no folder in a folder). A board is
in at most one folder (Board.folder_id) or in none. Deleting a folder keeps its boards, which are
then in no folder. Folder names follow the rule of board names (checked_name) and are unique in
the workspace regardless of case.

Viewers see the folders; editors and owners create, rename, and delete them and move boards
(Action.EDIT_CONTENT): no content is lost by any of it. Read links show only their board, never a
folder.

The functions without a request are shared with the MCP tools (manypens.draw.mcp_tools), the copy
of a board (manypens.draw.copying), and the import as a new board (manypens.draw.boardio), which
answer the same refusals in their own form."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session as DbSession

from manypens.core import events
from manypens.core.auth import Db, error, require_csrf
from manypens.core.models import ACTOR_ACCOUNT, Account, Workspace
from manypens.core.permissions import Action, Forbidden, NotFound, check_workspace
from manypens.core.workspaces import Me, NameIn, checked_name, workspace_role

from .events import BOARD_MOVED, FOLDER_CREATED, FOLDER_DELETED, FOLDER_RENAMED
from .models import Board, Folder

router = APIRouter(prefix="/api")

# The most folders a workspace may have: enough to sort the boards of a team, few enough for one
# row of tabs and one menu to list them all
MAX_FOLDERS = 200


class FolderExists(Exception):
    """A folder of the workspace has this name already (regardless of case)."""

    def __init__(self, folder: Folder) -> None:
        super().__init__(f"a folder named {folder.name!r} exists already")
        self.folder = folder


class TooManyFolders(Exception):
    """The workspace has MAX_FOLDERS folders already."""

    def __init__(self) -> None:
        super().__init__(f"at most {MAX_FOLDERS} folders")


class FolderMissing(Exception):
    """The folder does not exist in the workspace (any more)."""


def folder_ref(folder: Folder | None) -> dict[str, Any] | None:
    """A folder in an event: {id, name}, or None for no folder."""
    return None if folder is None else events.ref(folder.id, folder.name)


def folder_json(folder: Folder, boards: int) -> dict:
    return {
        "id": str(folder.id),
        "name": folder.name,
        "boardCount": boards,
        "createdAt": folder.created_at.isoformat(),
    }


def _key(name: str) -> str:
    """What two folder names are compared by: their case folded, so that "Archive" and "archive"
    are the same name (also beyond ASCII, which the LOWER of SQLite does not cover)."""
    return name.casefold()


def folders_of(db: DbSession, workspace_id: uuid.UUID) -> list[Folder]:
    """The folders of the workspace, sorted by name regardless of case."""
    found = db.scalars(select(Folder).where(Folder.workspace_id == workspace_id)).all()
    return sorted(found, key=lambda f: (_key(f.name), f.name, str(f.id)))


def board_counts(db: DbSession, workspace_id: uuid.UUID) -> dict[uuid.UUID, int]:
    """The number of boards in each folder of the workspace that holds any."""
    rows = db.execute(
        select(Board.folder_id, func.count())
        .where(Board.workspace_id == workspace_id, Board.folder_id.is_not(None))
        .group_by(Board.folder_id)
    ).all()
    return dict(rows)


def listing(db: DbSession, workspace_id: uuid.UUID) -> list[dict]:
    """The folders of the workspace with the number of their boards, as the API gives them."""
    counts = board_counts(db, workspace_id)
    return [folder_json(f, counts.get(f.id, 0)) for f in folders_of(db, workspace_id)]


def named(db: DbSession, workspace_id: uuid.UUID, name: str) -> Folder | None:
    """The folder of the workspace with this name, regardless of case; None if there is none."""
    wanted = _key(name)
    for folder in db.scalars(select(Folder).where(Folder.workspace_id == workspace_id)).all():
        if _key(folder.name) == wanted:
            return folder
    return None


def _lock_workspace(db: DbSession, workspace_id: uuid.UUID) -> None:
    """Lock the row of the workspace until the commit, so that two folders cannot get the same name
    or pass the limit at the same time (PostgreSQL: SELECT ... FOR NO KEY UPDATE, which does not
    stop other rows from referring to the workspace; SQLite: the write lock of the database)."""
    db.execute(
        select(Workspace.id).where(Workspace.id == workspace_id).with_for_update(key_share=True)
    )


def add_folder(
    db: DbSession, workspace_id: uuid.UUID, name: str, created_by: uuid.UUID | None
) -> Folder:
    """In the transaction that creates the folder: a new folder named `name` (already checked),
    under the lock of the workspace. Raises FolderExists for a name the workspace has already and
    TooManyFolders at MAX_FOLDERS; nothing is added then. The caller commits."""
    _lock_workspace(db, workspace_id)
    existing = named(db, workspace_id, name)
    if existing is not None:
        raise FolderExists(existing)
    count = db.scalar(
        select(func.count()).select_from(Folder).where(Folder.workspace_id == workspace_id)
    )
    if (count or 0) >= MAX_FOLDERS:
        raise TooManyFolders
    folder = Folder(workspace_id=workspace_id, name=name, created_by=created_by)
    db.add(folder)
    db.flush()
    return folder


def rename(db: DbSession, folder: Folder, name: str) -> str | None:
    """In the transaction that renames the folder (locked by the caller): the name before if it
    changed, None for the same name. Another folder of the workspace with the new name (regardless
    of case) raises FolderExists. A change of case only ("archive" to "Archive") is a rename."""
    if folder.name == name:
        return None
    _lock_workspace(db, folder.workspace_id)
    existing = named(db, folder.workspace_id, name)
    if existing is not None and existing.id != folder.id:
        raise FolderExists(existing)
    before = folder.name
    folder.name = name
    return before


def remove(db: DbSession, folder: Folder) -> int:
    """In the transaction that deletes the folder: its boards are then in no folder (set here, not
    only by ON DELETE SET NULL, so that the number is the one stored); the number of those
    boards."""
    moved = db.execute(
        update(Board)
        .where(Board.folder_id == folder.id)
        .values(folder_id=None)
        .execution_options(synchronize_session=False)
    ).rowcount
    db.delete(folder)
    return moved or 0


def held(db: DbSession, workspace_id: uuid.UUID, folder_id: uuid.UUID | None) -> Folder | None:
    """In the transaction that puts a board into a folder: the folder, if it is one of the
    workspace; its row is held until the commit, so that it cannot be deleted before the board
    refers to it (PostgreSQL: SELECT ... FOR KEY SHARE, which a rename does not wait for). None for
    no folder; raises FolderMissing for a folder that does not exist in the workspace."""
    if folder_id is None:
        return None
    folder = db.get(
        Folder,
        folder_id,
        with_for_update={"read": True, "key_share": True},
        populate_existing=True,
    )
    if folder is None or folder.workspace_id != workspace_id:
        raise FolderMissing
    return folder


def exists(db: DbSession, workspace_id: uuid.UUID, folder_id: uuid.UUID) -> bool:
    """Whether the folder is one of the workspace, without a lock: a check before work that takes
    long (reading an imported file), which must not keep the folder from being deleted meanwhile;
    `still_held` decides when the board is stored."""
    folder = db.get(Folder, folder_id)
    return folder is not None and folder.workspace_id == workspace_id


def still_held(
    db: DbSession, workspace_id: uuid.UUID, folder_id: uuid.UUID | None
) -> uuid.UUID | None:
    """As `held`, for a folder that was chosen before (the folder of the original of a copy, the
    folder an import was started in): the ID of the folder if it still exists, otherwise None, so
    that a folder deleted meanwhile leaves the new board in no folder instead of failing it."""
    try:
        folder = held(db, workspace_id, folder_id)
    except FolderMissing:
        return None
    return None if folder is None else folder.id


def move(db: DbSession, board: Board, folder: Folder | None) -> Folder | bool | None:
    """In the transaction that moves the board (locked by the caller) into `folder` (held, or None
    for no folder): the folder it was in (None for none), or False if it is in that folder
    already. The board keeps its time of the last change: its content did not change."""
    target = None if folder is None else folder.id
    if board.folder_id == target:
        return False
    before = None if board.folder_id is None else db.get(Folder, board.folder_id)
    board.folder_id = target
    return before


# --- Events (from the thread pool, after the commit) ---------------------------------------------


def created(app: Any, actor: dict, folder: Folder) -> None:
    created_ref(app, actor, folder.workspace_id, folder_ref(folder))


def created_ref(app: Any, actor: dict, workspace_id: uuid.UUID, folder: dict | None) -> None:
    app.state.events.emitter("draw").emit(
        FOLDER_CREATED, actor=actor, workspace_id=str(workspace_id), folder=folder
    )


def renamed(app: Any, actor: dict, folder: Folder, before: str) -> None:
    app.state.events.emitter("draw").emit(
        FOLDER_RENAMED,
        actor=actor,
        workspace_id=str(folder.workspace_id),
        folder=folder_ref(folder),
        name_before=before,
    )


def deleted(app: Any, actor: dict, workspace_id: uuid.UUID, ref: dict, boards: int) -> None:
    app.state.events.emitter("draw").emit(
        FOLDER_DELETED, actor=actor, workspace_id=str(workspace_id), folder=ref, boards=boards
    )


def moved(
    app: Any,
    actor: dict,
    workspace_id: uuid.UUID,
    board: dict,
    folder: dict | None,
    before: dict | None,
) -> None:
    app.state.events.emitter("draw").emit(
        BOARD_MOVED,
        actor=actor,
        workspace_id=str(workspace_id),
        board=board,
        folder=folder,
        folder_before=before,
    )


# --- The web interface ----------------------------------------------------------------------------


def _actor(me: Account) -> dict:
    return events.actor(ACTOR_ACCOUNT, me.id, me.name)


def folder_exists(exc: FolderExists) -> HTTPException:
    """409 folder_exists, with the ID of the folder that has the name."""
    return HTTPException(
        status_code=409, detail={"code": "folder_exists", "folderId": str(exc.folder.id)}
    )


def too_many_folders() -> HTTPException:
    return HTTPException(status_code=409, detail={"code": "too_many_folders", "limit": MAX_FOLDERS})


def folder_for(db: Db, me: Account, folder_id: uuid.UUID, action: Action) -> Folder:
    """The folder if the account may do `action` in its workspace; otherwise 404 not_found for a
    folder it cannot see, 403 forbidden for one it may not do this on."""
    folder = db.get(Folder, folder_id)
    try:
        if folder is None:
            raise NotFound
        check_workspace(db, me.id, folder.workspace_id, action)
    except NotFound:
        raise error(404, "not_found") from None
    except Forbidden:
        raise error(403, "forbidden") from None
    return folder


@router.get("/workspaces/{workspace_id}/folders")
def list_folders(workspace_id: uuid.UUID, db: Db, me: Me) -> dict:
    """The folders of the workspace with the number of their boards, sorted by name."""
    workspace_role(db, me, workspace_id, Action.VIEW)
    return {"folders": listing(db, workspace_id)}


@router.post(
    "/workspaces/{workspace_id}/folders", status_code=201, dependencies=[Depends(require_csrf)]
)
def create_folder(workspace_id: uuid.UUID, body: NameIn, request: Request, db: Db, me: Me) -> dict:
    """A new, empty folder; 409 folder_exists for a name the workspace has already (regardless of
    case), 409 too_many_folders at MAX_FOLDERS."""
    workspace_role(db, me, workspace_id, Action.EDIT_CONTENT)
    name = checked_name(body.name)
    try:
        folder = add_folder(db, workspace_id, name, me.id)
    except FolderExists as exc:
        db.rollback()
        raise folder_exists(exc) from None
    except TooManyFolders:
        db.rollback()
        raise too_many_folders() from None
    db.commit()
    db.refresh(folder)
    created(request.app, _actor(me), folder)
    return folder_json(folder, 0)


@router.patch("/folders/{folder_id}", dependencies=[Depends(require_csrf)])
def rename_folder(folder_id: uuid.UUID, body: NameIn, request: Request, db: Db, me: Me) -> dict:
    folder_for(db, me, folder_id, Action.EDIT_CONTENT)
    # Read again under its lock: it may have been renamed or deleted since the check of the rights.
    # FOR NO KEY UPDATE: boards may still be put into the folder meanwhile (held), and the lock of
    # the workspace that rename takes next cannot wait for them in a circle.
    folder = db.get(Folder, folder_id, with_for_update={"key_share": True}, populate_existing=True)
    if folder is None:
        raise error(404, "not_found")
    given = body.name.strip()
    # The current name passes as it is stored, as for boards (manypens.draw.boards.rename_board)
    name = folder.name if given == folder.name else checked_name(body.name)
    try:
        before = rename(db, folder, name)
    except FolderExists as exc:
        db.rollback()
        raise folder_exists(exc) from None
    db.commit()
    if before is not None:
        renamed(request.app, _actor(me), folder, before)
    counts = board_counts(db, folder.workspace_id)
    return folder_json(folder, counts.get(folder.id, 0))


@router.delete("/folders/{folder_id}", dependencies=[Depends(require_csrf)])
def delete_folder(folder_id: uuid.UUID, request: Request, db: Db, me: Me) -> dict:
    """Delete the folder; its boards stay, in no folder. The answer names how many boards were in
    it."""
    folder_for(db, me, folder_id, Action.EDIT_CONTENT)
    if me.guest:
        # A guest of the demo workspace may create and rename folders but deletes nothing
        raise error(403, "forbidden")
    # The boards of the folder first, then the folder: the order in which a move takes them (the
    # board, then the folder it goes into), so that the two never wait for each other in a circle
    db.execute(select(Board.id).where(Board.folder_id == folder_id).with_for_update())
    folder = db.get(Folder, folder_id, with_for_update=True, populate_existing=True)
    if folder is None:
        raise error(404, "not_found")
    workspace_id, ref = folder.workspace_id, folder_ref(folder)
    boards = remove(db, folder)
    db.commit()
    deleted(request.app, _actor(me), workspace_id, ref, boards)
    return {"ok": True, "boards": boards}


class FolderIn(BaseModel):
    """The folder a board goes into: its ID, or null for no folder."""

    folderId: uuid.UUID | None = None


@router.put("/boards/{board_id}/folder", dependencies=[Depends(require_csrf)])
def move_board(board_id: uuid.UUID, body: FolderIn, request: Request, db: Db, me: Me) -> dict:
    """Put the board into a folder of its workspace (folderId), or into none (null). 404
    folder_not_found for a folder that is not one of the workspace. The answer is the board as in
    the list of boards."""
    from .boards import board_for, board_json

    board_for(db, me, board_id, Action.EDIT_CONTENT)
    board = db.get(Board, board_id, with_for_update=True, populate_existing=True)
    if board is None:
        raise error(404, "not_found")
    try:
        folder = held(db, board.workspace_id, body.folderId)
    except FolderMissing:
        db.rollback()
        raise error(404, "folder_not_found") from None
    before = move(db, board, folder)
    change = (folder_ref(folder), None if before is False else folder_ref(before))
    db.commit()
    if before is not False:
        ref = events.ref(board.id, board.name)
        moved(request.app, _actor(me), board.workspace_id, ref, *change)
    return board_json(board)
