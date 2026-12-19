"""API keys for MCP: owners create and revoke them in the workspace.

- A key is bound to exactly one workspace and one role (editor or viewer), has an expiry date (1 to
  365 days after its creation), and can be revoked.
- The plain text (`mp_` + 256 bits of randomness) is only in the response to the creation. Stored
  are its SHA-256 and the first characters for recognizing it (`prefix`).
- Only owners create, list, and revoke keys (Action.MANAGE).
- `key_for_token` is the one place where the plain text of a key is checked (MCP).

The OAuth connections of a workspace are rows of the same table (manypens.core.oauth, `resource`
set): owners see them in the list of keys (`kind` "oauth", with the client and the host it gets its
codes at) and revoke them the same way. They are revoked with the keys of their account when it is
disabled or removed from the workspace; when the role of their account drops below the role of a
connection; and when its password is reset.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Annotated
from urllib.parse import urlsplit

from anyio import from_thread
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from . import agents, security
from .auth import Db, account_names, error, require_account, require_csrf
from .models import (
    ACTOR_ACCOUNT,
    ACTOR_SYSTEM,
    CORE_TOOL,
    Account,
    Agent,
    AgentAction,
    ApiKey,
    Membership,
    OAuthClient,
    utcnow,
)
from .permissions import RANK, Action, Forbidden, NotFound, Role, check_workspace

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


# What a row of api_keys is (`kind` in key_json): an access key, or an OAuth connection.
KIND_KEY = "key"
KIND_OAUTH = "oauth"


def is_connection(key: ApiKey) -> bool:
    return key.resource is not None


def key_json(key: ApiKey, db: DbSession) -> dict:
    """A key as the owners of its workspace see it. An OAuth connection also has the name of its
    client (`client`, as the client gave it) and the host its client gets its codes at
    (`redirectHost`); `createdBy` is the person who connected it."""
    return keys_json(db, [key])[0]


def keys_json(db: DbSession, keys: Sequence[ApiKey]) -> list[dict]:
    """The keys as key_json gives them. The names of their creators and the clients of the OAuth
    connections are loaded with one query each, however many keys there are. Every key also says
    which agents it may act as (`agentsAll`: every agent a person created; `agents`: the IDs of
    those granted by name)."""
    creators = account_names(db, (key.created_by for key in keys))
    grants = agents.keys_grants(db, keys)
    client_ids = {key.client_id for key in keys if key.client_id and is_connection(key)}
    clients = {}
    if client_ids:
        clients = {
            c.id: c for c in db.scalars(select(OAuthClient).where(OAuthClient.id.in_(client_ids)))
        }
    return [
        {
            **_key_json(
                key,
                creators.get(key.created_by) if key.created_by else None,
                clients.get(key.client_id) if key.client_id else None,
            ),
            "agentsAll": key.agents_all,
            "agents": grants[key.id],
        }
        for key in keys
    ]


def _key_json(key: ApiKey, creator: str | None, client: OAuthClient | None) -> dict:
    out = {
        "id": str(key.id),
        "name": key.name,
        "role": key.role,
        "prefix": key.prefix,
        "createdAt": key.created_at.isoformat(),
        "expiresAt": key.expires_at.isoformat(),
        "revokedAt": key.revoked_at.isoformat() if key.revoked_at else None,
        "createdBy": creator,
        "status": status(key),
        "kind": KIND_OAUTH if is_connection(key) else KIND_KEY,
    }
    if is_connection(key):
        out["client"] = key.name
        out["redirectHost"] = redirect_hosts(client)
    return out


def redirect_host(uri: str) -> str:
    """The host (with its port) of a redirect URI."""
    try:
        return urlsplit(uri).netloc.rsplit("@", 1)[-1]
    except ValueError:
        return ""


def redirect_hosts(client: OAuthClient | None) -> str | None:
    """The hosts an OAuth client gets its codes at: of its redirect URIs, several separated by
    commas. None once the client is removed."""
    if client is None:
        return None
    hosts = sorted({redirect_host(u) for u in client.redirect_uris if isinstance(u, str)})
    return ", ".join(h for h in hosts if h) or None


def _active_of(
    account_id: uuid.UUID, workspace_id: uuid.UUID | None, connections: bool | None = False
):
    """The valid rows the account created: access keys (`connections` False), OAuth connections
    (True), or both (None)."""
    q = select(ApiKey).where(
        ApiKey.created_by == account_id, ApiKey.revoked_at.is_(None), ApiKey.expires_at > utcnow()
    )
    if connections is not None:
        q = q.where(ApiKey.resource.is_not(None) if connections else ApiKey.resource.is_(None))
    return q.where(ApiKey.workspace_id == workspace_id) if workspace_id is not None else q


def active_key_count(
    db: DbSession, account_id: uuid.UUID, workspace_id: uuid.UUID | None = None
) -> int:
    """Number of valid access keys the account created (in one workspace or everywhere), OAuth
    connections not counted; the web client shows it before an account is disabled, removed, or
    demoted."""
    return db.scalar(_active_of(account_id, workspace_id).with_only_columns(func.count())) or 0


def active_connections(
    db: DbSession, account_id: uuid.UUID, workspace_id: uuid.UUID | None = None
) -> dict[str, int]:
    """Number of valid OAuth connections the account approved (in one workspace or everywhere), per
    role of the connection; the web client names them next to the access keys before an account is
    disabled or removed (which revokes all of them) or demoted (which revokes those above the new
    role)."""
    counts = {str(role): 0 for role in KEY_ROLES}
    for key in db.scalars(_active_of(account_id, workspace_id, True)).all():
        counts[key.role] = counts.get(key.role, 0) + 1
    return counts


class ActiveCounts:
    """The valid access keys and OAuth connections of many accounts, counted by the database in one
    query, for the lists that name them in every row (members of a workspace, accounts in the admin
    area): the same numbers as active_key_count and active_connections, without a query per row."""

    def __init__(self, rows: Sequence[tuple[uuid.UUID, uuid.UUID, str, bool, int]]) -> None:
        # (account, workspace) and (account, None) → [access keys, {role of a connection: number}]
        self._counts: dict[
            tuple[uuid.UUID, uuid.UUID | None], tuple[list[int], dict[str, int]]
        ] = {}
        for account_id, workspace_id, role, connection, number in rows:
            for where in (workspace_id, None):
                keys, connections = self._counts.setdefault((account_id, where), ([0], {}))
                if connection:
                    connections[role] = connections.get(role, 0) + number
                else:
                    keys[0] += number

    def keys(self, account_id: uuid.UUID, workspace_id: uuid.UUID | None = None) -> int:
        """As active_key_count."""
        counts = self._counts.get((account_id, workspace_id))
        return counts[0][0] if counts else 0

    def connections(
        self, account_id: uuid.UUID, workspace_id: uuid.UUID | None = None
    ) -> dict[str, int]:
        """As active_connections."""
        found = self._counts.get((account_id, workspace_id))
        counts = {str(role): 0 for role in KEY_ROLES}
        if found:
            for role, number in found[1].items():
                counts[role] = counts.get(role, 0) + number
        return counts


def active_counts(db: DbSession, workspace_ids: Sequence[uuid.UUID] | None = None) -> ActiveCounts:
    """Count the valid access keys and OAuth connections of every account, per workspace and role,
    in the given workspaces (None: in all)."""
    connection = ApiKey.resource.is_not(None)
    q = (
        select(ApiKey.created_by, ApiKey.workspace_id, ApiKey.role, connection, func.count())
        .where(
            ApiKey.created_by.is_not(None),
            ApiKey.revoked_at.is_(None),
            ApiKey.expires_at > utcnow(),
        )
        .group_by(ApiKey.created_by, ApiKey.workspace_id, ApiKey.role, connection)
    )
    if workspace_ids is not None:
        q = q.where(ApiKey.workspace_id.in_(workspace_ids))
    return ActiveCounts([tuple(row) for row in db.execute(q).all()])


# Entries the server writes into the action log itself carry codes instead of texts; the web client
# translates them. Their tool is `core`, and `action` names what happened:
REVOCATION = "key_revoked"
# `message` of such an entry: why the key was revoked. The platform (actor `system`) revokes keys by
# a rule:
REASON_OWNER_ROLE_REMOVED = "owner_role_removed"
REASON_REMOVED_FROM_WORKSPACE = "removed_from_workspace"
REASON_ACCOUNT_DISABLED = "account_disabled"
# An owner revokes a key by hand, or a person disconnects an OAuth connection: the actor is that
# account (`account`, its ID, and its name at that time in `account_name`).
REASON_BY_HAND = "by_hand"
# Only for OAuth connections (manypens.core.oauth). By the platform: the role of the account in the
# workspace is now below the role of the connection; the password of the account was reset (a
# connection comes from a sign-in in the browser, which a reset ends); a code or a refresh token of
# the connection was used a second time.
REASON_ROLE_LOWERED = "role_lowered"
REASON_PASSWORD_RESET = "password_reset"  # noqa: S105  (a code of the log, not a password)
REASON_TOKEN_REUSED = "token_reused"  # noqa: S105  (a code of the log, not a token)
# The OAuth client revoked the connection itself (RFC 7009): the actor is the connection (`key`, its
# ID).
REASON_BY_CLIENT = "by_client"


def revoke(
    db: DbSession,
    key: ApiKey,
    reason: str,
    *,
    actor_kind: str = ACTOR_SYSTEM,
    actor_id: str | None = None,
    account_name: str | None = None,
) -> None:
    """Revoke a key or a connection (the caller has locked it and knows it is not revoked yet) and
    record it in the action log: the actor, the key it is about, and the code `reason` as its
    message, with `account_name` where the reason names an account. Its sessions as agents end with
    it. The caller commits and afterward calls `forget_agents`."""
    key.revoked_at = utcnow()
    agents.end_sessions(db, key_id=key.id)
    db.add(
        AgentAction(
            workspace_id=key.workspace_id,
            actor_kind=actor_kind,
            actor_id=actor_id,
            key_id=key.id,
            key_name=key.name,
            key_prefix=key.prefix,
            tool=CORE_TOOL,
            action=REVOCATION,
            target_id=None,
            target_name=None,
            item_ids=[],
            result="revoked",
            message=reason,
            account_name=account_name,
        )
    )


def revoke_keys_of(
    db: DbSession,
    account_id: uuid.UUID,
    workspace_id: uuid.UUID | None,
    reason: str,
    account_name: str | None = None,
    *,
    connections: bool | None = None,
) -> list[str]:
    """Revoke the valid keys and OAuth connections an account created (`connections`: False only the
    keys, True only the connections). Used when the account is disabled or removed from the
    workspace (both), or is no longer an owner there (the keys). Every revocation is recorded in the
    action log with the platform as its actor (`revoke`). The caller commits and afterward calls
    `forget_agents` with the returned IDs."""
    ids = []
    for key in db.scalars(
        _active_of(account_id, workspace_id, connections).with_for_update()
    ).all():
        revoke(db, key, reason, account_name=account_name)
        ids.append(str(key.id))
    return ids


def revoke_connections_above(
    db: DbSession, account_id: uuid.UUID, workspace_id: uuid.UUID, role: Role
) -> list[str]:
    """Revoke the valid OAuth connections of the account in the workspace whose role is above
    `role`, its new role there (a connection never has more rights than its account). Recorded like
    revoke_keys_of."""
    ids = []
    for key in db.scalars(_active_of(account_id, workspace_id, True).with_for_update()).all():
        if RANK[Role(key.role)] > RANK[role]:
            revoke(db, key, REASON_ROLE_LOWERED)
            ids.append(str(key.id))
    return ids


def forget_agents(tools, key_ids: list[str]) -> None:
    """Agents of revoked keys disappear from every tool at once (as with a manual revocation);
    `tools` is the registry of the application (manypens.core.registry.Registry), which tells every
    tool. Called in the event loop, to which the hubs of the tools belong. Every agent the key acted
    as goes with it."""
    for key_id in key_ids:
        tools.agent_gone(key_id, None)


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
    keys = db.scalars(
        select(ApiKey).where(ApiKey.workspace_id == workspace_id).order_by(ApiKey.created_at.desc())
    ).all()
    return {"keys": keys_json(db, keys)}


class KeyIn(BaseModel):
    name: security.Name
    role: security.Short
    expiresInDays: int


@router.post(
    "/workspaces/{workspace_id}/keys", status_code=201, dependencies=[Depends(require_csrf)]
)
def create_key(workspace_id: uuid.UUID, body: KeyIn, db: Db, me: Me) -> dict:
    """New key. The plain text is only in this response."""
    _owner(db, me, workspace_id)
    name = body.name.strip()
    if not name or len(name) > NAME_MAX:
        raise error(422, "name_invalid")
    if security.has_name_control_characters(name):  # as the names of workspaces and boards
        raise error(422, "name_control_characters")
    if body.role not in KEY_ROLES:
        raise error(422, "role_invalid")
    if not 1 <= body.expiresInDays <= MAX_DAYS:
        raise error(422, "expiry_invalid")
    # Lock membership and account and check them again: a role change, a removal, and disabling an
    # account lock the same rows. If one of them comes first, this request is rejected; if the
    # creation comes first, the other request revokes the new key. Otherwise a key created at the
    # same moment would survive.
    member = db.get(Membership, (workspace_id, me.id), with_for_update=True, populate_existing=True)
    account = db.get(Account, me.id, with_for_update=True, populate_existing=True)
    if member is None or member.role != Role.OWNER or account is None or account.disabled:
        raise error(403, "forbidden")
    token = new_key()
    key = ApiKey(
        workspace_id=workspace_id,
        name=name,
        role=body.role,
        key_hash=security.sha256_hex(token),
        prefix=token[:PREFIX_LEN],
        created_by=me.id,
        expires_at=utcnow() + timedelta(days=body.expiresInDays),
    )
    db.add(key)
    db.commit()
    db.refresh(key)
    return {**key_json(key, db), "key": token}


@router.delete("/workspaces/{workspace_id}/keys/{key_id}", dependencies=[Depends(require_csrf)])
def revoke_key(
    workspace_id: uuid.UUID, key_id: uuid.UUID, request: Request, db: Db, me: Me
) -> dict:
    """Revocation: takes effect with the next call (MCP checks the key on every request); the agent
    disappears from the participant lists of every tool at once instead of only after the idle
    timeout. The revocation is recorded in the action log with the owner as its actor (once:
    revoking a revoked key again records nothing)."""
    _owner(db, me, workspace_id)
    # Locked, so that of two concurrent revocations of the same key only one is recorded.
    key = db.get(ApiKey, key_id, with_for_update=True, populate_existing=True)
    if key is None or key.workspace_id != workspace_id:
        raise error(404, "not_found")
    if key.revoked_at is None:
        revoke(
            db,
            key,
            REASON_BY_HAND,
            actor_kind=ACTOR_ACCOUNT,
            actor_id=str(me.id),
            account_name=me.name,
        )
    db.commit()  # also ends the lock of a key that was revoked already
    tools = getattr(request.app.state, "registry", None)
    if tools is not None:
        # This route runs in a worker thread, but the hubs of the tools belong to the event loop:
        # hand the call over to the loop.
        from_thread.run_sync(tools.agent_gone, str(key.id), None)
    return key_json(key, db)


# --- Action log
# --------------------------------------------------------------------------------------------------

LOG_LIMIT = 500


@router.get("/workspaces/{workspace_id}/agent-log")
def agent_log(
    workspace_id: uuid.UUID,
    request: Request,
    db: Db,
    me: Me,
    target: uuid.UUID | None = None,
    key: uuid.UUID | None = None,
    agent: uuid.UUID | None = None,
    before: int | None = None,
) -> dict:
    """Actions of the agents in the workspace, newest first, filtered by target, key, and agent
    (owners only). Paginated: `before` is the smallest ID of the previous page. `agents` lists the
    agents of the workspace for the filter, disabled ones too: their entries stay in the log."""
    _owner(db, me, workspace_id)
    q = select(AgentAction).where(AgentAction.workspace_id == workspace_id)
    if target is not None:
        q = q.where(AgentAction.target_id == target)
    if key is not None:
        q = q.where(AgentAction.key_id == key)
    if agent is not None:
        q = q.where(AgentAction.agent_id == agent)
    if before is not None:
        q = q.where(AgentAction.id < before)
    rows = db.scalars(q.order_by(AgentAction.id.desc()).limit(LOG_LIMIT + 1)).all()
    more = len(rows) > LOG_LIMIT
    rows = rows[:LOG_LIMIT]
    # The current names of the targets in the workspace, by their id
    # (manypens.core.registry.Content.names)
    targets = request.app.state.registry.names(db, workspace_id)
    keys = db.scalars(
        select(ApiKey).where(ApiKey.workspace_id == workspace_id).order_by(ApiKey.created_at.desc())
    ).all()
    return {
        "actions": [
            {
                "id": a.id,
                "at": a.created_at.isoformat(),
                "actorKind": a.actor_kind,
                "actorId": a.actor_id,
                "keyId": str(a.key_id) if a.key_id else None,
                "keyName": a.key_name,
                "keyPrefix": a.key_prefix,
                "tool": a.tool,
                "action": a.action,
                "targetId": str(a.target_id) if a.target_id else None,
                "targetName": targets.get(a.target_id, a.target_name) if a.target_id else None,
                "itemIds": a.item_ids,
                "result": a.result,
                "message": a.message,
                "accountName": a.account_name,
                "agentId": str(a.agent_id) if a.agent_id else None,
                "agentName": a.agent_name,
            }
            for a in rows
        ],
        "more": more,
        "targets": [
            {"id": str(i), "name": n} for i, n in sorted(targets.items(), key=lambda x: x[1])
        ],
        "keys": [{"id": str(k.id), "name": k.name, "prefix": k.prefix} for k in keys],
        "agents": [
            {"id": str(a.id), "name": a.name, "handle": a.handle}
            for a in db.scalars(
                select(Agent)
                .where(Agent.workspace_id == workspace_id)
                .order_by(Agent.name, Agent.handle)
            )
        ],
    }
