"""Each package of ManyPens declares what its modules import.

The import graph of a package (every `import` and `from ... import` in its sources, at the top or
inside a function, and importlib.import_module with a string) is checked against the dependencies
in its pyproject.toml:

- every distribution a module imports is a declared dependency of the package or is installed with
  one (a dependency of a dependency, extras included), so that an installation of that package
  alone can import it: manypens-core imports nothing that only manypens-draw brings along (pycrdt,
  Pillow, jsonschema, resvg-py, uharfbuzz);
- a module of another package of ManyPens (manypens.core in manypens.draw) is imported only by a
  package that declares that package;
- every declared dependency is imported, or is in INDIRECT with the reason it is needed.

The installed metadata of the development environment (uv sync) gives the dependencies of the
dependencies. Each check has a counter-example that it has to find.
"""

from __future__ import annotations

import ast
import re
import sys
import tomllib
from collections.abc import Iterable
from importlib.metadata import PackageNotFoundError, distribution, packages_distributions
from pathlib import Path

import pytest
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]

# The packages with modules, and the part of the package manypens that is theirs
OWNED = {
    "manypens-core": "manypens",
    "manypens-draw": "manypens.draw",
    "manypens-projects": "manypens.projects",
}

# Declared, but not imported by the modules of the package: why the package needs it
INDIRECT = {
    "manypens-core": {
        "python-multipart": "FastAPI parses the forms (sign-in, uploads) with it",
        "opentelemetry-api": "FastAPI's telemetry needs it (see the comment in pyproject.toml)",
    },
    "manypens-draw": {},
    "manypens-projects": {
        "tzdata": "zoneinfo reads the time zones of the quiet hours from it where the system has none",
    },
}


def normalized(name: str) -> str:
    """A distribution name as PyPI compares them (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def project(package: str) -> dict:
    """The [project] table of a package of this repository."""
    directory = "suite" if package == "manypens" else package.removeprefix("manypens-")
    text = (ROOT / "packages" / directory / "pyproject.toml").read_text(encoding="utf-8")
    return tomllib.loads(text)["project"]


def declared(package: str) -> list[Requirement]:
    """The dependencies of a package, without those of its extras."""
    return [Requirement(line) for line in project(package)["dependencies"]]


def _sources(package: str) -> list[Path]:
    """The module files of a package; manypens-core leaves out manypens/draw (another package)."""
    top = ROOT / "packages" / package.removeprefix("manypens-") / "src"
    files = sorted(top.rglob("*.py"))
    if package == "manypens-core":
        files = [f for f in files if not f.relative_to(top).as_posix().startswith("manypens/draw/")]
    return files


def imported_modules(tree: ast.AST) -> set[str]:
    """The absolute names of the modules a module imports (relative imports stay in the package)."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute | ast.Name)
            and (node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id)
            == "import_module"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
            and not node.args[0].value.startswith(".")
        ):
            names.add(node.args[0].value)
    return names


def owner(module: str) -> str | None:
    """The package of ManyPens a module of the package manypens belongs to (None: not ManyPens)."""
    if module != "manypens" and not module.startswith("manypens."):
        return None
    owners = [
        p for p, prefix in OWNED.items() if module == prefix or module.startswith(prefix + ".")
    ]
    return max(owners, key=lambda p: len(OWNED[p]))


def installed_with(requirements: Iterable[Requirement]) -> set[str]:
    """The distributions installed with these requirements: themselves and, recursively, theirs."""
    seen: set[str] = set()
    todo = [(r, frozenset(r.extras)) for r in requirements]
    while todo:
        requirement, extras = todo.pop()
        name = normalized(requirement.name)
        key = name + "[" + ",".join(sorted(extras)) + "]"
        if key in seen:
            continue
        seen.add(key)
        try:
            requires = distribution(name).requires or []
        except PackageNotFoundError:
            continue  # not installed here: a dependency on another platform
        for line in requires:
            nested = Requirement(line)
            environments = [{"extra": e} for e in extras] or [{"extra": ""}]
            if nested.marker is None or any(nested.marker.evaluate(env) for env in environments):
                todo.append((nested, frozenset(nested.extras)))
    return {key.split("[")[0] for key in seen}


def not_brought(name: str, module: str, names: Iterable[str], package: str) -> str:
    """The finding for an import that an installation of the package alone cannot satisfy."""
    return (
        f"{name}: imports {module} ({', '.join(names)}), but {package} does not depend on it, "
        "not even through one of its dependencies"
    )


def findings(
    package: str,
    sources: Iterable[Path],
    requirements: list[Requirement],
    indirect: dict[str, str],
    distributions: dict[str, list[str]],
) -> list[str]:
    """What the imports of a package and its declared dependencies do not agree on."""
    direct = {normalized(r.name) for r in requirements}
    available = installed_with(requirements)
    used: set[str] = set()
    result = []
    for path in sources:
        for module in sorted(imported_modules(ast.parse(path.read_text(encoding="utf-8")))):
            top = module.split(".")[0]
            if top in sys.stdlib_module_names or top == "__future__":
                continue
            ours = owner(module)
            if ours is not None:
                names = [ours]
            else:
                names = [normalized(n) for n in distributions.get(top, [])]
                if not names:
                    result.append(
                        f"{path.name}: imports {module}, which no installed distribution provides"
                    )
                    continue
            used.update(names)
            if ours == package:
                continue
            if not any(n in available for n in names):
                result.append(not_brought(path.name, module, names, package))
    for name in sorted(direct - used - {normalized(n) for n in indirect}):
        result.append(f"{package} declares {name}, but none of its modules imports it")
    return result


@pytest.mark.parametrize("package", sorted(OWNED))
def test_every_import_of_a_package_comes_with_its_dependencies(package: str) -> None:
    assert (
        findings(
            package,
            _sources(package),
            declared(package),
            INDIRECT[package],
            packages_distributions(),
        )
        == []
    )


def test_the_packages_with_modules_are_those_of_the_repository() -> None:
    suite = {normalized(r.name) for r in declared("manypens")}
    assert set(OWNED) == suite, (
        "every package the suite installs has its line in OWNED and INDIRECT"
    )
    assert set(INDIRECT) == set(OWNED)


@pytest.mark.parametrize("package", ["manypens-draw", "manypens-projects"])
def test_a_tool_depends_on_the_platform_in_its_own_version(package: str) -> None:
    version = project(package)["version"]
    assert f"manypens-core=={version}" in project(package)["dependencies"]


def test_the_platform_imports_none_of_the_dependencies_of_the_whiteboard() -> None:
    # jsonschema also comes with mcp, so the check above alone would let it through
    only_draw = {normalized(r.name) for r in declared("manypens-draw")} - {"manypens-core"}
    assert only_draw, "manypens-draw declares dependencies of its own"
    distributions = packages_distributions()
    imported = {
        normalized(name)
        for path in _sources("manypens-core")
        for module in imported_modules(ast.parse(path.read_text(encoding="utf-8")))
        for name in distributions.get(module.split(".")[0], [])
    }
    assert not only_draw & imported


# Counter-examples: each check has to find what it is there for


def _module(tmp_path: Path, text: str) -> list[Path]:
    path = tmp_path / "module.py"
    path.write_text(text, encoding="utf-8")
    return [path]


def test_an_import_the_package_does_not_bring_along_is_a_finding(tmp_path: Path) -> None:
    sources = _module(tmp_path, "def f():\n    from PIL import Image\n")
    result = findings(
        "manypens-core",
        sources,
        declared("manypens-core"),
        INDIRECT["manypens-core"],
        packages_distributions(),
    )
    assert not_brought("module.py", "PIL", ["pillow"], "manypens-core") in result


def test_import_module_with_a_string_counts_as_an_import(tmp_path: Path) -> None:
    sources = _module(tmp_path, "import importlib\nimportlib.import_module('pycrdt')\n")
    result = findings(
        "manypens-core",
        sources,
        declared("manypens-core"),
        INDIRECT["manypens-core"],
        packages_distributions(),
    )
    assert not_brought("module.py", "pycrdt", ["pycrdt"], "manypens-core") in result


def test_the_whiteboard_in_the_platform_is_a_finding(tmp_path: Path) -> None:
    sources = _module(tmp_path, "from manypens.draw import tool\n")
    result = findings(
        "manypens-core",
        sources,
        declared("manypens-core"),
        INDIRECT["manypens-core"],
        packages_distributions(),
    )
    assert not_brought("module.py", "manypens.draw", ["manypens-draw"], "manypens-core") in result


def test_the_platform_in_a_package_that_does_not_declare_it_is_a_finding(tmp_path: Path) -> None:
    sources = _module(
        tmp_path,
        "from manypens.core import db\nimport pycrdt, PIL, jsonschema, resvg_py, uharfbuzz\n",
    )
    without_core = [r for r in declared("manypens-draw") if r.name != "manypens-core"]
    assert findings("manypens-draw", sources, without_core, {}, packages_distributions()) == [
        not_brought("module.py", "manypens.core", ["manypens-core"], "manypens-draw"),
    ]


def test_a_declared_dependency_that_nothing_imports_is_a_finding(tmp_path: Path) -> None:
    sources = _module(tmp_path, "import fastapi\n")
    result = findings(
        "manypens-core",
        sources,
        declared("manypens-core"),
        INDIRECT["manypens-core"],
        packages_distributions(),
    )
    assert "manypens-core declares alembic, but none of its modules imports it" in result
    assert not any("python-multipart" in line for line in result)


def test_an_import_of_no_installed_distribution_is_a_finding(tmp_path: Path) -> None:
    sources = _module(tmp_path, "import a_module_nobody_installed\n")
    result = findings(
        "manypens-core", sources, declared("manypens-core"), INDIRECT["manypens-core"], {}
    )
    assert (
        result[0]
        == "module.py: imports a_module_nobody_installed, which no installed distribution provides"
    )


def test_dependencies_come_with_the_extras_they_name() -> None:
    # uvicorn[standard] brings websockets along; uvicorn alone does not
    assert "websockets" in installed_with([Requirement("uvicorn[standard]")])
    assert "websockets" not in installed_with([Requirement("uvicorn")])
