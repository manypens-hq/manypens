"""OAuth 2.1 for the MCP endpoint: ManyPens is the authorization server of /mcp and its resource
server. A person signs in in the browser and approves a client on the consent page of the web
interface, with a workspace and a role; the client gets short-lived access tokens that act as an
OAuth connection. A connection is a row of api_keys (manypens.core.models.ApiKey, with `resource`
set): the same roles, action log, limits, and revocation apply as to an access key, and /mcp
checks it on every request the same way (manypens.core.mcp_server.key_for).

- Metadata: the protected resource (RFC 9728) and the authorization server (RFC 8414). Every
  address comes from the setting base_url, never from a header of the request. With a path in the
  base URL, the well-known path comes before it (RFC 8414, 3.1; RFC 9728, 3.1).
- Registration of clients (RFC 7591), open to anyone, limited: per client address
  (core.oauth_registrations), at most MAX_UNUSED_CLIENTS clients that were never connected, only
  redirect URIs of the setting oauth_redirect_uris, and unused clients are removed
  (manypens.core.cleanup).
- Authorization: code flow with PKCE (S256 only) and the resource indicator (RFC 8707, required).
  A request with an unknown client or a redirect URI that is not registered for it gets a page of
  its own, never a redirect (no open redirector); every other error goes back to the client with
  `state` and `iss` (RFC 9207). A valid request is stored as a pending request and bound to the
  browser by a cookie (one value per browser, so that several requests of it can be open side by
  side); the consent page decides it once, with the session of the person and its CSRF token
  (`/api/oauth/requests/...`). The access log of the server shows these paths without the handle
  (`AccessLogMask`).
- Token endpoint: the code (single use, 60 s) and refresh tokens (single use, rotated). A code or a
  refresh token used a second time revokes the whole connection. Access tokens live one hour,
  refresh tokens 30 days, a connection 90 days from its approval.
- Revocation (RFC 7009) and the connections of the signed-in account (`/api/oauth/connections`).

Only SHA-256 hashes of secrets (client secrets, handles, cookie values, codes, tokens) are stored;
each plain text exists only in the one response that hands it out. OAuth is only there when the
base URL is https or on a loopback address and the setting oauth is on (`server_of`); otherwise
these routes answer 404 and /mcp takes access keys only.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import html
import ipaddress
import json
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Any
from urllib.parse import parse_qsl, unquote_plus, urlencode, urlsplit, urlunsplit

from anyio import from_thread
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session as DbSession
from starlette.concurrency import run_in_threadpool

from . import apikeys, bodylimit, ratelimit, security
from .auth import CurrentSession, Db, error, require_csrf, require_person, secure_cookies
from .config import LOOPBACK_HOSTS, Settings, redirect_uri_problem
from .models import (
    ACTOR_ACCOUNT,
    ACTOR_KEY,
    Account,
    AgentAction,
    ApiKey,
    Membership,
    OAuthClient,
    OAuthCode,
    OAuthRequest,
    OAuthToken,
    Session,
    Workspace,
    utcnow,
)
from .permissions import RANK, Role

log = logging.getLogger("manypens.oauth")

router = APIRouter(include_in_schema=False)
api_router = APIRouter(prefix="/api")
# A person: a guest of the demo workspace (manypens.core.demo) connects no OAuth client
Me = Annotated[Account, Depends(require_person)]

# Each plain text: a prefix that tells what it is, then random characters (manypens.core.security).
CLIENT_PREFIX = "mpc_"  # client ID, 128 bits
CONFIDENTIAL_PREFIX = "mps_"  # client secret of a confidential client, 256 bits
CODE_PREFIX = "mpk_"  # authorization code
ACCESS_PREFIX = "mpa_"  # access token
REFRESH_PREFIX = "mpr_"  # refresh token
TOKEN_MAX = 200  # longer than any plain text handed out here
# How long each lives.
REQUEST_LIFETIME = timedelta(minutes=10)
CODE_LIFETIME = timedelta(seconds=60)
ACCESS_LIFETIME = timedelta(hours=1)
REFRESH_LIFETIME = timedelta(days=30)
CONNECTION_LIFETIME = timedelta(days=90)
# The one scope. Unknown scopes are not refused but not granted; offline_access is taken and
# ignored (there is always a refresh token). The role chosen on the consent page decides the rights.
SCOPE = "mcp"
SCOPES_SUPPORTED = ("mcp", "offline_access")
# Active connections per account, over every workspace.
MAX_CONNECTIONS = 20
# Clients that were never connected; above this, registrations are refused until the removal of
# unused clients (manypens.core.cleanup) makes room.
MAX_UNUSED_CLIENTS = 1000
REGISTRATION_BYTES = 16 * 1024
REDIRECT_URIS_MAX = 10
NAME_MAX = 100
STATE_MAX = 500
# The marks that change the direction of text (Unicode bidi controls): in the name of a client they
# could make the consent page show a name other than the one the client registered.
BIDI_CONTROLS = frozenset(
    "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)
# The separators of lines and of paragraphs (U+2028, U+2029): they would break the name of a client
# into several lines. Python counts them as white space, so they are looked for before the name is
# stripped.
LINE_SEPARATORS = frozenset("\u2028\u2029")
AUTH_METHODS = ("none", "client_secret_post", "client_secret_basic")
# RFC 7591, 2: a client that names no method authenticates with HTTP Basic.
DEFAULT_AUTH_METHOD = "client_secret_basic"
GRANT_TYPES = ("authorization_code", "refresh_token")
# The prefix of a connection in api_keys, where an access key has the first characters of its key.
CONNECTION_PREFIX = "oauth"
# PKCE (RFC 7636): the verifier is 43 to 128 unreserved characters; an S256 challenge is the
# base64url of a SHA-256 without padding, 43 characters.
VERIFIER = re.compile(r"[A-Za-z0-9\-._~]{43,128}")
CHALLENGE = re.compile(r"[A-Za-z0-9\-_]{43}")
HANDLE = re.compile(r"[A-Za-z0-9\-_]{43}")
BROWSER = HANDLE  # the value of the cookie that binds a request: the same form as a handle
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
# The paths that carry the handle of a pending request: the consent page and its API.
HANDLE_IN_PATH = re.compile(r"(/oauth/consent/|/api/oauth/requests/)[^/?&#\s\"]+")
HANDLE_MASK = "***"
# The words of a search (GET /api/workspaces/{id}/search?q=...): what people look for can be as
# telling as what they write, so the access log masks it too (AccessLogMask).
SEARCH_TERMS_IN_PATH = re.compile(
    r"(/api/workspaces/[^/?#\s\"]+/search\?(?:[^#\s\"]*&)?q=)[^&#\s\"]*"
)


# --- Where OAuth is -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Server:
    """The addresses of the authorization server and of the protected resource, from base_url."""

    issuer: str  # the base URL without a trailing slash
    origin: str  # scheme and host of the base URL
    path: str  # its path ("" without one)

    @property
    def resource(self) -> str:
        """The canonical address of the MCP endpoint: the audience of every access token."""
        return f"{self.issuer}/mcp"

    @property
    def resource_metadata_path(self) -> str:
        return f"/.well-known/oauth-protected-resource{self.path}/mcp"

    @property
    def resource_metadata_url(self) -> str:
        return self.origin + self.resource_metadata_path

    @property
    def metadata_path(self) -> str:
        return f"/.well-known/oauth-authorization-server{self.path}"

    def url(self, path: str) -> str:
        return self.issuer + path

    def resources(self) -> set[str]:
        """What a client may name as the resource: the MCP endpoint, also with a trailing slash, and
        the base URL. All of them mean this server; the canonical address is stored."""
        return {self.resource, f"{self.resource}/", self.issuer}


def server_of(settings: Settings) -> tuple[Server | None, str]:
    """The OAuth server of the settings, or None with the reason why there is none. All endpoints
    of an authorization server have to be https; a loopback address is fine for development."""
    if not settings.oauth:
        return None, "the setting oauth is off"
    base = settings.base_url.rstrip("/")
    parts = urlsplit(base)
    if parts.scheme != "https" and not (parts.scheme == "http" and _loopback(parts.hostname)):
        return None, "the base URL is neither https nor on a loopback address"
    if parts.query or parts.fragment:
        return None, "the base URL has a query or a fragment"
    return Server(base, f"{parts.scheme}://{parts.netloc}", parts.path), ""


def _loopback(host: str | None) -> bool:
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def resource_of(app: Any) -> str | None:
    """The audience access tokens must have at /mcp; None while there is no OAuth (no token then
    works)."""
    server = getattr(getattr(app, "state", None), "oauth", None)
    return server.resource if isinstance(server, Server) else None


def challenge(app: Any, token_given: bool) -> str:
    """The WWW-Authenticate header of a 401 of /mcp. With OAuth it names the metadata of the
    protected resource and the scope (RFC 9728, 5.1); error="invalid_token" only when a token was
    sent (RFC 6750, 3.1). Without OAuth it stays as it always was."""
    server = getattr(app.state, "oauth", None)
    if not isinstance(server, Server):
        return 'Bearer error="invalid_token"'
    value = f'Bearer resource_metadata="{server.resource_metadata_url}", scope="{SCOPE}"'
    return f'{value}, error="invalid_token"' if token_given else value


def _server(request: Request) -> Server:
    server = getattr(request.app.state, "oauth", None)
    if not isinstance(server, Server):
        raise HTTPException(status_code=404)
    return server


def _address(request: Request) -> str:
    return ratelimit.client_key(ratelimit.client_ip(request.scope))


# --- The access log -------------------------------------------------------------------------------


class AccessLogMask(logging.Filter):
    """Replaces the handle of a pending request in the lines of the access log (uvicorn.access) with
    HANDLE_MASK: the log keeps the method, the path, and the status of every request, but no handle.
    The handle alone decides nothing; it stays out of the log all the same, as every other secret
    of OAuth. The words of a search are masked the same way (SEARCH_TERMS_IN_PATH)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(_masked(a) if isinstance(a, str) else a for a in record.args)
        if isinstance(record.msg, str):
            record.msg = _masked(record.msg)
        return True


def _masked(text: str) -> str:
    text = HANDLE_IN_PATH.sub(lambda m: m.group(1) + HANDLE_MASK, text)
    return SEARCH_TERMS_IN_PATH.sub(lambda m: m.group(1) + HANDLE_MASK, text)


# One filter for the process: adding it again changes nothing (logging.Filterer.addFilter).
ACCESS_LOG_MASK = AccessLogMask()


# --- Access tokens at /mcp ------------------------------------------------------------------------


def key_for_access_token(db: DbSession, token: str | None, resource: str | None) -> ApiKey | None:
    """The connection of a valid access token: known, an access token, not expired, its connection
    active and for exactly this resource (the audience). Otherwise None."""
    if not token or resource is None or not token.startswith(ACCESS_PREFIX):
        return None
    if len(token) > TOKEN_MAX:
        return None
    row = db.get(OAuthToken, security.sha256_hex(token))
    if row is None or row.kind != "access" or row.expires_at <= utcnow():
        return None
    key = db.get(ApiKey, row.key_id)
    if key is None or apikeys.status(key) != "active" or key.client_id is None:
        return None
    if key.resource != resource:
        return None
    return key


def usable(db: DbSession, key: ApiKey) -> bool:
    """Whether a connection may still get tokens: active, its client there, its account enabled and
    still a member of the workspace with at least the role of the connection."""
    if apikeys.status(key) != "active" or key.client_id is None or key.created_by is None:
        return False
    account = db.get(Account, key.created_by)
    if account is None or account.disabled:
        return False
    member = db.get(Membership, (key.workspace_id, key.created_by))
    return member is not None and RANK[Role(member.role)] >= RANK[Role(key.role)]


# --- Redirect URIs --------------------------------------------------------------------------------


def _loopback_http(parts: Any) -> bool:
    return parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS


def _same_but_port(a: str, b: str) -> bool:
    """Two loopback http URIs that differ at most in their port (RFC 8252, 7.3)."""
    try:
        pa, pb = urlsplit(a), urlsplit(b)
        _ = pa.port, pb.port  # a port that is not a number raises
    except ValueError:
        return False
    return (
        _loopback_http(pa)
        and _loopback_http(pb)
        and pa.hostname == pb.hostname
        and pa.path == pb.path
        and pa.query == pb.query
        and not pa.fragment
        and not pb.fragment
        and "@" not in pa.netloc
        and "@" not in pb.netloc
    )


def allowed(settings: Settings, uri: str) -> bool:
    """Whether the setting oauth_redirect_uris allows the redirect URI: the same text, or, for an
    entry on a loopback host without a port, the same URI with any port."""
    if redirect_uri_problem(uri):
        return False
    for entry in settings.oauth_redirect_uris:
        if uri == entry:
            return True
        parts = urlsplit(entry)
        if _loopback_http(parts) and parts.port is None and _same_but_port(entry, uri):
            return True
    return False


def registered(client: OAuthClient, uri: str) -> bool:
    """Whether the client registered the redirect URI: the same text, or a loopback URI that differs
    only in its port, which a native client picks when it starts (RFC 8252, 7.3)."""
    uris = [u for u in client.redirect_uris if isinstance(u, str)]
    return uri in uris or any(_same_but_port(u, uri) for u in uris)


def _with_query(uri: str, params: list[tuple[str, str | None]]) -> str:
    """The redirect URI with the parameters of the answer added to its own query."""
    parts = urlsplit(uri)
    extra = urlencode([(k, v) for k, v in params if v is not None])
    query = f"{parts.query}&{extra}" if parts.query else extra
    return urlunsplit(parts._replace(query=query))


# --- Metadata -------------------------------------------------------------------------------------


def _public(body: dict) -> JSONResponse:
    """A metadata document: public, without cookies, so any origin may read it."""
    return JSONResponse(body, headers={"Access-Control-Allow-Origin": "*"})


def protected_resource(request: Request) -> JSONResponse:
    server = _server(request)
    return _public(
        {
            "resource": server.resource,
            "authorization_servers": [server.issuer],
            "bearer_methods_supported": ["header"],
            "scopes_supported": [SCOPE],
            "resource_name": "ManyPens",
        }
    )


def authorization_server(request: Request) -> JSONResponse:
    server = _server(request)
    return _public(
        {
            "issuer": server.issuer,
            "authorization_endpoint": server.url("/oauth/authorize"),
            "token_endpoint": server.url("/oauth/token"),
            "registration_endpoint": server.url("/oauth/register"),
            "revocation_endpoint": server.url("/oauth/revoke"),
            "response_types_supported": ["code"],
            "grant_types_supported": list(GRANT_TYPES),
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": list(AUTH_METHODS),
            "revocation_endpoint_auth_methods_supported": list(AUTH_METHODS),
            "scopes_supported": list(SCOPES_SUPPORTED),
            "authorization_response_iss_parameter_supported": True,
        }
    )


# --- Errors ---------------------------------------------------------------------------------------


def _error(status: int, code: str, description: str, headers: dict | None = None) -> JSONResponse:
    """An error of the token, revocation, or registration endpoint (RFC 6749, 5.2; RFC 7591,
    3.2.2)."""
    return JSONResponse(
        {"error": code, "error_description": description},
        status_code=status,
        headers={**NO_STORE, **(headers or {})},
    )


def _too_many(retry: int, message: str | None, what: str) -> JSONResponse:
    return JSONResponse(
        {
            "error": "rate_limited",
            "error_description": message or f"Too many {what} from this address",
            "retryAfter": retry,
        },
        status_code=429,
        headers={**NO_STORE, "Retry-After": str(retry)},
    )


PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ManyPens: the app cannot be connected</title>
</head>
<body>
<main>
<h1>The app cannot be connected</h1>
<p>{message}</p>
<p>Go back to the app and start connecting again. If this keeps happening, tell the people who run
this ManyPens server.</p>
</main>
</body>
</html>
"""


def error_page(message: str, status: int = 400, headers: dict | None = None) -> HTMLResponse:
    """The page of an authorization request that cannot go back to its client: without a known
    client and one of its redirect URIs there is nowhere safe to send it. Plain HTML without scripts
    or styles of its own (the content security policy allows neither inline)."""
    return HTMLResponse(
        PAGE.format(message=html.escape(message)),
        status_code=status,
        headers={**NO_STORE, **(headers or {})},
    )


# --- Registration (RFC 7591) ----------------------------------------------------------------------


class Invalid(Exception):
    def __init__(self, code: str, description: str) -> None:
        super().__init__(description)
        self.code = code
        self.description = description


def _string_list(value: Any, field: str, default: list[str]) -> list[str]:
    if value is None:
        return default
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise Invalid("invalid_client_metadata", f"{field} must be a list of strings")
    return value


def client_metadata(settings: Settings, body: Any) -> dict:
    """The checked metadata of a registration; raises Invalid. Fields this server does not use (a
    logo, a home page, contacts, ...) are ignored: the consent page shows nothing of a client but
    its name, as text."""
    if not isinstance(body, dict):
        raise Invalid("invalid_client_metadata", "The body must be a JSON object")
    uris = body.get("redirect_uris")
    if not isinstance(uris, list) or not uris or len(uris) > REDIRECT_URIS_MAX:
        raise Invalid(
            "invalid_redirect_uri",
            f"redirect_uris must be a list of 1 to {REDIRECT_URIS_MAX} redirect URIs",
        )
    for uri in uris:
        if not isinstance(uri, str) or not allowed(settings, uri):
            raise Invalid(
                "invalid_redirect_uri",
                "A redirect URI is not allowed on this server (the setting oauth_redirect_uris)",
            )
    method = body.get("token_endpoint_auth_method", DEFAULT_AUTH_METHOD)
    if method not in AUTH_METHODS:
        raise Invalid(
            "invalid_client_metadata",
            f"token_endpoint_auth_method must be one of {', '.join(AUTH_METHODS)}",
        )
    grants = _string_list(body.get("grant_types"), "grant_types", ["authorization_code"])
    if not set(grants) <= set(GRANT_TYPES) or "authorization_code" not in grants:
        raise Invalid(
            "invalid_client_metadata",
            "grant_types must be authorization_code, with or without refresh_token",
        )
    responses = _string_list(body.get("response_types"), "response_types", ["code"])
    if set(responses) != {"code"}:
        raise Invalid("invalid_client_metadata", "response_types must be code")
    if body.get("scope") is not None and not isinstance(body.get("scope"), str):
        raise Invalid("invalid_client_metadata", "scope must be a string")
    name = body.get("client_name")
    if name is not None and not isinstance(name, str):
        raise Invalid("invalid_client_metadata", "client_name must be a string")
    given = name or ""
    name = given.strip()
    if (
        len(name) > NAME_MAX
        or security.has_control_characters(name)
        or not BIDI_CONTROLS.isdisjoint(name)
        or not LINE_SEPARATORS.isdisjoint(given)
    ):
        raise Invalid(
            "invalid_client_metadata",
            f"client_name must be at most {NAME_MAX} characters, without control characters, "
            "separators of lines or paragraphs, or marks of the text direction",
        )
    return {
        "redirect_uris": list(dict.fromkeys(uris)),
        "auth_method": method,
        "name": name or apikeys.redirect_host(uris[0]) or "OAuth client",
    }


@router.post("/oauth/register")
async def register(request: Request) -> Response:
    """Register a client. The client secret of a confidential client is only in this response."""
    _server(request)
    limiter = request.app.state.limits.oauth_register
    if retry := limiter.hit(_address(request)):
        return _too_many(retry, limiter.rule.message, "registrations of clients")
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "application/json":
        return _error(400, "invalid_client_metadata", "The body must be JSON (application/json)")
    bodylimit.allow(request, REGISTRATION_BYTES)
    try:
        body = json.loads(await request.body())
        metadata = client_metadata(request.app.state.settings, body)
    except (ValueError, RecursionError):
        return _error(400, "invalid_client_metadata", "The body is not valid JSON")
    except Invalid as exc:
        return _error(400, exc.code, exc.description)

    def store() -> JSONResponse:
        with request.app.state.sessionmaker() as db, db.begin():
            unused = db.scalar(
                select(func.count())
                .select_from(OAuthClient)
                .where(OAuthClient.connected_at.is_(None))
            )
            if (unused or 0) >= MAX_UNUSED_CLIENTS:
                return _error(
                    429,
                    "too_many_clients",
                    "Too many registered clients that were never connected; try again later",
                )
            secret = None
            if metadata["auth_method"] != "none":
                secret = CONFIDENTIAL_PREFIX + security.new_token()
            client = OAuthClient(
                client_id=CLIENT_PREFIX + security.new_token()[:22],
                secret_hash=security.sha256_hex(secret) if secret else None,
                auth_method=metadata["auth_method"],
                name=metadata["name"],
                redirect_uris=metadata["redirect_uris"],
            )
            db.add(client)
            db.flush()
            issued = int(client.created_at.timestamp())
            answer: dict[str, Any] = {
                "client_id": client.client_id,
                "client_id_issued_at": issued,
                "client_name": client.name,
                "redirect_uris": client.redirect_uris,
                "grant_types": list(GRANT_TYPES),
                "response_types": ["code"],
                "token_endpoint_auth_method": client.auth_method,
                "scope": SCOPE,
            }
            if secret is not None:
                answer["client_secret"] = secret
                answer["client_secret_expires_at"] = 0
        log.info("OAuth client %s registered (%s)", answer["client_id"], metadata["auth_method"])
        return JSONResponse(answer, status_code=201, headers=NO_STORE)

    return await run_in_threadpool(store)


# --- Authorization --------------------------------------------------------------------------------


def oauth_cookie_name(request: Request) -> str:
    # The __Host- prefix requires Secure; local development over http uses the name without it.
    return "__Host-mp_oauth" if secure_cookies(request) else "mp_oauth"


def _single(params: dict[str, list[str]], name: str) -> tuple[str | None, bool]:
    """The value of a parameter (an empty one counts as missing, RFC 6749, 3.1) and whether it was
    sent more than once (which is an error, RFC 6749, 3.1)."""
    values = params.get(name, [])
    if len(values) > 1:
        return None, True
    return (values[0] or None) if values else None, False


@router.get("/oauth/authorize")
def authorize(request: Request, db: Db) -> Response:
    """Check an authorization request, store it as a pending request bound to this browser, and
    send the browser to the consent page. The cookie that binds it is set again with its full
    lifetime, also when the browser has it already."""
    server = _server(request)
    limiter = request.app.state.limits.oauth_token
    if retry := limiter.hit(f"authorize|{_address(request)}"):
        return error_page(
            "Too many requests to connect an app from this address. Wait a moment.",
            429,
            {"Retry-After": str(retry)},
        )
    params: dict[str, list[str]] = {}
    for name, value in request.query_params.multi_items():
        params.setdefault(name, []).append(value)
    client_id, twice = _single(params, "client_id")
    if twice or not client_id:
        return error_page("The request does not name the app (client_id).")
    client = None
    if len(client_id) <= 64:
        client = db.scalar(select(OAuthClient).where(OAuthClient.client_id == client_id))
    if client is None:
        return error_page("The app is not registered on this server (unknown client_id).")
    redirect_uri, twice = _single(params, "redirect_uri")
    if twice or not redirect_uri:
        return error_page("The request does not name where to return to (redirect_uri).")
    settings = request.app.state.settings
    if not registered(client, redirect_uri) or not allowed(settings, redirect_uri):
        return error_page("The address to return to is not registered for this app (redirect_uri).")
    state, twice = _single(params, "state")
    if twice or (
        state is not None and (len(state) > STATE_MAX or security.has_control_characters(state))
    ):
        return error_page(
            f"The state of the request is invalid (sent twice, longer than {STATE_MAX} "
            "characters, or with control characters)."
        )

    def back(code: str, description: str) -> RedirectResponse:
        target = _with_query(
            redirect_uri,
            [
                ("error", code),
                ("error_description", description),
                ("state", state),
                ("iss", server.issuer),
            ],
        )
        return RedirectResponse(target, status_code=302, headers=NO_STORE)

    for name in ("response_type", "code_challenge", "code_challenge_method", "scope"):
        if _single(params, name)[1]:
            return back("invalid_request", f"{name} is given more than once")
    if _single(params, "response_type")[0] != "code":
        return back("unsupported_response_type", "response_type must be code")
    if _single(params, "code_challenge_method")[0] != "S256":
        return back("invalid_request", "PKCE is required, with code_challenge_method S256")
    code_challenge = _single(params, "code_challenge")[0]
    if not code_challenge or not CHALLENGE.fullmatch(code_challenge):
        return back("invalid_request", "code_challenge is missing or not an S256 challenge")
    resource, twice = _single(params, "resource")
    if twice or resource not in server.resources():
        return back("invalid_target", f"resource must be {server.resource}")
    handle = security.new_token()
    # A browser keeps the value of its cookie: a newer request is bound to the same value, so the
    # requests this browser started earlier stay decidable in it (another site that opens the
    # authorization endpoint in this browser does not take them away). A missing cookie, or one
    # that is not a value this server hands out, gets a new value.
    browser = request.cookies.get(oauth_cookie_name(request)) or ""
    if not BROWSER.fullmatch(browser):
        browser = security.new_token()
    now = utcnow()
    db.add(
        OAuthRequest(
            id_hash=security.sha256_hex(handle),
            client_id=client.id,
            redirect_uri=redirect_uri,
            state=state,
            code_challenge=code_challenge,
            scope=SCOPE,
            resource=server.resource,
            browser_hash=security.sha256_hex(browser),
            created_at=now,
            expires_at=now + REQUEST_LIFETIME,
        )
    )
    db.commit()
    response = RedirectResponse(
        server.url(f"/oauth/consent/{handle}"), status_code=303, headers=NO_STORE
    )
    response.set_cookie(
        oauth_cookie_name(request),
        browser,
        max_age=int(REQUEST_LIFETIME.total_seconds()),
        path="/",
        httponly=True,
        secure=secure_cookies(request),
        samesite="lax",
    )
    return response


# --- Consent (the API of the consent page) --------------------------------------------------------


def _pending(db: DbSession, request: Request, handle: str, *, lock: bool = False) -> OAuthRequest:
    """The pending request of the handle, if it belongs to this browser and is still open."""
    pending = None
    if HANDLE.fullmatch(handle):
        pending = db.get(
            OAuthRequest,
            security.sha256_hex(handle),
            with_for_update=lock,
            populate_existing=lock,
        )
    if pending is None:
        raise error(404, "not_found")
    cookie = request.cookies.get(oauth_cookie_name(request)) or ""
    if not cookie or not security.constant_time_equal(
        security.sha256_hex(cookie), pending.browser_hash
    ):
        raise error(403, "wrong_browser")
    if pending.decided_at is not None:
        raise error(409, "request_decided")
    if pending.expires_at <= utcnow():
        raise error(410, "request_expired")
    return pending


def _grantable(role: str) -> list[str]:
    """The roles a member with `role` may give a connection: viewer always, editor for an editor
    or an owner, never owner."""
    return [r for r in (Role.VIEWER, Role.EDITOR) if RANK[r] <= RANK[Role(role)]]


@api_router.get("/oauth/requests/{handle}")
def get_request(handle: str, request: Request, db: Db, me: Me) -> dict:
    """What the consent page shows: the name the client gave itself, the redirect URI with its
    host, and the workspaces of the account with the roles it may grant in each."""
    _server(request)
    pending = _pending(db, request, handle)
    client = db.get(OAuthClient, pending.client_id)
    if client is None:
        raise error(404, "not_found")
    rows = db.execute(
        select(Workspace, Membership.role)
        .join(Membership, Membership.workspace_id == Workspace.id)
        .where(Membership.account_id == me.id)
        .order_by(Workspace.name)
    ).all()
    parts = urlsplit(pending.redirect_uri)
    return {
        "client": {"name": client.name},
        "redirectUri": pending.redirect_uri,
        "redirectHost": apikeys.redirect_host(pending.redirect_uri),
        "loopback": _loopback_http(parts),
        "expiresAt": pending.expires_at.isoformat(),
        "workspaces": [
            {"id": str(ws.id), "name": ws.name, "role": role, "roles": _grantable(role)}
            for ws, role in rows
        ],
    }


class ApproveIn(BaseModel):
    workspaceId: uuid.UUID
    role: security.Short


@api_router.post("/oauth/requests/{handle}/approve", dependencies=[Depends(require_csrf)])
def approve(
    handle: str, body: ApproveIn, request: Request, db: Db, me: Me, sess: CurrentSession
) -> dict:
    """Connect the client to a workspace with a role, at most the own role there and never owner,
    and answer with the redirect that hands the client its code.

    The pending request, the client, the membership, and the account are locked and checked again,
    as when a key is created: a change of the role, a removal, and disabling the account lock the
    same rows. If one of them comes first, this is refused; if the approval comes first, the other
    request revokes the new connection where its rule says so.

    The session the approval came with is read again after the lock of the account: a password
    reset and disabling the account change the account, end all its sessions, and revoke its
    connections in one transaction. If that transaction comes first, the session is gone and
    nothing is connected; if the approval comes first, it revokes the new connection."""
    server = _server(request)
    pending = _pending(db, request, handle, lock=True)
    if body.role not in (Role.EDITOR, Role.VIEWER):
        raise error(422, "role_invalid")
    client = db.get(OAuthClient, pending.client_id, with_for_update=True, populate_existing=True)
    member = db.get(
        Membership, (body.workspaceId, me.id), with_for_update=True, populate_existing=True
    )
    account = db.get(Account, me.id, with_for_update=True, populate_existing=True)
    if client is None:
        raise error(404, "not_found")
    if account is None or account.disabled:
        raise error(403, "forbidden")
    signed_in = (
        db.get(Session, sess.token_hash, with_for_update=True, populate_existing=True)
        if sess is not None
        else None
    )
    if signed_in is None or signed_in.account_id != me.id or signed_in.expires_at <= utcnow():
        raise error(401, "not_authenticated")
    if member is None:
        # Not (or no longer) a member of the chosen workspace: the request stays open, and the
        # consent page offers the workspaces of the account again.
        raise error(403, "workspace_unavailable")
    if RANK[Role(body.role)] > RANK[Role(member.role)]:
        raise error(403, "role_too_high")
    now = utcnow()
    active = db.scalar(
        select(func.count())
        .select_from(ApiKey)
        .where(
            ApiKey.created_by == me.id,
            ApiKey.resource.is_not(None),
            ApiKey.revoked_at.is_(None),
            ApiKey.expires_at > now,
        )
    )
    if (active or 0) >= MAX_CONNECTIONS:
        raise error(409, "too_many_connections")
    key = ApiKey(
        workspace_id=body.workspaceId,
        name=client.name[:NAME_MAX],
        role=body.role,
        key_hash=security.sha256_hex(security.new_token()),  # never handed out
        prefix=CONNECTION_PREFIX,
        created_by=me.id,
        created_at=now,
        expires_at=now + CONNECTION_LIFETIME,
        client_id=client.id,
        resource=pending.resource,
    )
    db.add(key)
    db.flush()
    code = CODE_PREFIX + security.new_token()
    db.add(
        OAuthCode(
            code_hash=security.sha256_hex(code),
            client_id=client.id,
            key_id=key.id,
            redirect_uri=pending.redirect_uri,
            code_challenge=pending.code_challenge,
            resource=pending.resource,
            scope=pending.scope,
            created_at=now,
            expires_at=now + CODE_LIFETIME,
        )
    )
    pending.decided_at = now
    client.connected_at = client.connected_at or now
    client.last_used_at = now
    redirect_uri, state = pending.redirect_uri, pending.state
    db.commit()
    log.info("OAuth connection %s approved for client %s", key.id, client.client_id)
    return {
        "redirect": _with_query(
            redirect_uri, [("code", code), ("state", state), ("iss", server.issuer)]
        )
    }


@api_router.post("/oauth/requests/{handle}/deny", dependencies=[Depends(require_csrf)])
def deny(handle: str, request: Request, db: Db, me: Me) -> dict:
    """Refuse the request: the client gets access_denied."""
    server = _server(request)
    pending = _pending(db, request, handle, lock=True)
    pending.decided_at = utcnow()
    redirect_uri, state = pending.redirect_uri, pending.state
    db.commit()
    return {
        "redirect": _with_query(
            redirect_uri,
            [
                ("error", "access_denied"),
                ("error_description", "The person did not allow the connection"),
                ("state", state),
                ("iss", server.issuer),
            ],
        )
    }


# --- Token and revocation endpoints ---------------------------------------------------------------


class Refused(Exception):
    """A refused request to the token or revocation endpoint; `answer` is the response. A refusal
    after something was stored (a used code, a revoked connection) is raised after the commit."""

    def __init__(self, answer: JSONResponse) -> None:
        super().__init__(answer.status_code)
        self.answer = answer


def _invalid_grant(description: str) -> Refused:
    return Refused(_error(400, "invalid_grant", description))


async def _form(request: Request) -> dict[str, str]:
    """The parameters of a form-encoded body; raises Refused for another body or a parameter sent
    twice. An empty parameter counts as missing (RFC 6749, 3.1)."""
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "application/x-www-form-urlencoded":
        raise Refused(
            _error(400, "invalid_request", "The body must be application/x-www-form-urlencoded")
        )
    try:
        pairs = parse_qsl((await request.body()).decode("utf-8"), keep_blank_values=True)
    except (UnicodeDecodeError, ValueError):
        raise Refused(_error(400, "invalid_request", "The body is not a valid form")) from None
    form: dict[str, str] = {}
    for name, value in pairs:
        if name in form:
            raise Refused(_error(400, "invalid_request", f"{name} is given more than once"))
        form[name] = value
    return {k: v for k, v in form.items() if v}


@dataclass
class Credentials:
    client_id: str | None
    secret: str | None
    method: str  # how the client presented itself: none, client_secret_post, client_secret_basic


def _credentials(request: Request, form: dict[str, str]) -> Credentials:
    """The client authentication of the request (RFC 6749, 2.3.1); one method only."""
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() == "basic":
        if "client_secret" in form:
            raise Refused(
                _error(400, "invalid_request", "More than one client authentication method")
            )
        try:
            decoded = base64.b64decode(value.strip(), validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            raise _invalid_client(basic=True) from None
        name, colon, secret = decoded.partition(":")
        if not colon:
            raise _invalid_client(basic=True)
        client_id, secret = unquote_plus(name), unquote_plus(secret)
        if form.get("client_id", client_id) != client_id:
            raise _invalid_client(basic=True)
        return Credentials(client_id, secret, "client_secret_basic")
    if header:
        raise _invalid_client()
    if "client_secret" in form:
        return Credentials(form.get("client_id"), form["client_secret"], "client_secret_post")
    return Credentials(form.get("client_id"), None, "none")


def _invalid_client(*, basic: bool = False) -> Refused:
    headers = {"WWW-Authenticate": 'Basic realm="oauth"'} if basic else None
    return Refused(_error(401, "invalid_client", "Client authentication failed", headers))


def _client(db: DbSession, credentials: Credentials) -> OAuthClient:
    """The client that authenticated with the method it registered; raises Refused otherwise. The
    secret is compared by its SHA-256, in constant time."""
    basic = credentials.method == "client_secret_basic"
    if not credentials.client_id or len(credentials.client_id) > 64:
        raise _invalid_client(basic=basic)
    client = db.scalar(select(OAuthClient).where(OAuthClient.client_id == credentials.client_id))
    if client is None or client.auth_method != credentials.method:
        raise _invalid_client(basic=basic)
    if client.auth_method != "none":
        if not credentials.secret or not client.secret_hash:
            raise _invalid_client(basic=basic)
        if not security.constant_time_equal(
            security.sha256_hex(credentials.secret), client.secret_hash
        ):
            raise _invalid_client(basic=basic)
    return client


def _s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def _issue(db: DbSession, key: ApiKey, client: OAuthClient, now: datetime) -> dict:
    """A new access token and a new refresh token for the connection; neither outlives it."""
    access = ACCESS_PREFIX + security.new_token()
    refresh = REFRESH_PREFIX + security.new_token()
    access_end = min(now + ACCESS_LIFETIME, key.expires_at)
    refresh_end = min(now + REFRESH_LIFETIME, key.expires_at)
    for token, kind, end in ((access, "access", access_end), (refresh, "refresh", refresh_end)):
        db.add(
            OAuthToken(
                token_hash=security.sha256_hex(token),
                kind=kind,
                key_id=key.id,
                created_at=now,
                expires_at=end,
            )
        )
    client.last_used_at = now
    return {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": max(1, int((access_end - now).total_seconds())),
        "refresh_token": refresh,
        "scope": SCOPE,
    }


def _revoke(db: DbSession, key: ApiKey, reason: str, revoked: list[str], **actor: Any) -> None:
    if key.revoked_at is None:
        apikeys.revoke(db, key, reason, **actor)
        revoked.append(str(key.id))


def _resource_matches(server: Server, form: dict[str, str], key: ApiKey) -> bool:
    """The resource of a token request, if it names one, has to be the one of the connection."""
    resource = form.get("resource")
    return resource is None or (resource in server.resources() and server.resource == key.resource)


def _code_grant(
    db: DbSession,
    server: Server,
    client: OAuthClient,
    form: dict[str, str],
    revoked: list[str],
) -> dict | Refused:
    code = form.get("code")
    if not code:
        return Refused(_error(400, "invalid_request", "code is missing"))
    if "code_verifier" not in form:
        return Refused(_error(400, "invalid_request", "code_verifier is missing"))
    if len(code) > TOKEN_MAX or not code.startswith(CODE_PREFIX):
        return _invalid_grant("The code is invalid")
    code_hash = security.sha256_hex(code)
    row = db.get(OAuthCode, code_hash, with_for_update=True, populate_existing=True)
    if row is None:
        return _invalid_grant("The code is invalid")
    key = db.get(ApiKey, row.key_id, with_for_update=True, populate_existing=True)
    # Used up by exactly one request: of two at the same time only one changes the row.
    now = utcnow()
    taken = db.execute(
        update(OAuthCode)
        .where(OAuthCode.code_hash == code_hash, OAuthCode.used_at.is_(None))
        .values(used_at=now)
        .execution_options(synchronize_session=False)
    ).rowcount
    if not taken:
        # A code used a second time: someone else may have it. The connection is revoked.
        if key is not None:
            _revoke(db, key, apikeys.REASON_TOKEN_REUSED, revoked)
            log.warning("OAuth code used a second time: connection %s revoked", key.id)
        return _invalid_grant("The code was used already")
    if row.expires_at <= now:
        return _invalid_grant("The code has expired")
    if row.client_id != client.id or key is None:
        return _invalid_grant("The code was not issued to this client")
    if "redirect_uri" in form and form["redirect_uri"] != row.redirect_uri:
        return _invalid_grant("redirect_uri differs from the one of the authorization request")
    verifier = form["code_verifier"]
    if not VERIFIER.fullmatch(verifier) or not security.constant_time_equal(
        _s256(verifier), row.code_challenge
    ):
        return _invalid_grant("The code_verifier does not match the code_challenge")
    if not _resource_matches(server, form, key) or key.resource != row.resource:
        return Refused(_error(400, "invalid_target", f"resource must be {server.resource}"))
    if not usable(db, key):
        return _invalid_grant("The connection is no longer valid")
    return _issue(db, key, client, now)


def _refresh_grant(
    db: DbSession,
    server: Server,
    client: OAuthClient,
    form: dict[str, str],
    revoked: list[str],
) -> dict | Refused:
    token = form.get("refresh_token")
    if not token:
        return Refused(_error(400, "invalid_request", "refresh_token is missing"))
    if len(token) > TOKEN_MAX or not token.startswith(REFRESH_PREFIX):
        return _invalid_grant("The refresh token is invalid")
    token_hash = security.sha256_hex(token)
    row = db.get(OAuthToken, token_hash, with_for_update=True, populate_existing=True)
    if row is None or row.kind != "refresh":
        return _invalid_grant("The refresh token is invalid")
    key = db.get(ApiKey, row.key_id, with_for_update=True, populate_existing=True)
    if key is None:
        return _invalid_grant("The refresh token is invalid")
    now = utcnow()
    taken = db.execute(
        update(OAuthToken)
        .where(OAuthToken.token_hash == token_hash, OAuthToken.used_at.is_(None))
        .values(used_at=now)
        .execution_options(synchronize_session=False)
    ).rowcount
    if not taken or key.client_id != client.id:
        # A rotated refresh token used again, or one presented by another client: it got out. The
        # whole connection is revoked (also when a client only repeated a request after an error
        # of the network: it connects again then).
        _revoke(db, key, apikeys.REASON_TOKEN_REUSED, revoked)
        log.warning("OAuth refresh token used a second time: connection %s revoked", key.id)
        return _invalid_grant("The refresh token was used already")
    if row.expires_at <= now:
        return _invalid_grant("The refresh token has expired")
    if not _resource_matches(server, form, key):
        return Refused(_error(400, "invalid_target", f"resource must be {server.resource}"))
    if not usable(db, key):
        return _invalid_grant("The connection is no longer valid")
    return _issue(db, key, client, now)


def _throttled(request: Request) -> JSONResponse | None:
    """429 while the address is at its limit of failed requests to the token and revocation
    endpoints (core.oauth_token_requests); nothing of it is looked up then."""
    limiter = request.app.state.limits.oauth_token
    if retry := limiter.retry_after(f"token|{_address(request)}"):
        return _too_many(retry, limiter.rule.message, "failed token requests")
    return None


def _failed(request: Request, answer: JSONResponse) -> JSONResponse:
    request.app.state.limits.oauth_token.record(f"token|{_address(request)}")
    return answer


def _forget(request: Request, revoked: list[str]) -> None:
    """The agents of revoked connections disappear at once (from a worker thread, as revoke_key)."""
    tools = getattr(request.app.state, "registry", None)
    if tools is not None and revoked:
        from_thread.run_sync(apikeys.forget_agents, tools, revoked)


@router.post("/oauth/token")
async def token(request: Request) -> JSONResponse:
    """Exchange a code or a refresh token for a new access token and refresh token."""
    server = _server(request)
    if (refusal := _throttled(request)) is not None:
        return refusal
    try:
        form = await _form(request)
    except Refused as refused:
        return _failed(request, refused.answer)

    def work() -> JSONResponse:
        revoked: list[str] = []
        try:
            with request.app.state.sessionmaker() as db:
                credentials = _credentials(request, form)
                client = _client(db, credentials)
                grant = form.get("grant_type")
                if grant == "authorization_code":
                    outcome = _code_grant(db, server, client, form, revoked)
                elif grant == "refresh_token":
                    outcome = _refresh_grant(db, server, client, form, revoked)
                elif grant is None:
                    outcome = Refused(_error(400, "invalid_request", "grant_type is missing"))
                else:
                    outcome = Refused(
                        _error(400, "unsupported_grant_type", f"{grant} is not supported")
                    )
                db.commit()  # also what a refusal stored: a used code, a revoked connection
        except Refused as refused:
            outcome = refused
        _forget(request, revoked)
        if isinstance(outcome, Refused):
            return _failed(request, outcome.answer)
        return JSONResponse(outcome, headers=NO_STORE)

    return await run_in_threadpool(work)


@router.post("/oauth/revoke")
async def revoke(request: Request) -> Response:
    """RFC 7009: a refresh token revokes its whole connection, an access token only itself. The
    answer is 200 for a token that is unknown, of another client, or already invalid."""
    _server(request)
    if (refusal := _throttled(request)) is not None:
        return refusal
    try:
        form = await _form(request)
        if "token" not in form:
            raise Refused(_error(400, "invalid_request", "token is missing"))
    except Refused as refused:
        return _failed(request, refused.answer)

    def work() -> Response:
        revoked: list[str] = []
        try:
            with request.app.state.sessionmaker() as db:
                client = _client(db, _credentials(request, form))
                value = form["token"]
                row = None
                if len(value) <= TOKEN_MAX:
                    row = db.get(OAuthToken, security.sha256_hex(value), with_for_update=True)
                key = db.get(ApiKey, row.key_id, with_for_update=True) if row else None
                if row is not None and key is not None and key.client_id == client.id:
                    if row.kind == "refresh":
                        _revoke(
                            db,
                            key,
                            apikeys.REASON_BY_CLIENT,
                            revoked,
                            actor_kind=ACTOR_KEY,
                            actor_id=str(key.id),
                        )
                    else:
                        db.delete(row)
                db.commit()
        except Refused as refused:
            return _failed(request, refused.answer)
        _forget(request, revoked)
        return Response(status_code=200, headers=NO_STORE)

    return await run_in_threadpool(work)


def _post_only() -> JSONResponse:
    return JSONResponse(
        {"error": "invalid_request", "error_description": "Use POST"},
        status_code=405,
        headers={"Allow": "POST"},
    )


@router.get("/oauth/register")
@router.get("/oauth/token")
@router.get("/oauth/revoke")
def post_only(request: Request) -> JSONResponse:
    """These endpoints take POST only; a GET is not a page of the web interface."""
    _server(request)
    return _post_only()


# --- Connections of the signed-in account ---------------------------------------------------------


def _last_used(db: DbSession, key: ApiKey) -> datetime | None:
    """The time of the last MCP call of the connection, from the action log."""
    return db.scalar(
        select(func.max(AgentAction.created_at)).where(
            AgentAction.key_id == key.id, AgentAction.actor_kind == ACTOR_KEY
        )
    )


def connection_json(db: DbSession, key: ApiKey) -> dict:
    client = db.get(OAuthClient, key.client_id) if key.client_id else None
    workspace = db.get(Workspace, key.workspace_id)
    last = _last_used(db, key)
    return {
        "id": str(key.id),
        "client": key.name,
        "redirectHost": apikeys.redirect_hosts(client),
        "workspace": {"id": str(key.workspace_id), "name": workspace.name if workspace else None},
        "role": key.role,
        "connectedAt": key.created_at.isoformat(),
        "lastUsedAt": last.isoformat() if last else None,
        "expiresAt": key.expires_at.isoformat(),
        "status": apikeys.status(key),
    }


@api_router.get("/oauth/connections")
def connections(request: Request, db: Db, me: Me) -> dict:
    """The active connections the account approved, in every workspace, newest first."""
    _server(request)
    rows = db.scalars(
        select(ApiKey)
        .where(
            ApiKey.created_by == me.id,
            ApiKey.resource.is_not(None),
            ApiKey.revoked_at.is_(None),
            ApiKey.expires_at > utcnow(),
        )
        .order_by(ApiKey.created_at.desc())
    ).all()
    return {"connections": [connection_json(db, key) for key in rows]}


@api_router.delete("/oauth/connections/{key_id}", dependencies=[Depends(require_csrf)])
def disconnect(key_id: uuid.UUID, request: Request, db: Db, me: Me) -> dict:
    """Revoke a connection the account approved (only its own): its tokens stop working at once,
    and its agent disappears. Recorded in the action log like an owner's revocation of a key."""
    _server(request)
    key = db.get(ApiKey, key_id, with_for_update=True, populate_existing=True)
    if key is None or key.created_by != me.id or key.resource is None:
        raise error(404, "not_found")
    revoked: list[str] = []
    _revoke(
        db,
        key,
        apikeys.REASON_BY_HAND,
        revoked,
        actor_kind=ACTOR_ACCOUNT,
        actor_id=str(me.id),
        account_name=me.name,
    )
    db.commit()  # also ends the lock of a connection that was revoked already
    _forget(request, revoked)
    return connection_json(db, key)


def install(app: FastAPI) -> None:
    """The routes of OAuth. They are always there (answering 404 without OAuth), except those of the
    metadata, whose paths follow the base URL; without OAuth the log says once why. The access log
    masks the handles of pending requests and the words of searches (AccessLogMask)."""
    settings: Settings = app.state.settings
    # On the logger, not on a handler: a configuration of the logging that comes later (that of
    # `manypens serve`, which uvicorn applies again when it starts) replaces the handlers and keeps
    # the filters of a logger.
    logging.getLogger("uvicorn.access").addFilter(ACCESS_LOG_MASK)
    server, reason = server_of(settings)
    app.state.oauth = server
    if server is None:
        log.info(
            "OAuth for /mcp is off: %s; MCP clients connect with access keys only (manypens.toml: "
            "oauth, base_url)",
            reason,
        )
    else:
        for path in {server.resource_metadata_path, "/.well-known/oauth-protected-resource"}:
            app.add_api_route(path, protected_resource, methods=["GET"], include_in_schema=False)
        app.add_api_route(
            server.metadata_path, authorization_server, methods=["GET"], include_in_schema=False
        )
    app.include_router(router)
    app.include_router(api_router)
