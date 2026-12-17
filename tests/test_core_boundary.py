"""The platform (manypens.core) does not depend on the whiteboard (manypens.draw), not even
indirectly through the modules that put the application together (manypens.app, manypens.cli).

Three checks, each from another side:

- the sources: a module under packages/core/src/manypens/core imports from the package manypens
  only modules of manypens.core, in any form (absolute or relative, at the top or inside a
  function, through importlib.import_module or __import__ with a string); relative imports do not
  leave core/;
- the running interpreter: importing every module of manypens.core loads no module of manypens
  outside manypens.core (the package manypens itself aside);
- the database: no table of the platform has a foreign key to a table of the whiteboard, so that
  the tables of the platform can be created and migrated without those of the whiteboard;
- the names: no module of the package uses a private name (one with a leading underscore) of
  another module of the package, so that whatever one module needs of another is part of the
  public interface of that module, also across the line between manypens.core and manypens.draw.

The tools build on the platform alone: no module of manypens.draw imports manypens.projects, and
none of manypens.projects imports manypens.draw.

Each check has a counter-example that it has to find.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import Column, ForeignKey, MetaData, Table

ROOT = Path(__file__).resolve().parents[1]
# The source directories of the packages; each holds a part of the package manypens
SOURCES = sorted((ROOT / "packages").glob("*/src"))
PACKAGE = ROOT / "packages" / "core" / "src" / "manypens"  # the platform: manypens-core
CORE = PACKAGE / "core"
CORE_PACKAGE = "manypens.core"


def module_name(path: Path) -> str:
    """The dotted name of a module file below the source directory of its package."""
    source = next(s for s in SOURCES if path.is_relative_to(s))
    parts = path.relative_to(source).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def resolve(module: str, level: int, importer: str, is_package: bool) -> str:
    """The absolute name of `from <level dots><module> import ...` in the module `importer`."""
    if level == 0:
        return module
    base = importer.split(".")
    if not is_package:
        base = base[:-1]
    base = base[: len(base) - (level - 1)]
    return ".".join([*base, module] if module else base)


def outside_core(name: str) -> bool:
    """A module of the package manypens that is not part of manypens.core (also manypens itself)."""
    in_package = name == "manypens" or name.startswith("manypens.")
    in_core = name == CORE_PACKAGE or name.startswith(CORE_PACKAGE + ".")
    return in_package and not in_core


def outside_imports(source: str, importer: str, is_package: bool = False) -> list[str]:
    """Every place where the source of the module `importer` imports something of the package
    manypens from outside manypens.core: "line: what"."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found += [f"{node.lineno}: import {a.name}" for a in node.names if outside_core(a.name)]
        elif isinstance(node, ast.ImportFrom):
            target = resolve(node.module or "", node.level, importer, is_package)
            names = [f"{target}.{a.name}" for a in node.names]
            # `from manypens import core` names manypens.core, which is fine.
            if (outside_core(target) and target != "manypens") or any(
                outside_core(n) for n in names
            ):
                found.append(
                    f"{node.lineno}: from {target} import {', '.join(a.name for a in node.names)}"
                )
        elif isinstance(node, ast.Call):
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if called not in ("import_module", "__import__") or not node.args:
                continue
            first = node.args[0]
            if not isinstance(first, ast.Constant) or not isinstance(first.value, str):
                found.append(f"{node.lineno}: {called} with a computed name")
                continue
            name = first.value
            if name.startswith("."):  # importlib.import_module(".draw", "manypens")
                package = node.args[1] if len(node.args) > 1 else None
                anchor = package.value if isinstance(package, ast.Constant) else importer
                level = len(name) - len(name.lstrip("."))
                name = resolve(name.lstrip("."), level, f"{anchor}.x", False)
            if outside_core(name):
                found.append(f"{node.lineno}: {called}({first.value!r})")
    return found


def core_files() -> list[Path]:
    return sorted(CORE.rglob("*.py"))


def test_the_core_has_modules():
    names = {p.stem for p in core_files()}
    assert {"__init__", "auth", "models", "realtime", "mcp_server", "workspaces"} <= names, names


@pytest.mark.parametrize("path", core_files(), ids=lambda p: p.relative_to(PACKAGE).as_posix())
def test_no_module_of_the_core_imports_from_outside_the_core(path: Path):
    found = outside_imports(
        path.read_text(encoding="utf-8"), module_name(path), path.name == "__init__.py"
    )
    assert not found, f"{path.relative_to(ROOT)} imports from outside {CORE_PACKAGE}: {found}"


# The tools of the repository: each builds on the platform alone, never on another tool
TOOLS = {"manypens.draw": "draw", "manypens.projects": "projects"}


def imported_modules(source: str, importer: str, is_package: bool = False) -> set[str]:
    """The absolute names of the modules and of the names in them that a source imports, also
    relatively and with importlib.import_module or __import__ and a string."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            target = resolve(node.module or "", node.level, importer, is_package)
            found |= {target, *(f"{target}.{a.name}" for a in node.names)}
        elif isinstance(node, ast.Call):
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            first = node.args[0] if node.args else None
            if called in ("import_module", "__import__") and isinstance(first, ast.Constant):
                found.add(str(first.value))
    return found


def other_tools(names: set[str], own: str) -> list[str]:
    """The names that belong to a tool other than `own`."""
    return sorted(
        name
        for name in names
        for tool in TOOLS
        if tool != own and (name == tool or name.startswith(tool + "."))
    )


def tool_files() -> list[tuple[str, Path]]:
    return [
        (tool, path)
        for tool, directory in TOOLS.items()
        for path in sorted(
            (ROOT / "packages" / directory / "src" / "manypens" / directory).rglob("*.py")
        )
    ]


@pytest.mark.parametrize(
    ("tool", "path"), tool_files(), ids=lambda v: v if isinstance(v, str) else v.name
)
def test_no_tool_imports_another_tool(tool: str, path: Path):
    names = imported_modules(
        path.read_text(encoding="utf-8"), module_name(path), path.name == "__init__.py"
    )
    assert other_tools(names, tool) == [], path.relative_to(ROOT)


@pytest.mark.parametrize(
    ("source", "importer"),
    [
        ("import manypens.draw.boards", "manypens.projects.api"),
        ("from manypens.draw import models", "manypens.projects.api"),
        ("from ...draw import models", "manypens.projects.sub.api"),
        ("importlib.import_module('manypens.projects.tool')", "manypens.draw.tool"),
    ],
)
def test_the_tool_check_finds_an_import_of_another_tool(source: str, importer: str):
    own = next(tool for tool in TOOLS if importer.startswith(tool + "."))
    assert other_tools(imported_modules(source, importer), own) != []


def test_the_tool_check_leaves_the_platform_and_the_own_tool_alone():
    source = "from manypens.core import db\nfrom . import models\nimport manypens.projects.quiet"
    assert other_tools(imported_modules(source, "manypens.projects.api"), "manypens.projects") == []


def one_line(source: str) -> str:
    """The ID of a test of a source example: its lines without indentation, joined with " / ", so
    that the report shows them on one line (pytest would show the line breaks as \\n)."""
    return " / ".join(line.strip() for line in source.splitlines() if line.strip())


@pytest.mark.parametrize(
    "source",
    [
        "import manypens.draw",
        "import manypens.draw.boards as b",
        "from manypens.draw import boards",
        "from manypens.draw.models import Board",
        "from manypens import draw",
        "from .. import draw",
        "from ..draw import boards",
        "from ..draw.models import Board",
        "def f():\n    from ..draw import boards\n",
        "class C:\n    def m(self):\n        import manypens.draw.realtime\n",
        "import importlib\nimportlib.import_module('manypens.draw.boards')",
        "from importlib import import_module\nimport_module('manypens.draw')",
        "import importlib\nimportlib.import_module('..draw', 'manypens.core')",
        "import importlib\nimportlib.import_module(NAME)",
        "__import__('manypens.draw.models')",
        # the modules that put the application together include the whiteboard
        "def f():\n    from .. import app\n",
        "from manypens import cli",
        "import manypens.app",
        "from ..main import app",
        "import importlib\nimportlib.import_module('manypens.cli')",
        "import importlib\nimportlib.import_module('..app', 'manypens.core')",
        # and nothing else of the package outside the core either
        "import manypens",
        "from manypens import __version__",
        "from .. import __version__",
    ],
    ids=one_line,
)
def test_the_source_check_finds_every_form_of_import(source: str):
    assert outside_imports(source, "manypens.core.example")


@pytest.mark.parametrize(
    "source",
    [
        "from . import auth",
        "from .models import Account",
        "from manypens.core import db",
        "from manypens import core",
        "import manypens.core.auth",
        "from ..core.models import Account",
        "import importlib\nimportlib.import_module('manypens.core.auth')",
        "import json\nfrom sqlalchemy import select",
        "text = 'manypens.draw is the whiteboard'",
    ],
    ids=one_line,
)
def test_the_source_check_leaves_other_imports_alone(source: str):
    assert outside_imports(source, "manypens.core.example") == []


def test_the_package_init_of_the_core_resolves_relative_imports_from_itself():
    # In manypens/core/__init__.py, "from .. import draw" is manypens.draw, and "from . import x" is
    # manypens.core.x.
    assert outside_imports("from .. import draw", "manypens.core", is_package=True)
    assert outside_imports("from . import realtime", "manypens.core", is_package=True) == []


IMPORT_ALL = """
import importlib, json, pkgutil, sys
import manypens.core
names = [m.name for m in pkgutil.walk_packages(manypens.core.__path__, "manypens.core.")]
for name in names + sys.argv[1:]:
    importlib.import_module(name)
loaded = sorted(m for m in sys.modules if m.startswith("manypens"))
print(json.dumps({"imported": names, "loaded": loaded}))
"""


def import_core(*extra: str) -> dict:
    """Import every module of manypens.core (and `extra`) in a fresh interpreter; the modules it
    imported and every module of manypens loaded by then."""
    result = subprocess.run(
        [sys.executable, "-c", IMPORT_ALL, *extra],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-3000:]
    out: dict = json.loads(result.stdout.splitlines()[-1])
    return out


def loaded_outside(result: dict) -> list[str]:
    """Loaded modules of manypens outside manypens.core; the package manypens itself is always
    loaded first."""
    return [m for m in result["loaded"] if outside_core(m) and m != "manypens"]


def test_importing_the_core_loads_nothing_outside_the_core():
    result = import_core()
    # every module except __init__ and the migrations (scripts that Alembic runs, not modules)
    modules = [p for p in core_files() if "migrations" not in p.relative_to(CORE).parts]
    assert len(result["imported"]) == len(modules) - 1
    assert "manypens.core.realtime" in result["loaded"]
    assert loaded_outside(result) == []


@pytest.mark.parametrize(
    ("extra", "expected"),
    # manypens.app gets the whiteboard only through the registry, when it builds an application
    [("manypens.draw.boards", "manypens.draw.models"), ("manypens.app", "manypens.app")],
)
def test_the_import_check_notices_a_module_outside_the_core(extra: str, expected: str):
    assert expected in loaded_outside(import_core(extra))


def owners(metadata: MetaData, models: dict[str, str]) -> dict[str, str]:
    """The package (core, draw, or projects) of every table: that of the module of its mapped
    class."""
    return {
        table: module.split(".")[1] for table, module in models.items() if table in metadata.tables
    }


def foreign_keys_from_core_to_tool(metadata: MetaData, owner: dict[str, str]) -> list[str]:
    found = []
    for table in metadata.tables.values():
        if owner[table.name] != "core":
            continue
        for fk in table.foreign_keys:
            target = fk.column.table.name
            if owner[target] != "core":
                found.append(f"{table.name}.{fk.parent.name} -> {target}.{fk.column.name}")
    return found


def mapped_tables() -> tuple[MetaData, dict[str, str]]:
    from manypens.core import models  # noqa: F401  (registers the tables of the platform)
    from manypens.core.db import Base
    from manypens.draw import models as draw_models  # noqa: F401  (and those of the whiteboard)
    from manypens.projects import models as projects_models  # noqa: F401  (and of Projects)

    modules = {m.local_table.name: m.class_.__module__ for m in Base.registry.mappers}
    return Base.metadata, modules


def test_every_table_belongs_to_the_core_or_to_a_tool():
    metadata, modules = mapped_tables()
    assert sorted(modules) == sorted(metadata.tables)  # every table has a model
    owner = owners(metadata, modules)
    assert set(owner.values()) == {"core", "draw", "projects"}, owner
    assert owner["accounts"] == "core"
    assert owner["draw_boards"] == "draw"
    assert owner["projects_projects"] == "projects"


def test_no_table_of_a_tool_refers_to_a_table_of_another_tool():
    metadata, modules = mapped_tables()
    owner = owners(metadata, modules)
    found = [
        f"{table.name}.{fk.parent.name} -> {fk.column.table.name}"
        for table in metadata.tables.values()
        if owner[table.name] != "core"
        for fk in table.foreign_keys
        if owner[fk.column.table.name] not in {"core", owner[table.name]}
    ]
    assert found == []


def test_no_table_of_the_core_refers_to_a_table_of_a_tool():
    metadata, modules = mapped_tables()
    assert foreign_keys_from_core_to_tool(metadata, owners(metadata, modules)) == []


def test_the_table_check_finds_a_foreign_key_from_the_core_to_the_whiteboard():
    metadata = MetaData()
    Table("boards", metadata, Column("id", primary_key=True))
    Table("accounts", metadata, Column("id", primary_key=True))
    Table(
        "notes",
        metadata,
        Column("id", primary_key=True),
        Column("board_id", ForeignKey("boards.id")),
        Column("account_id", ForeignKey("accounts.id")),
    )
    owner = {"boards": "draw", "accounts": "core", "notes": "core"}
    assert foreign_keys_from_core_to_tool(metadata, owner) == ["notes.board_id -> boards.id"]


def is_module(name: str) -> bool:
    """Whether the dotted name is a module or a package of the sources of the packages."""
    return any(
        (path := source.joinpath(*name.split("."))).with_suffix(".py").is_file()
        or (path / "__init__.py").is_file()
        for source in SOURCES
    )


def private_uses(source: str, importer: str, is_package: bool = False) -> list[str]:
    """Every place where the source of the module `importer` uses a private name of another module
    of the package manypens, imported by name or read from an imported module: "line: what"."""
    found = []
    modules: set[str] = set()  # local names that stand for a module of the package
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("manypens."):
                    modules.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom):
            target = resolve(node.module or "", node.level, importer, is_package)
            if not (target == "manypens" or target.startswith("manypens.")):
                continue
            for alias in node.names:
                if alias.name.startswith("_") and not alias.name.startswith("__"):
                    found.append(f"{node.lineno}: from {target} import {alias.name}")
                elif is_module(f"{target}.{alias.name}"):
                    modules.add(alias.asname or alias.name)
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Attribute) and node.attr.startswith("_")):
            continue
        if node.attr.startswith("__"):
            continue
        value, path = node.value, []
        while isinstance(value, ast.Attribute):  # manypens.core.ydecode._Reader
            path.insert(0, value.attr)
            value = value.value
        if isinstance(value, ast.Name) and ".".join([value.id, *path]) in modules | {
            m.split(".")[0] for m in modules if "." in m
        }:
            found.append(f"{node.lineno}: {'.'.join([value.id, *path])}.{node.attr}")
    return found


def package_files() -> list[Path]:
    return sorted(
        p for s in SOURCES for p in (s / "manypens").rglob("*.py") if "migrations" not in p.parts
    )


@pytest.mark.parametrize("path", package_files(), ids=lambda p: p.relative_to(ROOT).as_posix())
def test_no_module_uses_a_private_name_of_another_module(path: Path):
    found = private_uses(
        path.read_text(encoding="utf-8"), module_name(path), path.name == "__init__.py"
    )
    assert not found, f"{path.relative_to(ROOT)} uses private names of other modules: {found}"


@pytest.mark.parametrize(
    "source",
    [
        "from manypens.core.workspaces import _helper",
        "from manypens.core.workspaces import NAME_MAX, _helper",
        "from .boards import _helper",
        "from ..core.auth import _helper as helper",
        "from . import _private_module",
        "from manypens.core import ydecode\nydecode._Reader(b'')",
        "from ..core import ydecode as y\ny._Reader(b'')",
        "import manypens.core.ydecode\nmanypens.core.ydecode._Reader(b'')",
        "import manypens.core.ydecode as y\ny._Reader(b'')",
        "def f():\n    from .boards import _helper\n",
    ],
    ids=one_line,
)
def test_the_name_check_finds_every_use_of_a_private_name(source: str):
    assert private_uses(source, "manypens.draw.example")


@pytest.mark.parametrize(
    "source",
    [
        "from manypens.core.workspaces import NAME_MAX, checked_name",
        "from manypens.core import ydecode\nydecode.Reader(b'')",
        "import os\nos._exit(0)",
        "from concurrent.futures import process as _process",
        "from collections import _private",
        "from manypens.core import ydecode\nydecode.__name__",
        "class C:\n    def m(self):\n        return self._value",
        "from .models import Board\nBoard._sa_class_manager",
    ],
    ids=one_line,
)
def test_the_name_check_leaves_public_names_and_other_packages_alone(source: str):
    assert private_uses(source, "manypens.draw.example") == []
