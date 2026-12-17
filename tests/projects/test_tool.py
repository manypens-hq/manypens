"""ManyPens Projects as an installed tool of ManyPens: found through its entry point, started by
`create_app`, and offered to the shell with its pages under /projects."""

from __future__ import annotations

import re

from fastapi.testclient import TestClient
from manypens.core import registry
from manypens.extensions import TOOL_INTERFACE

from manypens_projects.tool import INTERFACE, tool


def test_the_entry_point_names_the_tool() -> None:
    installed = {found.name: found for found in registry.installed()}
    assert installed["projects"] is tool
    assert "draw" in installed
    assert tool.tool_interface == TOOL_INTERFACE


def test_the_shell_lists_the_interface(app: TestClient) -> None:
    response = app.get("/api/tools")
    assert response.status_code == 200
    manifests = {found["name"]: found for found in response.json()["tools"]}
    projects = manifests["projects"]
    assert projects["title"] == {"en": "Projects", "de": "Projects"}
    assert projects["path"] == "/projects"
    assert projects["toolInterface"] == TOOL_INTERFACE
    assert projects["entry"] == "/assets/tools/projects/projects.js"
    assert projects["css"] == ["/assets/tools/projects/projects.css"]
    # The icon the shell draws for Projects, and where the shell asks for the number next to it.
    assert projects["icon"] == "kanban"
    assert projects["countPath"] == "/api/projects/workspaces/{workspace}/open-questions"
    assert "draw" in manifests


def test_the_shell_lists_projects_after_draw(app: TestClient) -> None:
    # The navigation of the shell follows the order of GET /api/tools, and its start page leads to
    # the first tool: ManyPens Draw has the place 10, Projects the place 20.
    assert INTERFACE.order == 20
    names = [found["name"] for found in app.get("/api/tools").json()["tools"]]
    assert names.index("draw") < names.index("projects")
    assert names[0] == "draw"


def test_the_bundle_of_the_interface_is_served(app: TestClient) -> None:
    for file in (INTERFACE.entry, *INTERFACE.css):
        assert file is not None
        assert (tool.files / file).is_file(), f"{file} is missing: build the interface (web/)"
    entry = app.get("/assets/tools/projects/projects.js")
    assert entry.status_code == 200
    assert "javascript" in entry.headers["content-type"]
    # The shell calls mount and checks toolInterface: both are exports of the entry module.
    exports = re.findall(r"export\s*\{([^}]*)\}", entry.text)
    names = {item.split(" as ")[-1].strip() for found in exports for item in found.split(",")}
    assert {"mount", "toolInterface"} <= names, names
    style = app.get("/assets/tools/projects/projects.css")
    assert style.status_code == 200
    assert "text/css" in style.headers["content-type"]


def test_the_bundle_has_no_source_maps() -> None:
    assert not list((tool.files / "static").rglob("*.map"))
