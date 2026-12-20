"""Admin area: all workspaces with members and roles, all accounts, the admin log, and, without an
SMTP server, reset links for accounts. For administrators only; every other account gets 403, a
request without a session 401 (require_admin)."""

import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from starlette.concurrency import run_in_threadpool

from . import apikeys, events, passwords
from .adminlog import entry_json
from .auth import (
    Db,
    error,
    forget_sessions_of,
    require_admin,
    require_csrf,
    require_password_sign_in,
)
from .mail import smtp_configured
from .models import ACTOR_ACCOUNT, Account, AdminAction, Membership, Session, Workspace
from .registry import Tool
from .workspaces import members_of

log = logging.getLogger("manypens.admin")
router = APIRouter(prefix="/api/admin")
Admin = Annotated[Account, Depends(require_admin)]
# The newest entries of the admin log that GET /api/admin/actions shows.
LOG_ENTRIES = 500


def acting(account: Account) -> dict:
    """An account as the actor of an event (manypens.core.events.actor)."""
    return events.actor(ACTOR_ACCOUNT, account.id, account.name)


def admin_account_json(a: Account) -> dict:
    return {
        "id": str(a.id),
        "name": a.name,
        "email": a.email,
        "isAdmin": a.is_admin,
        "disabled": a.disabled,
        "createdAt": a.created_at.isoformat(),
    }


def tool_title(tool: Tool) -> dict[str, str]:
    """The display name of a tool per language, as GET /api/tools gives it; its name for a tool
    without pages."""
    return (
        dict(tool.interface.title)
        if tool.interface is not None and tool.interface.title
        else {"en": tool.name}
    )


@router.get("/workspaces")
def list_all_workspaces(request: Request, db: Db, admin: Admin) -> dict:
    """List every workspace of the instance with its members and their roles, including workspaces
    the admin is not a member of. Per tool that holds content, the number of its items: in the field
    the tool names ("<item>Count") and in `counts`, with the name and the display name of the tool,
    so that the web interface names the items of every tool without knowing what they are."""
    # per tool its field and the number of its items per workspace (manypens.core.registry.Content)
    counts = request.app.state.registry.tool_counts(db)
    rows = db.scalars(select(Workspace).order_by(Workspace.name, Workspace.created_at)).all()
    members = members_of(db)
    return {
        "workspaces": [
            {
                "id": str(w.id),
                "name": w.name,
                "createdAt": w.created_at.isoformat(),
                **{field: per_workspace.get(w.id, 0) for _, field, per_workspace in counts},
                "counts": [
                    {
                        "tool": tool.name,
                        "title": tool_title(tool),
                        "count": per_workspace.get(w.id, 0),
                    }
                    for tool, _, per_workspace in counts
                ],
                "members": members.get(w.id, []),
            }
            for w in rows
        ]
    }


@router.get("/accounts")
def list_accounts(db: Db, admin: Admin) -> dict:
    memberships = dict(
        db.execute(
            select(Membership.account_id, func.count()).group_by(Membership.account_id)
        ).all()
    )
    # The guests of the demo workspace (manypens.core.demo) are not accounts of people: not listed
    rows = db.scalars(
        select(Account).where(Account.guest.is_(False)).order_by(Account.name, Account.email)
    ).all()
    active = apikeys.active_counts(db)
    return {
        "accounts": [
            {
                **admin_account_json(a),
                "workspaceCount": memberships.get(a.id, 0),
                "activeKeys": active.keys(a.id),
                "activeConnections": active.connections(a.id),
            }
            for a in rows
        ]
    }


class AccountPatch(BaseModel):
    disabled: bool


@router.patch("/accounts/{account_id}", dependencies=[Depends(require_csrf)])
async def set_disabled(
    account_id: uuid.UUID, body: AccountPatch, request: Request, db: Db, admin: Admin
) -> dict:
    """Disable or enable an account. Disabled: all sessions are deleted, its realtime connections
    end at once, and login is rejected. Administrators cannot disable themselves, so there is always
    an administrator left.

    The database work runs in the thread pool (it may wait for the write lock, see
    manypens.core.db), the connections are closed from the event loop after the commit."""

    def store() -> tuple[Account, list[str], list[str], bool]:
        account = db.get(Account, account_id)
        if account is None or account.guest:
            raise error(404, "not_found")
        if account.id == admin.id and body.disabled:
            raise error(422, "cannot_disable_self")
        changed = account.disabled != body.disabled
        account.disabled = body.disabled
        keys: list[str] = []
        connections: list[str] = []
        if body.disabled:
            db.execute(delete(Session).where(Session.account_id == account.id))
            # Counted apart: the answer and the admin log name the access keys and the OAuth
            # connections each.
            keys = apikeys.revoke_keys_of(
                db,
                account.id,
                None,
                apikeys.REASON_ACCOUNT_DISABLED,
                account_name=account.name,
                connections=False,
            )
            connections = apikeys.revoke_keys_of(
                db,
                account.id,
                None,
                apikeys.REASON_ACCOUNT_DISABLED,
                account_name=account.name,
                connections=True,
            )
        db.commit()
        return account, keys, connections, changed

    account, keys, connections, changed = await run_in_threadpool(store)
    revoked = keys + connections
    tools = (
        request.app.state.registry
    )  # the realtime channels of every tool (manypens.core.registry)
    apikeys.forget_agents(tools, revoked)
    if body.disabled:
        forget_sessions_of(
            request, account_id
        )  # the API limit counts none of its ended sessions any more
        closed = await tools.disconnect_account(account_id)
        log.info("Account %s disabled, %d connections closed", account_id, closed)
    else:
        log.info("Account %s enabled", account_id)
    if changed:  # the admin log keeps it (manypens.core.adminlog)
        emitter = request.app.state.events.emitter("core")
        target = events.ref(account.id, account.name)
        if body.disabled:
            # An optional field is left out where it does not apply: revoked_connections only if
            # there were any.
            extra = {"revoked_connections": len(connections)} if connections else {}
            await emitter.publish(
                events.ACCOUNT_DISABLED,
                actor=acting(admin),
                account=target,
                revoked_keys=len(keys),
                **extra,
            )
        else:
            await emitter.publish(events.ACCOUNT_ENABLED, actor=acting(admin), account=target)

    def answer() -> dict:
        memberships = db.scalar(
            select(func.count()).select_from(Membership).where(Membership.account_id == account_id)
        )
        return {
            **admin_account_json(account),
            "workspaceCount": memberships,
            "activeKeys": apikeys.active_key_count(db, account_id),
            "activeConnections": apikeys.active_connections(db, account_id),
            "revokedKeys": len(keys),
            "revokedConnections": len(connections),
        }

    return await run_in_threadpool(answer)


@router.post("/accounts/{account_id}/reset-link", dependencies=[Depends(require_csrf)])
def create_reset_link(account_id: uuid.UUID, request: Request, db: Db, admin: Admin) -> dict:
    """Without an SMTP server: a password reset link for the account, for the administrator to pass
    on. It is the same link as the one of the reset mail: valid for the same time, usable once, and
    it replaces older open links of the account. A later request "forgot password" does not replace
    it (passwords.new_reset). The link is also written to the log, with the id of the administrator
    who created it; the admin log keeps who created a link for whom, without the link.

    With an SMTP server this is refused (409 mail_configured): the person requests the link by mail
    themselves. A disabled account gets no link (409 account_disabled), as in the reset by mail.
    With another authentication than the password there are no reset links (409
    password_sign_in_disabled, before anything else)."""
    require_password_sign_in(request)
    if smtp_configured(request.app.state.settings):
        raise error(409, "mail_configured")
    account = db.get(Account, account_id)
    if account is None or account.guest:
        raise error(404, "not_found")
    if account.disabled:
        raise error(409, "account_disabled")
    token = passwords.new_reset(db, account, by_admin=True)
    db.commit()
    link = passwords.reset_link(request, token)
    log.warning(
        "RESET LINK (created by an administrator, no SMTP server configured) by=%s account=%s "
        "link=%s",
        admin.id,
        account.email,
        link,
    )
    request.app.state.events.emitter("core").emit(
        events.RESET_LINK_CREATED, actor=acting(admin), account=events.ref(account.id, account.name)
    )
    return {"link": link}


@router.get("/actions")
def list_admin_actions(request: Request, db: Db, admin: Admin) -> dict:
    """The admin log, newest first (the newest LOG_ENTRIES entries): what administrators did to
    accounts and every change of a role in a workspace (manypens.core.adminlog); `missedEntries`:
    the entries that could not be written since the start of the server ({count, lastAt})."""
    rows = db.scalars(
        select(AdminAction)
        .order_by(AdminAction.created_at.desc(), AdminAction.id.desc())
        .limit(LOG_ENTRIES)
    ).all()
    return {
        "actions": [entry_json(entry) for entry in rows],
        "missedEntries": request.app.state.admin_log.missed_json(),
    }
