"""Boards over REST: create (in a folder, if given), read, rename, and delete them. Every request
goes through permissions.

Also the boards in the answers of the platform (manypens.core.registry.Content): in the workspace,
in the admin area, and in the action log, and the quota of the number of boards in a workspace
(draw.boards), which every place that creates a board applies: here, the import as a new board
(manypens.draw.boardio), and the MCP tools draw_create_board and draw_copy_board
(manypens.draw.mcp_tools)."""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from manypens.core import events
from manypens.core.auth import Db, error, require_csrf
from manypens.core.models import ACTOR_ACCOUNT, Account, Workspace, utcnow
from manypens.core.permissions import Action, Forbidden, NotFound, Role, check_workspace
from manypens.core.quotas import Limit, exceeded
from manypens.core.workspaces import Me, NameIn, checked_name, workspace_role

from . import folders
from .events import BOARD_CREATED, BOARD_DELETED, BOARD_RENAMED
from .models import Board

router = APIRouter(prefix="/api")

# The quota draw.boards: the number of boards in a workspace. There is no limit built in; its
# built-in value is the largest whole number that every JSON reader keeps exact (2^53 - 1), more
# boards than a workspace can have.
BOARDS_QUOTA = "draw.boards"
UNLIMITED_BOARDS = 2**53 - 1


def check_board(
    db: DbSession, account_id: uuid.UUID, board_id: uuid.UUID, action: Action, lock: bool = False
) -> tuple[Board, Role]:
    """The board and the role of the account in its workspace, if it allows the action. `lock`: the
    rows read are held until the end of the transaction (manypens.core.permissions.role_in)."""
    board = db.get(Board, board_id, with_for_update={"read": True} if lock else None)
    if board is None:
        raise NotFound
    return board, check_workspace(db, account_id, board.workspace_id, action, lock)


def board_for(db: Db, me: Account, board_id: uuid.UUID, action: Action) -> tuple[Board, Role]:
    """The board and the role of the account in its workspace if it may do `action` on it; otherwise
    the answer of the API: 404 not_found for a board it cannot see, 403 forbidden for one it may not
    do this on."""
    try:
        return check_board(db, me.id, board_id, action)
    except NotFound:
        raise error(404, "not_found") from None
    except Forbidden:
        raise error(403, "forbidden") from None


def board_json(board: Board) -> dict:
    return {
        "id": str(board.id),
        "workspaceId": str(board.workspace_id),
        "name": board.name,
        "folderId": None if board.folder_id is None else str(board.folder_id),
        "createdAt": board.created_at.isoformat(),
        "updatedAt": board.updated_at.isoformat(),
    }


class WorkspaceBoards:
    """The boards in the answers of the platform (manypens.core.registry.Content), from
    manypens.draw.tool."""

    count_field = "boardCount"

    def listing(self, db: DbSession, workspace_id: uuid.UUID) -> dict:
        boards = db.scalars(
            select(Board).where(Board.workspace_id == workspace_id).order_by(Board.name)
        ).all()
        # The folders come as a field of their own: a client that does not know them keeps the
        # list of boards as it was, with every board in it
        return {
            "boards": [board_json(b) for b in boards],
            "folders": folders.listing(db, workspace_id),
        }

    def counts(self, db: DbSession) -> dict[uuid.UUID, int]:
        return dict(
            db.execute(select(Board.workspace_id, func.count()).group_by(Board.workspace_id)).all()
        )

    def names(self, db: DbSession, workspace_id: uuid.UUID) -> dict[uuid.UUID, str]:
        return {
            b.id: b.name
            for b in db.scalars(select(Board).where(Board.workspace_id == workspace_id)).all()
        }


# --- The number of boards (quota draw.boards) -----------------------------------------------------


def boards_limit(app: Any, workspace_id: uuid.UUID, account_id: uuid.UUID | None) -> Limit:
    """The quota draw.boards of the quota policy for the workspace and the account that creates the
    board (None for an access key, which is no account). In the thread pool, before the writing
    transaction: a policy may take its time, and the write lock of SQLite is the lock of the whole
    database."""
    return app.state.quotas.limit(
        BOARDS_QUOTA, UNLIMITED_BOARDS, workspace_id=workspace_id, account_id=account_id
    )


class TooManyBoards(Exception):
    """The workspace has as many boards as the quota draw.boards allows."""

    def __init__(self, limit: Limit) -> None:
        super().__init__(f"at most {limit.value} boards")
        self.limit = limit


def board_count(db: DbSession, workspace_id: uuid.UUID) -> int:
    return (
        db.scalar(select(func.count()).select_from(Board).where(Board.workspace_id == workspace_id))
        or 0
    )


def check_room(db: DbSession, workspace_id: uuid.UUID, limit: Limit) -> None:
    """Whether the workspace has room for one more board; raises TooManyBoards otherwise. A check
    before work that takes long (reading a file, copying a board), without a lock: make_room
    decides."""
    if board_count(db, workspace_id) >= limit.value:
        raise TooManyBoards(limit)


def make_room(db: DbSession, workspace_id: uuid.UUID, limit: Limit) -> None:
    """In the transaction that creates the board, before it is added: lock the row of the workspace
    until the commit, then count its boards; raises TooManyBoards when the workspace has `limit`
    boards already.

    Two boards created in the same workspace at the same time cannot both pass: the second creation
    waits for the lock until the first has committed, and then counts its board (PostgreSQL: SELECT
    ... FOR NO KEY UPDATE, which does not stop other rows from referring to the workspace; SQLite:
    the write lock of the database, manypens.core.db)."""
    db.execute(
        select(Workspace.id).where(Workspace.id == workspace_id).with_for_update(key_share=True)
    )
    check_room(db, workspace_id, limit)


def too_many_boards(limit: Limit) -> HTTPException:
    """The answer at the limit of draw.boards, in the form of the other quotas: the code, the limit,
    and the message of the quota policy if it has one."""
    return exceeded(409, {"code": "too_many_boards", "limit": limit.value}, limit)


def board_created(request: Request, me: Account, board: Board) -> None:
    """The event draw.board.created (from the thread pool)."""
    created(request.app, events.actor(ACTOR_ACCOUNT, me.id, me.name), board)


def created(app: Any, actor: dict, board: Board, copied_from: uuid.UUID | None = None) -> None:
    """The event draw.board.created with the actor {kind, id, name} (from the thread pool); for a
    copy of a board with the ID of the original (copied_from), otherwise without that field."""
    copy = {} if copied_from is None else {"copied_from": str(copied_from)}
    app.state.events.emitter("draw").emit(
        BOARD_CREATED,
        actor=actor,
        workspace_id=str(board.workspace_id),
        board=events.ref(board.id, board.name),
        **copy,
    )


def renamed(app, actor: dict, board: Board, before: str) -> None:
    """The event draw.board.renamed, for a name that changed (from the thread pool)."""
    app.state.events.emitter("draw").emit(
        BOARD_RENAMED,
        actor=actor,
        workspace_id=str(board.workspace_id),
        board=events.ref(board.id, board.name),
        name_before=before,
    )


class NewBoardIn(NameIn):
    """A new board: its name, and the folder it goes into (None: no folder)."""

    folderId: uuid.UUID | None = None


@router.post(
    "/workspaces/{workspace_id}/boards", status_code=201, dependencies=[Depends(require_csrf)]
)
def create_board(
    workspace_id: uuid.UUID, body: NewBoardIn, request: Request, db: Db, me: Me
) -> dict:
    """A new, empty board, in the folder folderId if given (404 folder_not_found for a folder that
    is not one of the workspace); within the quota draw.boards (409 too_many_boards)."""
    workspace_role(db, me, workspace_id, Action.EDIT_CONTENT)
    name = checked_name(body.name)
    limit = boards_limit(request.app, workspace_id, me.id)
    board = Board(workspace_id=workspace_id, name=name, created_by=me.id)
    try:
        make_room(db, workspace_id, limit)
        folder = folders.held(db, workspace_id, body.folderId)
        board.folder_id = None if folder is None else folder.id
    except TooManyBoards as exc:
        db.rollback()
        raise too_many_boards(exc.limit) from None
    except folders.FolderMissing:
        db.rollback()
        raise error(404, "folder_not_found") from None
    db.add(board)
    db.commit()
    db.refresh(board)
    board_created(request, me, board)
    return board_json(board)


@router.get("/boards/{board_id}")
def get_board(board_id: uuid.UUID, db: Db, me: Me) -> dict:
    board, role = board_for(db, me, board_id, Action.VIEW)
    ws = db.get(Workspace, board.workspace_id)
    return {**board_json(board), "workspaceName": ws.name, "role": role}


@router.patch("/boards/{board_id}", dependencies=[Depends(require_csrf)])
def rename_board(board_id: uuid.UUID, body: NameIn, request: Request, db: Db, me: Me) -> dict:
    board_for(db, me, board_id, Action.EDIT_CONTENT)
    # The board is read again under its lock: it may have been renamed or deleted since the check of
    # the rights. A board deleted meanwhile is not found (404), as it would have been a moment
    # later.
    board = db.get(Board, board_id, with_for_update=True, populate_existing=True)
    if board is None:
        raise error(404, "not_found")
    before = board.name
    # The current name passes as it is stored even if the rule of names became stricter after it was
    # given (the rename form sends it unchanged when only saved); every other name has to follow the
    # rule. Whether it is the current name is decided under the lock, against the name stored at
    # that moment.
    given = body.name.strip()
    board.name = before if given == before else checked_name(body.name)
    board.updated_at = utcnow()
    db.commit()
    if board.name != before:
        renamed(request.app, events.actor(ACTOR_ACCOUNT, me.id, me.name), board, before)
    return board_json(board)


@router.delete("/boards/{board_id}", dependencies=[Depends(require_csrf)])
def delete_board(board_id: uuid.UUID, request: Request, db: Db, me: Me) -> dict:
    board, _ = board_for(db, me, board_id, Action.DELETE_CONTENT)
    workspace_id, ref = board.workspace_id, events.ref(board.id, board.name)
    db.delete(board)
    db.commit()
    request.app.state.events.emitter("draw").emit(
        BOARD_DELETED,
        actor=events.actor(ACTOR_ACCOUNT, me.id, me.name),
        workspace_id=str(workspace_id),
        board=ref,
    )
    return {"ok": True}
