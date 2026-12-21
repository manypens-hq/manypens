"""Agents: members of a workspace without an account, which access keys and OAuth connections act
as.

- An agent has a handle (unique in its workspace), a name, a color, a role (editor or viewer), and
  instructions in Markdown, of which every change is a new version (AgentInstruction). No one signs
  in as an agent; it is never deleted, only disabled.
- A key may act as the agents it is granted (AgentKey) and, with `agents_all`, as every agent of its
  workspace that a person created. A key with any such grant has to act as an agent in every call
  but agent_start and agent_list (manypens.core.mcp_server); a key without one works as before, with
  its own role.
- agent_start begins a session of the key as the agent and gives its token (`mpa_` + 256 bits of
  randomness), which the agent sends with every call as the argument `agent_token`. Only its SHA-256
  is stored. A token is valid only with the key that started it; it ends when the key is revoked or
  expires, when the key may no longer act as the agent, when the agent is disabled, and after IDLE
  without a call. It is never written to a log.
- A call as an agent works with the lower of the two roles, of the key and of the agent, checked
  again on every call.
- In the web interface owners and editors manage agents (Action.MANAGE_AGENTS); which agents a key
  may act as is up to the owners, like the keys themselves (Action.MANAGE), and so are the switches
  `may_manage_agents` and `mcp_managed`. Over MCP an agent with `may_manage_agents` creates agents
  and changes those it created, and those a person created that an owner marked `mcp_managed`; never
  itself, never an agent that may manage agents, never one with a role above its own, and it gives
  no role above its own (`refusal`).

Every change of an agent is reported as an event (core.agent.created, .updated, .disabled,
.instructions_changed), which the admin log keeps.

The members of a workspace are its accounts and its agents (`members`); `member_ref` names one of
either kind.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated, Any

from anyio import from_thread
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DbSession

from . import events, presence, security
from .auth import Db, error, require_account, require_csrf
from .models import (
    ACTOR_ACCOUNT,
    ACTOR_AGENT,
    Account,
    Agent,
    AgentInstruction,
    AgentKey,
    AgentSession,
    ApiKey,
    Membership,
    Workspace,
    utcnow,
)
from .permissions import RANK, Action, Forbidden, NotFound, Role, check_workspace

router = APIRouter(prefix="/api")
Me = Annotated[Account, Depends(require_account)]

TOKEN_PREFIX = "mpa_"  # noqa: S105  (the visible start of every agent token, not a secret)
# The handle of an agent: what @-mentions and the tools name it by, unique in its workspace.
HANDLE = re.compile(r"[a-z][a-z0-9-]{0,31}")
NAME_MAX = 100
# The instructions of an agent, at most this many bytes in UTF-8: with every character escaped in
# JSON (at most three times its size, `\u00e9` for the two bytes of "é") they still fit in the body
# of a request of the API (manypens.core.bodylimit.BODY_BYTES, 64 KiB).
INSTRUCTIONS_MAX_BYTES = 16 * 1024
# Control characters the instructions may hold: tab and line breaks (others would take six bytes
# each in JSON)
INSTRUCTIONS_CONTROLS = frozenset("\t\n\r")
COLOR = re.compile(r"#[0-9a-f]{6}")
AGENT_ROLES = (Role.EDITOR, Role.VIEWER)
# The agents that agents create in one workspace (agent_create over MCP; disabled ones count, an
# agent is never deleted): the quota core.agents_by_agents, with this built-in value. Agents people
# create are not counted.
AGENTS_BY_AGENTS_QUOTA = "core.agents_by_agents"
AGENTS_BY_AGENTS = 50
# A session as an agent ends after this long without a call.
IDLE = timedelta(hours=24)
# The time of the last call of a session is written at most this often: a call of an agent does not
# write to the database each time only to say that it is still there.
TOUCH_EVERY = timedelta(minutes=1)


class AgentError(Exception):
    """A change of an agent that cannot be made: `code` for the API, `message` for an agent."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def effective_role(key_role: Role | str, agent_role: Role | str) -> Role:
    """The role a call of a key as an agent works with: the lower of the two."""
    key_role, agent_role = Role(key_role), Role(agent_role)
    return key_role if RANK[key_role] <= RANK[agent_role] else agent_role


def color_of(agent_id: uuid.UUID | str) -> str:
    """The color an agent gets when none is given: the one the realtime channels give its
    identity."""
    return presence.color_for(f"agent:{agent_id}")


def member_ref(kind: str, member_id: uuid.UUID | str) -> str:
    """The reference of a member of a workspace: `account:<id>` or `agent:<id>`."""
    return f"{kind}:{member_id}"


def members(db: DbSession, workspace_id: uuid.UUID) -> list[dict[str, Any]]:
    """The members of a workspace, accounts and agents (disabled agents left out): kind, id, handle
    (None for an account), name, color, and the reference (`member_ref`). Accounts first, each kind
    by name."""
    found: list[dict[str, Any]] = []
    accounts = db.execute(
        select(Account.id, Account.name)
        .join(Membership, Membership.account_id == Account.id)
        .where(Membership.workspace_id == workspace_id)
        .order_by(Account.name, Account.id)
    ).all()
    for account_id, name in accounts:
        found.append(
            {
                "kind": ACTOR_ACCOUNT,
                "id": str(account_id),
                "handle": None,
                "name": name,
                "color": presence.color_for(str(account_id)),
                "ref": member_ref(ACTOR_ACCOUNT, account_id),
            }
        )
    for agent in db.scalars(
        select(Agent)
        .where(Agent.workspace_id == workspace_id, Agent.disabled_at.is_(None))
        .order_by(Agent.name, Agent.handle)
    ):
        found.append(
            {
                "kind": ACTOR_AGENT,
                "id": str(agent.id),
                "handle": agent.handle,
                "name": agent.name,
                "color": agent.color,
                "ref": member_ref(ACTOR_AGENT, agent.id),
            }
        )
    return found


# --- Checks of the fields -------------------------------------------------------------------------


def checked_handle(value: str) -> str:
    handle = value.strip()
    if not HANDLE.fullmatch(handle):
        raise AgentError(
            "handle_invalid",
            "The handle has to be 1 to 32 lower case letters, digits, and hyphens, "
            "starting with a letter.",
        )
    return handle


def checked_name(value: str) -> str:
    name = value.strip()
    if not name or len(name) > NAME_MAX:
        raise AgentError("name_invalid", f"The name has to have 1 to {NAME_MAX} characters.")
    if security.has_name_control_characters(name):
        raise AgentError("name_control_characters", "The name cannot hold control characters.")
    return name


def checked_color(value: str) -> str:
    color = value.strip().lower()
    if not COLOR.fullmatch(color):
        raise AgentError("color_invalid", "The color has to be a hex color such as #1971c2.")
    return color


def checked_role(value: str, highest: Role = Role.EDITOR) -> Role:
    if value not in AGENT_ROLES:
        raise AgentError("role_invalid", "The role of an agent is editor or viewer.")
    role = Role(value)
    if RANK[role] > RANK[highest]:
        raise AgentError(
            "role_too_high", f"The role {role} is above the role {highest} this call works with."
        )
    return role


def checked_instructions(value: str) -> str:
    """Instructions in Markdown: line breaks and tabs are fine, but no other control character (NUL,
    which PostgreSQL does not store, included) and no unpaired surrogate; at most
    INSTRUCTIONS_MAX_BYTES in UTF-8."""
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        raise AgentError(
            "instructions_invalid", "The instructions cannot hold unpaired surrogates."
        ) from None
    if any((c < " " or "\x7f" <= c <= "\x9f") and c not in INSTRUCTIONS_CONTROLS for c in value):
        raise AgentError(
            "instructions_invalid",
            "The instructions cannot hold control characters other than tabs and line breaks.",
        )
    if size > INSTRUCTIONS_MAX_BYTES:
        raise AgentError(
            "instructions_too_long",
            f"The instructions have {size:,} bytes, more than the {INSTRUCTIONS_MAX_BYTES:,} "
            "allowed.",
        )
    return value


# --- Agents and their instructions ----------------------------------------------------------------


@dataclass(frozen=True)
class Author:
    """Who makes a change: an account or an agent, with its ID and its name at that time."""

    kind: str
    id: uuid.UUID
    name: str

    def actor(self) -> dict[str, Any]:
        return events.actor(self.kind, self.id, self.name)


def current_instructions(db: DbSession, agent: Agent) -> AgentInstruction | None:
    return db.get(AgentInstruction, (agent.id, agent.instructions_version))


def created_by_agents(db: DbSession, workspace_id: uuid.UUID) -> int:
    """How many agents of the workspace an agent created (disabled ones too)."""
    return (
        db.scalar(
            select(func.count())
            .select_from(Agent)
            .where(Agent.workspace_id == workspace_id, Agent.created_by_kind == ACTOR_AGENT)
        )
        or 0
    )


def create(
    db: DbSession,
    workspace_id: uuid.UUID,
    author: Author,
    *,
    handle: str,
    name: str,
    role: str,
    color: str | None = None,
    instructions: str = "",
    may_manage_agents: bool = False,
    mcp_managed: bool = False,
) -> Agent:
    """A new agent with the first version of its instructions (flushed, not committed). AgentError
    for invalid fields, `handle_taken` when the workspace has an agent of this handle."""
    agent = Agent(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        handle=checked_handle(handle),
        name=checked_name(name),
        role=str(checked_role(role)),
        may_manage_agents=may_manage_agents,
        mcp_managed=mcp_managed,
        instructions_version=1,
        created_by_kind=author.kind,
        created_by_id=str(author.id),
    )
    agent.color = checked_color(color) if color else color_of(agent.id)
    text = checked_instructions(instructions)
    if db.scalar(
        select(exists().where(Agent.workspace_id == workspace_id, Agent.handle == agent.handle))
    ):
        raise AgentError(
            "handle_taken", f"The workspace has an agent with the handle {agent.handle} already."
        )
    db.add(agent)
    db.flush()
    db.add(
        AgentInstruction(
            agent_id=agent.id,
            version=1,
            text=text,
            author_kind=author.kind,
            author_id=str(author.id),
            author_name=author.name[:NAME_MAX],
        )
    )
    db.flush()
    return agent


def set_instructions(db: DbSession, agent: Agent, text: str, author: Author) -> bool:
    """A new version of the instructions, unless they are the same as now. True if there is one."""
    text = checked_instructions(text)
    current = current_instructions(db, agent)
    if current is not None and current.text == text:
        return False
    agent.instructions_version += 1
    db.add(
        AgentInstruction(
            agent_id=agent.id,
            version=agent.instructions_version,
            text=text,
            author_kind=author.kind,
            author_id=str(author.id),
            author_name=author.name[:NAME_MAX],
        )
    )
    agent.updated_at = utcnow()
    return True


def end_sessions(
    db: DbSession, *, agent_id: uuid.UUID | None = None, key_id: uuid.UUID | None = None
) -> list[str]:
    """End the open sessions of an agent, of a key, or of the agent with the key (not committed).
    The IDs of the keys whose sessions ended, for the realtime channels (`Registry.agent_gone`)."""
    query = select(AgentSession).where(AgentSession.ended_at.is_(None))
    if agent_id is not None:
        query = query.where(AgentSession.agent_id == agent_id)
    if key_id is not None:
        query = query.where(AgentSession.key_id == key_id)
    now = utcnow()
    keys = set()
    for session in db.scalars(query.with_for_update()).all():
        session.ended_at = now
        keys.add(str(session.key_id))
    return sorted(keys)


def agent_gone(tools, pairs: Iterable[tuple[str, str | None]]) -> None:
    """Tell the realtime channels of every tool that the keys no longer act as the agents (None: as
    any agent); `tools` is the registry of the application. Called in the event loop."""
    if tools is None:
        return
    for key_id, agent_id in pairs:
        tools.agent_gone(key_id, agent_id)


# --- Which agents a key may act as ----------------------------------------------------------------


def _granted(key: ApiKey):
    """The condition on Agent: the key may act as it (not looking at disabled_at)."""
    explicit = exists().where(AgentKey.key_id == key.id, AgentKey.agent_id == Agent.id)
    if key.agents_all:
        return or_(explicit, Agent.created_by_kind == ACTOR_ACCOUNT)
    return explicit


def has_grants(db: DbSession, key_id: uuid.UUID, agents_all: bool) -> bool:
    """Whether the key may act as any agent (`agents_all`, as the key was looked up, or agents
    granted by name): then it has to act as one."""
    return agents_all or bool(db.scalar(select(exists().where(AgentKey.key_id == key_id))))


def may_act_as(db: DbSession, key: ApiKey, agent: Agent) -> bool:
    """Whether the key may act as the agent now: same workspace, not disabled, granted."""
    if agent.workspace_id != key.workspace_id or agent.disabled_at is not None:
        return False
    if key.agents_all and agent.created_by_kind == ACTOR_ACCOUNT:
        return True
    return db.get(AgentKey, (key.id, agent.id)) is not None


def selectable(db: DbSession, key: ApiKey) -> Sequence[Agent]:
    """The agents the key may act as now, by handle."""
    return db.scalars(
        select(Agent)
        .where(Agent.workspace_id == key.workspace_id, Agent.disabled_at.is_(None), _granted(key))
        .order_by(Agent.handle)
    ).all()


def by_handle(db: DbSession, workspace_id: uuid.UUID, handle: str) -> Agent | None:
    return db.scalar(
        select(Agent).where(
            Agent.workspace_id == workspace_id, Agent.handle == handle.strip().lower()
        )
    )


def start_session(db: DbSession, key: ApiKey, agent: Agent) -> str:
    """A new session of the key as the agent (not committed); the plain token, which only this
    returns."""
    token = TOKEN_PREFIX + security.new_token()
    db.add(AgentSession(token_hash=security.sha256_hex(token), agent_id=agent.id, key_id=key.id))
    return token


# What an agent does when it may not act as an agent (any more): the agents it may act as.
CHOOSE_ANOTHER = "agent_list names the agents this connection may act as."


def acting_refusal(db: DbSession, key: ApiKey, agent: Agent) -> str | None:
    """Why the key may not act as the agent now, with what to do next; None if it may."""
    if agent.workspace_id != key.workspace_id:
        return CHOOSE_ANOTHER
    if agent.disabled_at is not None:
        return (
            f"The agent {agent.handle} is disabled: an owner or editor of the workspace turns it "
            f"on again on the page Agents. {CHOOSE_ANOTHER}"
        )
    if not may_act_as(db, key, agent):
        return (
            f"This connection may not act as the agent {agent.handle}: an owner of the workspace "
            f"lets its key act as it on the page of the keys. {CHOOSE_ANOTHER}"
        )
    return None


class SessionRefused(Exception):
    """A token that does not make the key act as an agent; the message says why, without the
    token."""


def session_agent(db: DbSession, key_id: uuid.UUID, token: object, *, touch: bool = True) -> Agent:
    """The agent of a session token of the key: a token of this key, not ended, used within IDLE, of
    an agent that is not disabled and that the key may still act as. Raises SessionRefused
    otherwise. `touch` notes the call (at most every TOUCH_EVERY) and commits it."""
    refused = SessionRefused("The agent_token is invalid or has ended: call agent_start again.")
    if not isinstance(token, str) or not token.startswith(TOKEN_PREFIX) or len(token) > 200:
        raise refused
    session = db.get(AgentSession, security.sha256_hex(token))
    now = utcnow()
    if session is None or session.key_id != key_id:
        raise refused
    if session.ended_at is not None:
        # A session ends when the agent is disabled or the key may no longer act as it: the
        # message says which, if one of them is still so.
        agent = db.get(Agent, session.agent_id)
        key = db.get(ApiKey, key_id)
        reason = acting_refusal(db, key, agent) if agent is not None and key is not None else None
        if reason is not None:
            raise SessionRefused(f"The agent_token has ended. {reason}")
        raise refused
    if now - session.last_used_at >= IDLE:
        raise SessionRefused(
            "The agent_token has ended after a day without a call: call agent_start again."
        )
    agent = db.get(Agent, session.agent_id)
    key = db.get(ApiKey, key_id)
    if agent is None or key is None:
        raise refused
    if (reason := acting_refusal(db, key, agent)) is not None:
        raise SessionRefused(f"The agent_token has ended. {reason}")
    if touch and now - session.last_used_at >= TOUCH_EVERY:
        db.execute(
            update(AgentSession)
            .where(AgentSession.token_hash == session.token_hash)
            .values(last_used_at=now)
        )
        db.commit()
    return agent


def as_key_agent(agent: Agent) -> dict[str, Any]:
    """The agent as the frame of the MCP tools hands it to a tool (the key dict, `agent`)."""
    return {
        "id": agent.id,
        "handle": agent.handle,
        "name": agent.name,
        "color": agent.color,
        "role": Role(agent.role),
        "may_manage_agents": agent.may_manage_agents,
    }


# --- Changes over MCP -----------------------------------------------------------------------------


def refusal(manager: Agent, effective: Role, target: Agent) -> str | None:
    """Why the agent `manager` (a call that works with the role `effective`) may not change the
    agent `target` over MCP, or None if it may."""
    if not manager.may_manage_agents:
        return f"The agent {manager.handle} may not manage agents."
    if target.id == manager.id:
        return "An agent cannot change itself."
    if target.may_manage_agents:
        return f"The agent {target.handle} may manage agents itself; only a person changes it."
    if RANK[Role(target.role)] > RANK[effective]:
        return (
            f"The agent {target.handle} has a role above the role {effective} this call works with."
        )
    if target.created_by_kind == ACTOR_AGENT:
        if target.created_by_id != str(manager.id):
            return f"The agent {target.handle} was created by another agent."
    elif not target.mcp_managed:
        return (
            f"The agent {target.handle} was created by a person, who did not allow changes over "
            "MCP."
        )
    return None


# --- JSON for the API -----------------------------------------------------------------------------


def agent_json(agent: Agent) -> dict[str, Any]:
    return {
        "id": str(agent.id),
        "handle": agent.handle,
        "name": agent.name,
        "color": agent.color,
        "role": agent.role,
        "mayManageAgents": agent.may_manage_agents,
        "mcpManaged": agent.mcp_managed,
        "instructionsVersion": agent.instructions_version,
        "disabledAt": agent.disabled_at.isoformat() if agent.disabled_at else None,
        "createdBy": {"kind": agent.created_by_kind, "id": agent.created_by_id},
        "createdAt": agent.created_at.isoformat(),
        "updatedAt": agent.updated_at.isoformat(),
    }


def instruction_json(entry: AgentInstruction) -> dict[str, Any]:
    return {
        "version": entry.version,
        "text": entry.text,
        "author": {"kind": entry.author_kind, "id": entry.author_id, "name": entry.author_name},
        "createdAt": entry.created_at.isoformat(),
    }


def grants_json(db: DbSession, key: ApiKey) -> dict[str, Any]:
    """Which agents a key may act as: `all` (every agent a person created) and the agents granted by
    name."""
    ids = db.scalars(select(AgentKey.agent_id).where(AgentKey.key_id == key.id)).all()
    return {"all": key.agents_all, "agents": sorted(str(i) for i in ids)}


# --- Events ---------------------------------------------------------------------------------------


def workspace_ref(db: DbSession, workspace_id: uuid.UUID) -> dict[str, Any]:
    ws = db.get(Workspace, workspace_id)
    return events.ref(workspace_id, ws.name if ws is not None else None)


def report(
    app, event_type: events.EventType, author: Author, workspace: dict, agent: Agent, **data: Any
) -> None:
    """Report an event about an agent (from the thread pool)."""
    app.state.events.emitter("core").emit(
        event_type,
        actor=author.actor(),
        workspace=workspace,
        agent=events.ref(agent.id, agent.name),
        **data,
    )


# --- REST -----------------------------------------------------------------------------------------


def _role(db: DbSession, me: Account, workspace_id: uuid.UUID, action: Action) -> Role:
    try:
        return check_workspace(db, me.id, workspace_id, action)
    except NotFound:
        raise error(404, "not_found") from None
    except Forbidden:
        raise error(403, "forbidden") from None


def _agent(
    db: DbSession, workspace_id: uuid.UUID, agent_id: uuid.UUID, lock: bool = False
) -> Agent:
    agent = db.get(Agent, agent_id, with_for_update=lock, populate_existing=lock)
    if agent is None or agent.workspace_id != workspace_id:
        raise error(404, "not_found")
    return agent


def _unprocessable(exc: AgentError):
    return error(409 if exc.code == "handle_taken" else 422, exc.code)


@router.get("/workspaces/{workspace_id}/agents")
def list_agents(workspace_id: uuid.UUID, db: Db, me: Me) -> dict:
    """The agents of the workspace, disabled ones too (every member sees them; a guest of the demo
    workspace does not, as agents are no part of the demo)."""
    if _role(db, me, workspace_id, Action.VIEW) == Role.GUEST:
        raise error(403, "forbidden")
    agents = db.scalars(
        select(Agent).where(Agent.workspace_id == workspace_id).order_by(Agent.name, Agent.handle)
    )
    return {"agents": [agent_json(a) for a in agents]}


@router.get("/workspaces/{workspace_id}/agents/{agent_id}")
def get_agent(workspace_id: uuid.UUID, agent_id: uuid.UUID, db: Db, me: Me) -> dict:
    """An agent with every version of its instructions, the newest first (owners and editors)."""
    _role(db, me, workspace_id, Action.MANAGE_AGENTS)
    agent = _agent(db, workspace_id, agent_id)
    versions = db.scalars(
        select(AgentInstruction)
        .where(AgentInstruction.agent_id == agent.id)
        .order_by(AgentInstruction.version.desc())
    ).all()
    return {**agent_json(agent), "instructions": [instruction_json(v) for v in versions]}


class AgentIn(BaseModel):
    handle: Annotated[str, Field(max_length=40)]
    name: security.Name
    role: security.Short
    color: Annotated[str, Field(max_length=20)] | None = None
    instructions: Annotated[str, Field(max_length=INSTRUCTIONS_MAX_BYTES * 2)] = ""
    mayManageAgents: bool = False
    mcpManaged: bool = False


def _owner_switches(role: Role, may_manage: bool | None, mcp_managed: bool | None) -> None:
    """Only an owner sets the switches of an agent."""
    if (may_manage or mcp_managed) and role != Role.OWNER:
        raise error(403, "forbidden")


@router.post(
    "/workspaces/{workspace_id}/agents", status_code=201, dependencies=[Depends(require_csrf)]
)
def create_agent(workspace_id: uuid.UUID, body: AgentIn, request: Request, db: Db, me: Me) -> dict:
    role = _role(db, me, workspace_id, Action.MANAGE_AGENTS)
    _owner_switches(role, body.mayManageAgents, body.mcpManaged)
    author = Author(ACTOR_ACCOUNT, me.id, me.name)
    try:
        agent = create(
            db,
            workspace_id,
            author,
            handle=body.handle,
            name=body.name,
            role=body.role,
            color=body.color,
            instructions=body.instructions,
            may_manage_agents=body.mayManageAgents,
            mcp_managed=body.mcpManaged,
        )
        db.commit()
    except AgentError as exc:
        db.rollback()
        raise _unprocessable(exc) from None
    except IntegrityError:
        db.rollback()  # another request created an agent of this handle meanwhile
        raise error(409, "handle_taken") from None
    report(
        request.app,
        events.AGENT_CREATED,
        author,
        workspace_ref(db, workspace_id),
        agent,
        role=agent.role,
    )
    return agent_json(agent)


class AgentChange(BaseModel):
    name: security.Name | None = None
    color: Annotated[str, Field(max_length=20)] | None = None
    role: security.Short | None = None
    instructions: Annotated[str, Field(max_length=INSTRUCTIONS_MAX_BYTES * 2)] | None = None
    mayManageAgents: bool | None = None
    mcpManaged: bool | None = None
    disabled: bool | None = None


@dataclass
class Changed:
    """What a change of an agent changed: the names of its fields, whether its instructions got a
    new version, whether it was disabled, and the keys whose sessions as it ended."""

    fields: list[str]
    instructions: bool = False
    disabled: bool = False
    ended: list[str] | None = None


def change(
    db: DbSession,
    agent: Agent,
    author: Author,
    *,
    name: str | None = None,
    color: str | None = None,
    role: str | None = None,
    instructions: str | None = None,
    may_manage_agents: bool | None = None,
    mcp_managed: bool | None = None,
    disabled: bool | None = None,
    highest: Role = Role.EDITOR,
) -> Changed:
    """Change an agent (locked by the caller; not committed). AgentError for an invalid field."""
    fields: list[str] = []
    new = {
        "name": checked_name(name) if name is not None else None,
        "color": checked_color(color) if color is not None else None,
        "role": str(checked_role(role, highest)) if role is not None else None,
        "may_manage_agents": may_manage_agents,
        "mcp_managed": mcp_managed,
    }
    for field, value in new.items():
        if value is not None and getattr(agent, field) != value:
            setattr(agent, field, value)
            fields.append(field)
    result = Changed(fields)
    if instructions is not None:
        result.instructions = set_instructions(db, agent, instructions, author)
    if disabled is not None and (agent.disabled_at is not None) != disabled:
        agent.disabled_at = utcnow() if disabled else None
        result.disabled = disabled
        if disabled:
            result.ended = end_sessions(db, agent_id=agent.id)
        else:
            fields.append("enabled")
    if fields or result.instructions or result.disabled:
        agent.updated_at = utcnow()
    return result


def reported(app, author: Author, workspace: dict, agent: Agent, changed: Changed) -> None:
    """The events of a change of an agent."""
    if changed.fields:
        report(app, events.AGENT_UPDATED, author, workspace, agent, changed=list(changed.fields))
    if changed.instructions:
        report(
            app,
            events.AGENT_INSTRUCTIONS_CHANGED,
            author,
            workspace,
            agent,
            version=agent.instructions_version,
        )
    if changed.disabled:
        report(app, events.AGENT_DISABLED, author, workspace, agent)


@router.patch("/workspaces/{workspace_id}/agents/{agent_id}", dependencies=[Depends(require_csrf)])
def change_agent(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    body: AgentChange,
    request: Request,
    db: Db,
    me: Me,
) -> dict:
    """Change an agent (owners and editors; the switches only owners). Disabling it ends its
    sessions at once."""
    role = _role(db, me, workspace_id, Action.MANAGE_AGENTS)
    _owner_switches(role, body.mayManageAgents is not None, body.mcpManaged is not None)
    agent = _agent(db, workspace_id, agent_id, lock=True)
    author = Author(ACTOR_ACCOUNT, me.id, me.name)
    try:
        changed = change(
            db,
            agent,
            author,
            name=body.name,
            color=body.color,
            role=body.role,
            instructions=body.instructions,
            may_manage_agents=body.mayManageAgents,
            mcp_managed=body.mcpManaged,
            disabled=body.disabled,
        )
        db.commit()
    except AgentError as exc:
        db.rollback()
        raise _unprocessable(exc) from None
    if changed.ended:
        from_thread.run_sync(
            agent_gone,
            getattr(request.app.state, "registry", None),
            [(key_id, str(agent.id)) for key_id in changed.ended],
        )
    reported(request.app, author, workspace_ref(db, workspace_id), agent, changed)
    return agent_json(agent)


# --- Which agents a key may act as (owners) -------------------------------------------------------


def _key(db: DbSession, workspace_id: uuid.UUID, key_id: uuid.UUID, lock: bool = False) -> ApiKey:
    key = db.get(ApiKey, key_id, with_for_update=lock, populate_existing=lock)
    if key is None or key.workspace_id != workspace_id:
        raise error(404, "not_found")
    return key


@router.get("/workspaces/{workspace_id}/keys/{key_id}/agents")
def key_agents(workspace_id: uuid.UUID, key_id: uuid.UUID, db: Db, me: Me) -> dict:
    _role(db, me, workspace_id, Action.MANAGE)
    return grants_json(db, _key(db, workspace_id, key_id))


# The most agents one request grants a key by name (the body stays far below the limit of the API)
GRANTS_MAX = 500


class GrantsIn(BaseModel):
    all: bool = False
    agents: Annotated[list[uuid.UUID], Field(max_length=GRANTS_MAX)] = []


@router.put("/workspaces/{workspace_id}/keys/{key_id}/agents", dependencies=[Depends(require_csrf)])
def set_key_agents(
    workspace_id: uuid.UUID, key_id: uuid.UUID, body: GrantsIn, request: Request, db: Db, me: Me
) -> dict:
    """Which agents a key may act as (owners). An agent it may no longer act as ends its sessions
    with the key at once; it leaves the realtime channels at once too."""
    _role(db, me, workspace_id, Action.MANAGE)
    key = _key(db, workspace_id, key_id, lock=True)
    wanted = set(body.agents)
    if wanted:
        found = set(
            db.scalars(
                select(Agent.id).where(Agent.workspace_id == workspace_id, Agent.id.in_(wanted))
            )
        )
        if found != wanted:
            raise error(422, "agent_unknown")
    before = {a.id for a in selectable(db, key)}
    db.execute(delete(AgentKey).where(AgentKey.key_id == key.id, AgentKey.agent_id.not_in(wanted)))
    have = set(db.scalars(select(AgentKey.agent_id).where(AgentKey.key_id == key.id)))
    for agent_id in wanted - have:
        db.add(AgentKey(key_id=key.id, agent_id=agent_id))
    key.agents_all = body.all
    db.flush()
    after = {a.id for a in selectable(db, key)}
    gone = sorted(before - after)
    for agent_id in gone:
        end_sessions(db, agent_id=agent_id, key_id=key.id)
    db.commit()
    if gone:
        from_thread.run_sync(
            agent_gone,
            getattr(request.app.state, "registry", None),
            [(str(key.id), str(agent_id)) for agent_id in gone],
        )
    return grants_json(db, key)


def keys_grants(db: DbSession, keys: Sequence[ApiKey]) -> dict[uuid.UUID, list[str]]:
    """The agents granted by name to each of the keys (one query)."""
    found: dict[uuid.UUID, list[str]] = {key.id: [] for key in keys}
    if keys:
        for key_id, agent_id in db.execute(
            select(AgentKey.key_id, AgentKey.agent_id).where(AgentKey.key_id.in_(list(found)))
        ):
            found[key_id].append(str(agent_id))
    return {key_id: sorted(ids) for key_id, ids in found.items()}
