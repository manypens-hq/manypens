"""The MCP tools for the tabs of a board: draw_list_tabs, draw_create_tab, draw_rename_tab, and
draw_delete_tab, in the frame of the board tools (manypens.draw.mcp_tools.BoardTools).

Tabs are content of the board (manypens.draw.tabs): a change goes through `Hub.change` like a change
of elements, as one transaction that everyone viewing the board sees at once and that is checked
like every update of the realtime channel. Deleting a tab deletes the elements on it; over MCP that
cannot be undone (the editor can undo its own deletion). Moving and duplicating tabs is done in the
editor.
"""

from typing import TYPE_CHECKING, Annotated

from mcp.server.mcpserver import Context
from mcp_types import CallToolResult, ToolAnnotations
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from manypens.core.mcp_server import tool_result
from manypens.core.permissions import Action

from . import agent_edits, tabs
from .summary import counted

if TYPE_CHECKING:
    from .mcp_tools import BoardTools

LIST, CREATE, RENAME, DELETE = (
    "draw_list_tabs",
    "draw_create_tab",
    "draw_rename_tab",
    "draw_delete_tab",
)
# The messages of a refused change: they name the rule, never a value of the call
MESSAGES = {
    "not_found": "no tab with this ID in the board (draw_list_tabs lists the tabs)",
    "invalid_name": f"a tab name has 1 to {tabs.name_max()} characters, not only spaces",
    "too_many_tabs": f"a board has at most {tabs.max_tabs()} tabs",
    "last_tab": "the last tab of a board cannot be deleted",
    "suggestion_mode": "the suggestion mode is on for this board: a tab with elements on it is not "
    "deleted; suggest deleting its elements with draw_delete_elements, and a person deletes the "
    "tab in the editor",
}
PLACES = {"not_found": "$.tab_id", "invalid_name": "$.name"}


class TabRefused(agent_edits.EditError):
    """A refused change of tabs: the error of an invalid call, which leaves the board unchanged.
    Its message starts with what was not done (`refusal`) instead of naming element data, and
    names a place in the input only where one argument is at fault."""

    def __init__(self, path: str | None, message: str, refusal: str) -> None:
        super().__init__(path or "$", message)
        self.refusal = refusal
        if path is None:
            self.args = (message,)


def _tab_change(fn, refusal: str):
    """A change of tabs for Hub.change: a refused change as the error of an invalid call
    (TabRefused, starting with `refusal`), which leaves the board unchanged."""

    def change(doc):
        try:
            return fn(doc)
        except tabs.TabError as exc:
            raise TabRefused(PLACES.get(exc.code), MESSAGES[exc.code], refusal) from None

    return change


def _listed(board_tabs: list[tabs.Tab]) -> list[dict]:
    return [t.json() for t in board_tabs]


def _lines(board_tabs: list[tabs.Tab]) -> str:
    return "\n".join(f'- "{t.name}" (id {t.id})' for t in board_tabs)


async def list_tabs(tools: "BoardTools", ctx: Context, board_id: str) -> CallToolResult:
    async def work(key, board):
        language = await run_in_threadpool(tools.language, key)
        board_tabs = tabs.localized(await tools.hub.read(board[0], tabs.of), language)
        tools.presence(key, board, None)
        text = (
            f'{counted(len(board_tabs), "tab")} of the board "{board[1]}", in their order:\n'
            + _lines(board_tabs)
        )
        return tool_result(text, {"tabs": _listed(board_tabs)}), []

    return await tools.run(ctx, LIST, Action.VIEW, board_id, work)


async def create(tools: "BoardTools", ctx: Context, board_id: str, name: str) -> CallToolResult:
    from .mcp_tools import NO_LINK  # mcp_tools imports this module

    async def work(key, board):
        # The first tab of a board without tabs of its own gets its entry now, named in the language
        # of the account of the key, as the editor names it in the language of its interface
        language = await run_in_threadpool(tools.language, key)
        tab = await tools.hub.change(
            board[0],
            _tab_change(
                lambda doc: tabs.create(doc, name, language=language), "The tab is not created"
            ),
            tools.storing,
        )
        tools.presence(key, board, None)
        url = tools.link(board[0], tab.id)
        text = f'Tab "{tab.name}" (id {tab.id}) created after the last tab of "{board[1]}". '
        data = {"tab": tab.json()}
        if url:
            data["url"] = url
            text += f"The tab in the browser: {url}"
        else:
            text += NO_LINK.format(what="the board", name=board[1])
        return tool_result(text, data), [tab.id]

    return await tools.run(ctx, CREATE, Action.EDIT_CONTENT, board_id, work)


async def rename(
    tools: "BoardTools", ctx: Context, board_id: str, tab_id: str, name: str
) -> CallToolResult:
    async def work(key, board):
        tab = await tools.hub.change(
            board[0],
            _tab_change(lambda doc: tabs.rename(doc, tab_id, name), "The tab is not renamed"),
            tools.storing,
        )
        tools.presence(key, board, None)
        text = f'Tab {tab.id} of "{board[1]}" is now named "{tab.name}".'
        return tool_result(text, {"tab": tab.json()}), [tab.id]

    return await tools.run(ctx, RENAME, Action.EDIT_CONTENT, board_id, work)


async def delete(tools: "BoardTools", ctx: Context, board_id: str, tab_id: str) -> CallToolResult:
    async def work(key, board):
        # Deleting a tab deletes its elements: where changes of agents wait as suggestions
        # (manypens.draw.suggestions), only an empty tab is deleted directly
        guarded = await run_in_threadpool(tools._mode_on, key, board[0])

        def delete_tab(doc):
            tab, gone = tabs.delete(doc, tab_id)
            if guarded and gone:
                raise tabs.TabError("suggestion_mode", MESSAGES["suggestion_mode"])
            return tab, gone

        tab, gone = await tools.hub.change(
            board[0], _tab_change(delete_tab, "The tab is not deleted"), tools.storing
        )
        tools.presence(key, board, None)
        text = (
            f'Tab "{tab.name}" (id {tab.id}) of "{board[1]}" deleted, with '
            f"{counted(len(gone), 'element')} on it."
        )
        return tool_result(text, {"tab": tab.json(), "elements": len(gone)}), [tab.id]

    return await tools.run(ctx, DELETE, Action.EDIT_CONTENT, board_id, work)


def add_tools(server, tools: "BoardTools", board_id_type) -> None:
    """The tab tools on `server`, with the board_id argument of the other board tools."""
    from .mcp_tools import TELL_LINK, URL_FIELD  # mcp_tools imports this module

    tab_id_type = Annotated[
        str,
        Field(description="ID of the tab (main or a UUID, as draw_list_tabs returns it)."),
    ]
    name_type = Annotated[
        str,
        Field(
            description=f"Name of the tab: 1 to {tabs.name_max()} characters after leading and "
            "trailing spaces are removed (they are). Names need not be unique."
        ),
    ]

    @server.tool(
        name=LIST,
        description="List the tabs (pages) of a board in their order, like the sheets of a "
        "spreadsheet: every board has at least one; a board without tabs of its own has one, "
        "main. Returns as text and as structured content {tabs: [{id, name}]}. Give an id as "
        "tab_id to draw_read_board, draw_create_elements, draw_render_png, and the other tools "
        "that work on one tab; without tab_id they work on the first tab.",
        annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False),
        structured_output=False,
    )
    async def list_board_tabs(board_id: board_id_type, ctx: Context) -> CallToolResult:
        return await list_tabs(tools, ctx, board_id)

    @server.tool(
        name=CREATE,
        description="Create an empty tab after the last tab of a board, as one change that "
        "everyone viewing the board sees at once. Returns as text and as structured content "
        "{tab: {id, name}, url}; url opens the board at the new tab. "
        + URL_FIELD
        + f" A board has at most {tabs.max_tabs()} tabs. "
        + TELL_LINK
        + " Needs an access key with the editor role.",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=False
        ),
        structured_output=False,
    )
    async def create_tab(board_id: board_id_type, name: name_type, ctx: Context) -> CallToolResult:
        return await create(tools, ctx, board_id, name)

    @server.tool(
        name=RENAME,
        description="Rename a tab of a board. Returns as text and as structured content "
        "{tab: {id, name}}. Needs an access key with the editor role.",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=True
        ),
        structured_output=False,
    )
    async def rename_tab(
        board_id: board_id_type, tab_id: tab_id_type, name: name_type, ctx: Context
    ) -> CallToolResult:
        return await rename(tools, ctx, board_id, tab_id, name)

    @server.tool(
        name=DELETE,
        description="Delete a tab of a board and every element on it; this cannot be undone over "
        "MCP. The last tab of a board cannot be deleted, and where the suggestion mode is on for "
        "the board only an empty tab. Returns as text and as structured content "
        "{tab: {id, name}, elements} (the number of elements deleted). Needs an access key with "
        "the editor role.",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=True, idempotent_hint=False
        ),
        structured_output=False,
    )
    async def delete_tab(
        board_id: board_id_type, tab_id: tab_id_type, ctx: Context
    ) -> CallToolResult:
        return await delete(tools, ctx, board_id, tab_id)
