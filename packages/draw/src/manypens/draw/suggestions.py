"""The suggestion mode: changes of agents to the elements of a board wait for a person.

While the mode is on for a board, the writing MCP tools (draw_create_elements, draw_update_elements,
draw_delete_elements, draw_create_mermaid) do not change the board. They run their change with the
same rules on a copy of it (`compute`: agent_edits and the check of the realtime channel, `stage`),
and store what it would change as a suggestion (models.Suggestion): per element its state before and
after, as stored in the board. People who may edit the board accept or reject it in the editor;
agents list and withdraw their own (manypens.draw.mcp_tools). People in the editor are never
affected, and with the mode off every change applies directly, as without it.

- Switch: the setting of the workspace (`WorkspaceSettings.agents_suggest`, owners, off by default)
  and the switch of a board (`BoardSettings.suggestions`, editors), which overrides it in either
  direction; None follows the workspace (`mode_on`).
- Accept: the server applies the suggestion in one change of the board (`Hub.change`, checked like
  every update, seen at once by everyone in the board). A suggestion is stale when an element it
  changes no longer looks as it did when it was made, or would land on a tab the board no longer has
  (`stale_ids`); a stale one is refused and can
  only be rejected. The editor of the person who accepted keeps a step in its undo history that
  writes the earlier states back.
- Reject drops it, withdraw (the agent) as well; neither changes the board.
- Limits: a board has at most OPEN_PER_BOARD open suggestions, an access key at most OPEN_PER_KEY
  in its workspace (the quotas draw.open_suggestions_per_board and draw.open_suggestions_per_key);
  a change beyond them is refused and stores nothing. A suggestion that was decided or withdrawn
  is deleted DECIDED_KEPT after that (`remove_decided`, with the removal of unused images,
  manypens.draw.unused); the action log keeps every decision.
- Every decision is in the action log of the workspace with the account as its actor and the agent
  of the suggestion (`log_decision`), and is reported as an event (draw.suggestion.*). Members in
  the board hear of every change of its suggestions over the realtime channel
  (Hub.suggestions_changed) and read them again.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Annotated, Any

from anyio import from_thread
from fastapi import APIRouter, Depends, HTTPException, Request
from pycrdt import Doc, Map
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DbSession
from starlette.concurrency import run_in_threadpool

from manypens.core import events
from manypens.core.agents import Agent
from manypens.core.auth import Db, error, require_account, require_csrf
from manypens.core.models import ACTOR_ACCOUNT, Account, AgentAction, ApiKey, utcnow
from manypens.core.permissions import Action, Forbidden, NotFound, check_workspace
from manypens.core.quotas import Limit

from . import tabs
from .boards import board_for
from .events import SUGGESTION_ACCEPTED, SUGGESTION_REJECTED
from .models import Board, BoardSettings, Suggestion, WorkspaceSettings

router = APIRouter(prefix="/api")
Me = Annotated[Account, Depends(require_account)]

OPEN = "open"
ACCEPTED = "accepted"
REJECTED = "rejected"
WITHDRAWN = "withdrawn"
STATUSES = (OPEN, ACCEPTED, REJECTED, WITHDRAWN)
NOTE_MAX = 200
# Open suggestions at most, per board and per access key in its workspace: each one may hold a
# change of a whole board, so that without a limit one key could fill the database. The built-in
# values of the quotas OPEN_PER_BOARD_QUOTA and OPEN_PER_KEY_QUOTA.
OPEN_PER_BOARD_QUOTA = "draw.open_suggestions_per_board"
OPEN_PER_BOARD = 50
OPEN_PER_KEY_QUOTA = "draw.open_suggestions_per_key"
OPEN_PER_KEY = 200
# How long a decided or withdrawn suggestion is kept after its decision
DECIDED_KEPT = timedelta(days=30)
# Rows per transaction of the removal
REMOVE_BATCH = 500
# The action log names a decision of a person with these actions (tool draw, actor the account)
ACTION_ACCEPTED = "suggestion_accepted"
ACTION_REJECTED = "suggestion_rejected"


class Stale(Exception):
    """The board changed since the suggestion was made: its elements no longer look as they did."""

    def __init__(self, ids: list[str]) -> None:
        super().__init__(", ".join(ids))
        self.ids = ids


# --- Switch ---------------------------------------------------------------------------------------


def workspace_mode(db: DbSession, workspace_id: uuid.UUID) -> bool:
    """The suggestion mode of the workspace (off without a row)."""
    found = db.get(WorkspaceSettings, workspace_id)
    return bool(found and found.agents_suggest)


def board_switch(db: DbSession, board_id: uuid.UUID) -> bool | None:
    """The switch of the board: True or False overrides the workspace, None follows it."""
    found = db.get(BoardSettings, board_id)
    return None if found is None else found.suggestions


def mode_on(db: DbSession, workspace_id: uuid.UUID, board_id: uuid.UUID) -> bool:
    """Whether changes of agents to this board become suggestions."""
    switch = board_switch(db, board_id)
    return workspace_mode(db, workspace_id) if switch is None else switch


# --- Making a suggestion (in the thread pool, on a copy of the board) -----------------------------


def states(doc: Doc) -> dict[str, Any]:
    """Every element of the document as it is stored (style as an object), by ID."""
    if "elements" not in doc:
        return {}
    return doc.get("elements", type=Map).to_py() or {}


def compute(state: list[bytes], fn) -> tuple[Any, list[dict]]:
    """Run the change `fn(doc)` on a copy of the board built from `state` (Hub.snapshot), checked
    like every update of the realtime channel, and return its result and what it changes: a list of
    {op, id, before, after}, in the order of the elements of the board after the change. Raises as
    the change would (invalid elements, the check of the channel); the board itself stays as it
    is."""
    from .realtime import stage

    doc = Doc()
    for update in state:
        doc.apply_update(update)
    before = states(doc)
    result = None

    def write(target: Doc) -> None:
        nonlocal result
        with target.transaction():
            result = fn(target)

    stage(doc, write)
    after = states(doc)
    changes = []
    for eid in list(after) + [e for e in before if e not in after]:
        old, new = before.get(eid), after.get(eid)
        if old == new:
            continue
        op = "create" if old is None else "delete" if new is None else "update"
        changes.append({"op": op, "id": eid, "before": old, "after": new})
    return result, changes


# --- Applying (in a change of the board) ----------------------------------------------------------


def stale_ids(
    states: dict[str, Any], changes: list[dict], tab_ids: set[str] | None = None
) -> list[str]:
    """The elements of the suggestion that look different in the board now than when it was made
    (`states`: every element of the board as stored), and, with `tab_ids` (the tabs of the board
    now), those it would create on a tab that was deleted since: they would land on the first tab.
    An element it changes went with its tab, which the comparison with `before` already finds."""
    out = [c["id"] for c in changes if states.get(c["id"]) != c["before"]]
    if tab_ids is not None:
        out += [
            c["id"]
            for c in changes
            if c["op"] == "create"
            and c["id"] not in out
            and c["after"].get("tab", tabs.MAIN) not in tab_ids
        ]
    return out


def tab_ids(doc: Doc) -> set[str]:
    """The IDs of the tabs of the board now (with the implicit first tab of a board without any)."""
    return {tab.id for tab in tabs.of(doc)}


def _style_map(style: dict) -> Map:
    return Map(dict(style))


def _write(target: Map, eid: str, before: dict | None, after: dict) -> None:
    """Write the state `after` of an element, as the editor stores it: a new element as a Y.Map with
    `style` as a Y.Map; an existing one field by field (only what differs), so that the change of
    each field stays its own and the undo of the editor restores exactly these fields."""
    if before is None or eid not in target:
        fields = {k: (_style_map(v) if k == "style" else v) for k, v in after.items()}
        target[eid] = Map(fields)
        return
    m = target[eid]
    for k in [k for k in list(m.keys()) if k not in after]:
        del m[k]
    for k, v in after.items():
        if k == "style" and isinstance(v, dict) and isinstance(m.get("style"), Map):
            style = m["style"]
            for sk in [sk for sk in list(style.keys()) if sk not in v]:
                del style[sk]
            for sk, sv in v.items():
                if style.get(sk) != sv:
                    style[sk] = sv
        elif k == "style":
            m[k] = _style_map(v)
        elif m.get(k) != v:
            m[k] = v


def apply(doc: Doc, changes: list[dict]) -> list[str]:
    """Apply the changes of a suggestion to the document (in its transaction); raises Stale, before
    anything is written, if an element no longer looks as it did. Result: the IDs it changed."""
    if stale := stale_ids(states(doc), changes, tab_ids(doc)):
        raise Stale(stale)
    if "elements" not in doc:
        doc["elements"] = Map()
    target = doc.get("elements", type=Map)
    for change in changes:
        eid, after = change["id"], change["after"]
        if after is None:
            if eid in target:
                del target[eid]
        else:
            _write(target, eid, change["before"], after)
    return [c["id"] for c in changes]


# --- Rows and answers -----------------------------------------------------------------------------


def counts(changes: list[dict]) -> dict[str, int]:
    """How many elements the suggestion creates, changes, and deletes."""
    out = {"create": 0, "update": 0, "delete": 0}
    for change in changes:
        out[change["op"]] += 1
    return out


class TooMany(Exception):
    """The board or the key has as many open suggestions as its limit allows."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def limits_of(app: Any, key: dict) -> tuple[Limit, Limit]:
    """The limits of open suggestions for the workspace of the key: per board, per key. In the
    thread pool, before the writing transaction: a policy may take its time."""
    quotas = app.state.quotas
    return (
        quotas.limit(OPEN_PER_BOARD_QUOTA, OPEN_PER_BOARD, workspace_id=key["workspace_id"]),
        quotas.limit(OPEN_PER_KEY_QUOTA, OPEN_PER_KEY, workspace_id=key["workspace_id"]),
    )


def _open_count(db: DbSession, *where: Any) -> int:
    return db.scalar(select(func.count()).select_from(Suggestion).where(*where)) or 0


def store(
    db: DbSession,
    key: dict,
    board_id: uuid.UUID,
    tool: str,
    note: str | None,
    changes: list[dict],
    limits: tuple[Limit, Limit] | None = None,
) -> Suggestion:
    """Store a new open suggestion of the key (and the agent it acts as); the caller commits. With
    `limits` (limits_of), TooMany if the board or the key has as many open suggestions as they
    allow. The board is locked for the count, so that two suggestions to the same board at the same
    time do not both find room for one more; suggestions of one key to different boards at the same
    time may pass the limit of the key by as many, which keeps it a bound all the same."""
    if limits is not None:
        per_board, per_key = limits
        db.get(Board, board_id, with_for_update=True)
        if _open_count(db, Suggestion.board_id == board_id, Suggestion.status == OPEN) >= (
            per_board.value
        ):
            raise TooMany(
                per_board.message
                or f"The board has {per_board.value} open suggestions, as many as it may have: "
                "a person accepts or rejects some of them, or the agent withdraws its own, before "
                "it takes a further one. Nothing changed."
            )
        if (
            _open_count(
                db,
                Suggestion.workspace_id == key["workspace_id"],
                Suggestion.key_id == key["id"],
                Suggestion.status == OPEN,
            )
            >= per_key.value
        ):
            raise TooMany(
                per_key.message
                or f"This access key has {per_key.value} open suggestions, as many as it may have: "
                "people decide some of them, or the agent withdraws its own, before it makes a "
                "further one. Nothing changed."
            )
    agent = key.get("agent")
    row = Suggestion(
        board_id=board_id,
        workspace_id=key["workspace_id"],
        key_id=key["id"],
        key_name=key["name"],
        agent_id=agent["id"] if agent else None,
        agent_name=agent["name"] if agent else None,
        agent_color=(agent.get("color") or None) if agent else None,
        tool=tool,
        note=note or None,
        changes=changes,
        status=OPEN,
    )
    db.add(row)
    db.flush()
    return row


def remove_decided(sessionmaker: Callable[[], DbSession], now: datetime | None = None) -> int:
    """Delete the suggestions that were decided or withdrawn DECIDED_KEPT ago or earlier, in
    transactions of at most REMOVE_BATCH rows; their number. Runs in a thread."""
    before = (now or utcnow()) - DECIDED_KEPT
    query = select(Suggestion.id).where(
        Suggestion.status != OPEN,
        Suggestion.decided_at.is_not(None),
        Suggestion.decided_at <= before,
    )
    removed = 0
    while True:
        with sessionmaker() as db, db.begin():
            batch = db.scalars(query.limit(REMOVE_BATCH)).all()
            if batch:
                db.execute(delete(Suggestion).where(Suggestion.id.in_(batch)))
        removed += len(batch)
        if len(batch) < REMOVE_BATCH:
            return removed


def author(row: Suggestion) -> str:
    """Who made the suggestion: the agent, or the access key that acted without one."""
    return row.agent_name or row.key_name


def suggestion_json(row: Suggestion, with_changes: bool = True) -> dict:
    out = {
        "id": str(row.id),
        "boardId": str(row.board_id),
        "status": row.status,
        "author": author(row),
        "agent": None
        if row.agent_id is None
        else {"id": str(row.agent_id), "name": row.agent_name, "color": row.agent_color or ""},
        "key": {"id": None if row.key_id is None else str(row.key_id), "name": row.key_name},
        "tool": row.tool,
        "note": row.note,
        "counts": counts(row.changes),
        "createdAt": row.created_at.isoformat(),
        "decidedAt": row.decided_at.isoformat() if row.decided_at else None,
    }
    if with_changes:
        out["changes"] = row.changes
    return out


def event_ref(row: Suggestion) -> dict:
    """The suggestion in the events: its ID, who made it (the agent or the key), and its counts."""
    return {
        "id": str(row.id),
        "author": events.ref(row.agent_id or row.key_id, author(row)),
        "counts": counts(row.changes),
    }


def log_decision(
    db: DbSession,
    row: Suggestion,
    account_id: uuid.UUID,
    account_name: str,
    board: Board,
    action: str,
) -> None:
    """The decision of a person in the action log of the workspace: the account as its actor, the
    key and the agent of the suggestion (as they are still known), the board as its target, the
    elements, and the ID of the suggestion as its message."""
    key = db.get(ApiKey, row.key_id) if row.key_id else None
    agent = db.get(Agent, row.agent_id) if row.agent_id else None
    db.add(
        AgentAction(
            workspace_id=row.workspace_id,
            actor_kind=ACTOR_ACCOUNT,
            actor_id=str(account_id),
            key_id=key.id if key else None,
            key_name=row.key_name,
            key_prefix=key.prefix if key else "",
            tool="draw",
            action=action,
            target_id=board.id,
            target_name=board.name,
            item_ids=[c["id"] for c in row.changes][:1000],
            result="ok",
            message=str(row.id),
            agent_id=agent.id if agent else None,
            agent_name=row.agent_name,
            account_name=account_name,
        )
    )


# --- Web API --------------------------------------------------------------------------------------


def _member(db: DbSession, me: Account, workspace_id: uuid.UUID, action: Action) -> None:
    try:
        check_workspace(db, me.id, workspace_id, action)
    except NotFound:
        raise error(404, "not_found") from None
    except Forbidden:
        raise error(403, "forbidden") from None


def _not_a_guest(me: Account) -> None:
    """Guests of the demo workspace edit the content but neither see the suggestions of agents (they
    name access keys and agents) nor switch the mode or decide them: 403, as the editor does not
    offer them either."""
    if me.guest:
        raise error(403, "forbidden")


class WorkspaceModeIn(BaseModel):
    enabled: bool


@router.get("/workspaces/{workspace_id}/suggestion-settings")
def read_workspace_mode(workspace_id: uuid.UUID, db: Db, me: Me) -> dict:
    """The suggestion mode of the workspace; every member reads it."""
    _member(db, me, workspace_id, Action.VIEW)
    return {"enabled": workspace_mode(db, workspace_id)}


@router.put("/workspaces/{workspace_id}/suggestion-settings", dependencies=[Depends(require_csrf)])
def set_workspace_mode(
    request: Request, workspace_id: uuid.UUID, body: WorkspaceModeIn, db: Db, me: Me
) -> dict:
    """Owners switch the suggestion mode of the workspace. Switching it off keeps the open
    suggestions; people still accept or reject them."""
    _member(db, me, workspace_id, Action.MANAGE)
    values = {"agents_suggest": body.enabled, "updated_by": me.id, "updated_at": utcnow()}
    found = db.get(WorkspaceSettings, workspace_id)
    if found is None:
        db.add(WorkspaceSettings(workspace_id=workspace_id, **values))
        try:
            db.commit()
        except IntegrityError:  # another owner stored the first row at the same moment
            db.rollback()
            found = db.get(WorkspaceSettings, workspace_id)
    if found is not None:
        for name, value in values.items():
            setattr(found, name, value)
        db.commit()
    # The editors open on boards of the workspace show the mode: they read it again
    boards = db.scalars(select(Board.id).where(Board.workspace_id == workspace_id)).all()
    hub = request.app.state.hub
    from_thread.run_sync(lambda: [hub.suggestions_changed(b) for b in boards])
    return {"enabled": body.enabled}


def _board_mode(db: DbSession, board: Board) -> dict:
    switch = board_switch(db, board.id)
    workspace = workspace_mode(db, board.workspace_id)
    return {
        "board": switch,
        "workspace": workspace,
        "enabled": workspace if switch is None else switch,
    }


class BoardModeIn(BaseModel):
    # True or False overrides the workspace, None follows it
    enabled: bool | None


@router.get("/boards/{board_id}/suggestions")
def list_suggestions(board_id: uuid.UUID, db: Db, me: Me) -> dict:
    """The open suggestions of the board, oldest first, with their changes, and the mode of the
    board; every member reads them, a guest does not."""
    board, _ = board_for(db, me, board_id, Action.VIEW)
    _not_a_guest(me)
    rows = db.scalars(
        select(Suggestion)
        .where(Suggestion.board_id == board.id, Suggestion.status == OPEN)
        .order_by(Suggestion.created_at, Suggestion.id)
    ).all()
    return {"mode": _board_mode(db, board), "suggestions": [suggestion_json(r) for r in rows]}


@router.put("/boards/{board_id}/suggestion-mode", dependencies=[Depends(require_csrf)])
def set_board_mode(
    request: Request, board_id: uuid.UUID, body: BoardModeIn, db: Db, me: Me
) -> dict:
    """Editors switch the suggestion mode of the board: on, off, or as the workspace (null); a guest
    does not."""
    board, _ = board_for(db, me, board_id, Action.EDIT_CONTENT)
    _not_a_guest(me)
    values = {"suggestions": body.enabled, "updated_by": me.id, "updated_at": utcnow()}
    found = db.get(BoardSettings, board.id)
    if found is None:
        db.add(BoardSettings(board_id=board.id, **values))
        try:
            db.commit()
        except IntegrityError:  # another editor stored the first row at the same moment
            db.rollback()
            found = db.get(BoardSettings, board.id)
    if found is not None:
        for name, value in values.items():
            setattr(found, name, value)
        db.commit()
    # A plain route runs in a worker thread; the members in the board are told in the event loop
    from_thread.run_sync(request.app.state.hub.suggestions_changed, board.id)
    return _board_mode(db, board)


def _status(app, suggestion_id: uuid.UUID) -> str | None:
    with app.state.sessionmaker() as db:
        row = db.get(Suggestion, suggestion_id)
        return None if row is None else row.status


def _conflict(code: str, **more: Any) -> HTTPException:
    return HTTPException(status_code=409, detail={"code": code, **more})


async def _decide(
    request: Request, board_id: uuid.UUID, suggestion_id: uuid.UUID, me: Account, accept: bool
) -> dict:
    """Accept or reject an open suggestion of the board (who may edit the board). Accepting applies
    it in one change of the board, refused with 409 stale (and the IDs of the elements) if the board
    changed since; rejecting drops it. A suggestion that is no longer open: 409 not_open. A guest
    decides none (403)."""
    app = request.app
    account_id, account_name = me.id, me.name

    def load() -> tuple[str, list[dict]]:
        with app.state.sessionmaker() as db:
            board, _ = board_for(db, me, board_id, Action.EDIT_CONTENT)
            _not_a_guest(me)
            row = db.get(Suggestion, suggestion_id)
            if row is None or row.board_id != board.id:
                raise error(404, "not_found")
            if row.status != OPEN:
                raise _conflict("not_open")
            return board.name, row.changes

    board_name, changes = await run_in_threadpool(load)

    def decide(status: str) -> dict:
        """Mark the suggestion decided, if it is still open, with the entry of the action log; the
        permission is checked again in the same transaction."""
        with app.state.sessionmaker() as db, db.begin():
            board, _ = board_for(db, me, board_id, Action.EDIT_CONTENT)
            found = db.get(Suggestion, suggestion_id, with_for_update=True)
            if found is None or found.status != OPEN:
                raise _conflict("not_open")
            found.status = status
            found.decided_at = utcnow()
            found.decided_by = account_id
            action = ACTION_ACCEPTED if status == ACCEPTED else ACTION_REJECTED
            log_decision(db, found, account_id, account_name, board, action)
            db.flush()
            return {
                "json": suggestion_json(found),
                "ref": event_ref(found),
                "ws": found.workspace_id,
            }

    decided: list[dict] = []
    if accept:

        async def storing() -> None:
            # Decided right before the change is stored, while the board is held, so that the
            # suggestion is applied at most once. If storing then fails (a server error), the
            # suggestion stays accepted without being applied: deliberately, rather than twice.
            decided.append(await run_in_threadpool(decide, ACCEPTED))

        try:
            await app.state.hub.change(board_id, lambda doc: apply(doc, changes), storing)
        except Stale as exc:
            # A second accept of the same suggestion waits for the board and then finds its
            # elements changed by the first one: it is no longer open rather than stale
            if await run_in_threadpool(_status, app, suggestion_id) != OPEN:
                raise _conflict("not_open") from None
            raise _conflict("stale", ids=exc.ids) from None
        if not decided:  # nothing to write: the board already looks like the suggestion
            decided.append(await run_in_threadpool(decide, ACCEPTED))
    else:
        decided.append(await run_in_threadpool(decide, REJECTED))
    app.state.hub.suggestions_changed(board_id)
    app.state.events.emitter("draw").emit(
        SUGGESTION_ACCEPTED if accept else SUGGESTION_REJECTED,
        actor=events.actor(ACTOR_ACCOUNT, account_id, account_name),
        workspace_id=str(decided[0]["ws"]),
        board=events.ref(board_id, board_name),
        suggestion=decided[0]["ref"],
    )
    return {"suggestion": decided[0]["json"]}


@router.post(
    "/boards/{board_id}/suggestions/{suggestion_id}/accept", dependencies=[Depends(require_csrf)]
)
async def accept(request: Request, board_id: uuid.UUID, suggestion_id: uuid.UUID, me: Me) -> dict:
    return await _decide(request, board_id, suggestion_id, me, True)


@router.post(
    "/boards/{board_id}/suggestions/{suggestion_id}/reject", dependencies=[Depends(require_csrf)]
)
async def reject(request: Request, board_id: uuid.UUID, suggestion_id: uuid.UUID, me: Me) -> dict:
    return await _decide(request, board_id, suggestion_id, me, False)
