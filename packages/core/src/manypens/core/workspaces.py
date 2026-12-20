"""Workspaces and members over REST. Every request goes through permissions.

What a workspace holds besides its members (in GET /api/workspaces/{id}, the admin area, and the
action log) comes from the tools of the platform: app.state.registry asks every tool
(manypens.core.registry.Content)."""

import uuid
from collections.abc import Sequence
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import exists, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased
from starlette.concurrency import run_in_threadpool

from . import apikeys, events, security
from .auth import Db, error, require_account, require_csrf, require_person
from .models import ACTOR_ACCOUNT, Account, Membership, Workspace
from .permissions import MEMBER_ROLES, Action, Forbidden, NotFound, Role, check_workspace

router = APIRouter(prefix="/api")
Me = Annotated[Account, Depends(require_account)]
# A person, not a guest of the demo workspace (manypens.core.demo)
Person = Annotated[Account, Depends(require_person)]
NAME_MAX = 100


def checked_name(value: str) -> str:
    """The name of a workspace or a board: without leading and trailing white space, 1 to NAME_MAX
    characters, and without control characters (422 name_control_characters): a name is one line of
    text, and a database cannot store every one of them (PostgreSQL no NUL, neither an unpaired
    surrogate). Neither may it hold a line or paragraph separator or a control that embeds,
    overrides, or isolates a direction of the text (security.has_name_control_characters). The rule
    applies when a name is given; names stored before stay as they are."""
    name = value.strip()
    if not name or len(name) > NAME_MAX:
        raise error(422, "name_invalid")
    if security.has_name_control_characters(name):
        raise error(422, "name_control_characters")
    return name


def workspace_role(db: Db, me: Account, workspace_id: uuid.UUID, action: Action) -> Role:
    """The role of the account in the workspace if it may do `action` there; otherwise the answer of
    the API: 404 not_found for a workspace it cannot see, 403 forbidden for one it may not do this
    in."""
    try:
        return check_workspace(db, me.id, workspace_id, action)
    except NotFound:
        raise error(404, "not_found") from None
    except Forbidden:
        raise error(403, "forbidden") from None


def members_of(
    db: Db, workspace_ids: Sequence[uuid.UUID] | None = None
) -> dict[uuid.UUID, list[dict]]:
    """The members of the given workspaces (None: of all), each with the valid keys and connections
    they created there: two queries however many workspaces and members there are. The guests of
    the demo workspace (manypens.core.demo) are no members to list."""
    q = (
        select(Membership.workspace_id, Account, Membership.role)
        .join(Membership, Membership.account_id == Account.id)
        .where(Account.guest.is_(False))
        .order_by(Account.name, Account.email)
    )
    if workspace_ids is not None:
        q = q.where(Membership.workspace_id.in_(workspace_ids))
    rows = db.execute(q).all()
    counts = apikeys.active_counts(db, workspace_ids)
    members: dict[uuid.UUID, list[dict]] = {w: [] for w in workspace_ids or ()}
    for workspace_id, a, role in rows:
        members.setdefault(workspace_id, []).append(
            {
                "accountId": str(a.id),
                "name": a.name,
                "email": a.email,
                "role": role,
                "activeKeys": counts.keys(a.id, workspace_id),
                "activeConnections": counts.connections(a.id, workspace_id),
            }
        )
    return members


def members_json(db: Db, workspace_id: uuid.UUID) -> list[dict]:
    return members_of(db, [workspace_id])[workspace_id]


# --- Workspaces -----------------------------------------------------------------------------------


class NameIn(BaseModel):
    name: security.Name


@router.get("/workspaces")
def list_workspaces(db: Db, me: Me) -> dict:
    rows = db.execute(
        select(Workspace, Membership.role)
        .join(Membership, Membership.workspace_id == Workspace.id)
        .where(Membership.account_id == me.id)
        .order_by(Workspace.name)
    ).all()
    return {"workspaces": [{"id": str(w.id), "name": w.name, "role": role} for w, role in rows]}


@router.post("/workspaces", status_code=201, dependencies=[Depends(require_csrf)])
def create_workspace(body: NameIn, db: Db, me: Person) -> dict:
    ws = Workspace(name=checked_name(body.name))
    db.add(ws)
    db.flush()
    db.add(Membership(workspace_id=ws.id, account_id=me.id, role=Role.OWNER))
    db.commit()
    return {"id": str(ws.id), "name": ws.name, "role": Role.OWNER}


@router.patch("/workspaces/{workspace_id}", dependencies=[Depends(require_csrf)])
async def rename_workspace(
    workspace_id: uuid.UUID, body: NameIn, request: Request, db: Db, me: Me
) -> dict:
    """Give the workspace a new name; owners only. The event comes only when the name changed."""

    def store() -> tuple[str, str, Role]:
        role = workspace_role(db, me, workspace_id, Action.MANAGE)
        ws = db.get(Workspace, workspace_id)
        before = ws.name
        ws.name = checked_name(body.name)
        db.commit()
        return before, ws.name, role

    before, name, role = await run_in_threadpool(store)
    if name != before:
        await request.app.state.events.emitter("core").publish(
            events.WORKSPACE_RENAMED,
            actor=events.actor(ACTOR_ACCOUNT, me.id, me.name),
            workspace=events.ref(workspace_id, name),
            name_before=before,
        )
    return {"id": str(workspace_id), "name": name, "role": role}


@router.get("/workspaces/{workspace_id}")
def get_workspace(workspace_id: uuid.UUID, request: Request, db: Db, me: Me) -> dict:
    role = workspace_role(db, me, workspace_id, Action.VIEW)
    ws = db.get(Workspace, workspace_id)
    content = request.app.state.registry.listing(db, workspace_id)  # what the tools hold in it
    return {
        "id": str(ws.id),
        "name": ws.name,
        "role": role,
        # A guest sees no members: the list holds the addresses of the people of the workspace
        "members": [] if role == Role.GUEST else members_json(db, workspace_id),
        **content,
    }


# --- Members --------------------------------------------------------------------------------------


class MemberIn(BaseModel):
    email: security.Email
    role: Role


class RoleIn(BaseModel):
    role: Role


def member_role(role: Role) -> Role:
    """A role a person gives: every role but guest, which only the guest accounts of the demo
    workspace have (422 role_invalid)."""
    if role not in MEMBER_ROLES:
        raise error(422, "role_invalid")
    return role


def _lock_owners(db: Db, workspace_id: uuid.UUID) -> int:
    """Lock the memberships of the workspace until the commit and count the owners, so that no
    concurrent change can remove the last owner."""
    rows = db.scalars(
        select(Membership).where(Membership.workspace_id == workspace_id).with_for_update()
    ).all()
    return sum(1 for m in rows if m.role == Role.OWNER)


def _workspace_ref(db: Db, workspace_id: uuid.UUID) -> dict:
    ws = db.get(Workspace, workspace_id)
    return events.ref(workspace_id, ws.name if ws is not None else None)


def addable_account(db: Db, me: Account, email: str) -> Account | None:
    """The account with this address that `me` may add to a workspace: an enabled account that
    already shares a workspace with `me`, whose address `me` can see in its member lists anyway; for
    an administrator, who sees every account in the admin area, any enabled account. One query
    whatever the outcome, so that neither the answer nor its time tells an account that does not
    exist from one that is disabled or shares no workspace with `me`."""
    query = select(Account).where(
        Account.email == email, Account.disabled.is_(False), Account.guest.is_(False)
    )
    if not me.is_admin:
        theirs, mine = aliased(Membership), aliased(Membership)
        query = query.where(
            exists().where(
                theirs.account_id == Account.id,
                mine.account_id == me.id,
                mine.workspace_id == theirs.workspace_id,
            )
        )
    return db.scalar(query)


@router.post(
    "/workspaces/{workspace_id}/members", status_code=201, dependencies=[Depends(require_csrf)]
)
def add_member(workspace_id: uuid.UUID, body: MemberIn, request: Request, db: Db, me: Me) -> dict:
    """Add an account by its email address. Whether an account exists for an address is not
    revealed: an address without an account, a disabled account, and one that `me` may not add
    (addable_account) all get the same answer, 404 no_addable_account. An address with a control
    character (NUL, ...) is invalid, 422 email_invalid, as everywhere else an address is entered; no
    account can have one. An account that is a member already gets 409 already_member, also when a
    request at the same time added it between the check and the commit."""
    workspace_role(db, me, workspace_id, Action.MANAGE)
    member_role(body.role)
    email = body.email.strip().lower()
    if security.has_control_characters(email):
        raise error(422, "email_invalid")
    account = addable_account(db, me, email)
    if account is None:
        raise error(404, "no_addable_account")
    account_id = account.id
    if db.get(Membership, (workspace_id, account_id)):
        raise error(409, "already_member")
    db.add(Membership(workspace_id=workspace_id, account_id=account_id, role=body.role))
    try:
        db.commit()
    except IntegrityError:
        # Two requests passed the check above at the same time and the other one committed first:
        # its membership stands (with its role), this one adds nothing. Any other conflict (the
        # workspace or the account was deleted meanwhile) is not answered as already_member.
        db.rollback()  # expires `account`, which may be gone now: look up by the ID taken before
        if db.get(Membership, (workspace_id, account_id)):
            raise error(409, "already_member") from None
        raise
    request.app.state.events.emitter("core").emit(
        events.MEMBER_ADDED,
        actor=events.actor(ACTOR_ACCOUNT, me.id, me.name),
        workspace=_workspace_ref(db, workspace_id),
        account=events.ref(account.id, account.name),
        role=str(body.role),
    )
    return {"members": members_json(db, workspace_id)}


def _membership(db: Db, workspace_id: uuid.UUID, account_id: uuid.UUID) -> Membership:
    """The membership of the account, locked; a guest of the demo workspace is no member a person
    changes (404, as it is in no list)."""
    m = db.get(Membership, (workspace_id, account_id), with_for_update=True)
    if m is None or m.role == Role.GUEST:
        raise error(404, "not_found")
    return m


@router.patch(
    "/workspaces/{workspace_id}/members/{account_id}", dependencies=[Depends(require_csrf)]
)
async def change_role(
    workspace_id: uuid.UUID, account_id: uuid.UUID, body: RoleIn, request: Request, db: Db, me: Me
) -> dict:
    # The database work runs in the thread pool: it waits for the lock of the memberships (on SQLite
    # the write lock of the database), and in the event loop that would stop every realtime channel
    # meanwhile. The realtime channels of the tools are told from the event loop after the commit.
    member_role(body.role)

    def store() -> tuple[str, list[str]]:
        workspace_role(db, me, workspace_id, Action.MANAGE)
        owners = _lock_owners(db, workspace_id)
        m = _membership(db, workspace_id, account_id)
        if m.role == Role.OWNER and body.role != Role.OWNER and owners <= 1:
            raise error(409, "last_owner")
        before = m.role
        revoked: list[str] = []
        if m.role == Role.OWNER and body.role != Role.OWNER:  # only owners manage keys
            revoked = apikeys.revoke_keys_of(
                db, account_id, workspace_id, apikeys.REASON_OWNER_ROLE_REMOVED, connections=False
            )
        # An OAuth connection never has more rights than its account: those above the new role go
        revoked += apikeys.revoke_connections_above(db, account_id, workspace_id, Role(body.role))
        m.role = body.role
        db.commit()
        return before, revoked

    before, revoked = await run_in_threadpool(store)
    changed = before != body.role
    apikeys.forget_agents(request.app.state.registry, revoked)
    if changed:  # open realtime connections continue with the new role at once
        await request.app.state.registry.role_changed(account_id, workspace_id, Role(body.role))

        def reported() -> tuple[dict, dict]:
            member = db.get(Account, account_id)
            return _workspace_ref(db, workspace_id), events.ref(
                account_id, member.name if member else None
            )

        workspace, member = await run_in_threadpool(reported)
        await request.app.state.events.emitter("core").publish(
            events.ROLE_CHANGED,
            actor=events.actor(ACTOR_ACCOUNT, me.id, me.name),
            workspace=workspace,
            account=member,
            role_before=str(Role(before)),
            role=str(body.role),
        )
    return {"members": await run_in_threadpool(members_json, db, workspace_id)}


@router.delete(
    "/workspaces/{workspace_id}/members/{account_id}", dependencies=[Depends(require_csrf)]
)
async def remove_member(
    workspace_id: uuid.UUID, account_id: uuid.UUID, request: Request, db: Db, me: Me
) -> dict:
    # Database work in the thread pool, the realtime channel is told from the event loop (as in
    # change_role).
    def store() -> tuple[Role, list[str], dict, dict]:
        workspace_role(db, me, workspace_id, Action.MANAGE)
        owners = _lock_owners(db, workspace_id)
        m = _membership(db, workspace_id, account_id)
        if m.role == Role.OWNER and owners <= 1:
            raise error(409, "last_owner")
        before = Role(m.role)
        member = db.get(Account, account_id)
        # The names as they are at the removal, for the event
        reported = (
            _workspace_ref(db, workspace_id),
            events.ref(account_id, member.name if member else None),
        )
        revoked = apikeys.revoke_keys_of(
            db, account_id, workspace_id, apikeys.REASON_REMOVED_FROM_WORKSPACE
        )
        db.delete(m)
        db.commit()
        return before, revoked, *reported

    before, revoked, workspace, member = await run_in_threadpool(store)
    apikeys.forget_agents(request.app.state.registry, revoked)
    await request.app.state.registry.role_changed(
        account_id, workspace_id, None
    )  # access ends at once
    await request.app.state.events.emitter("core").publish(
        events.MEMBER_REMOVED,
        actor=events.actor(ACTOR_ACCOUNT, me.id, me.name),
        workspace=workspace,
        account=member,
        role_before=str(before),
    )
    return {"members": await run_in_threadpool(members_json, db, workspace_id)}
