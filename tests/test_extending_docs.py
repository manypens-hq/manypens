"""docs/extending.md says what the code does: its list of events is the list of the events of the
platform and of the installed tools (name, version, fields), its reserved names are those of the
registry, and its relative links lead to files of the repository."""

from __future__ import annotations

import ast
import inspect
import re
from pathlib import Path

from manypens.core import events, registry

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "extending.md"


def text() -> str:
    return DOC.read_text(encoding="utf-8")


def names(listed: str) -> tuple[str, ...]:
    return tuple(f.strip() for f in listed.split(",")) if listed else ()


def test_the_list_of_events_is_that_of_the_code() -> None:
    """Name, version, fields, and optional fields (after "; optional:") of every event."""
    pattern = r"^\| `([a-z0-9_.]+)` \| (\d+) \| ([a-z_, ]+?)(?:; optional: ([a-z_, ]+))? \|$"
    rows = re.findall(pattern, text(), re.M)
    documented = {
        name: (int(version), names(fields), names(optional))
        for name, version, fields, optional in rows
    }
    assert len(documented) == len(rows)  # no event twice
    declared = [
        *events.CORE_EVENTS,
        *(t for tool in registry.installed() for t in tool.event_types),
    ]
    assert documented == {t.name: (t.version, t.fields, t.optional) for t in declared}
    assert documented["draw.board.created"][2] == ("copied_from",)


def test_the_admin_events_are_named() -> None:
    sentence = re.search(r"The admin log keeps (.*?)\.\n", text(), re.S)
    assert sentence
    named = set(re.findall(r"`([a-z0-9_.]+)`", sentence.group(1)))
    assert named == {t.name for t in events.ADMIN_EVENTS}


def test_the_reserved_names_are_those_of_the_registry() -> None:
    line = re.search(r"Reserved, never the name of a tool: (.*?)\.\n", text(), re.S)
    assert line
    assert set(re.findall(r"`([a-z]+)`", line.group(1))) == registry.RESERVED_NAMES


def test_the_quotas_of_the_platform_are_those_it_asks_for() -> None:
    from manypens.core.config import Settings
    from manypens.core.quotas import ConfiguredQuotas, Limit, Quota, Quotas
    from manypens.core.ratelimit import Limits

    pattern = r"The platform asks for its limits\s+once at the start: (.*?) \("
    sentence = re.search(pattern, text(), re.S)
    assert sentence
    asked: list[str] = []

    class Recorded(ConfiguredQuotas):
        def limit(self, quota: Quota) -> Limit:
            asked.append(quota.name)
            return super().limit(quota)

    Limits(Settings(secret_key="s" * 40, data_dir=ROOT / ".no-such-dir"), quotas=Quotas(Recorded()))
    assert re.findall(r"`([a-z0-9_.]+)`", sentence.group(1)) == asked


def test_the_quotas_of_draw_are_those_it_asks_for() -> None:
    """The quotas Draw asks for per request: the constants of its modules that name one."""
    from manypens.draw import boardio, boards, images, suggestions

    sentence = re.search(r"Draw asks per\s+request: (.*?)\.\s+The\s+MCP", text(), re.S)
    assert sentence
    asked = {
        value
        for module in (boardio, boards, images, suggestions)
        for key, value in vars(module).items()
        if key.endswith("QUOTA") and isinstance(value, str)
    }
    assert "draw.boards" in asked
    assert set(re.findall(r"`(draw\.[a-z_]+)`", sentence.group(1))) == asked


def mcp_tools_asking_for(function: str) -> set[str]:
    """The MCP tools of Draw whose work calls `function` (by name, as `function` or `x.function`):
    the tools as their registration names them (`@server.tool(name=...)` in
    manypens.draw.mcp_tools, which call a method of `tools`), through the methods of BoardTools
    those call or pass on (`self.<method>`), however deep, and the functions of
    manypens.draw.copying they call (`copying.<function>`, shared with the web interface)."""
    from manypens.draw import copying, mcp_tools

    tree = ast.parse(inspect.getsource(mcp_tools))
    frame = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "BoardTools")
    methods = {
        f.name: f for f in frame.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
    }

    def calls_directly(node: ast.AST) -> bool:
        return any(
            (isinstance(n, ast.Attribute) and n.attr == function)
            or (isinstance(n, ast.Name) and n.id == function)
            for n in ast.walk(node)
        )

    shared = {
        f.name
        for f in ast.parse(inspect.getsource(copying)).body
        if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and calls_directly(f)
    }

    def calls(node: ast.AST) -> bool:
        return calls_directly(node) or any(
            isinstance(n, ast.Attribute)
            and isinstance(n.value, ast.Name)
            and n.value.id == "copying"
            and n.attr in shared
            for n in ast.walk(node)
        )

    def used(node: ast.AST) -> set[str]:
        return {
            n.attr
            for n in ast.walk(node)
            if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
            if n.value.id in ("self", "tools") and n.attr in methods
        }

    def reaches(name: str, seen: frozenset[str] = frozenset()) -> bool:
        if name in seen:
            return False
        method = methods[name]
        return calls(method) or any(reaches(m, seen | {name}) for m in used(method))

    registered: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if isinstance(decorator, ast.Call) and getattr(decorator.func, "attr", "") == "tool":
                names = [k.value for k in decorator.keywords if k.arg == "name"]
                if names and isinstance(names[0], ast.Constant):
                    registered[str(names[0].value)] = used(node)
    assert len(registered) >= 10, registered  # every MCP tool of Draw is found
    return {tool for tool, used_methods in registered.items() if any(map(reaches, used_methods))}


def test_the_mcp_tools_that_create_a_board_ask_for_the_quota_of_boards() -> None:
    """The documentation names the MCP tools that ask for draw.boards, and those are the tools
    whose work asks for it (manypens.draw.boards.boards_limit)."""
    sentence = re.search(
        r"The\s+MCP\s+tools\s+ask for the same quotas: (.*?); for an", text(), re.S
    )
    assert sentence
    named = re.search(
        r"((?:`draw_[a-z_]+`(?:,\s+and\s+|,\s+|\s+and\s+))*`draw_[a-z_]+`)\s+for\s+`draw\.boards`",
        sentence.group(1),
    )
    assert named
    documented = set(re.findall(r"`(draw_[a-z_]+)`", named.group(1)))
    asking = mcp_tools_asking_for("boards_limit")
    assert asking  # the tools that create a board
    assert documented == asking


def test_the_relative_links_lead_to_files_of_the_repository() -> None:
    links = re.findall(r"\]\(([^)]+)\)", text())
    assert links
    for link in links:
        assert not re.match(r"[a-z]+:", link), link  # relative only
        assert (DOC.parent / link).resolve().exists(), link
