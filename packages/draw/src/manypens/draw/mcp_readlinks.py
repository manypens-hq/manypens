"""The MCP tools for read links: draw_create_read_link, draw_list_read_links, and
draw_revoke_read_link, in the frame of the board tools (manypens.draw.mcp_tools.BoardTools).

They follow the rules of the read links of the web interface (manypens.draw.readlinks), with a
switch instead of the owner role: an owner has to allow agents to manage read links in the settings
of the workspace (off by default), and then a call needs the editor role (the lower of the roles of
the key and of the agent it acts as; agents have the editor role at most). The switch is the consent
of the owners for every board of the workspace; they see and revoke every link in the board, with
the agent that created it. Every call is recorded in the action
log like any other tool call, with the ID of the link; the token and the password of a new link are
only in the answer of the call, never in the log.
"""

import secrets
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Annotated, Any

from mcp.server.mcpserver import Context
from mcp_types import CallToolResult, ToolAnnotations
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from manypens.core import security
from manypens.core.mcp_server import Denied, shown_id, tool_result
from manypens.core.models import utcnow
from manypens.core.permissions import Action

from . import readlinks, tabs
from .models import Board
from .tool import read_link_fragment, read_link_url

if TYPE_CHECKING:
    from .mcp_tools import BoardTools

CREATE, LIST, REVOKE = "draw_create_read_link", "draw_list_read_links", "draw_revoke_read_link"
# Days a new link may be valid: from one day to a year.
DAYS_MIN, DAYS_MAX = 1, 365
# A generated password: 12 random bytes, 16 URL-safe characters.
PASSWORD_BYTES = 12

SWITCH = (
    "Only where an owner allowed agents to manage read links in the settings of the workspace "
    '(Draw, the button "Read links" on the list of boards); off by default. Needs an access key '
    "with the editor role."
)
NOT_ALLOWED = (
    "Agents may not manage read links in this workspace: an owner allows it in the settings of "
    'the workspace (Draw, the button "Read links" on the list of boards). Nothing changed.'
)
NO_TAB = "Tab not found in this board (draw_list_tabs lists its tabs)."
LINK_FIELDS = "{id, prefix, createdAt, createdBy, overMcp, expiresAt, password}"


def _via(key: dict) -> str:
    """Who created a link over MCP, as the list of links shows it: the agent, or else the key."""
    agent = key.get("agent")
    return (agent["name"] if agent else key["name"])[:100]


def _check_allowed(tools: "BoardTools", key: dict) -> None:
    with tools.sessionmaker() as db:
        if not readlinks.agents_allowed(db, key["workspace_id"]):
            raise Denied("denied", NOT_ALLOWED)


def _describe(link: dict) -> str:
    expiry = f"expires {link['expiresAt']}" if link["expiresAt"] else "no expiry"
    password = "with a password" if link["password"] else "without a password"
    return (
        f"- {link['prefix']}… (id {link['id']}, created {link['createdAt']} by "
        f"{link['createdBy'] or 'unknown'}, {expiry}, {password})"
    )


async def create(
    tools: "BoardTools",
    ctx: Context,
    board_id: str,
    expires_in_days: int | None,
    password: bool,
    tab_id: str | None = None,
) -> CallToolResult:
    async def work(key, board):
        if tab_id is not None:
            try:
                tabs.find(await tools.hub.read(board[0], tabs.of), tab_id)
            except tabs.TabError:
                raise Denied("not_found", NO_TAB) from None
        expires_at = (
            utcnow() + timedelta(days=expires_in_days) if expires_in_days is not None else None
        )

        def store() -> tuple[dict, str, str | None]:
            _check_allowed(tools, key)
            plain = secrets.token_urlsafe(PASSWORD_BYTES) if password else None
            # The slow hash outside a transaction (security.hash_password)
            hashed = security.hash_password(plain) if plain is not None else None
            with tools.sessionmaker() as db:
                row = db.get(Board, board[0])
                if row is None or row.workspace_id != key["workspace_id"]:  # deleted meanwhile
                    raise Denied("not_found", f"Board {shown_id(board_id)} not found")
                tools.storing()
                link, token = readlinks.add_link(
                    db, board[0], None, expires_at, hashed, created_via=_via(key)
                )
                return readlinks.link_json(link, db), token, plain

        link, token, plain = await run_in_threadpool(store)
        settings = tools.app.state.settings
        address = (
            read_link_url(settings.base_url, token, tab_id) if settings.base_url_given else None
        )
        lines = [f'Read link {link["prefix"]}… created for the board "{board[1]}".']
        if address is not None:
            lines.append(f"Link: {address}")
        else:
            lines.append(
                "The server has no base_url set, so there is no complete link: it is the address "
                f"of the server followed by /draw/r#{read_link_fragment(token, tab_id)}"
            )
        if plain is not None:
            lines.append(f"Password: {plain}")
        lines.append(
            "Anyone with the link"
            + (" and the password" if plain is not None else "")
            + " can view the board live and export it, without an account, until it "
            + (f"expires ({link['expiresAt']}) or " if link["expiresAt"] else "")
            + "is revoked. The link"
            + (" and the password are" if plain is not None else " is")
            + " shown only in this answer: give "
            + ("them" if plain is not None else "it")
            + " to the person now; they are stored nowhere."
        )
        structured: dict[str, Any] = {**link, "token": token, "link": address}
        if plain is not None:
            structured["passwordText"] = plain
        return tool_result("\n".join(lines), structured), [link["id"]]

    return await tools.run(ctx, CREATE, Action.EDIT_CONTENT, board_id, work)


async def list_links(tools: "BoardTools", ctx: Context, board_id: str) -> CallToolResult:
    async def work(key, board):
        def query() -> list[dict]:
            _check_allowed(tools, key)
            with tools.sessionmaker() as db:
                return readlinks.links_json(db, readlinks.active_links(db, board[0]))

        links = await run_in_threadpool(query)
        plural = "" if len(links) == 1 else "s"
        text = f'{len(links)} valid read link{plural} of the board "{board[1]}"'
        text += (":\n" + "\n".join(_describe(x) for x in links)) if links else "."
        return tool_result(text, {"links": links}), []

    return await tools.run(ctx, LIST, Action.EDIT_CONTENT, board_id, work)


async def revoke(tools: "BoardTools", ctx: Context, board_id: str, link_id: str) -> CallToolResult:
    async def work(key, board):
        try:
            wanted = uuid.UUID(str(link_id))
        except ValueError:
            raise Denied("not_found", f"Read link {shown_id(link_id)} not found") from None

        def store() -> None:
            _check_allowed(tools, key)
            with tools.sessionmaker() as db:
                tools.storing()
                if not readlinks.revoke(db, board[0], wanted):
                    raise Denied("not_found", f"Read link {shown_id(link_id)} not found")

        await run_in_threadpool(store)
        closed = await tools.hub.disconnect_read_link(wanted)
        text = (
            f'Read link {wanted} of the board "{board[1]}" revoked; '
            f"{closed} open connection{'' if closed == 1 else 's'} through it closed."
        )
        return tool_result(text, {"id": str(wanted), "closed": closed}), [str(wanted)]

    return await tools.run(ctx, REVOKE, Action.EDIT_CONTENT, board_id, work)


def add_tools(server, tools: "BoardTools", board_id_type) -> None:
    """The read link tools on `server`, with the board_id argument of the other board tools."""

    @server.tool(
        name=CREATE,
        description="Create a read link for a board: anyone with it views the board live and "
        "exports it, without an account, and changes nothing. Optionally it expires after "
        f"expires_in_days ({DAYS_MIN} to {DAYS_MAX}) and needs a password (password true: the "
        "server generates one), and opens the board at a tab (tab_id; the link still shows every "
        "tab of the board, and the guest can switch between them). " + SWITCH + " Returns as text "
        "and as structured content "
        f"{LINK_FIELDS[:-1]}, token, link, passwordText}}: link is the complete address (null if "
        "the server has no base_url set), passwordText only with a password. The link and the "
        "password are shown only in this answer and stored nowhere: give them to the person who "
        "asked for the link, and do not write them into a board.",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=False
        ),
        structured_output=False,
    )
    async def create_read_link(
        board_id: board_id_type,
        ctx: Context,
        expires_in_days: Annotated[
            int | None,
            Field(
                strict=True,
                ge=DAYS_MIN,
                le=DAYS_MAX,
                description="Days until the link expires. Without it the link is valid until it "
                "is revoked.",
            ),
        ] = None,
        password: Annotated[
            bool,
            Field(description="true: the link needs a password, which the server generates."),
        ] = False,
        tab_id: Annotated[
            str | None,
            Field(
                description="ID of the tab the board opens at (main or a UUID, as draw_list_tabs "
                "returns it). Without it: the first tab."
            ),
        ] = None,
    ) -> CallToolResult:
        return await create(tools, ctx, board_id, expires_in_days, password, tab_id)

    @server.tool(
        name=LIST,
        description="List the valid read links of a board (neither revoked nor expired), oldest "
        "first: as text and as structured content {links: ["
        + LINK_FIELDS
        + "]}; prefix is the start of the token, overMcp whether the link was created over MCP "
        "(createdBy then names the agent or the access key), password whether it needs one. "
        "Tokens and passwords are not shown. " + SWITCH,
        annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False),
        structured_output=False,
    )
    async def list_read_links(board_id: board_id_type, ctx: Context) -> CallToolResult:
        return await list_links(tools, ctx, board_id)

    @server.tool(
        name=REVOKE,
        description="Revoke a read link of a board (id from draw_list_read_links): it is invalid "
        "at once, and views open through it end. Returns as text and as structured content "
        "{id, closed}; closed is the number of connections that ended. " + SWITCH,
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=True, idempotent_hint=False
        ),
        structured_output=False,
    )
    async def revoke_read_link(
        board_id: board_id_type,
        link_id: Annotated[
            str, Field(description="ID of the read link (as returned by draw_list_read_links).")
        ],
        ctx: Context,
    ) -> CallToolResult:
        return await revoke(tools, ctx, board_id, link_id)
