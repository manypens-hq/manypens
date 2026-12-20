"""Data model of the platform: accounts and sessions, the setup key, invitations, workspaces and
their members, the demo workspace, password resets, access keys and OAuth connections, the OAuth
clients with their pending requests, codes, and tokens, the agents of a workspace with their
instructions, the connections that may act as them, and their sessions, the action log of the
agents, and the admin log. The tables of a tool come with the tool (its `models`,
manypens.core.registry.Tool); none of the tables here refers to one of them."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Dialect,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from .db import Base
from .texts import DEFAULT_LANGUAGE


def utcnow() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """Point in time that is always read back as an aware datetime in UTC.

    PostgreSQL stores it as `timestamp with time zone`. SQLite has no time zone type: SQLAlchemy
    stores the text of the value and returns naive datetimes, also for values written by a server
    default (CURRENT_TIMESTAMP, which is UTC). So every value is converted to UTC before it is
    written, and every value read is marked as UTC; comparisons with utcnow() then work the same on
    both databases. Naive values are rejected when written, because their time zone is unknown.

    The `created_at` and `updated_at` columns get their value from utcnow() when the application
    writes a row, and from the server default only when a row is written without it. On SQLite
    CURRENT_TIMESTAMP has whole seconds only: rows created within the same second would have the
    same time and no order ("newest first")."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError(
                "naive datetime: the time zone of a stored point in time must be known"
            )
        value = value.astimezone(UTC)
        return value.replace(tzinfo=None) if dialect.name == "sqlite" else value

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


# Primary key that counts up by itself: bigint with a sequence on PostgreSQL. On SQLite only a
# column of type INTEGER becomes the row id and counts up; the tables with this key also set
# sqlite_autoincrement, so that SQLite, like a sequence, never hands out the id of a deleted row
# again.
ROW_ID = BigInteger().with_variant(Integer(), "sqlite")


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(254), unique=True)  # always stored in lower case
    name: Mapped[str] = mapped_column(String(100))
    # None (NULL) for an account without a password, created with another authentication than the
    # password: no password signs it in (manypens.core.security.verify_password) until one is set
    # through a reset link
    password_hash: Mapped[str | None] = mapped_column(String(255))
    # server_default as the migration created the column; default for new rows from the code
    language: Mapped[str] = mapped_column(String(5), default=DEFAULT_LANGUAGE, server_default="en")
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    disabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # A guest of the demo workspace (manypens.core.demo): made for one visitor without a sign-in,
    # with a made-up address no mail reaches, no password, and the role guest in the demo
    # workspace only. It appears in no list of accounts or members and goes with its last session.
    guest: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )


class Session(Base):
    """Server-side session. The cookie holds the plain token; only its SHA-256 is stored here."""

    __tablename__ = "sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("accounts.id", ondelete="CASCADE"), index=True
    )
    csrf_token: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())


class SetupState(Base):
    """Exactly one row (id = 1): the hash of the current setup key and the time it was redeemed."""

    __tablename__ = "setup_state"
    __table_args__ = (CheckConstraint("id = 1", name="setup_state_single_row"),)

    # The only id is 1, written by the application; no sequence or other counter generates it.
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    key_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    used_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class Invitation(Base):
    """Invitation to the instance: allows exactly one registration. Only the SHA-256 of the token is
    stored."""

    __tablename__ = "invitations"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(254), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())
    used_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    # Language of the invitation mail and of the account created from it (server_default: as in the
    # migration)
    language: Mapped[str] = mapped_column(String(5), default=DEFAULT_LANGUAGE, server_default="en")


class Workspace(Base):
    """Workspace: what the tools hold belongs to exactly one workspace, and each member has a role
    in it."""

    __tablename__ = "workspaces"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )


class Membership(Base):
    """Role of an account in a workspace: owner, editor, or viewer, and guest for the guest accounts
    of the demo workspace (manypens.core.demo). Every workspace has at least one owner."""

    __tablename__ = "memberships"
    __table_args__ = (
        CheckConstraint("role IN ('owner', 'editor', 'viewer', 'guest')", name="memberships_role"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("accounts.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    role: Mapped[str] = mapped_column(String(10))
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )


class DemoWorkspace(Base):
    """The demo workspace of the instance (manypens.core.demo): at most one row (id = 1), set by an
    administrator. Visitors enter it as guests without an account; every `reset_minutes` its content
    is put back to the state saved last (`seed_saved_at`; the tools keep their part of it in tables
    of their own). `last_reset_at` is the end of the last reset, which the next one counts from."""

    __tablename__ = "core_demo"
    __table_args__ = (
        CheckConstraint("id = 1", name="core_demo_single_row"),
        CheckConstraint("reset_minutes BETWEEN 15 AND 1440", name="core_demo_reset_minutes"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), unique=True
    )
    reset_minutes: Mapped[int] = mapped_column(Integer, default=60, server_default="60")
    seed_saved_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_reset_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )


class PasswordReset(Base):
    """Link from a "forgot password" request or, without an SMTP server, created by an administrator
    (`by_admin`): single use, limited in time. Only the SHA-256 of the token is stored."""

    __tablename__ = "password_resets"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("accounts.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())
    used_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    by_admin: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class OAuthClient(Base):
    """An OAuth client that registered itself (RFC 7591, manypens.core.oauth): its client ID, the
    SHA-256 of its secret (only for a confidential client), how it authenticates at the token
    endpoint, the name it gave itself, and its redirect URIs. `connected_at` is the first time a
    person connected it, `last_used_at` the last time it used the token endpoint or was connected;
    the removal of unused clients goes by them (manypens.core.cleanup). The tables of OAuth take the
    prefix of api_keys, whose rows are its connections: a table of the platform takes a reserved
    prefix, so that no tool can have a table of the same name
    (manypens.core.registry.RESERVED_NAMES)."""

    __tablename__ = "api_oauth_clients"
    __table_args__ = (
        CheckConstraint(
            "auth_method IN ('none', 'client_secret_post', 'client_secret_basic')",
            name="api_oauth_clients_auth_method",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    client_id: Mapped[str] = mapped_column(String(64), unique=True)
    secret_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    auth_method: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(100))
    redirect_uris: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )
    connected_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class ApiKey(Base):
    """Access key for MCP: bound to one workspace and one role (editor or viewer), with an expiry
    time and revocation. Only the SHA-256 of the key and a prefix for recognizing it are stored; the
    plain key appears only in the response that creates it.

    An OAuth connection is a row of this table as well (manypens.core.oauth): a person connected an
    OAuth client (`client_id`) to a workspace with a role, and the client's access tokens act as
    this key. It has the canonical address of the MCP endpoint its tokens are for in `resource`
    (NULL for an access key), the name of the client as its name, `oauth` as its prefix, and the
    SHA-256 of a random value that was never handed out as its key."""

    __tablename__ = "api_keys"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(10))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    prefix: Mapped[str] = mapped_column(String(16))
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # The OAuth client of a connection (NULL for an access key, and once the client is removed) and
    # the canonical address of the MCP endpoint its tokens are for (NULL for an access key, so it
    # tells the two apart).
    client_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("api_oauth_clients.id", ondelete="SET NULL", name="api_keys_client_id_fkey"),
        nullable=True,
        index=True,
    )
    resource: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    # The key may act as every agent of its workspace that a person created (manypens.core.agents);
    # the agents it may act as besides are in agent_keys.
    agents_all: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class OAuthRequest(Base):
    """A pending authorization request (manypens.core.oauth): what the client asked for, until a
    person decides on the consent page or it expires. Only the SHA-256 of its handle (in the address
    of the consent page) and of the value of the cookie that binds it to the browser that made it
    are stored."""

    __tablename__ = "api_oauth_requests"

    id_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("api_oauth_clients.id", ondelete="CASCADE"), index=True
    )
    redirect_uri: Mapped[str] = mapped_column(String(2048))
    state: Mapped[str | None] = mapped_column(String(500), nullable=True)
    code_challenge: Mapped[str] = mapped_column(String(128))
    scope: Mapped[str] = mapped_column(String(100))
    resource: Mapped[str] = mapped_column(String(2048))
    browser_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class OAuthCode(Base):
    """An authorization code: single use and short-lived, for the connection (`key_id`) a person
    just approved, with what the token request has to match. Only the SHA-256 of the code is
    stored."""

    __tablename__ = "api_oauth_codes"

    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("api_oauth_clients.id", ondelete="CASCADE"), index=True
    )
    key_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("api_keys.id", ondelete="CASCADE"), index=True
    )
    redirect_uri: Mapped[str] = mapped_column(String(2048))
    code_challenge: Mapped[str] = mapped_column(String(128))
    resource: Mapped[str] = mapped_column(String(2048))
    scope: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())
    used_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class OAuthToken(Base):
    """An access or refresh token of an OAuth connection (`key_id`). Only its SHA-256 is stored. A
    refresh token is used once (`used_at`): the refresh gives a new pair, and the used one stays
    until it expires, so that a second use is recognized."""

    __tablename__ = "api_oauth_tokens"
    __table_args__ = (
        CheckConstraint("kind IN ('access', 'refresh')", name="api_oauth_tokens_kind"),
    )

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))
    key_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("api_keys.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())
    used_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class Agent(Base):
    """An agent of a workspace: a member without an account, which no one signs in as. An access key
    or an OAuth connection of the workspace acts as it once it may (AgentKey, ApiKey.agents_all) and
    has started a session as it (AgentSession, manypens.core.agents). Its role (editor or viewer)
    limits every call: a call works with the lower of the role of the key and the role of the agent.

    `handle` is unique in its workspace (lower case letters, digits, and hyphens, starting with a
    letter). `may_manage_agents` lets it create agents and change those it created over MCP;
    `mcp_managed` lets an agent with that right change this one although a person created it. Only
    an owner sets either. Who created it is `created_by_kind` (account or agent) with its ID; an
    agent is never deleted, only disabled (`disabled_at`), so that the log keeps naming it.
    `instructions_version` is the number of its current instructions (AgentInstruction)."""

    __tablename__ = "agents"
    __table_args__ = (
        UniqueConstraint("workspace_id", "handle", name="agents_workspace_id_handle_key"),
        CheckConstraint("role IN ('editor', 'viewer')", name="agents_role"),
        CheckConstraint("created_by_kind IN ('account', 'agent')", name="agents_created_by_kind"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    handle: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(100))
    color: Mapped[str] = mapped_column(String(7))
    role: Mapped[str] = mapped_column(String(10))
    may_manage_agents: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    mcp_managed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    instructions_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    disabled_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # No foreign key: the account or agent that created it may be gone, the agent stays.
    created_by_kind: Mapped[str] = mapped_column(String(10))
    created_by_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )


class AgentInstruction(Base):
    """A version of the instructions of an agent (Markdown): every change adds a version, none is
    changed afterward. The author is an account or an agent (`author_kind`, its ID, and its name at
    that time)."""

    __tablename__ = "agent_instructions"
    __table_args__ = (
        CheckConstraint(
            "author_kind IN ('account', 'agent')", name="agent_instructions_author_kind"
        ),
    )

    agent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    text: Mapped[str] = mapped_column(Text)
    author_kind: Mapped[str] = mapped_column(String(10))
    author_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    author_name: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )


class AgentKey(Base):
    """An agent that an access key or an OAuth connection may act as (besides those of
    ApiKey.agents_all)."""

    __tablename__ = "agent_keys"

    key_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("api_keys.id", ondelete="CASCADE"), primary_key=True
    )
    agent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )


class AgentSession(Base):
    """A session of a key as an agent, which agent_start begins: only the SHA-256 of its token is
    stored. The token is valid only together with the key that started it, while the key may act as
    the agent, the agent is not disabled, and it was used within the idle time
    (manypens.core.agents.IDLE); `ended_at` ends it for good."""

    __tablename__ = "agent_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    agent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), index=True
    )
    key_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("api_keys.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )
    last_used_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


# Who can act in the action log of the agents (AgentAction.actor_kind) and in the admin log: an
# access key, an account, the platform, an agent (a key that acts as one of the agents of its
# workspace).
ACTOR_KEY = "key"
ACTOR_ACCOUNT = "account"
ACTOR_SYSTEM = "system"
ACTOR_AGENT = "agent"
ACTOR_KINDS = (ACTOR_KEY, ACTOR_ACCOUNT, ACTOR_SYSTEM, ACTOR_AGENT)
# The tool of the entries of the platform itself (AgentAction.tool); no tool of the platform has
# this name (manypens.core.registry.RESERVED_NAMES).
CORE_TOOL = "core"


class AgentAction(Base):
    """Action log: every call of an MCP tool, including rejected calls, with its time, who acted
    (the access key, with its name and prefix at that time), the tool of the platform and what was
    called, the target with its name, the affected items, and the result. Entries the platform
    writes itself (a key revoked because of a change of roles) have the tool `core` and the actor
    `system`; a key an owner revokes by hand has the tool `core` and that account as its actor. A
    call of a key that acts as an agent has the agent as its actor (`agent`, its ID, and
    `agent_name`), and the key as its connection. The key itself is never stored, nor the token of a
    session as an agent.

    `message` of a call of an MCP tool is a text for people (why a call was refused or failed). An
    entry of the platform carries a code there instead, which the web client translates
    (manypens.core.apikeys): its `action` is `key_revoked` and its `message` the reason,
    `owner_role_removed` (the account of the key is no longer an owner of the workspace),
    `removed_from_workspace` (it was removed from the workspace), `account_disabled` (an
    administrator disabled it), or `by_hand` (an owner revoked the key, or a person disconnected an
    OAuth connection). For an OAuth connection there are four more: `role_lowered` (the role of its
    account in the workspace is now below the role of the connection), `password_reset` (the
    password of its account was reset), `token_reused` (a code or a refresh token of it was used a
    second time), each with the platform as its actor, and `by_client` (the OAuth client revoked it
    itself, RFC 7009), with the connection as its actor (`key`)."""

    __tablename__ = "agent_actions"
    __table_args__ = (
        CheckConstraint(
            f"actor_kind IN ({', '.join(repr(k) for k in ACTOR_KINDS)})",
            name="agent_actions_actor_kind",
        ),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(ROW_ID, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now(), index=True
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    # Who acted: an access key (its ID), an account (its ID), or the platform itself (system,
    # without an ID). No foreign key, so that the entry outlives a deleted key or account.
    actor_kind: Mapped[str] = mapped_column(String(10))
    actor_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The access key of the entry: the one that acted, or the one a server entry is about; NULL once
    # it is deleted.
    key_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("api_keys.id", ondelete="SET NULL"), nullable=True, index=True
    )
    key_name: Mapped[str] = mapped_column(String(100))
    key_prefix: Mapped[str] = mapped_column(String(16))
    # The tool of the platform (manypens.core.registry.Tool.name), `core` for the platform itself,
    # and what was done: the name of the MCP tool, or the code of a server entry (key_revoked).
    tool: Mapped[str] = mapped_column(String(40))
    action: Mapped[str] = mapped_column(String(64))
    # The target as the tool of the call found it. No foreign key: the id may name a deleted target
    # or one of another workspace.
    target_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    target_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    item_ids: Mapped[list] = mapped_column(JSON, default=list)
    result: Mapped[str] = mapped_column(
        String(20)
    )  # ok, denied, invalid, not_found, error, rate_limited, revoked
    message: Mapped[str | None] = mapped_column(
        String(500), nullable=True
    )  # a text, or a code (see above)
    # The agent the key acted as (actor `agent`), with its name at that time; NULL for every other
    # entry, and the ID once the agent is deleted with its workspace.
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agents.id", ondelete="SET NULL", name="agent_actions_agent_id_fkey"),
        nullable=True,
        index=True,
    )
    agent_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Name of the account of an entry, as it was at that time: the account an entry of the platform
    # is about (a key revoked because its account was disabled), or the account that acted (an owner
    # who revoked a key by hand); empty for every other entry.
    account_name: Mapped[str | None] = mapped_column(String(100), nullable=True)


class AdminAction(Base):
    """Admin log: what administrators did to accounts (a reset link created, an account disabled or
    enabled) and every change of a role in a workspace, with its time, who acted (kind, ID, and name
    at that time), the event of the action (manypens.core.events.ADMIN_EVENTS), and the account it
    was about with its name at that time. The entries come from the events of the platform
    (manypens.core.adminlog); `details` holds the other fields of the event (the workspace and the
    roles of a change of roles, the number of revoked keys). No foreign keys: an entry outlives the
    accounts it names."""

    __tablename__ = "admin_actions"
    __table_args__ = (
        CheckConstraint(
            f"actor_kind IN ({', '.join(repr(k) for k in ACTOR_KINDS)})",
            name="admin_actions_actor_kind",
        ),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(ROW_ID, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now(), index=True
    )
    actor_kind: Mapped[str] = mapped_column(String(10))
    actor_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    actor_name: Mapped[str] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(64))
    target_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    details: Mapped[dict] = mapped_column(JSON, default=dict)


class SearchDocument(Base):
    """An entry of the shared search (manypens.core.search): something a tool holds in a workspace,
    as its search source describes it. `app` is the tool and `key` its name for the entry there,
    unique within the tool; `group` holds entries that go together (the elements of a board), so
    that a source can replace them as a whole. `title_terms` and `text_terms` are the title and the
    text folded for the full-text index (lower case, without accents, words of letters and digits
    only), on SQLite in the FTS5 table `core_search_index`, on PostgreSQL in the GIN index
    `ix_core_search_documents_terms`; both are made by the migration. The entries go with their
    workspace."""

    __tablename__ = "core_search_documents"
    __table_args__ = (
        UniqueConstraint("app", "key", name="core_search_documents_app_key_key"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(ROW_ID, primary_key=True, autoincrement=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    app: Mapped[str] = mapped_column(String(40))
    key: Mapped[str] = mapped_column(String(200))
    group: Mapped[str] = mapped_column("grp", String(200), index=True)
    kind: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(300))
    text: Mapped[str] = mapped_column(Text)
    context: Mapped[str] = mapped_column(String(300))
    ref: Mapped[dict] = mapped_column(JSON, default=dict)
    path: Mapped[str] = mapped_column(String(500))
    title_terms: Mapped[str] = mapped_column(Text)
    text_terms: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )


class SearchScope(Base):
    """A scope of an entry of the search: what a viewer must be allowed to see to find it, as its
    source names it (`project:<id>`). An entry without scopes is found by everyone its source lets
    see the whole workspace."""

    __tablename__ = "core_search_scopes"

    document_id: Mapped[int] = mapped_column(
        ROW_ID, ForeignKey("core_search_documents.id", ondelete="CASCADE"), primary_key=True
    )
    scope: Mapped[str] = mapped_column(String(200), primary_key=True, index=True)


class SearchSourceState(Base):
    """What the search index holds of a tool: the version of its search source the entries were
    made with, and when the index of the tool was last rebuilt. A tool without a row, or with
    another version, is rebuilt (manypens.core.search)."""

    __tablename__ = "core_search_sources"

    app: Mapped[str] = mapped_column(String(40), primary_key=True)
    version: Mapped[int] = mapped_column(Integer)
    built_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )
