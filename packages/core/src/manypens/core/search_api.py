"""The shared search over REST, for the web interface: GET /api/workspaces/{id}/search.

Members of the workspace search what they may see in it (manypens.core.search); for anyone else
the workspace does not exist (404). Read links and guests have no account and so no search.

    GET /api/workspaces/{id}/search?q=<query>[&app=<tool>][&kind=<kind>][&limit=<n>]

answers `{"hits": [...], "apps": {...}}`: the hits, the best first (app, kind, title, excerpt,
context, ref, path), and the tools with a search source with their titles and the titles of their
kinds per language, in the order of the navigation, for the grouping of the hits.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request

from . import search
from .auth import Db
from .permissions import Action
from .workspaces import Me, workspace_role

router = APIRouter(prefix="/api")


def apps_of(request: Request) -> dict[str, Any]:
    """The tools with a search source: their titles (of their web interface, else their name) and
    the titles of their kinds."""
    index: search.SearchIndex = request.app.state.search
    tools = {tool.name: tool for tool in request.app.state.registry.tools}
    apps: dict[str, Any] = {}
    for name, source in index.sources.items():
        tool = tools.get(name)
        interface = tool.interface if tool is not None else None
        title = dict(interface.title) if interface is not None and interface.title else {"en": name}
        apps[name] = {
            "title": title,
            "kinds": {kind: dict(titles) for kind, titles in source.kinds.items()},
        }
    return apps


@router.get("/workspaces/{workspace_id}/search")
def search_workspace(
    workspace_id: uuid.UUID,
    request: Request,
    db: Db,
    me: Me,
    q: Annotated[str, Query(max_length=search.QUERY_MAX)] = "",
    app: Annotated[str | None, Query(max_length=40)] = None,
    kind: Annotated[str | None, Query(max_length=search.KIND_MAX)] = None,
    limit: Annotated[int, Query(ge=1, le=search.LIMIT_MAX)] = search.LIMIT_DEFAULT,
) -> dict[str, Any]:
    role = workspace_role(db, me, workspace_id, Action.VIEW)
    index: search.SearchIndex = request.app.state.search
    viewer = search.Viewer(workspace_id=workspace_id, role=role, account_id=me.id)
    hits = index.search(db, viewer, q, app=app, kind=kind, limit=limit)
    return {"hits": [hit.as_json() for hit in hits], "apps": apps_of(request)}
