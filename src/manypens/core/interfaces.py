"""The web interfaces of the tools for the shell, the web interface of the platform (web/src).

GET /api/tools lists the manifest of every tool with an interface whose bundle is there (name,
display name per language, path, entry module, style sheets, pages open without an account, the
version of the tool interface it is built for, and, if the tool names them, its icon and the address
of its count), in the order of the navigation (`Interface.order`, then the name); the shell leads
from its start page to the first of them. It needs no account,
because the pages of a read link load a tool as well. The bundle of a tool (the directory of its
entry, manypens.core.registry.Interface) is served at /assets/tools/<name>/. Its entry and style
sheets keep their names from one version to the next, so every answer asks the browser to check for
a newer file first (Cache-Control: no-cache; an unchanged file costs a 304).
"""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Request
from fastapi.staticfiles import StaticFiles

from .registry import BUNDLES, Interface, Tool, navigation_order

if TYPE_CHECKING:
    from fastapi import FastAPI
    from starlette.responses import Response
    from starlette.types import Scope

log = logging.getLogger("manypens")

router = APIRouter()


class BundleFiles(StaticFiles):
    """The files of the bundle of a tool, always checked again by the browser (see above)."""

    def file_response(
        self,
        full_path: str | os.PathLike[str],
        stat_result: os.stat_result,
        scope: Scope,
        status_code: int = 200,
    ) -> Response:
        response = super().file_response(full_path, stat_result, scope, status_code)
        response.headers["Cache-Control"] = "no-cache"
        return response


def served(tools: Sequence[Tool]) -> list[tuple[Tool, Interface, str]]:
    """The tools whose interface is there (an entry, and its files in the package), each with its
    interface and the directory of its bundle. A tool whose bundle is incomplete is named in the
    log; its pages are not offered. In the order of the navigation (`navigation_order`)."""
    found = []
    for tool in sorted(tools, key=navigation_order):
        interface = tool.interface
        if interface is None or interface.entry is None or not interface.bundle:
            continue
        missing = [f for f in (interface.entry, *interface.css) if not (tool.files / f).is_file()]
        if missing:
            log.warning(
                "The web interface of the tool %s is incomplete (missing in %s: %s); its pages are "
                "not offered",
                tool.name,
                tool.files,
                ", ".join(missing),
            )
            continue
        found.append((tool, interface, interface.bundle))
    return found


def manifest(tool: Tool, interface: Interface, entry: str) -> dict[str, Any]:
    """The manifest of a tool for the shell (web/src/tools.ts, ToolManifest). The optional fields
    (icon, countPath) are there only when the tool names them, so the manifest of a tool without
    them stays as it was."""
    found: dict[str, Any] = {
        "name": tool.name,
        "title": dict(interface.title),
        "path": interface.path,
        "entry": interface.url(tool.name, entry),
        "css": [interface.url(tool.name, f) for f in interface.css],
        "public": list(interface.public),
        "toolInterface": tool.tool_interface,
    }
    if interface.icon is not None:
        found["icon"] = interface.icon
    if interface.count_path is not None:
        found["countPath"] = interface.count_path
    return found


def install(app: FastAPI, tools: Sequence[Tool]) -> None:
    """Serve the bundles of the tools (before the files of the shell under /assets) and list them in
    GET /api/tools."""
    offered = served(tools)
    app.state.interfaces = [
        manifest(tool, interface, interface.entry or "") for tool, interface, _ in offered
    ]
    for tool, _, bundle in offered:
        app.mount(
            f"{BUNDLES}/{tool.name}",
            BundleFiles(directory=tool.files / bundle),
            name=f"bundle-{tool.name}",
        )
    app.include_router(router)


@router.get("/api/tools")
def list_tools(request: Request) -> dict[str, Any]:
    return {"tools": request.app.state.interfaces}
