"""The platform (manypens.core) does not depend on the whiteboard (manypens.draw), not even
indirectly through the modules that put the application together (manypens.app, manypens.cli).

Three checks, each from another side:

- the sources: a module under src/manypens/core imports from the package manypens only modules of
  manypens.core, in any form (absolute or relative, at the top or inside a function, through
  importlib.import_module or __import__ with a string); relative imports do not leave core/;
- the running interpreter: importing every module of manypens.core loads no module of manypens
  outside manypens.core (the package manypens itself aside);
- the database: no table of the platform has a foreign key to a table of the whiteboard, so that
  the tables of the platform can be created and migrated without those of the whiteboard.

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
PACKAGE = ROOT / "src" / "manypens"
CORE = PACKAGE / "core"
CORE_PACKAGE = "manypens.core"


def module_name(path: Path) -> str:
    """The dotted name of a module file below src/."""
    parts = path.relative_to(PACKAGE.parent).with_suffix("").parts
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
    """The package (core or draw) of every table: that of the module of its mapped class."""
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

    modules = {m.local_table.name: m.class_.__module__ for m in Base.registry.mappers}
    return Base.metadata, modules


def test_every_table_belongs_to_the_core_or_to_the_whiteboard():
    metadata, modules = mapped_tables()
    assert sorted(modules) == sorted(metadata.tables)  # every table has a model
    owner = owners(metadata, modules)
    assert set(owner.values()) == {"core", "draw"}, owner
    assert owner["accounts"] == "core"
    assert owner["draw_boards"] == "draw"


def test_no_table_of_the_core_refers_to_a_table_of_the_whiteboard():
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
