"""The MCP tools of the platform itself: the agents of the workspace (manypens.core.agents).

- agent_list: the agents this connection may act as.
- agent_start: begin a session as one of them: its instructions (text, version, author, time of the
  change), the role the session works with, and the agent_token that every further call gives.
- agent_create and agent_update: for an agent that may manage agents, within the rules of
  `agents.refusal`.

Their names take the prefix agent_, a name no tool can have (manypens.core.registry.RESERVED_NAMES);
their entries in the action log name the platform (`core`) as their tool and the agent as their
target. The registry adds them to the MCP server of the application before the MCP tools of the
tools (Registry.mcp_server).
"""

from __future__ import annotations

import functools
import uuid
from typing import Annotated, Any

from mcp.server.mcpserver import Context
from mcp_types import CallToolResult, ToolAnnotations
from pydantic import Field
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from . import agents, events
from .mcp_server import Denied, Tools, tool_result
from .models import ACTOR_AGENT, CORE_TOOL, Agent, AgentKey, ApiKey, Workspace
from .permissions import Action, Role

PREFIX = "agent"

INSTRUCTIONS = """Agents: a connection may act as one of the agents of its workspace, members with \
a name, a role, and instructions of their own. agent_list names the agents this connection may act \
as; agent_start begins a session as one of them and returns its instructions, which you follow, \
and an agent_token. Give that agent_token in every further call, of every tool: once a connection \
may act as an agent, calls without it are refused. A call works with the lower of the roles of the \
connection and the agent. A connection that may act as no agent works as before."""

START_DESCRIPTION = (
    "Begin a session as an agent of the workspace (agent: its handle, as agent_list names it). "
    "Returns the instructions of the agent (text, version, author, and time of the last change), "
    "which you follow, the role the session works with (the lower of the roles of the connection "
    "and of the agent), and the agent_token: give it as the argument agent_token in every further "
    "call, of every tool. The token ends after a day without a call, when the agent is disabled, "
    "and when the connection may no longer act as the agent; then call agent_start again. "
    "Structured content: {agent: {handle, name, color, role}, role, agent_token, instructions: "
    "{version, text, author: {kind, name}, changedAt}}."
)
LIST_DESCRIPTION = (
    "List the agents this connection may act as: handle, name, color, the role of the agent, and "
    "the role a session as it works with, as text and as structured content {agents: [{handle, "
    "name, color, role, sessionRole}]}. Empty for a connection that may act as no agent; it then "
    "works without agent_start."
)
CREATE_DESCRIPTION = (
    "Create an agent in the workspace. Only for a session as an agent that may manage agents (the "
    "switch an owner sets in the web interface). handle: 1 to 32 lower case letters, digits, and "
    "hyphens, starting with a letter, unique in the workspace; name: up to 100 characters; role: "
    "editor or viewer, at most the role this session works with; color: a hex color such as "
    "#1971c2 (optional); instructions: Markdown, up to 16 KiB (optional). The new agent may be "
    "chosen by this connection only; an owner grants it to others in the web interface. Returns "
    "the agent as text and as structured content {agent: {handle, name, color, role, "
    "instructionsVersion}}."
)
UPDATE_DESCRIPTION = (
    "Change an agent (agent: its handle): name, color, role, instructions (a new version), or "
    "disabled (true disables it and ends its sessions; only a person enables a disabled agent "
    "again, in the web interface). Only for a session "
    "as an agent that may manage agents, and only for an agent it created itself, or one a person "
    "created and allowed to be changed over MCP; never itself, never an agent that may manage "
    "agents, never one with a role above the role this session works with, and no role above it. "
    "Returns the agent as text and as structured content {agent: {handle, name, color, role, "
    "instructionsVersion, disabled}, changed}."
)


def _agent_out(agent: Agent) -> dict[str, Any]:
    return {
        "handle": agent.handle,
        "name": agent.name,
        "color": agent.color,
        "role": agent.role,
        "instructionsVersion": agent.instructions_version,
        "disabled": agent.disabled_at is not None,
    }


class AgentTools(Tools):
    """The MCP tools of the agents, in the frame of manypens.core.mcp_server.Tools. The target of a
    call is an agent, named by its handle."""

    tool = CORE_TOOL
    target_argument = "agent"
    agent_optional = frozenset({"agent_start", "agent_list"})

    def find_target(self, key: dict, handle: str) -> tuple[uuid.UUID, str]:
        with self.sessionmaker() as db:
            agent = agents.by_handle(db, key["workspace_id"], handle)
            if agent is None:
                raise Denied("not_found", f"Agent {handle} not found: {agents.CHOOSE_ANOTHER}")
            return agent.id, agent.name

    @staticmethod
    def _manager(key: dict) -> dict:
        """The agent of a call that changes agents: one that may manage them."""
        agent = key.get("agent")
        if agent is None:
            raise Denied(
                "denied",
                "Only a session as an agent that may manage agents changes agents over MCP: "
                "call agent_start first. Nothing changed.",
            )
        if not agent["may_manage_agents"]:
            raise Denied(
                "denied", f"The agent {agent['handle']} may not manage agents. Nothing changed."
            )
        return agent

    async def _tell(self, ended: list[tuple[str, str | None]]) -> None:
        if ended:
            agents.agent_gone(getattr(self.app.state, "registry", None), ended)

    # --- Tools ------------------------------------------------------------------------------------

    async def start(self, ctx: Context, handle: str) -> CallToolResult:
        async def work(key, target):
            def begin() -> dict[str, Any]:
                with self.sessionmaker() as db:
                    agent = db.get(Agent, target[0])
                    row = db.get(ApiKey, key["id"])
                    reason = (
                        agents.acting_refusal(db, row, agent)
                        if agent is not None and row is not None
                        else agents.CHOOSE_ANOTHER
                    )
                    if reason is not None:
                        raise Denied("denied", f"{reason} Nothing changed.")
                    token = agents.start_session(db, row, agent)
                    db.commit()
                    current = agents.current_instructions(db, agent)
                    role = agents.effective_role(key.get("key_role", key["role"]), agent.role)
                    return {
                        "agent": {
                            "handle": agent.handle,
                            "name": agent.name,
                            "color": agent.color,
                            "role": agent.role,
                        },
                        "role": str(role),
                        "agent_token": token,
                        "instructions": {
                            "version": agent.instructions_version,
                            "text": current.text if current else "",
                            "author": {
                                "kind": current.author_kind if current else None,
                                "name": current.author_name if current else None,
                            },
                            "changedAt": current.created_at.isoformat() if current else None,
                        },
                    }

            out = await run_in_threadpool(begin)
            instructions = out["instructions"]
            text = (
                f"You act as the agent {out['agent']['name']} (@{out['agent']['handle']}) with the "
                f"role {out['role']}. Give agent_token {out['agent_token']} in every further "
                f"call.\n\nInstructions, version {instructions['version']}, by "
                f"{instructions['author']['name']}, "
                f"{instructions['changedAt']}:\n\n{instructions['text'] or '(none)'}"
            )
            return tool_result(text, out), []

        return await self.run(ctx, "agent_start", Action.VIEW, handle, work)

    async def list(self, ctx: Context) -> CallToolResult:
        async def work(key, _):
            def query() -> list[dict[str, Any]]:
                with self.sessionmaker() as db:
                    row = db.get(ApiKey, key["id"])
                    if row is None:
                        return []
                    own = key.get("key_role", key["role"])
                    return [
                        {
                            "handle": a.handle,
                            "name": a.name,
                            "color": a.color,
                            "role": a.role,
                            "sessionRole": str(agents.effective_role(own, a.role)),
                        }
                        for a in agents.selectable(db, row)
                    ]

            found = await run_in_threadpool(query)
            lines = [
                f"- {a['name']} (@{a['handle']}, role {a['role']}, a session works as "
                f"{a['sessionRole']})"
                for a in found
            ]
            text = (
                "Agents this connection may act as:\n" + "\n".join(lines)
                if lines
                else "This connection may act as no agent; it works without agent_start."
            )
            return tool_result(text, {"agents": found}), []

        return await self.run(ctx, "agent_list", Action.VIEW, None, work)

    async def create(
        self, ctx: Context, handle: str, name: str, role: str, color: str | None, instructions: str
    ) -> CallToolResult:
        async def work(key, _):
            manager = self._manager(key)
            author = agents.Author(ACTOR_AGENT, manager["id"], manager["name"])

            # Asked in the thread pool, before the writing transaction: a policy may take its time
            limit = await run_in_threadpool(
                functools.partial(
                    self.app.state.quotas.limit,
                    agents.AGENTS_BY_AGENTS_QUOTA,
                    agents.AGENTS_BY_AGENTS,
                    workspace_id=key["workspace_id"],
                )
            )

            def store() -> tuple[Agent, dict]:
                with self.sessionmaker() as db:
                    try:
                        agents.checked_role(role, Role(key["role"]))
                        self.storing()
                        # The workspace is locked, so that two creations at the same time do not
                        # both find room for one more
                        db.get(Workspace, key["workspace_id"], with_for_update=True)
                        if agents.created_by_agents(db, key["workspace_id"]) >= limit.value:
                            raise Denied(
                                "denied",
                                limit.message
                                or f"The workspace has {limit.value} agents that agents created, "
                                "as many as it may have; a person creates further agents in the "
                                "web interface. Nothing changed.",
                            )
                        agent = agents.create(
                            db,
                            key["workspace_id"],
                            author,
                            handle=handle,
                            name=name,
                            role=role,
                            color=color,
                            instructions=instructions,
                        )
                        db.add(AgentKey(key_id=key["id"], agent_id=agent.id))
                        db.commit()
                    except agents.AgentError as exc:
                        raise Denied("invalid", f"{exc.message} Nothing changed.") from None
                    except IntegrityError:
                        raise Denied(
                            "invalid",
                            f"The workspace has an agent with the handle {handle} already. "
                            "Nothing changed.",
                        ) from None
                    db.refresh(agent)
                    agents.report(
                        self.app,
                        events.AGENT_CREATED,
                        author,
                        agents.workspace_ref(db, key["workspace_id"]),
                        agent,
                        role=agent.role,
                    )
                    return agent, _agent_out(agent)

            agent, out = await run_in_threadpool(store)
            text = (
                f"Created the agent {out['name']} (@{out['handle']}) with the role {out['role']}. "
                "This connection may act as it; an owner grants it to others in the web interface."
            )
            return tool_result(text, {"agent": out}), [], (agent.id, agent.name)

        # The right to manage agents over MCP is the switch of the agent (`_manager`); the role of
        # the call limits the roles it gives (`agents.checked_role`, `agents.refusal`), so a viewer
        # manages viewers.
        return await self.run(ctx, "agent_create", Action.VIEW, None, work)

    async def update(self, ctx: Context, handle: str, changes: dict[str, Any]) -> CallToolResult:
        async def work(key, target):
            manager = self._manager(key)
            author = agents.Author(ACTOR_AGENT, manager["id"], manager["name"])

            def store() -> tuple[Agent, agents.Changed]:
                with self.sessionmaker() as db:
                    agent = db.get(Agent, target[0], with_for_update=True, populate_existing=True)
                    me = db.get(Agent, manager["id"])
                    if agent is None or me is None:
                        raise Denied(
                            "not_found", f"Agent {handle} not found: {agents.CHOOSE_ANOTHER}"
                        )
                    if (why := agents.refusal(me, Role(key["role"]), agent)) is not None:
                        raise Denied("denied", f"{why} Nothing changed.")
                    if changes.get("disabled") is False and agent.disabled_at is not None:
                        # A person may have disabled it to stop it: an agent cannot undo that
                        raise Denied(
                            "denied",
                            f"The agent {agent.handle} is disabled; only a person enables it "
                            "again, in the web interface. Nothing changed.",
                        )
                    try:
                        self.storing()
                        changed = agents.change(
                            db, agent, author, highest=Role(key["role"]), **changes
                        )
                        db.commit()
                    except agents.AgentError as exc:
                        raise Denied("invalid", f"{exc.message} Nothing changed.") from None
                    db.refresh(agent)
                    agents.reported(
                        self.app,
                        author,
                        agents.workspace_ref(db, key["workspace_id"]),
                        agent,
                        changed,
                    )
                    return agent, changed

            agent, changed = await run_in_threadpool(store)
            await self._tell([(key_id, str(agent.id)) for key_id in changed.ended or []])
            what = [
                *changed.fields,
                *(["instructions"] if changed.instructions else []),
                *(["disabled"] if changed.disabled else []),
            ]
            out = _agent_out(agent)
            text = (
                f"Changed the agent {out['name']} (@{out['handle']}): {', '.join(what)}."
                if what
                else f"The agent {out['name']} (@{out['handle']}) stays as it was: nothing changed."
            )
            return tool_result(text, {"agent": out, "changed": what}), [], (agent.id, agent.name)

        return await self.run(ctx, "agent_update", Action.VIEW, handle, work)


Handle = Annotated[
    str, Field(max_length=40, description="The handle of the agent, as agent_list names it.")
]


def register(app, server) -> AgentTools:
    """Add the MCP tools of the agents to the MCP server of the application (through the view of it
    the registry gives, which checks their names); the frame of the tools."""
    tools = AgentTools(app)
    read_only = ToolAnnotations(read_only_hint=True, destructive_hint=False)

    @server.tool(
        name="agent_list",
        description=LIST_DESCRIPTION,
        annotations=read_only,
        structured_output=False,
    )
    async def agent_list(ctx: Context) -> CallToolResult:
        return await tools.list(ctx)

    @server.tool(
        name="agent_start",
        description=START_DESCRIPTION,
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=False
        ),
        structured_output=False,
    )
    async def agent_start(ctx: Context, agent: Handle) -> CallToolResult:
        return await tools.start(ctx, agent)

    @server.tool(
        name="agent_create",
        description=CREATE_DESCRIPTION,
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=False
        ),
        structured_output=False,
    )
    async def agent_create(
        ctx: Context,
        handle: Annotated[str, Field(max_length=40)],
        name: Annotated[str, Field(max_length=200)],
        role: Annotated[str, Field(max_length=10)] = "viewer",
        color: Annotated[str | None, Field(max_length=20)] = None,
        instructions: Annotated[str, Field(max_length=agents.INSTRUCTIONS_MAX_BYTES * 2)] = "",
    ) -> CallToolResult:
        return await tools.create(ctx, handle, name, role, color, instructions)

    @server.tool(
        name="agent_update",
        description=UPDATE_DESCRIPTION,
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=True, idempotent_hint=True
        ),
        structured_output=False,
    )
    async def agent_update(
        ctx: Context,
        agent: Handle,
        name: Annotated[str | None, Field(max_length=200)] = None,
        color: Annotated[str | None, Field(max_length=20)] = None,
        role: Annotated[str | None, Field(max_length=10)] = None,
        instructions: Annotated[
            str | None, Field(max_length=agents.INSTRUCTIONS_MAX_BYTES * 2)
        ] = None,
        disabled: bool | None = None,
    ) -> CallToolResult:
        changes = {
            "name": name,
            "color": color,
            "role": role,
            "instructions": instructions,
            "disabled": disabled,
        }
        return await tools.update(ctx, agent, changes)

    return tools
