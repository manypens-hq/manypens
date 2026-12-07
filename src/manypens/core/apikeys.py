"""API keys for MCP: owners create and revoke them in the workspace.

- A key is bound to exactly one workspace and one role (editor or viewer), has an expiry date (1 to 365 days after
  its creation), and can be revoked.
- The plain text (`mp_` + 256 bits of randomness) is only in the response to the creation. Stored are its SHA-256
  and the first characters for recognizing it (`prefix`).
- Only owners create, list, and revoke keys (Action.MANAGE).
- `key_for_token` is the one place where a plain text is checked (MCP).
"""

import uuid
from datetime import datetime, timedelta
from typing import Annotated

from anyio import from_thread
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from . import security
from .auth import Db, error, require_account, require_csrf
from .models import ACTOR_ACCOUNT, ACTOR_SYSTEM, CORE_TOOL, Account, AgentAction, ApiKey, Membership, utcnow
from .permissions import Action, Forbidden, NotFound, Role, check_workspace

router = APIRouter(prefix="/api")
Me = Annotated[Account, Depends(require_account)]
KEY_PREFIX = "mp_"
PREFIX_LEN = len(KEY_PREFIX) + 6  # e.g. mp_AbC123
MAX_DAYS = 365
NAME_MAX = 100
KEY_ROLES = (Role.EDITOR, Role.VIEWER)


def new_key() -> str:
    return KEY_PREFIX + security.new_token()


def status(key: ApiKey, now: datetime | None = None) -> str:
    now = now or utcnow()
    if key.revoked_at is not None:
        return "revoked"
    if key.expires_at <= now:
        return "expired"
    return "active"


def key_for_token(db: DbSession, token: str | None) -> ApiKey | None:
    """Valid key for the plain text: known, not revoked, not expired. Otherwise None."""
    if not token or not token.startswith(KEY_PREFIX) or len(token) > 200:
        return None
    key = db.scalar(select(ApiKey).where(ApiKey.key_hash == security.sha256_hex(token)))
    if key is None or status(key) != "active":
        return None
    return key


def key_json(key: ApiKey, db: DbSession) -> dict:
    creator = db.get(Account, key.created_by) if key.created_by else None
    return {"id": str(key.id), "name": key.name, "role": key.role, "prefix": key.prefix,
            "createdAt": key.created_at.isoformat(), "expiresAt": key.expires_at.isoformat(),
            "revokedAt": key.revoked_at.isoformat() if key.revoked_at else None,
            "createdBy": creator.name if creator else None, "status": status(key)}


def _active_of(account_id: uuid.UUID, workspace_id: uuid.UUID | None):
    q = select(ApiKey).where(ApiKey.created_by == account_id, ApiKey.revoked_at.is_(None),
                             ApiKey.expires_at > utcnow())
    return q.where(ApiKey.workspace_id == workspace_id) if workspace_id is not None else q


def active_key_count(db: DbSession, account_id: uuid.UUID, workspace_id: uuid.UUID | None = None) -> int:
    """Number of valid keys the account created (in one workspace or everywhere); the web client shows it before
    an account is disabled, removed, or demoted."""
    return len(db.scalars(_active_of(account_id, workspace_id)).all())


# Entries the server writes into the action log itself carry codes instead of texts; the web client translates
# them. Their tool is `core`, and `action` names what happened:
REVOCATION = "key_revoked"
# `message` of such an entry: why the key was revoked. The platform (actor `system`) revokes keys by a rule:
REASON_OWNER_ROLE_REMOVED = "owner_role_removed"
REASON_REMOVED_FROM_WORKSPACE = "removed_from_workspace"
REASON_ACCOUNT_DISABLED = "account_disabled"
# An owner revokes a key by hand: the actor is that account (`account`, its ID, and its name at that time in
# `account_name`).
REASON_BY_HAND = "by_hand"


def revoke_keys_of(db: DbSession, account_id: uuid.UUID, workspace_id: uuid.UUID | None, reason: str,
                   account_name: str | None = None) -> list[str]:
    """Revoke the valid keys an account created. Used when the account is disabled, removed from the workspace, or
    no longer an owner there. Every revocation is recorded in the action log, with the platform as its actor, the key
    it is about, the code `reason` as its message and, where the reason names an account, `account_name` in a column
    of its own. The caller commits and afterward calls `forget_agents` with the returned IDs."""
    ids = []
    for key in db.scalars(_active_of(account_id, workspace_id).with_for_update()).all():
        key.revoked_at = utcnow()
        db.add(AgentAction(workspace_id=key.workspace_id, actor_kind=ACTOR_SYSTEM, actor_id=None, key_id=key.id,
                           key_name=key.name, key_prefix=key.prefix, tool=CORE_TOOL, action=REVOCATION,
                           target_id=None, target_name=None, item_ids=[], result="revoked", message=reason,
                           account_name=account_name))
        ids.append(str(key.id))
    return ids


def forget_agents(tools, key_ids: list[str]) -> None:
    """Agents of revoked keys disappear from every tool at once (as with a manual revocation); `tools` is the
    registry of the application (manypens.core.registry.Registry), which tells every tool. Called in the event loop,
    to which the hubs of the tools belong."""
    for key_id in key_ids:
        tools.agent_gone(key_id)


def _owner(db: Db, me: Account, workspace_id: uuid.UUID) -> None:
    try:
        check_workspace(db, me.id, workspace_id, Action.MANAGE)
    except NotFound:
        raise error(404, "not_found") from None
    except Forbidden:
        raise error(403, "forbidden") from None


@router.get("/workspaces/{workspace_id}/keys")
def list_keys(workspace_id: uuid.UUID, db: Db, me: Me) -> dict:
    _owner(db, me, workspace_id)
    keys = db.scalars(select(ApiKey).where(ApiKey.workspace_id == workspace_id)
                      .order_by(ApiKey.created_at.desc())).all()
    return {"keys": [key_json(k, db) for k in keys]}


class KeyIn(BaseModel):
    name: security.Name
    role: security.Short
    expiresInDays: int


@router.post("/workspaces/{workspace_id}/keys", status_code=201, dependencies=[Depends(require_csrf)])
def create_key(workspace_id: uuid.UUID, body: KeyIn, db: Db, me: Me) -> dict:
    """New key. The plain text is only in this response."""
    _owner(db, me, workspace_id)
    name = body.name.strip()
    if not name or len(name) > NAME_MAX:
        raise error(422, "name_invalid")
    if security.has_control_characters(name):  # as the names of workspaces and boards
        raise error(422, "name_control_characters")
    if body.role not in KEY_ROLES:
        raise error(422, "role_invalid")
    if not 1 <= body.expiresInDays <= MAX_DAYS:
        raise error(422, "expiry_invalid")
    # Lock membership and account and check them again: a role change, a removal, and disabling an account lock
    # the same rows. If one of them comes first, this request is rejected; if the creation comes first, the other
    # request revokes the new key. Otherwise a key created at the same moment would survive.
    member = db.get(Membership, (workspace_id, me.id), with_for_update=True, populate_existing=True)
    account = db.get(Account, me.id, with_for_update=True, populate_existing=True)
    if member is None or member.role != Role.OWNER or account is None or account.disabled:
        raise error(403, "forbidden")
    token = new_key()
    key = ApiKey(workspace_id=workspace_id, name=name, role=body.role, key_hash=security.sha256_hex(token),
                 prefix=token[:PREFIX_LEN], created_by=me.id,
                 expires_at=utcnow() + timedelta(days=body.expiresInDays))
    db.add(key)
    db.commit()
    db.refresh(key)
    return {**key_json(key, db), "key": token}


@router.delete("/workspaces/{workspace_id}/keys/{key_id}", dependencies=[Depends(require_csrf)])
def revoke_key(workspace_id: uuid.UUID, key_id: uuid.UUID, request: Request, db: Db, me: Me) -> dict:
    """Revocation: takes effect with the next call (MCP checks the key on every request); the agent disappears
    from the participant lists of every tool at once instead of only after the idle timeout. The revocation is
    recorded in the action log with the owner as its actor (once: revoking a revoked key again records nothing)."""
    _owner(db, me, workspace_id)
    # Locked, so that of two concurrent revocations of the same key only one is recorded.
    key = db.get(ApiKey, key_id, with_for_update=True, populate_existing=True)
    if key is None or key.workspace_id != workspace_id:
        raise error(404, "not_found")
    if key.revoked_at is None:
        key.revoked_at = utcnow()
        db.add(AgentAction(workspace_id=key.workspace_id, actor_kind=ACTOR_ACCOUNT, actor_id=str(me.id),
                           key_id=key.id, key_name=key.name, key_prefix=key.prefix, tool=CORE_TOOL,
                           action=REVOCATION, target_id=None, target_name=None, item_ids=[], result="revoked",
                           message=REASON_BY_HAND, account_name=me.name))
    db.commit()  # also ends the lock of a key that was revoked already
    tools = getattr(request.app.state, "registry", None)
    if tools is not None:
        # This route runs in a worker thread, but the hubs of the tools belong to the event loop: hand the call over
        # to the loop.
        from_thread.run_sync(tools.agent_gone, str(key.id))
    return key_json(key, db)


# --- Action log --------------------------------------------------------------------------------------------------

LOG_LIMIT = 500


@router.get("/workspaces/{workspace_id}/agent-log")
def agent_log(workspace_id: uuid.UUID, request: Request, db: Db, me: Me, target: uuid.UUID | None = None,
              key: uuid.UUID | None = None, before: int | None = None) -> dict:
    """Actions of the agents in the workspace, newest first, filtered by target and key (owners only).
    Paginated: `before` is the smallest ID of the previous page."""
    _owner(db, me, workspace_id)
    q = select(AgentAction).where(AgentAction.workspace_id == workspace_id)
    if target is not None:
        q = q.where(AgentAction.target_id == target)
    if key is not None:
        q = q.where(AgentAction.key_id == key)
    if before is not None:
        q = q.where(AgentAction.id < before)
    rows = db.scalars(q.order_by(AgentAction.id.desc()).limit(LOG_LIMIT + 1)).all()
    more = len(rows) > LOG_LIMIT
    rows = rows[:LOG_LIMIT]
    # The current names of the targets in the workspace, by their id (manypens.core.registry.Content.names)
    targets = request.app.state.registry.names(db, workspace_id)
    keys = db.scalars(select(ApiKey).where(ApiKey.workspace_id == workspace_id)
                      .order_by(ApiKey.created_at.desc())).all()
    return {
        "actions": [{"id": a.id, "at": a.created_at.isoformat(), "actorKind": a.actor_kind, "actorId": a.actor_id,
                     "keyId": str(a.key_id) if a.key_id else None, "keyName": a.key_name, "keyPrefix": a.key_prefix,
                     "tool": a.tool, "action": a.action,
                     "targetId": str(a.target_id) if a.target_id else None,
                     "targetName": targets.get(a.target_id, a.target_name) if a.target_id else None,
                     "itemIds": a.item_ids, "result": a.result, "message": a.message, "accountName": a.account_name}
                    for a in rows],
        "more": more,
        "targets": [{"id": str(i), "name": n} for i, n in sorted(targets.items(), key=lambda x: x[1])],
        "keys": [{"id": str(k.id), "name": k.name, "prefix": k.prefix} for k in keys],
    }
