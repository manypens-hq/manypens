"""The boundary between the shell and the tools in the web interface, as
tests/test_core_boundary.py draws it for the server.

- The shell (web/src) imports nothing of Draw (web/draw) or Projects (web/projects), in any form of
  import.
- Each tool takes the shell only through the module "@manypens/shell" (web/src/sdk.ts), which the
  shell provides at runtime, never by a path into web/src; the tests of Draw may use the shell
  directly. The tools import nothing of each other.
- The built bundles of the tools carry no copy of the libraries the shell provides (React,
  ReactDOM, Yjs, y-protocols, lib0): they read each of them from the shell, and the shell carries
  each once.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
SHELL, DRAW, PROJECTS = WEB / "src", WEB / "draw", WEB / "projects"
CORE_PACKAGE = ROOT / "packages" / "core" / "src" / "manypens"
DRAW_PACKAGE = ROOT / "packages" / "draw" / "src" / "manypens"
PROJECTS_PACKAGE = ROOT / "packages" / "projects" / "src" / "manypens"
SHELL_MODULE = "@manypens/shell"
# import ... from "x", import "x", export ... from "x", import("x"), and ?raw/?url imports alike
IMPORT = re.compile(
    r"""(?:\bimport\s*(?:[\w*{}\s,]+?\s*from\s*)?|\bexport\s*[\w*{}\s,]*?\s*from\s*|\bimport\s*\(\s*)"""
    r"""["']([^"']+)["']"""
)
# A text that only the code of each library contains (a message of its own)
SIGNATURES = {
    "React": "The argument must be a React element, but you passed ",
    "ReactDOM": "Skipping view transition because viewport size changed.",
    "Yjs": "Yjs was already imported",
    "y-protocols": "Caught error while handling a Yjs update",
    "lib0": "Unexpected end of array",
}


def sources(root: Path, tests: bool = False) -> dict[Path, str]:
    return {
        path: path.read_text(encoding="utf-8")
        for path in sorted(root.rglob("*"))
        if path.suffix in (".ts", ".tsx")
        and (tests or not path.name.endswith(".test.ts"))
        and "node_modules" not in path.parts
    }


def imports(source: str) -> list[str]:
    return IMPORT.findall(source)


def resolved(path: Path, specifier: str) -> Path | None:
    """The file or directory a relative import points to; None for a package."""
    if not specifier.startswith("."):
        return None
    return (path.parent / specifier.split("?")[0]).resolve()


def test_the_check_finds_every_form_of_import():
    sample = """
    import { a } from "./a";
    import * as B from '../draw/b';
    import "./c.css";
    import type { D } from "./d";
    export { e } from "./e";
    export * from "./f";
    const g = await import("./g");
    import h from "./h.ts?raw";
    import {
      i,
      j,
    } from "./ij";
    """
    assert imports(sample) == [
        "./a", "../draw/b", "./c.css", "./d", "./e", "./f", "./g", "./h.ts?raw", "./ij",
    ]  # fmt: skip


def into_draw(path: Path, spec: str) -> bool:
    """An import of the shell that reaches Draw (or the module of the shell meant for the tools)."""
    target = resolved(path, spec)
    return (target is not None and target.is_relative_to(DRAW)) or spec.startswith(
        ("@manypens/", "draw/")
    )


def into_draw_itself(path: Path, spec: str) -> bool:
    """An import that reaches Draw, from another tool (which takes the shell through its module)."""
    target = resolved(path, spec)
    return (target is not None and target.is_relative_to(DRAW)) or spec.startswith("draw/")


def into_projects(path: Path, spec: str) -> bool:
    """An import that reaches Projects."""
    target = resolved(path, spec)
    return (target is not None and target.is_relative_to(PROJECTS)) or spec.startswith("projects/")


def into_shell(path: Path, spec: str) -> bool:
    """An import of Draw that reaches the shell other than through its module."""
    target = resolved(path, spec)
    return (target is not None and target.is_relative_to(SHELL)) or (
        spec.startswith("@manypens/") and spec != SHELL_MODULE
    )


def crossings(found: dict[Path, str], crosses) -> list[str]:
    return [
        f"{path.relative_to(WEB)}: {spec}"
        for path, source in found.items()
        for spec in imports(source)
        if crosses(path, spec)
    ]


def test_the_shell_imports_nothing_of_draw():
    found = sources(SHELL, tests=True)
    assert len(found) > 20
    assert crossings(found, into_draw) == []


def test_draw_takes_the_shell_only_through_its_module():
    found = sources(DRAW)
    assert len(found) > 20
    assert crossings(found, into_shell) == []
    using = [path for path, source in found.items() if SHELL_MODULE in imports(source)]
    assert len(using) > 5  # the check sees the imports of the module


def test_the_shell_imports_nothing_of_projects():
    assert crossings(sources(SHELL, tests=True), into_projects) == []


def test_projects_takes_the_shell_only_through_its_module_also_in_its_tests():
    found = sources(PROJECTS, tests=True)
    assert len(found) > 10
    assert crossings(found, into_shell) == []
    using = [path for path, source in found.items() if SHELL_MODULE in imports(source)]
    assert len(using) > 5


def test_draw_and_projects_import_nothing_of_each_other():
    assert crossings(sources(DRAW, tests=True), into_projects) == []
    assert crossings(sources(PROJECTS, tests=True), into_draw_itself) == []


@pytest.mark.parametrize(
    ("where", "source", "crosses", "found"),
    [
        (SHELL / "x.ts", 'import { mount } from "../draw/index";', into_draw, True),
        (SHELL / "pages" / "x.ts", 'export { t } from "../../draw/i18n";', into_draw, True),
        (SHELL / "x.ts", 'const m = await import("../draw/index");', into_draw, True),
        (SHELL / "x.ts", 'import "@manypens/shell";', into_draw, True),
        (SHELL / "x.ts", 'import { t } from "./i18n";', into_draw, False),
        (DRAW / "x.ts", 'import { api } from "../src/api";', into_shell, True),
        (DRAW / "board" / "x.ts", 'import { t } from "../../src/i18n";', into_shell, True),
        (DRAW / "x.ts", 'import { api } from "@manypens/shell/api";', into_shell, True),
        (DRAW / "x.ts", 'import { api } from "@manypens/shell";', into_shell, False),
        (DRAW / "board" / "x.ts", 'import { t } from "../i18n";', into_shell, False),
        (DRAW / "board" / "x.ts", 'import s from "../../../schema/x.json";', into_shell, False),
        (SHELL / "x.ts", 'import { Board } from "../projects/board";', into_projects, True),
        (DRAW / "x.ts", 'import { t } from "../projects/i18n";', into_projects, True),
        (PROJECTS / "x.ts", 'import { api } from "../src/api";', into_shell, True),
        (PROJECTS / "x.ts", 'import { api } from "@manypens/shell";', into_shell, False),
        (PROJECTS / "x.ts", 'import { t } from "../draw/i18n";', into_draw_itself, True),
        (PROJECTS / "x.ts", 'import { api } from "@manypens/shell";', into_draw_itself, False),
    ],
)
def test_the_checks_find_an_import_across_the_boundary(where, source, crosses, found):
    assert bool(crossings({where: source}, crosses)) is found


def built(path: Path) -> str:
    assert path.is_file(), f"{path} is missing: build the web interface (scripts/dev.sh start)"
    return path.read_text(encoding="utf-8")


def test_the_bundle_of_draw_carries_no_copy_of_the_libraries_of_the_shell():
    draw = built(DRAW_PACKAGE / "draw" / "static" / "draw.js")
    shell = {
        p.name: p.read_text(encoding="utf-8")
        for p in (CORE_PACKAGE / "static" / "assets").glob("*.js")
    }
    assert shell, "the shell is not built"
    for library, signature in SIGNATURES.items():
        assert signature not in draw, library
        assert [name for name, code in shell.items() if signature in code] != [], library
        assert sum(code.count(signature) for code in shell.values()) == 1, library
    # Each of them comes from the shell at runtime instead
    provided = set(re.findall(r"ManyPens\?\.modules(?:\.([\w$]+)|\[`([^`]+)`\])", draw))
    names = {a or b for a, b in provided}
    assert {"react", "react/jsx-runtime", "react-dom/client", "yjs", SHELL_MODULE} <= names, names
    assert {name.split("/")[0] for name in names} <= {
        "react",
        "react-dom",
        "yjs",
        "y-protocols",
        "lib0",
        "@manypens",
    }


def test_the_bundle_of_projects_carries_no_copy_of_the_libraries_of_the_shell():
    projects = built(PROJECTS_PACKAGE / "projects" / "static" / "projects.js")
    for library, signature in SIGNATURES.items():
        assert signature not in projects, library
    provided = set(re.findall(r"ManyPens\?\.modules(?:\.([\w$]+)|\[`([^`]+)`\])", projects))
    names = {a or b for a, b in provided}
    assert {"react", "react-dom/client", SHELL_MODULE} <= names, names
    assert {name.split("/")[0] for name in names} <= {"react", "react-dom", "@manypens"}
