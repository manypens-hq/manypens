"""Permission checks in one place. REST, the realtime channel, and MCP ask here for role and
permission; a tool checks its own items on top of check_workspace.

An account without a membership does not learn whether a workspace or an item of a tool in it exists
(response 404). A member who lacks the permission gets 403.
"""

import uuid
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from .models import Membership


class Role(StrEnum):
    VIEWER = "viewer"
    EDITOR = "editor"
    OWNER = "owner"
    # A guest of the demo workspace (manypens.core.demo): sees and edits the content, nothing else.
    # Only the guest accounts have it, and only there; no person gives it.
    GUEST = "guest"


# For the comparisons of roles (the lower of two roles): a guest ranks with a viewer, since it may
# do nothing beyond what a viewer may except editing the content (GUEST_ACTIONS).
RANK = {Role.VIEWER: 1, Role.GUEST: 1, Role.EDITOR: 2, Role.OWNER: 3}
# The roles a person gives to a member, an access key, or an agent: every role but guest.
MEMBER_ROLES = (Role.OWNER, Role.EDITOR, Role.VIEWER)


class Action(StrEnum):
    # The content of a workspace: what the tools hold in it.
    VIEW = "view"  # view the workspace and its content
    EDIT_CONTENT = "edit_content"  # create, rename, and change content
    DELETE_CONTENT = "delete_content"  # delete content, share it without an account
    MANAGE = "manage"  # members and roles, API keys and the agents they may act as, action log
    MANAGE_AGENTS = "manage_agents"  # create, change, and disable the agents of the workspace


REQUIRED = {
    Action.VIEW: Role.VIEWER,
    Action.EDIT_CONTENT: Role.EDITOR,
    Action.DELETE_CONTENT: Role.OWNER,
    Action.MANAGE: Role.OWNER,
    Action.MANAGE_AGENTS: Role.EDITOR,
}
# What a guest may do: view the content and edit it (draw, create and rename), not delete or share
# it, manage the workspace, or create agents.
GUEST_ACTIONS = frozenset({Action.VIEW, Action.EDIT_CONTENT})


class NotFound(Exception):
    pass


class Forbidden(Exception):
    pass


def role_in(
    db: DbSession, account_id: uuid.UUID, workspace_id: uuid.UUID, lock: bool = False
) -> Role | None:
    """The role of the account in the workspace, None without a membership. `lock`: the membership
    read is held until the end of the transaction (PostgreSQL: SELECT ... FOR SHARE), so that a
    change of the role or the end of the membership waits for its commit; SQLite has one writer at a
    time anyway."""
    query = select(Membership.role).where(
        Membership.workspace_id == workspace_id, Membership.account_id == account_id
    )
    role = db.scalar(query.with_for_update(read=True) if lock else query)
    return Role(role) if role else None


def allowed(role: Role | None, action: Action) -> bool:
    if role == Role.GUEST:
        return action in GUEST_ACTIONS
    return role is not None and RANK[role] >= RANK[REQUIRED[action]]


def check_workspace(
    db: DbSession,
    account_id: uuid.UUID,
    workspace_id: uuid.UUID,
    action: Action,
    lock: bool = False,
) -> Role:
    """The role of the account, if it allows the action; NotFound without a membership, Forbidden
    otherwise. `lock` as in role_in."""
    role = role_in(db, account_id, workspace_id, lock)
    if role is None:
        raise NotFound
    if not allowed(role, action):
        raise Forbidden
    return role
