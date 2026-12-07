"""Everything a package that extends ManyPens needs is in manypens.extensions.

The tool of the tests (tests/tools/notes) and the stand-ins for the providers
(tests/providers/standin) import nothing of ManyPens but manypens.extensions; they run with it
(tests/test_second_tool.py starts `manypens serve` with the notes, tests/test_stand_in_providers.py
an instance with every stand-in).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from tool_site import NOTES, STANDIN

import manypens.extensions

PACKAGES = {"notes": NOTES, "standin": STANDIN}


def imports_of(path: Path) -> list[tuple[str, int]]:
    """The modules a file imports, with the level of a relative import (0: absolute)."""
    found: list[tuple[str, int]] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found += [(alias.name, 0) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            found.append((node.module or "", node.level))
    return found


@pytest.mark.parametrize("package", PACKAGES)
def test_an_extension_imports_only_the_public_interface_of_manypens(package: str) -> None:
    files = sorted(PACKAGES[package].rglob("*.py"))
    assert files
    for path in files:
        for module, level in imports_of(path):
            if level:
                assert level == 1, (path, module)  # within the package itself
                continue
            if module == "manypens" or module.startswith("manypens."):
                assert module == "manypens.extensions", (path, module)


def test_the_public_interface_has_what_it_names() -> None:
    for name in manypens.extensions.__all__:
        assert hasattr(manypens.extensions, name), name
    names = set(manypens.extensions.__all__)
    for package in PACKAGES.values():
        for path in package.rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.ImportFrom) and node.module == "manypens.extensions":
                    assert {a.name for a in node.names} <= names, path
