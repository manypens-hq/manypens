"""The web interfaces of the tools (manypens.core.registry.Interface, manypens.core.interfaces).

- The manifest of a tool names its display name per language (English at least), its path, its
  entry module, its style sheets, and the pages open without an account; its files lie in the
  directory of the entry (its bundle). It may name an icon of the shell and the API path of a
  count per workspace; a manifest without them is as before. An interface that breaks these rules,
  or a path of the shell or a former address of the whiteboard as its path, stops the platform
  with a message.
- GET /api/tools lists the manifest of every tool whose bundle is there, without an account; a tool
  whose bundle is missing is named in the log and not listed. The list is in the order of the
  navigation: tools that name a place (`order`) first, lower places first, then the others, each
  by name; the whiteboard names the first place, so the start page of the shell leads to it. The
  bundle is served under /assets/tools/<name>/ and checked again by the browser on every load
  (Cache-Control: no-cache); nothing else of the package of the tool is reachable there.
"""

from __future__ import annotations

import logging
import re
import uuid
from importlib import metadata
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from manypens.app import create_app
from manypens.core import interfaces, registry
from manypens.core.config import Settings
from manypens.core.headers import CSP
from manypens.core.registry import ExtensionError, Interface, Parts, Tool
from manypens.draw import tool as draw_tool

SECRET_KEY = "k" * 10 + "Random-1234567890-abcdefghijklmnop"
TITLE = {"en": "Gadget", "de": "Gadget (de)"}

TOOL_MODULE = """
from pathlib import Path
from manypens.core.registry import Interface, Parts, Tool
tool = Tool(name={name!r}, tool_interface=1, files=Path(__file__).parent, start=lambda app: Parts(),
            interface=Interface({interface}))
"""


def entry(name: str, value: str) -> metadata.EntryPoint:
    return metadata.EntryPoint(name=name, value=value, group=registry.GROUP)


@pytest.fixture
def load(tmp_path, monkeypatch):
    """Loads a tool `gadget` whose interface has the given arguments (Python source)."""
    monkeypatch.syspath_prepend(str(tmp_path))

    def run(interface: str) -> tuple[registry.Tool, ...]:
        module = f"gadget_{uuid.uuid4().hex[:8]}"
        source = TOOL_MODULE.format(name="gadget", interface=interface)
        (tmp_path / f"{module}.py").write_text(source)
        return registry.load([entry("tool.gadget", f"{module}:tool")])

    return run


VALID = (
    f"path='/gadget', title={TITLE!r}, entry='web/gadget.js', css=('web/gadget.css',), "
    "public=('/x',)"
)


def test_an_interface_names_itself_its_bundle_and_its_open_pages(load):
    (tool,) = load(VALID)
    assert tool.interface == Interface(
        path="/gadget",
        title=TITLE,
        entry="web/gadget.js",
        css=("web/gadget.css",),
        public=("/x",),
    )
    assert tool.interface.bundle == "web"
    assert tool.interface.url("gadget", "web/gadget.css") == "/assets/tools/gadget/gadget.css"
    # Without an entry, no pages: then neither a title nor files are needed
    (bare,) = load("path='/gadget'")
    assert bare.interface == Interface(path="/gadget")
    assert bare.interface.bundle is None


def test_an_interface_may_name_an_icon_and_the_address_of_its_count(load):
    count = "'/api/gadget/workspaces/{workspace}/open'"
    (tool,) = load(f"{VALID}, icon='kanban', count_path={count}")
    assert tool.interface is not None
    assert tool.interface.icon == "kanban"
    assert tool.interface.count_path == "/api/gadget/workspaces/{workspace}/open"
    found = interfaces.manifest(tool, tool.interface, "web/gadget.js")
    assert found["icon"] == "kanban"
    assert found["countPath"] == "/api/gadget/workspaces/{workspace}/open"
    # A name the shell does not know is no error: the shell shows a neutral icon for it
    (later,) = load(f"{VALID}, icon='someLaterIcon'")
    assert later.interface is not None
    assert later.interface.icon == "someLaterIcon"


def test_the_manifest_of_a_tool_without_icon_and_count_stays_as_it_was(load):
    (tool,) = load(VALID)
    assert tool.interface is not None
    assert tool.interface.icon is None
    assert tool.interface.count_path is None
    assert interfaces.manifest(tool, tool.interface, "web/gadget.js") == {
        "name": "gadget",
        "title": TITLE,
        "path": "/gadget",
        "entry": "/assets/tools/gadget/gadget.js",
        "css": ["/assets/tools/gadget/gadget.css"],
        "public": ["/x"],
        "toolInterface": 1,
    }


INVALID = {
    "no title": ("path='/gadget', entry='web/gadget.js'", r"has to name it in English at least"),
    "no English title": (
        "path='/gadget', title={'de': 'Gadget'}, entry='web/gadget.js'",
        r"has to name it in English at least",
    ),
    "empty title": (
        "path='/gadget', title={'en': ' '}, entry='web/gadget.js'",
        r"has to name it in English at least",
    ),
    "title not a mapping": (
        "path='/gadget', title='Gadget', entry='web/gadget.js'",
        r"has to name it in English at least",
    ),
    "entry outside the tool": (
        "path='/gadget', title={'en': 'G'}, entry='../gadget.js'",
        r"'\.\./gadget\.js' cannot be a file of its interface",
    ),
    "entry with ..": (
        "path='/gadget', title={'en': 'G'}, entry='web/../gadget.js'",
        r"'web/\.\./gadget\.js' cannot be a file of its interface",
    ),
    "absolute entry": (
        "path='/gadget', title={'en': 'G'}, entry='/web/gadget.js'",
        r"'/web/gadget\.js' cannot be a file of its interface",
    ),
    "entry next to the code": (
        "path='/gadget', title={'en': 'G'}, entry='gadget.js'",
        r"'gadget\.js' cannot be a file of its interface",
    ),
    "style sheet outside the bundle": (
        "path='/gadget', title={'en': 'G'}, entry='web/gadget.js', css=('other/gadget.css',)",
        r"'other/gadget\.css' is not in the bundle of its interface, the directory web",
    ),
    "style sheet without an entry": (
        "path='/gadget', css=('web/gadget.css',)",
        r"its interface has style sheets but no entry",
    ),
    "open page not below the path": (
        "path='/gadget', title={'en': 'G'}, entry='web/gadget.js', public=('x',)",
        r"'x' cannot be a page of its interface open without an account",
    ),
    "icon not a name": (f"{VALID}, icon='<svg/>'", r"'<svg/>' cannot be the icon of its interface"),
    "icon as a path": (f"{VALID}, icon='/icons/a.svg'", r"cannot be the icon of its interface"),
    "icon not a string": (f"{VALID}, icon=3", r"3 cannot be the icon of its interface"),
    "count without the workspace": (
        f"{VALID}, count_path='/api/gadget/open'",
        r"'/api/gadget/open' cannot be the address of its count",
    ),
    "count with the workspace twice": (
        f"{VALID}, count_path='/api/{{workspace}}/{{workspace}}'",
        r"cannot be the address of its count",
    ),
    "count on another server": (
        f"{VALID}, count_path='https://example.com/api/{{workspace}}'",
        r"cannot be the address of its count",
    ),
    "count protocol-relative": (
        f"{VALID}, count_path='//example.com/api/{{workspace}}'",
        r"cannot be the address of its count",
    ),
    "count outside the API": (
        f"{VALID}, count_path='/gadget/{{workspace}}/count'",
        r"cannot be the address of its count",
    ),
    "count with ..": (
        f"{VALID}, count_path='/api/../admin/{{workspace}}'",
        r"cannot be the address of its count",
    ),
    "count with a query": (
        f"{VALID}, count_path='/api/gadget/{{workspace}}?all=1'",
        r"cannot be the address of its count",
    ),
    "order as text": (f"{VALID}, order='1'", r"cannot be the place of its interface"),
    "order as a fraction": (f"{VALID}, order=1.5", r"cannot be the place of its interface"),
    "order as a truth value": (f"{VALID}, order=True", r"cannot be the place of its interface"),
}


@pytest.mark.parametrize("case", INVALID)
def test_an_interface_that_breaks_the_rules_is_refused(load, case):
    interface, message = INVALID[case]
    with pytest.raises(ExtensionError, match=message):
        load(interface)


SHELL = ["/setup", "/login", "/register", "/forgot", "/reset", "/admin", "/settings"]
FORMER = ["/b", "/w", "/r"]


@pytest.mark.parametrize("path", [*SHELL, *FORMER, "/api", "/assets", "/mcp", "/ws"])
def test_the_pages_of_the_shell_and_the_former_addresses_are_no_path_of_a_tool(load, path):
    with pytest.raises(ExtensionError, match=rf"'{path}' cannot be the path of its interface"):
        load(f"path={path!r}")


# The server answers below these paths itself: the consent page under /oauth, the metadata of
# authorization under /.well-known. A path is a single word, so no tool reaches below them either.
@pytest.mark.parametrize(
    "path", ["/oauth", "/oauth/consent", "/oauth/x", "/.well-known", "/.well-known/oauth"]
)
def test_the_addresses_of_authorization_are_no_path_of_a_tool(load, path):
    with pytest.raises(ExtensionError, match=rf"'{re.escape(path)}' cannot be the path"):
        load(f"path={path!r}")


# --- GET /api/tools and the bundles ---------------------------------------------------------------


@pytest.fixture
def client(tmp_path):
    app = create_app(
        Settings(database_url=f"sqlite:///{tmp_path / 'db.sqlite3'}", secret_key=SECRET_KEY),
        announce_setup_key=False,
    )
    with TestClient(app) as c:
        yield c


def test_the_tools_are_listed_with_their_manifest_without_an_account(client):
    assert draw_tool.tool.interface is not None
    r = client.get("/api/tools")
    assert r.status_code == 200
    assert r.json() == {
        "tools": [
            {
                "name": "draw",
                "title": {"en": "Draw", "de": "Draw"},
                "path": "/draw",
                "entry": "/assets/tools/draw/draw.js",
                "css": ["/assets/tools/draw/draw.css"],
                "public": ["/r"],
                "toolInterface": 1,
                "icon": "pen",
            },
            {
                "name": "projects",
                "title": {"en": "Projects", "de": "Projects"},
                "path": "/projects",
                "entry": "/assets/tools/projects/projects.js",
                "css": ["/assets/tools/projects/projects.css"],
                "public": [],
                "toolInterface": 1,
                "icon": "kanban",
                "countPath": "/api/projects/workspaces/{workspace}/open-questions",
            },
        ]
    }


def test_the_bundle_of_a_tool_is_served_and_checked_again_on_every_load(client):
    files = draw_tool.tool.files / "static"
    for address, file, kind in (
        ("/assets/tools/draw/draw.js", "draw.js", "javascript"),
        ("/assets/tools/draw/draw.css", "draw.css", "text/css"),
    ):
        r = client.get(address)
        assert r.status_code == 200, address
        assert r.content == (files / file).read_bytes()
        assert kind in r.headers["content-type"]
        assert r.headers["cache-control"] == "no-cache"
        assert r.headers["content-security-policy"] == CSP
        again = client.get(address, headers={"If-None-Match": r.headers["etag"]})
        assert again.status_code == 304
    # Nothing outside the bundle: not the code of the tool, not another tool
    for address in (
        "/assets/tools/draw/tool.py",
        "/assets/tools/draw/../tool.py",
        "/assets/tools/draw/%2E%2E/tool.py",
        "/assets/tools/draw/static/draw.js",
        "/assets/tools/notes/index.js",
    ):
        assert client.get(address).status_code == 404, address


def bundle(directory: Path, *files: str) -> Path:
    for file in files:
        (directory / file).parent.mkdir(parents=True, exist_ok=True)
        (directory / file).write_text("export function mount() {}\n")
    return directory


def tool(name: str, files: Path, interface: Interface | None) -> Tool:
    return Tool(
        name=name, tool_interface=1, files=files, start=lambda app: Parts(), interface=interface
    )


def test_a_tool_whose_bundle_is_missing_is_named_in_the_log_and_not_offered(tmp_path, caplog):
    full = Interface(path="/full", title={"en": "Full"}, entry="web/a.js", css=("web/a.css",))
    tools = [
        tool("complete", bundle(tmp_path / "complete", "web/a.js", "web/a.css"), full),
        tool("nostyle", bundle(tmp_path / "nostyle", "web/a.js"), full),
        tool("nothing", tmp_path / "nothing", full),
        tool("pageless", tmp_path / "pageless", Interface(path="/pageless")),
        tool("noface", tmp_path / "noface", None),
    ]
    with caplog.at_level(logging.WARNING, logger="manypens"):
        offered = interfaces.served(tools)
    assert [t.name for t, _, _ in offered] == ["complete"]
    messages = [r.getMessage() for r in caplog.records]
    assert messages == [
        f"The web interface of the tool nostyle is incomplete (missing in {tmp_path / 'nostyle'}: "
        "web/a.css); its pages are not offered",
        f"The web interface of the tool nothing is incomplete (missing in {tmp_path / 'nothing'}: "
        "web/a.js, web/a.css); its pages are not offered",
    ]
    (complete, interface, files) = offered[0]
    assert files == "web"
    assert interfaces.manifest(complete, interface, "web/a.js") == {
        "name": "complete",
        "title": {"en": "Full"},
        "path": "/full",
        "entry": "/assets/tools/complete/a.js",
        "css": ["/assets/tools/complete/a.css"],
        "public": [],
        "toolInterface": 1,
    }


def test_the_tools_are_offered_in_the_order_of_the_navigation_whatever_their_names(tmp_path):
    def offered(*tools: Tool) -> list[str]:
        return [t.name for t, _, _ in interfaces.served(tools)]

    def interface(name: str, order: int | None = None) -> Interface:
        return Interface(path=f"/{name}", title={"en": name}, entry="web/a.js", order=order)

    def with_bundle(name: str, order: int | None = None) -> Tool:
        return tool(name, bundle(tmp_path / name, "web/a.js"), interface(name, order))

    draw = tool("draw", draw_tool.tool.files, draw_tool.INTERFACE)
    assert draw_tool.INTERFACE.order is not None
    if not (draw.files / "static" / "draw.js").is_file():
        draw = with_bundle("draw", draw_tool.INTERFACE.order)
    # A tool whose name comes first, without a place: after the whiteboard
    assert offered(with_bundle("atlas"), draw) == ["draw", "atlas"]
    # A tool with a later place, and one without: the place first, then the name
    assert offered(with_bundle("atlas"), with_bundle("zeta", 20), draw) == ["draw", "zeta", "atlas"]
    # A lower place comes before the whiteboard; the same place goes by the name
    assert offered(draw, with_bundle("beta", 1)) == ["beta", "draw"]
    assert offered(with_bundle("zeta", 5), with_bundle("alpha", 5)) == ["alpha", "zeta"]
    # Without any place: by name, as the registry loads them
    assert offered(with_bundle("notes"), with_bundle("atlas")) == ["atlas", "notes"]


def test_a_place_in_the_navigation_is_not_part_of_the_manifest(load):
    (tool_,) = load(f"{VALID}, order=20")
    assert tool_.interface is not None
    assert tool_.interface.order == 20
    assert "order" not in interfaces.manifest(tool_, tool_.interface, "web/gadget.js")
