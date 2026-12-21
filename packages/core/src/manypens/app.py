"""FastAPI application: the REST API and the web client it serves, put together from the platform
(manypens.core) and the installed tools, which the registry finds (manypens.core.registry; the first
tool is the whiteboard, manypens.draw).

create_app builds the application for the given settings; `manypens serve` (manypens.cli) and
manypens.main (for `uvicorn manypens.main:app --no-proxy-headers`) start it."""

import asyncio
import functools
import logging
import mimetypes
from contextlib import asynccontextmanager
from pathlib import Path

import anyio.to_thread
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from . import __version__
from .core import (
    admin,
    adminlog,
    agents,
    apikeys,
    auth,
    bodylimit,
    cleanup,
    demo,
    events,
    headers,
    interfaces,
    invitations,
    mail,
    mcp_server,
    oauth,
    passwords,
    providers,
    proxy,
    quotas,
    ratelimit,
    registry,
    search,
    search_api,
    shutdown,
    workspaces,
)
from .core.config import CONFIG_FILE, REQUEST_THREADS, Settings, get_settings
from .core.db import make_engine
from .core.mail import smtp_configured

log = logging.getLogger("manypens")

# Web app manifest of the favicon set; not every Python version knows this file extension.
mimetypes.add_type("application/manifest+json", ".webmanifest")


def create_app(settings: Settings | None = None, *, announce_setup_key: bool = True) -> FastAPI:
    settings = settings or get_settings()
    tools = registry.installed()  # the installed tools, in the order of their names
    # The authentication, image store, quota policy, and receivers of events the settings choose
    chosen = providers.select(settings)
    log.info("Providers: %s", providers.describe(settings))
    engine = make_engine(settings.database_url, pool_size=settings.database_pool_size)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # The threads of the event loop that run synchronous endpoints and `run_in_threadpool`; the
        # pool of the database has a connection for each of them by default (database_pool_size)
        anyio.to_thread.current_default_thread_limiter().total_tokens = REQUEST_THREADS
        if announce_setup_key:
            auth.ensure_setup_key(engine)
        # The search index rebuilds in the background what is not current (a new tool, a source of
        # another version, the empty index after an upgrade)
        app.state.search.start()
        # Ended sessions, reset links, and invitations are removed at the start and then regularly;
        # with another authentication than the password every reset link has ended
        # (manypens.core.cleanup). The realtime connections of the guests it removes end with them.
        ended = cleanup.running(
            app.state.sessionmaker,
            password_sign_in=settings.auth == auth.BUILT_IN_SIGN_IN,
            guests_removed=functools.partial(demo.disconnect_guests, app.state.registry),
        )
        # The pending work of password reset requests is done before the application stops
        # The demo workspace is put back to its saved state at its interval (manypens.core.demo)
        async with mcp_server.running(app), ended, demo.running(app), passwords.running():
            yield
        # The time of the stop is over: a mail still on its way (an invitation whose request was
        # cancelled, a stopped reset) is stopped, so that a mail server that does not answer does
        # not hold the end up
        mail.stop_sending()
        # Before the process ends, the requests the server cancelled answer (503) and log, and the
        # senders of the mails just stopped put back what they changed for them (an invitation):
        # both within ANSWER_CANCELLED_S Meanwhile the receivers of events get what still waits for
        # them, up to events.DRAIN_S, after a stop signal only until the end of the process
        # (Bus.stop_limit)
        await asyncio.gather(
            app.state.connections.answered(),
            mail.wait_settled(shutdown.ANSWER_CANCELLED_S),
            asyncio.to_thread(app.state.events.close),
            asyncio.to_thread(app.state.search.close),
        )
        engine.dispose()

    app = FastAPI(
        title="ManyPens",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    # The account of a session cookie, as the API limit remembers it; signing out forgets it
    # (manypens.core.auth)
    app.state.session_accounts = ratelimit.SessionAccounts()
    app.add_middleware(
        ratelimit.ApiRateLimit,
        exempt=registry.exemptions(tools),
        accounts=app.state.session_accounts,
    )
    app.add_middleware(headers.SecurityHeaders, https=settings.base_url.startswith("https://"))
    app.add_middleware(StripApiSlash)
    app.add_middleware(HeadLikeGet)
    # The WebSockets and streams that stay open end when the server stops (`manypens serve` calls
    # end)
    app.state.connections = shutdown.OpenConnections()
    # Called by `manypens serve` when the stop begins, with its deadline (time.monotonic()):
    # background work starts now and may run until then
    app.state.on_stop = [passwords.stopping]
    app.add_middleware(shutdown.EndOnShutdown, connections=app.state.connections)
    # The body of a request is counted while it arrives, before any route reads or parses it
    # (manypens.core.bodylimit)
    app.add_middleware(bodylimit.BodyLimit)
    # Added last, so it runs first: everything after it sees the address of the client and the
    # scheme it used.
    app.add_middleware(proxy.ForwardedHeaders, trusted=settings.trusted_proxies)
    app.state.settings = settings
    if not smtp_configured(settings):
        log.info(
            "No SMTP server is configured (MP_SMTP_HOST, or smtp_host in %s): the links of "
            "invitations and password resets are written to this log instead of being mailed",
            CONFIG_FILE,
        )
    app.state.auth = chosen.auth
    app.state.images = chosen.images
    app.state.quotas = quotas.Quotas(chosen.quota)
    app.state.limits = ratelimit.Limits(settings, quotas=app.state.quotas)
    app.state.engine = engine
    # OAuth for /mcp: its metadata, the authorization and token endpoints, and the API of the
    # consent page. First of all routes, so that a route OAuth defines answers before a route of the
    # authentication (a sign-in extension may legitimately serve routes under /oauth) or of a tool
    # with the same method and path. Tools add no routes under /oauth, /api/oauth, and /.well-known
    # at all: the registry refuses them when they start (manypens.core.registry.SERVER_PREFIXES).
    oauth.install(app)
    auth.install(app, engine)
    # The events of the platform and of the tools; the admin log keeps the admin events within the
    # request, every chosen receiver gets them from the delivery thread of the bus
    app.state.admin_log = adminlog.AdminLog(app.state.sessionmaker)
    # The shared search gets every event within the request as well, and hands it on to a thread
    # of its own (manypens.core.search)
    app.state.search = search.SearchIndex(app.state.sessionmaker, search.sources_of(tools))
    app.state.events = events.Bus(
        (*events.CORE_EVENTS, *(event_type for tool in tools for event_type in tool.event_types)),
        chosen.sinks,
        immediate=(app.state.admin_log, app.state.search),
    )
    # `manypens serve` names the latest time its process ends once it begins to stop
    app.state.on_stop_limit = [app.state.events.stop_limit]
    # The platform (manypens.core) with its tools (manypens.core.registry): what they hold in the
    # answers of the workspaces, the admin area, and the action log, their API routes after those of
    # the workspaces, their realtime channels after every API route, and their tools in the MCP
    # server.
    app.state.registry = running = registry.Registry.start(app, tools)
    app.include_router(invitations.router)
    app.include_router(admin.router)
    demo.install(app)
    app.include_router(passwords.router)
    app.include_router(workspaces.router)
    app.include_router(search_api.router)
    # The pages of a workspace in the shell, before the routes of the tools: a tool may lead the
    # addresses below /w elsewhere (Draw leads its former addresses to /draw), but not these
    workspace_pages(app, settings.web_dist / "index.html")
    for router in running.routers():
        app.include_router(router)
    app.include_router(apikeys.router)
    app.include_router(agents.router)
    for router in running.channels():
        app.include_router(router)
    mcp_server.install(app, running.mcp_server(app))
    # The interfaces of the tools for the web client: GET /api/tools, and their bundles under
    # /assets/tools (before the files of the web client under /assets)
    interfaces.install(app, tools)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Name only the affected fields and never echo the input (it may contain passwords).
        fields = sorted({str(e["loc"][-1]) for e in exc.errors() if e.get("loc")})
        return JSONResponse(
            {"detail": {"code": "validation_error", "fields": fields}}, status_code=422
        )

    @app.get("/api/health")
    def health() -> JSONResponse:
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
        except Exception as exc:
            # One line with the reason, so that the log tells why the instance counts as unhealthy
            # (the answer itself names no reason); no traceback, a monitor asks again and again.
            log.warning("Health check: the database is unreachable (%s)", first_line(exc))
            return JSONResponse({"status": "error", "database": "unreachable"}, status_code=503)
        return JSONResponse({"status": "ok", "database": "ok", "version": __version__})

    # Also /api itself (and /api/, which StripApiSlash makes /api): a path of the API, never a page
    # of the web client
    @app.api_route(
        "/api", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False
    )
    @app.api_route(
        "/api/{path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        include_in_schema=False,
    )
    def api_not_found(path: str = "") -> None:
        raise auth.error(404, "not_found")

    @app.api_route("/ws", methods=CHANNEL_METHODS, include_in_schema=False)
    @app.api_route("/ws/{path:path}", methods=CHANNEL_METHODS, include_in_schema=False)
    def channel_without_upgrade(path: str = "") -> JSONResponse:
        """A realtime channel opened without a WebSocket upgrade (for example through a proxy that
        drops the Upgrade header): 426 with a code, not a page of the web client. The channels
        themselves are WebSocket routes, which a plain HTTP request never reaches. With Upgrade, the
        connection option `upgrade` as well (RFC 9110, 7.8)."""
        return JSONResponse(
            {"detail": {"code": "websocket_required"}},
            status_code=426,
            headers={"Upgrade": "websocket", "Connection": "upgrade"},
        )

    @app.get("/.well-known/{path:path}", include_in_schema=False)
    def well_known(path: str) -> None:
        """Every other well-known path, and those of OAuth while it is off (manypens.core.oauth):
        404 instead of the web client, so that a client looking for OAuth discovery does not get an
        HTML page."""
        raise HTTPException(status_code=404)

    dist = settings.web_dist
    incomplete = [
        name
        for name, there in (
            ("index.html", (dist / "index.html").is_file()),
            ("assets/", (dist / "assets").is_dir()),
        )
        if not there
    ]
    if not dist.is_dir():
        log.warning("The web interface is missing (no directory %s); only the API is served", dist)
    elif incomplete:
        # Without these files the web client cannot load; the API keeps working.
        log.warning(
            "The web interface in %s is incomplete (missing: %s); only the API is served",
            dist,
            ", ".join(incomplete),
        )
    elif dist.is_dir():
        app.mount("/assets", HashedFiles(directory=dist / "assets"), name="assets")
        index = dist / "index.html"

        @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
        def spa(path: str) -> FileResponse:
            """Serve files of the build directly; every other path is a page of the web client
            (index.html). HEAD answers like GET without the body (link checkers, monitors). These
            files keep their names from one version to the next, so the browser checks for a newer
            one first (no-cache; an unchanged file costs a 304): after an update it never runs an
            old index.html that names bundles which are gone."""
            # No file has a NUL, a name longer than 255 bytes, or a path longer than MAX_PATH_BYTES.
            # Resolving such a path fails (500), raises, or finds nothing depending on the system
            # and the version of Python (from 3.14 on, is_file() answers False where it raised
            # before, and the path would become a page of the web client), so it is not found before
            # it is resolved.
            if (
                "\0" in path
                or len(path.encode()) > MAX_PATH_BYTES
                or any(len(part.encode()) > 255 for part in path.split("/"))
            ):
                raise HTTPException(status_code=404)
            try:
                candidate = (dist / path).resolve()
                found = (
                    bool(path) and candidate.is_file() and candidate.is_relative_to(dist.resolve())
                )
            except (
                OSError,
                ValueError,
            ):  # any other path the file system refuses (too long as a whole)
                raise HTTPException(status_code=404) from None
            if found:
                return FileResponse(candidate, headers=NO_CACHE)
            if "." in path.rsplit("/", 1)[-1]:
                raise HTTPException(status_code=404)
            return FileResponse(index, headers=NO_CACHE)

    return app


NO_CACHE = {"Cache-Control": "no-cache"}
# The pages of a workspace that belong to the shell (web/src/workspace.tsx): its members, its access
# keys, and the action log of its agents, at /w/<id>/<page>; the page of an agent below the members,
# at /w/<id>/members/<agent id>
WORKSPACE_PAGES = ("members", "keys", "log")


def workspace_pages(app: FastAPI, index: Path) -> None:
    """Serve the web client (index.html) at the addresses of the pages of a workspace and of its
    agents, with and without a trailing slash. Only an id of the form of a UUID matches; any other
    address below /w is left to the routes after these. Without a built web interface there is no
    page: 404, as for every other page then."""

    def page() -> FileResponse:
        if not index.is_file():
            raise HTTPException(status_code=404)
        return FileResponse(index, headers=NO_CACHE)

    for name in WORKSPACE_PAGES:
        for path in (f"/w/{{workspace_id:uuid}}/{name}", f"/w/{{workspace_id:uuid}}/{name}/"):
            app.add_api_route(path, page, methods=["GET", "HEAD"], include_in_schema=False)
    for path in (
        "/w/{workspace_id:uuid}/members/{agent_id:uuid}",
        "/w/{workspace_id:uuid}/members/{agent_id:uuid}/",
    ):
        app.add_api_route(path, page, methods=["GET", "HEAD"], include_in_schema=False)


# The longest path of a file of the web client: the smallest limit of a whole path among the systems
# ManyPens runs on (macOS 1024 bytes, Linux 4096), so a path is refused alike everywhere.
MAX_PATH_BYTES = 1024
# Every method of HTTP that may reach a path of the realtime channels without an upgrade
CHANNEL_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"]
# The files under /assets carry a hash of their content in their name (Vite), so a new version has
# new names.
IMMUTABLE = "public, max-age=31536000, immutable"


class HashedFiles(StaticFiles):
    """The files of the web client under /assets: named by their content, so the browser keeps them
    for a year."""

    def file_response(self, full_path, stat_result, scope, status_code: int = 200) -> Response:
        response = super().file_response(full_path, stat_result, scope, status_code)
        response.headers["Cache-Control"] = IMMUTABLE
        return response


def first_line(exc: BaseException) -> str:
    """The type and the first line of an exception (of a database error: of the error of its
    driver), for one line in the log."""
    orig = getattr(exc, "orig", None)
    lines = str(orig if orig is not None else exc).strip().splitlines()
    return (
        f"{type(orig if orig is not None else exc).__name__}: {lines[0]}"
        if lines
        else type(exc).__name__
    )


class HeadLikeGet:
    """Answer HEAD on a path of the server like GET, without the body: the API (/api and below),
    OAuth (/oauth/...), and the well-known paths (/.well-known/...).

    The routes there are defined for GET only; without this, a HEAD request would pass them by and
    reach the pages of the web client, which answer every path with index.html (200), also where GET
    gets 404, 405, 503, or the metadata of OAuth. So a monitor or a link checker that asks with HEAD
    gets the status and the headers GET would get, and everything on the way (the rate limit and its
    exemptions for GET) treats it as the GET it stands for. Where GET gets a page of the web client
    (the consent page under /oauth/consent/), so does HEAD."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] != "HEAD"
            or not like_get(scope.get("path", ""))
        ):
            await self.app(scope, receive, send)
            return

        async def headers_only(message) -> None:
            if (
                message["type"] == "http.response.pathsend"
            ):  # a file the server would send by itself
                message = {"type": "http.response.body", "body": b""}
            elif message["type"] == "http.response.body":
                message = {**message, "body": b""}
            await send(message)

        await self.app(dict(scope, method="GET"), receive, headers_only)


# The paths below which HEAD answers like GET (HeadLikeGet), and /api itself
HEAD_LIKE_GET = ("/api/", "/oauth/", "/.well-known/")


def like_get(path: str) -> bool:
    return path == "/api" or path.startswith(HEAD_LIKE_GET)


class StripApiSlash:
    """Treat an API path with a trailing slash like the path without it.

    Otherwise `/api/admin/workspaces/` would end up in the catch-all route (404) instead of the
    permission check (401/403)."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        path = scope.get("path", "")
        if scope["type"] == "http" and path.startswith("/api/") and path.endswith("/"):
            clean = path.rstrip("/")
            scope = dict(scope, path=clean, raw_path=clean.encode())
        await self.app(scope, receive, send)
