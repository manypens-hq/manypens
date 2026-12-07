"""Permission checks in one place. REST, the realtime channel, and MCP ask here for role and permission; a tool
checks its own items on top of check_workspace.

An account without a membership does not learn whether a workspace or an item of a tool in it exists (response 404).
A member who lacks the permission gets 403.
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


RANK = {Role.VIEWER: 1, Role.EDITOR: 2, Role.OWNER: 3}


class Action(StrEnum):
    # The content of a workspace: what the tools hold in it.
    VIEW = "view"  # view the workspace and its content
    EDIT_CONTENT = "edit_content"  # create, rename, and change content
    DELETE_CONTENT = "delete_content"  # delete content, share it without an account
    MANAGE = "manage"  # members and roles, API keys, action log


REQUIRED = {Action.VIEW: Role.VIEWER, Action.EDIT_CONTENT: Role.EDITOR, Action.DELETE_CONTENT: Role.OWNER,
            Action.MANAGE: Role.OWNER}


class NotFound(Exception):
    pass


class Forbidden(Exception):
    pass


def role_in(db: DbSession, account_id: uuid.UUID, workspace_id: uuid.UUID) -> Role | None:
    role = db.scalar(select(Membership.role).where(Membership.workspace_id == workspace_id,
                                                   Membership.account_id == account_id))
    return Role(role) if role else None


def allowed(role: Role | None, action: Action) -> bool:
    return role is not None and RANK[role] >= RANK[REQUIRED[action]]


def check_workspace(db: DbSession, account_id: uuid.UUID, workspace_id: uuid.UUID, action: Action) -> Role:
    role = role_in(db, account_id, workspace_id)
    if role is None:
        raise NotFound
    if not allowed(role, action):
        raise Forbidden
    return role
