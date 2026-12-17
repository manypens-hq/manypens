"""The former addresses of the pages of the whiteboard.

Its pages were at the top of the server before the platform had tools: the workspaces at /, a
workspace at /w/<id>, a board at /b/<id>, a read link at /r#<token>. Now they are under the path of
the whiteboard (/draw). Every former address, with whatever follows it and its query, leads there
with a permanent redirect (301), so that bookmarks and shared links keep working; the fragment of a
read link (its token) never reaches the server and stays in the browser. The start page / stays a
page of the shell, which leads to the first tool.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

# The first part of each former address: /b/<id>, /w/<id>, /r
FORMER = ("/b", "/w", "/r")


def moved(path: str, raw_path: bytes | None, query: bytes) -> str:
    """The new address of a former one: `path` (or, as it was sent, `raw_path`) under `base`."""
    sent = raw_path.decode("latin-1") if raw_path else quote(path)
    return sent + (f"?{query.decode('latin-1')}" if query else "")


def former_addresses(base: str) -> APIRouter:
    """The routes of the former addresses, leading to the same address under `base`."""
    router = APIRouter(include_in_schema=False)

    def redirect(request: Request) -> RedirectResponse:
        scope = request.scope
        target = base + moved(scope["path"], scope.get("raw_path"), scope.get("query_string", b""))
        return RedirectResponse(target, status_code=301)

    for former in FORMER:
        for path in (former, f"{former}/{{rest:path}}"):
            router.add_api_route(path, redirect, methods=["GET", "HEAD"])
    return router
