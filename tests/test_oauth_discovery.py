"""How an MCP client finds OAuth: the metadata of the protected resource (RFC 9728) and of the
authorization server (RFC 8414), and the 401 of /mcp that names them.

Every address comes from base_url, never from the Host or X-Forwarded-* headers of the request;
with a path in the base URL the well-known path comes first. OAuth is only there with an https base
URL or one on a loopback address, and with the setting oauth on: otherwise the metadata and the
routes of OAuth answer 404, the 401 of /mcp stays as it was, and the log says once why. The
redirect URIs of the setting oauth_redirect_uris are checked when the application starts.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from oauth_site import BASE, RESOURCE, Site, open_site, settings_for
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Mount, Route

from manypens.core import registry
from manypens.core.config import (
    DEFAULT_OAUTH_REDIRECT_URIS,
    ConfigError,
    load_settings,
    redirect_uri_problem,
)
from manypens.core.headers import CSP
from manypens.core.registry import ExtensionError, Parts, Tool
from manypens.main import create_app

PRM = "/.well-known/oauth-protected-resource"
ASM = "/.well-known/oauth-authorization-server"
AS_FIELDS = {
    "issuer": BASE,
    "authorization_endpoint": f"{BASE}/oauth/authorize",
    "token_endpoint": f"{BASE}/oauth/token",
    "registration_endpoint": f"{BASE}/oauth/register",
    "revocation_endpoint": f"{BASE}/oauth/revoke",
    "response_types_supported": ["code"],
    "grant_types_supported": ["authorization_code", "refresh_token"],
    "code_challenge_methods_supported": ["S256"],
    "token_endpoint_auth_methods_supported": [
        "none",
        "client_secret_post",
        "client_secret_basic",
    ],
    "revocation_endpoint_auth_methods_supported": [
        "none",
        "client_secret_post",
        "client_secret_basic",
    ],
    "scopes_supported": ["mcp", "offline_access"],
    "authorization_response_iss_parameter_supported": True,
}


@pytest.fixture
def site(clean_db: str) -> Iterator[Site]:
    with open_site(clean_db) as site:
        yield site


def test_the_metadata_of_the_protected_resource_and_the_authorization_server(site: Site) -> None:
    client = site.anonymous()
    for path in (f"{PRM}/mcp", PRM):
        r = client.get(path)
        assert r.status_code == 200, path
        assert r.json() == {
            "resource": RESOURCE,
            "authorization_servers": [BASE],
            "bearer_methods_supported": ["header"],
            "scopes_supported": ["mcp"],
            "resource_name": "ManyPens",
        }
        assert r.headers["access-control-allow-origin"] == "*"
    r = client.get(ASM)
    assert r.status_code == 200
    assert r.json() == AS_FIELDS
    assert r.headers["access-control-allow-origin"] == "*"
    # No OpenID Connect discovery, and no other well-known document
    assert client.get("/.well-known/openid-configuration").status_code == 404
    assert client.get(f"{PRM}/other").status_code == 404


def test_the_metadata_never_takes_an_address_from_the_request(site: Site) -> None:
    client = TestClient(site.app, base_url="https://attacker.example")
    headers = {
        "X-Forwarded-Host": "attacker.example",
        "X-Forwarded-Proto": "http",
        "Forwarded": "host=attacker.example",
    }
    for path in (f"{PRM}/mcp", ASM):
        r = client.get(path, headers=headers)
        assert r.status_code == 200
        assert "attacker" not in r.text
    assert client.get(ASM, headers=headers).json()["issuer"] == BASE


def test_the_401_of_mcp_names_the_metadata_and_the_scope(site: Site) -> None:
    challenge = f'Bearer resource_metadata="{BASE}{PRM}/mcp", scope="mcp"'
    r = site.mcp(None)
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == challenge
    assert r.json()["error"] == "invalid_token"
    for token in ("mp_" + "x" * 43, "mpa_" + "x" * 43, "mpr_" + "x" * 43, "junk"):
        r = site.mcp(token)
        assert r.status_code == 401, token
        assert r.headers["www-authenticate"] == f'{challenge}, error="invalid_token"'


@pytest.mark.parametrize(
    ("base", "prm", "asm"),
    [
        ("https://h.example/pens", f"{PRM}/pens/mcp", f"{ASM}/pens"),
        ("https://h.example/pens/", f"{PRM}/pens/mcp", f"{ASM}/pens"),
        ("https://h.example:8443", f"{PRM}/mcp", ASM),
    ],
)
def test_a_path_in_the_base_url_comes_after_the_well_known_path(
    clean_db: str, base: str, prm: str, asm: str
) -> None:
    app = create_app(settings_for(clean_db, base_url=base), announce_setup_key=False)
    issuer = base.rstrip("/")
    origin = issuer.removesuffix("/pens")
    with TestClient(app, base_url=origin) as client:
        r = client.get(prm)
        assert r.status_code == 200, prm
        assert r.json()["resource"] == f"{issuer}/mcp"
        assert r.json()["authorization_servers"] == [issuer]
        # The same document at the root as well: a client that does not use the address of the
        # 401 tries the path of the MCP endpoint first and then the root
        root = client.get(PRM)
        assert root.status_code == 200
        assert root.json() == r.json()
        r = client.get(asm)
        assert r.status_code == 200, asm
        assert r.json()["issuer"] == issuer
        assert r.json()["token_endpoint"] == f"{issuer}/oauth/token"
        if asm != ASM:
            assert client.get(ASM).status_code == 404
        r = client.post("/mcp", json={})
        assert f'resource_metadata="{origin}{prm}"' in r.headers["www-authenticate"]


@pytest.mark.parametrize(
    ("given", "reason"),
    [
        ({"base_url": "http://pens.example.org"}, "neither https nor on a loopback address"),
        ({"base_url": "http://10.0.0.5:8100"}, "neither https nor on a loopback address"),
        ({"oauth": False}, "the setting oauth is off"),
    ],
)
def test_without_https_or_with_oauth_off_there_is_no_oauth(
    clean_db: str, caplog: pytest.LogCaptureFixture, given: dict[str, object], reason: str
) -> None:
    with caplog.at_level(logging.INFO, logger="manypens.oauth"):
        app = create_app(settings_for(clean_db, **given), announce_setup_key=False)
    messages = [r.getMessage() for r in caplog.records if r.name == "manypens.oauth"]
    assert len(messages) == 1, messages
    assert reason in messages[0]
    host = str(given.get("base_url", BASE))
    with TestClient(app, base_url=host) as client:
        for path in (f"{PRM}/mcp", PRM, ASM, "/oauth/authorize?client_id=x"):
            assert client.get(path).status_code == 404, path
        for path in ("/oauth/register", "/oauth/token", "/oauth/revoke"):
            assert client.post(path, data={"x": "y"}).status_code == 404, path
        assert client.get("/api/oauth/connections").status_code in (401, 404)
        r = client.post("/mcp", json={})
        assert r.status_code == 401
        # As without OAuth: no metadata named, the error as always
        assert r.headers["www-authenticate"] == 'Bearer error="invalid_token"'


@pytest.mark.parametrize(
    "base", ["http://127.0.0.1:8100", "http://localhost:8100", "http://[::1]:81"]
)
def test_a_loopback_base_url_is_enough_for_development(clean_db: str, base: str) -> None:
    app = create_app(settings_for(clean_db, base_url=base), announce_setup_key=False)
    with TestClient(app, base_url=base) as client:
        assert client.get(ASM).json()["issuer"] == base


def test_the_redirect_uris_of_the_setting_are_checked_at_the_start() -> None:
    def load(value: object) -> list[str]:
        settings = load_settings(
            secret_key="k" * 40, database_url="sqlite:///x.db", oauth_redirect_uris=value
        )
        return settings.oauth_redirect_uris

    assert load_settings(secret_key="k" * 40).oauth_redirect_uris == list(
        DEFAULT_OAUTH_REDIRECT_URIS
    )
    # The defaults are fixed https addresses, which the check at the start accepts
    assert len(DEFAULT_OAUTH_REDIRECT_URIS) == 2
    for uri in DEFAULT_OAUTH_REDIRECT_URIS:
        assert uri.startswith("https://")
        assert redirect_uri_problem(uri) is None
    # In the variable separated by commas, in manypens.toml a list; blanks and repetitions go
    assert load(" https://a.example/cb ,http://127.0.0.1/cb,, https://a.example/cb") == [
        "https://a.example/cb",
        "http://127.0.0.1/cb",
    ]
    assert load(["http://localhost:3000/cb", "http://[::1]/cb"]) == [
        "http://localhost:3000/cb",
        "http://[::1]/cb",
    ]
    assert load("") == []
    for wrong in (
        "http://pens.example.org/cb",  # http only on a loopback host
        "https://a.example/cb#fragment",
        "ftp://a.example/cb",
        "cursor://callback",
        "/relative/cb",
        "https://user:password@a.example/cb",
        "https://a.example:99999/cb",
        "https://a.example/c b",
    ):
        with pytest.raises(ConfigError, match=r"oauth.redirect.uris"):
            load(wrong)
    with pytest.raises(ConfigError, match=r"oauth.redirect.uris"):
        load([1])


def test_the_page_of_an_invalid_request_has_no_script_and_cannot_be_framed(site: Site) -> None:
    r = site.authorize(site.browsers["Anna"], {"client_id": "mpc_unknown"})
    assert r.status_code == 400
    assert r.headers["content-type"].startswith("text/html")
    assert "<script" not in r.text.lower()
    assert "style" not in r.text.lower()
    assert r.headers["content-security-policy"] == CSP
    assert "frame-ancestors 'none'" in CSP
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["cache-control"] == "no-store"
    assert "location" not in r.headers


def test_the_consent_page_is_served_by_the_web_interface_and_cannot_be_framed(
    site: Site,
) -> None:
    r = site.browsers["Anna"].get("/oauth/consent/" + "a" * 43)
    assert r.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    if site.app.state.settings.web_dist.joinpath("index.html").is_file():
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/html")


def test_the_endpoints_that_take_post_answer_405_to_get(site: Site) -> None:
    for path in ("/oauth/register", "/oauth/token", "/oauth/revoke"):
        r = site.anonymous().get(path)
        assert r.status_code == 405, path
        assert r.headers["allow"] == "POST"


def test_a_tool_with_routes_under_the_paths_of_oauth_does_not_start(
    clean_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tool whose API routes lie under the paths of OAuth is refused when the application
    starts; the message names the method and the path."""
    taken = APIRouter()
    paths = ("/oauth/token", "/oauth/authorize", ASM, PRM, f"{PRM}/mcp", "/api/oauth/connections")
    for path in paths:
        taken.add_api_route(path, lambda: {"tool": True}, methods=["GET", "POST"])
    intruder = Tool(
        name="intruder", tool_interface=2, files=Path(), start=lambda app: Parts(routers=(taken,))
    )
    tools = registry.installed()
    monkeypatch.setattr(registry, "installed", lambda: (*tools, intruder))
    with pytest.raises(
        ExtensionError,
        match=r"^The tool intruder did not start: it adds the route GET POST /oauth/token, and ",
    ):
        create_app(settings_for(clean_db), announce_setup_key=False)


def nothing(request: Request) -> PlainTextResponse:
    return PlainTextResponse("tool")


def in_a_mount(app: FastAPI, files: Path) -> Parts:
    router = APIRouter()
    router.routes.append(Mount("/api", routes=[Route("/oauth/connections/x", nothing)]))
    return Parts(routers=(router,))


def on_the_application(app: FastAPI, files: Path) -> Parts:
    app.add_api_route("/oauth/register", lambda: {"tool": True}, methods=["POST"])
    return Parts()


def mounted_on_the_application(app: FastAPI, files: Path) -> Parts:
    app.mount("/api", Starlette(routes=[Route("/oauth/x", nothing)]))
    return Parts()


def in_a_mount_with_middleware(app: FastAPI, files: Path) -> Parts:
    router = APIRouter()
    mount = Mount(
        "/api", routes=[Route("/oauth/x", nothing)], middleware=[Middleware(GZipMiddleware)]
    )
    router.routes.append(mount)
    return Parts(routers=(router,))


def frontend_of_a_mounted_application(app: FastAPI, files: Path) -> Parts:
    mounted = FastAPI()
    mounted.frontend("/oauth/files", directory=files)
    app.mount("/api", GZipMiddleware(mounted))
    return Parts()


def frontend_of_a_router(app: FastAPI, files: Path) -> Parts:
    router = APIRouter()
    router.frontend("/.well-known/tool", directory=files)
    return Parts(routers=(router,))


def frontend_of_the_application(app: FastAPI, files: Path) -> Parts:
    app.frontend("/oauth/files", directory=files)
    return Parts()


@pytest.mark.parametrize(
    ("start", "route"),
    [
        (in_a_mount, "GET HEAD /api/oauth/connections/x"),
        (on_the_application, "POST /oauth/register"),
        (mounted_on_the_application, "GET HEAD /api/oauth/x"),
        (in_a_mount_with_middleware, "GET HEAD /api/oauth/x"),
        (frontend_of_a_mounted_application, "GET HEAD /api/oauth/files"),
        (frontend_of_a_router, "GET HEAD /.well-known/tool"),
        (frontend_of_the_application, "GET HEAD /oauth/files"),
    ],
    ids=lambda v: v.__name__ if callable(v) else None,
)
def test_a_tool_that_adds_a_route_under_the_paths_of_oauth_another_way_does_not_start(
    clean_db: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, start, route: str
) -> None:
    """Every way a tool can put a route under the paths of OAuth is refused when the application
    starts: a route inside a mount of one of its routers (also with middleware), a route, a mount
    (also of an application with files of frontend(), behind middleware), or files of frontend()
    that it adds to the application itself while it starts (also with the method and the path of a
    route of the server), and the files of frontend() in one of its routers, which FastAPI keeps
    apart as routes of low priority."""
    (tmp_path / "index.html").write_text("tool", encoding="utf-8")
    intruder = Tool(
        name="intruder", tool_interface=2, files=Path(), start=lambda app: start(app, tmp_path)
    )
    tools = registry.installed()
    monkeypatch.setattr(registry, "installed", lambda: (*tools, intruder))
    with pytest.raises(
        ExtensionError,
        match=rf"^The tool intruder did not start: it adds the route {re.escape(route)}, and ",
    ):
        create_app(settings_for(clean_db), announce_setup_key=False)


def test_a_tool_may_add_routes_elsewhere_in_those_ways(
    clean_db: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The check of the paths leaves routes outside the paths of the server alone, whichever way
    the tool adds them."""
    (tmp_path / "index.html").write_text("tool", encoding="utf-8")

    def start(app: FastAPI) -> Parts:
        app.add_api_route("/api/tool/oauth", lambda: {"tool": True}, methods=["GET"])
        app.mount("/tool-mount", Starlette(routes=[Route("/oauth/x", nothing)]))
        router = APIRouter()
        router.routes.append(Mount("/api/tool", routes=[Route("/oauth", nothing)]))
        router.frontend("/tool-files", directory=tmp_path)
        return Parts(routers=(router,))

    guest = Tool(name="guest", tool_interface=2, files=Path(), start=start)
    tools = registry.installed()
    monkeypatch.setattr(registry, "installed", lambda: (*tools, guest))
    app = create_app(settings_for(clean_db), announce_setup_key=False)
    assert guest in app.state.registry.tools
