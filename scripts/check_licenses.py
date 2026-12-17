#!/usr/bin/env python3
"""License check of every dependency.

ManyPens is licensed under AGPL-3.0-or-later. This script checks that the
license of every dependency is on a list of licenses that are compatible with
it (ALLOWED below), and that the generated dependency documents are current.

What is checked
---------------

Python packages
    Every package of uv.lock but the packages of ManyPens itself (the members
    of the workspace: manypens-core, manypens-draw, manypens-projects, the
    suite manypens, and the workspace that is not built). The packages that `pip install manypens`
    and `pip install "manypens[postgres]"` install (on any platform) are the
    runtime groups; everything else is only used for development and tests.
    Each runtime package also names the packages of ManyPens that install it
    themselves (not through another package of ManyPens): manypens-draw
    installs manypens-core and what it adds to it, and so does
    manypens-projects.
    The license comes from the metadata of the installed package: the field
    License-Expression, a License field that is an SPDX expression (a single
    word that is no SPDX identifier, as UNKNOWN, is free text), or a license
    classifier. Every statement counts: a classifier that is not
    known here, or that does not agree with the stated expression, leaves the
    license unsettled. For the runtime groups several classifiers settle
    nothing either; for the development group they count as a choice.

Browser packages
    Every package of web/package-lock.json. The packages that are not marked
    as development packages end up in the bundled web interface, which is
    distributed in the wheels; for those the license in the lock file also has
    to match the installed package (web/node_modules). Each part of the web
    interface is the bundle of one package of ManyPens (PARTS): the shell of
    manypens-core, the bundle of Draw of manypens-draw, the bundle of
    Projects of manypens-projects. A part bundles the
    packages its sources import (outside the tests) with everything they need;
    the bundle of a tool takes the packages the shell provides
    (web/src/shared-modules.ts) from the shell instead. A package that no part
    bundles is a finding.

Declared licenses
    Where the metadata does not settle the license (no metadata, several
    classifiers, a package that is not installed on this platform), the
    license is declared in scripts/license_exceptions.json, with a reason. A
    declared license is checked against the list like every other. An entry
    without a reason, for a package that is not in a lock file, or for a
    package whose metadata settles the license is an error.

Packages with compiled parts
    Every Python package that has a platform-specific wheel in uv.lock, or no
    wheel at all (only a source distribution, which can compile code when it
    is installed), needs an assessment in scripts/binary_packages.toml (which
    libraries the wheel or the build bundles, under which licenses). For the
    runtime groups the assessment names the version it was made for, which has
    to be the locked one. On Linux x86-64 the shared libraries that a wheel
    bundles (the directory NAME.libs) have to be the ones the assessment lists.

Fonts
    Every file under assets/fonts is a font that scripts/dependencies.py
    lists or one of the license texts.

Generated documents
    docs/dependencies.md and the THIRD_PARTY_NOTICES.md of each package
    (packages/<name>/) have to be what
    scripts/dependencies.py writes from the current state. They are generated
    and checked on Linux x86-64 with all packages installed
    (uv sync --locked --extra postgres, npm ci in web/).

Usage:
    check_licenses.py [--root DIR]

Exit codes: 0 = everything allowed and current, 1 = findings.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import platform
import re
import sys
import tomllib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from packaging.licenses import InvalidLicenseExpression, canonicalize_license_expression

ROOT = Path(__file__).resolve().parents[1]
EXCEPTIONS_FILE = "scripts/license_exceptions.json"
BINARY_FILE = "scripts/binary_packages.toml"

# The licenses a dependency may have, by SPDX identifier, grouped by the reason why they are
# compatible with AGPL-3.0-or-later. The list is the smallest one that covers the dependencies:
# a license goes on it when a dependency needs it, with its reason.
FAMILIES: tuple[tuple[str, tuple[str, ...], str], ...] = (
    (
        "Permissive licenses",
        (
            "0BSD",
            "BSD-2-Clause",
            "BSD-3-Clause",
            "ISC",
            "MIT",
            "MIT-0",
            "MIT-CMU",
            "PSF-2.0",
            "Zlib",
        ),
        "They allow use, change, and distribution under other terms, as long as the copyright "
        "notice and the license text are kept (0BSD and MIT-0 do not even ask for that). None of "
        "them has a condition that the AGPL forbids to add, so code under them can be part of a "
        "work under AGPL-3.0-or-later. The Free Software Foundation lists the Expat (MIT), "
        "modified BSD, FreeBSD, ISC, zlib, and Python licenses as compatible with the GPL. "
        "MIT-CMU is the license of Pillow, an MIT variant with a clause against the use of the "
        "authors' names in advertising, as the modified BSD license has it.",
    ),
    (
        "Apache License 2.0",
        ("Apache-2.0",),
        "A permissive license with a patent grant and a patent termination clause. It is "
        "compatible with version 3 of the GPL and of the AGPL (not with GPL version 2 alone), "
        "which the Free Software Foundation and the Apache Software Foundation both state. "
        "Notices of a NOTICE file have to be kept.",
    ),
    (
        "Mozilla Public License 2.0",
        ("MPL-2.0",),
        "A copyleft per file: changes to the covered files stay under the MPL. Section 3.3 "
        "allows to combine and distribute covered code with code under the GPL and AGPL (the "
        "secondary licenses), unless a file is marked as incompatible with secondary licenses; "
        "no dependency carries that mark. Only development tools use it.",
    ),
    (
        "GNU licenses",
        ("GPL-2.0-or-later", "LGPL-3.0-only"),
        "The LGPL 3.0 is the GPL 3.0 with additional permissions; a work under the AGPL may use "
        "and be combined with a library under it, and section 13 of the GPL 3.0 and of the AGPL "
        "3.0 allows to combine works under the two licenses. The library concerned (the "
        "PostgreSQL driver psycopg) is a separate package that pip installs unchanged and that "
        "anyone can replace. Code under GPL 2.0 or later can be used under the terms of GPL 3.0; "
        "only a development tool uses it.",
    ),
    (
        "Public domain dedication",
        ("CC0-1.0",),
        "CC0 waives all copyright as far as the law allows and otherwise grants an unconditional "
        "license; the Free Software Foundation lists it as compatible with the GPL. It grants no "
        "patent license. Only parts of a development tool (NumPy) use it.",
    ),
    (
        "Font license",
        ("OFL-1.1",),
        "The SIL Open Font License covers the fonts that ManyPens ships. A font is not linked "
        "into the program: it is a separate file, distributed together with the software "
        "(which condition 2 of the license allows explicitly) and kept under the OFL with its "
        "copyright notice and license text. The license of the software does not extend to it, "
        "and the OFL does not extend to the software or to documents made with the font.",
    ),
)
ALLOWED: frozenset[str] = frozenset(spdx for _, licenses, _ in FAMILIES for spdx in licenses)
# The exceptions allowed after WITH (additional permissions on top of an allowed license). No
# dependency needs one today.
ALLOWED_EXCEPTIONS: frozenset[str] = frozenset()

# License classifiers of Python packages and the license they stand for: the common classifiers
# that name exactly one license with an SPDX identifier. A known classifier only names the
# license; whether that license is allowed is decided by the list above. Any other license
# classifier (one that names no license, like "Other/Proprietary License" or "Public Domain", a
# license without an SPDX identifier, or a rare one that is not listed here) leaves the license of
# its package unsettled, so that it needs a declared license with a reason.
_OSI = "License :: OSI Approved :: "
CLASSIFIERS: dict[str, str] = {
    _OSI + "MIT License": "MIT",
    _OSI + "MIT No Attribution License (MIT-0)": "MIT-0",
    _OSI + "CMU License (MIT-CMU)": "MIT-CMU",
    _OSI + "Zero-Clause BSD (0BSD)": "0BSD",
    _OSI + "ISC License (ISCL)": "ISC",
    _OSI + "zlib/libpng License": "Zlib",
    _OSI + "Apache Software License": "Apache-2.0",
    _OSI + "Python Software Foundation License": "PSF-2.0",
    _OSI + "The Unlicense (Unlicense)": "Unlicense",
    _OSI + "Boost Software License 1.0 (BSL-1.0)": "BSL-1.0",
    _OSI + "Blue Oak Model License (BlueOak-1.0.0)": "BlueOak-1.0.0",
    _OSI + "Universal Permissive License (UPL)": "UPL-1.0",
    _OSI + "Historical Permission Notice and Disclaimer (HPND)": "HPND",
    _OSI + "PostgreSQL License": "PostgreSQL",
    _OSI + "SIL Open Font License 1.1 (OFL-1.1)": "OFL-1.1",
    _OSI + "Mozilla Public License 1.1 (MPL 1.1)": "MPL-1.1",
    _OSI + "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
    _OSI + "Eclipse Public License 1.0 (EPL-1.0)": "EPL-1.0",
    _OSI + "Eclipse Public License 2.0 (EPL-2.0)": "EPL-2.0",
    _OSI + "European Union Public Licence 1.2 (EUPL 1.2)": "EUPL-1.2",
    _OSI + "Common Development and Distribution License 1.0 (CDDL-1.0)": "CDDL-1.0",
    _OSI + "GNU General Public License v2 (GPLv2)": "GPL-2.0-only",
    _OSI + "GNU General Public License v2 or later (GPLv2+)": "GPL-2.0-or-later",
    _OSI + "GNU General Public License v3 (GPLv3)": "GPL-3.0-only",
    _OSI + "GNU General Public License v3 or later (GPLv3+)": "GPL-3.0-or-later",
    _OSI + "GNU Lesser General Public License v2 (LGPLv2)": "LGPL-2.0-only",
    _OSI + "GNU Lesser General Public License v2 or later (LGPLv2+)": "LGPL-2.0-or-later",
    _OSI + "GNU Lesser General Public License v3 (LGPLv3)": "LGPL-3.0-only",
    _OSI + "GNU Lesser General Public License v3 or later (LGPLv3+)": "LGPL-3.0-or-later",
    _OSI + "GNU Affero General Public License v3": "AGPL-3.0-only",
    _OSI + "GNU Affero General Public License v3 or later (AGPLv3+)": "AGPL-3.0-or-later",
    "License :: CC0 1.0 Universal (CC0 1.0) Public Domain Dedication": "CC0-1.0",
}
# Classifiers that name a family of licenses: they settle nothing alone, and agree with a stated
# expression that names a license of the family
VAGUE_CLASSIFIERS: dict[str, frozenset[str]] = {
    _OSI + "BSD License": frozenset({"BSD-2-Clause", "BSD-3-Clause"}),
    _OSI + "GNU General Public License (GPL)": frozenset(
        {"GPL-2.0-only", "GPL-2.0-or-later", "GPL-3.0-only", "GPL-3.0-or-later"}
    ),
    _OSI + "GNU Library or Lesser General Public License (LGPL)": frozenset(
        {
            "LGPL-2.0-only",
            "LGPL-2.0-or-later",
            "LGPL-2.1-only",
            "LGPL-2.1-or-later",
            "LGPL-3.0-only",
            "LGPL-3.0-or-later",
        }
    ),
}
# Classifiers that say nothing about which license it is
NEUTRAL_CLASSIFIERS = frozenset({"License :: OSI Approved", "License :: DFSG approved"})

# The packages of ManyPens: the suite, which installs the others, and the parts of the web interface
# with the package that carries each, its sources, and whether it is the bundle of a tool (which
# takes the shared packages from the shell)
SUITE = "manypens"
PARTS: tuple[tuple[str, str, bool], ...] = (
    ("manypens-core", "web/src", False),
    ("manypens-draw", "web/draw", True),
    ("manypens-projects", "web/projects", True),
)
SHARED_MODULES_FILE = "web/src/shared-modules.ts"

# Groups: what the package is part of
RUNTIME = "runtime"  # installed by `pip install manypens`
POSTGRES = "postgres"  # installed in addition by `pip install "manypens[postgres]"`
BUNDLE = "bundle"  # browser package in the bundled web interface
DEV = "dev"  # development and tests only
STRICT_GROUPS = frozenset({RUNTIME, POSTGRES, BUNDLE})


# --- License expressions --------------------------------------------------------------------


_TOKEN = re.compile(r"\s*(\(|\)|[A-Za-z0-9.+-]+)")
_OPERATORS = frozenset({"AND", "OR", "WITH"})


def tokens(expression: str) -> list[str] | None:
    """The tokens of an SPDX license expression, or None if it is not one."""
    found: list[str] = []
    position = 0
    text = expression.strip()
    while position < len(text):
        match = _TOKEN.match(text, position)
        if match is None:
            return None
        found.append(match.group(1))
        position = match.end()
    return found or None


def violations(
    expression: str | None,
    allowed: frozenset[str] = ALLOWED,
    exceptions: frozenset[str] = ALLOWED_EXCEPTIONS,
) -> list[str]:
    """Why a license expression is not allowed; empty if it is.

    The expression is an SPDX license expression: `A OR B` is a choice, so one allowed side is
    enough; `A AND B` means both apply, so both have to be allowed; `A WITH E` is allowed when A
    and the exception E are; parentheses group; AND binds stronger than OR. `A+` stands for
    `A-or-later`, which has to be on the list itself (`MIT+` is not allowed). Identifiers are
    compared without regard to case; operators are upper case only, as package metadata has to
    write them (`MIT or Apache-2.0` is not an expression here). Anything else (no license, free
    text, an unknown identifier) is not allowed.
    """
    if expression is None or not expression.strip():
        return ["no license"]
    parts = tokens(expression)
    if parts is None:
        return [f"not an SPDX license expression: {expression!r}"]
    by_lower = {spdx.lower(): spdx for spdx in allowed}
    exceptions_lower = {name.lower() for name in exceptions}
    position = 0

    class Malformed(ValueError):
        pass

    def peek() -> str | None:
        return parts[position] if position < len(parts) else None

    def take() -> str:
        nonlocal position
        if position >= len(parts):
            raise Malformed("it ends too early")
        position += 1
        return parts[position - 1]

    def known(identifier: str) -> bool:
        lower = identifier.lower()
        if lower.endswith("+"):
            return lower[:-1] + "-or-later" in by_lower
        return lower in by_lower

    def simple() -> list[str]:
        token = take()
        if token == "(":
            inner = either()
            if take() != ")":
                raise Malformed("a parenthesis is not closed")
            return inner
        if token == ")" or token in _OPERATORS:
            raise Malformed(f"unexpected {token!r}")
        problems = [] if known(token) else [f"{token} is not on the list of allowed licenses"]
        if peek() == "WITH":
            take()
            exception = take()
            if exception in ("(", ")") or exception in _OPERATORS:
                raise Malformed("WITH without an exception")
            if exception.lower() not in exceptions_lower:
                problems.append(f"the exception {exception} is not on the list")
        return problems

    def both() -> list[str]:
        problems = simple()
        while peek() == "AND":
            take()
            problems += simple()
        return problems

    def either() -> list[str]:
        choices = [both()]
        while peek() == "OR":
            take()
            choices.append(both())
        if any(not problems for problems in choices):
            return []
        return [problem for problems in choices for problem in problems]

    try:
        problems = either()
        if position != len(parts):
            raise Malformed(f"unexpected {parts[position]!r}")
    except Malformed as error:
        return [f"not an SPDX license expression ({error}): {expression!r}"]
    return list(dict.fromkeys(problems))


def well_formed(expression: str) -> bool:
    """Whether a text is an SPDX license expression at all (whatever licenses it names)."""
    if "\n" in expression or len(expression) > 200:
        return False
    return not any(
        problem.startswith("not an SPDX license expression") for problem in violations(expression)
    )


def unknown_word(text: str) -> bool:
    """Whether a text is a single word that is not an SPDX license identifier, as old metadata
    write in the License field (UNKNOWN, PSF, Apache, BSD). Such a word is free text, not an
    expression: it neither settles the license nor contradicts a classifier. The identifiers are
    those of the SPDX license list that the package `packaging` carries."""
    parts = tokens(text)
    if parts is None or len(parts) != 1:
        return False
    try:
        canonicalize_license_expression(parts[0])
    except InvalidLicenseExpression:
        return True
    return False


# --- Packages ---------------------------------------------------------------------------------


@dataclass
class Package:
    ecosystem: str  # "python" or "npm"
    name: str
    version: str
    group: str
    license: str | None = None
    source: str = ""  # where the license comes from
    # Why the license is not settled; a declared license settles it
    problems: list[str] = field(default_factory=list)
    # What a declared license cannot settle (the installed package is not the locked one)
    errors: list[str] = field(default_factory=list)
    condition: str = ""  # the environments the package is installed in, if not in all
    installed: bool = True
    license_files: list[Path] = field(default_factory=list)
    wheels: list[str] = field(default_factory=list)  # file names of the wheels in the lock file
    directory: Path | None = None  # where the installed package is
    # The packages of ManyPens that install it (Python) or bundle it (browser), by their names
    packages: tuple[str, ...] = ()

    @property
    def strict(self) -> bool:
        return self.group in STRICT_GROUPS

    @property
    def label(self) -> str:
        return f"{self.ecosystem} package {self.name} {self.version} ({self.group})"


@dataclass
class Installed:
    """What the check needs of an installed Python package."""

    version: str
    metadata: Mapping[str, list[str]]  # field name -> values
    files: list[Path]  # every file of the package, absolute
    info: Path | None = None  # the directory NAME.dist-info


Finder = Callable[[str], Installed | None]


def normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def installed_package(name: str) -> Installed | None:
    """The installed package of this name in the environment that runs the script."""
    try:
        distribution = importlib.metadata.distribution(name)
    except importlib.metadata.PackageNotFoundError:
        return None
    metadata: dict[str, list[str]] = {}
    for key in ("License-Expression", "License", "Classifier", "License-File"):
        metadata[key] = [str(value) for value in distribution.metadata.get_all(key) or []]
    files = [Path(str(distribution.locate_file(file))) for file in distribution.files or []]
    info = next((file.parent for file in files if file.name == "METADATA"), None)
    return Installed(distribution.version, metadata, files, info)


def metadata_license(
    metadata: Mapping[str, list[str]], strict: bool
) -> tuple[str | None, str, str]:
    """(license, source, problem) from the metadata of a Python package.

    The license is None when the metadata does not settle it; the problem says why. Every
    statement of the metadata is looked at: the fields License-Expression and License and every
    license classifier. A classifier that is not known here, or one that does not agree with the
    stated expression, leaves the license unsettled, also when another statement is clear.
    """
    classifiers = [
        value
        for value in metadata.get("Classifier", [])
        if value.startswith("License ::") and value not in NEUTRAL_CLASSIFIERS
    ]
    unknown = [c for c in classifiers if c not in CLASSIFIERS and c not in VAGUE_CLASSIFIERS]
    if unknown:
        return None, "", f"the license classifier {unknown[0]!r} names no license known here"
    definite = sorted({CLASSIFIERS[value] for value in classifiers if value in CLASSIFIERS})
    vague = [VAGUE_CLASSIFIERS[value] for value in classifiers if value in VAGUE_CLASSIFIERS]

    def contradiction(stated: str) -> str:
        """Why the classifiers do not agree with a stated expression; empty if they do."""
        named = {token.lower() for token in tokens(stated) or []}
        missing = [spdx for spdx in definite if spdx.lower() not in named]
        missing += [
            " or ".join(sorted(family))
            for family in vague
            if not any(spdx.lower() in named for spdx in family)
        ]
        if missing:
            return f"{stated!r} is stated, but a license classifier says {missing[0]}"
        return ""

    expression = [value.strip() for value in metadata.get("License-Expression", []) if value]
    if expression:
        problem = contradiction(expression[0])
        return (None, "", problem) if problem else (expression[0], "License-Expression", "")
    text = [value.strip() for value in metadata.get("License", []) if value.strip()]
    if text and well_formed(text[0]) and not unknown_word(text[0]):
        problem = contradiction(text[0])
        return (None, "", problem) if problem else (text[0], "License field", "")
    if vague:
        return None, "", "the license classifier names a family of licenses, not one license"
    if len(definite) == 1:
        return definite[0], "license classifier", ""
    if definite:
        if strict:
            return None, "", "several license classifiers: " + ", ".join(definite)
        return " OR ".join(definite), "license classifiers (a choice)", ""
    if text:
        return None, "", "the License field is not an SPDX license expression"
    return None, "", "the metadata names no license"


_LICENSE_FILE = re.compile(r"^(LICEN[CS]E|COPYING|NOTICE|AUTHORS)", re.IGNORECASE)


def license_files(found: Installed) -> list[Path]:
    """The license files of an installed Python package: the ones its metadata names
    (License-File), otherwise the files of its metadata directory that are named like one."""
    if found.info is None:
        return []
    named = found.metadata.get("License-File", [])
    files = []
    for name in named:
        candidates = [found.info / "licenses" / name, found.info / name]
        files += [path for path in candidates if path.is_file()][:1]
    if not files:
        files = [
            path
            for path in found.files
            if path.parent == found.info and _LICENSE_FILE.match(path.name) and path.is_file()
        ]
    return sorted(files, key=lambda path: path.as_posix())


def _edges(package: Mapping[str, Any], extras: Iterable[str]) -> list[Mapping[str, Any]]:
    edges = list(package.get("dependencies", []))
    for extra in extras:
        edges += package.get("optional-dependencies", {}).get(extra, [])
    return edges


def _reach(
    packages: Mapping[str, Mapping[str, Any]],
    start: Sequence[Mapping[str, Any]],
    stop: frozenset[str] = frozenset(),
) -> dict[str, list[str | None]]:
    """The packages reached from the edges `start`, each with the marker of every edge that
    leads to it (None for an edge without one). The packages in `stop` are neither reached nor
    passed through."""
    markers: dict[str, list[str | None]] = {}
    seen: set[tuple[str, tuple[str, ...]]] = set()
    todo = list(start)
    while todo:
        edge = todo.pop()
        name = edge["name"]
        if name in stop:
            continue
        extras = tuple(sorted(edge.get("extra", [])))
        markers.setdefault(name, []).append(edge.get("marker"))
        if (name, extras) in seen:
            continue
        seen.add((name, extras))
        todo += _edges(packages[name], extras)
    return markers


def _condition(markers: list[str | None]) -> str:
    """The condition a package is installed under, if every edge to it has one."""
    if any(marker is None for marker in markers):
        return ""
    return " or ".join(sorted({marker for marker in markers if marker}))


def _with_extras(package: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The dependencies of a package together with those of all its extras."""
    return [*package.get("dependencies", []), *_extras(package)]


def _extras(package: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [edge for edges in package.get("optional-dependencies", {}).values() for edge in edges]


def python_packages(root: Path, find: Finder | None = None) -> list[Package]:
    """Every package of uv.lock with its group and its license, without the packages of the
    workspace (ManyPens itself)."""
    find = find or installed_package
    lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    packages = {package["name"]: package for package in lock["package"]}
    members = frozenset(
        p["name"] for p in lock["package"] if "virtual" in p["source"] or "editable" in p["source"]
    )
    suite = packages[SUITE]
    runtime = _reach(packages, suite.get("dependencies", []))
    with_extras = _reach(packages, _with_extras(suite))
    dev_edges = [
        edge
        for member in members
        for edges in packages[member].get("dev-dependencies", {}).values()
        for edge in edges
    ]
    dev = _reach(packages, dev_edges)
    # What each package of ManyPens installs itself: its dependencies with every extra, without
    # what comes through another package of the workspace
    installs = {
        member: _reach(packages, _with_extras(packages[member]), members) for member in members
    }
    result = []
    for name in sorted(packages):
        if name in members:
            continue
        if name in runtime:
            group, condition = RUNTIME, _condition(runtime[name])
        elif name in with_extras:
            group, condition = POSTGRES, _condition(with_extras[name])
        else:
            # Whatever nothing leads to counts as a development package as well
            group, condition = DEV, _condition(dev.get(name, [None]))
        package = Package("python", name, packages[name]["version"], group, condition=condition)
        package.packages = tuple(sorted(m for m in members if name in installs[m]))
        package.wheels = [w["url"].rsplit("/", 1)[-1] for w in packages[name].get("wheels", [])]
        found = find(name)
        if found is None:
            package.installed = False
            package.problems.append("it is not installed here, so its metadata cannot be read")
        elif found.version != package.version:
            package.installed = False
            package.errors.append(
                f"version {found.version} is installed instead (run uv sync --locked)"
            )
        else:
            package.license, package.source, problem = metadata_license(
                found.metadata, package.strict
            )
            if problem:
                package.problems.append(problem)
            package.license_files = license_files(found)
            package.directory = found.info.parent if found.info else None
        result.append(package)
    return result


def _npm_license(entry: Mapping[str, Any]) -> str | None:
    value = entry.get("license")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


_IMPORT = re.compile(r"""(?:\bfrom|\bimport)\s*\(?\s*["']([^"'./][^"']*)["']""")
_SHARED_PACKAGES = re.compile(r"SHARED_PACKAGES\s*=\s*\[([^\]]*)\]")


def _npm_name(module: str) -> str:
    """The package of an imported module: @scope/name or name."""
    parts = module.split("/")
    return "/".join(parts[:2]) if module.startswith("@") else parts[0]


def part_imports(root: Path, sources: str) -> set[str]:
    """The packages the sources of a part of the web interface import, outside the tests."""
    found: set[str] = set()
    for path in sorted((root / sources).rglob("*")):
        if path.suffix not in (".ts", ".tsx") or ".test." in path.name:
            continue
        found |= {_npm_name(m) for m in _IMPORT.findall(path.read_text(encoding="utf-8"))}
    return found


def shared_packages(root: Path) -> set[str]:
    """The packages the shell provides to the tools (SHARED_PACKAGES of shared-modules.ts)."""
    match = _SHARED_PACKAGES.search((root / SHARED_MODULES_FILE).read_text(encoding="utf-8"))
    if match is None:
        raise ValueError(f"{SHARED_MODULES_FILE}: SHARED_PACKAGES not found")
    return set(re.findall(r"[\"']([^\"']+)[\"']", match.group(1)))


def bundled_by(root: Path, lock: Mapping[str, Any]) -> dict[str, set[str]]:
    """For every package of ManyPens with a part of the web interface, the browser packages its
    bundle holds: those its sources import, with what they need (the dependencies in
    package-lock.json), and for the bundle of a tool without the packages the shell provides."""
    entries: dict[str, Mapping[str, Any]] = {
        path.rsplit("node_modules/", 1)[-1]: entry
        for path, entry in lock.get("packages", {}).items()
        if path and not entry.get("link")
    }
    shared = shared_packages(root)
    result: dict[str, set[str]] = {}
    for package, sources, tool in PARTS:
        stop = shared if tool else set()
        todo = [name for name in part_imports(root, sources) if name in entries]
        bundled: set[str] = set()
        while todo:
            name = todo.pop()
            if name in bundled or name in stop:
                continue
            bundled.add(name)
            todo += [n for n in entries[name].get("dependencies", {}) if n in entries]
        result[package] = bundled
    return result


def npm_packages(root: Path) -> list[Package]:
    """Every package of web/package-lock.json with its group and its license."""
    lock = json.loads((root / "web" / "package-lock.json").read_text(encoding="utf-8"))
    parts = bundled_by(root, lock)
    result = []
    for path, entry in sorted(lock.get("packages", {}).items()):
        if not path or entry.get("link"):
            continue  # the project itself
        name = path.rsplit("node_modules/", 1)[-1]
        group = DEV if entry.get("dev") or entry.get("devOptional") else BUNDLE
        package = Package("npm", name, str(entry.get("version", "")), group)
        if group == BUNDLE:
            package.packages = tuple(sorted(p for p, names in parts.items() if name in names))
            if not package.packages:
                package.errors.append(
                    "no part of the web interface bundles it: no source of a part imports it "
                    "or a package it needs (scripts/check_licenses.py, PARTS)"
                )
        package.license = _npm_license(entry)
        package.source = "package-lock.json"
        if package.license is None:
            package.problems.append("package-lock.json names no license")
        directory = root / "web" / path
        manifest = directory / "package.json"
        package.installed = manifest.is_file()
        if package.strict and not package.installed:
            package.errors.append("it is not installed (run npm ci in web/)")
        if package.installed:
            package.directory = directory
            data = json.loads(manifest.read_text(encoding="utf-8"))
            differs = data.get("version") != package.version or (
                package.license is not None and _npm_license(data) != package.license
            )
            if package.strict and differs:
                package.errors.append(
                    f"the installed package is version {data.get('version')} under "
                    f"{data.get('license')!r}, package-lock.json says otherwise"
                )
            package.license_files = sorted(
                path
                for path in directory.iterdir()
                if path.is_file() and _LICENSE_FILE.match(path.name)
            )
        result.append(package)
    return result


# --- Declared licenses ------------------------------------------------------------------------


@dataclass(frozen=True)
class Declared:
    ecosystem: str
    name: str
    license: str
    reason: str


def load_declared(path: Path) -> tuple[list[Declared], list[str]]:
    """The declared licenses of the exceptions file and what is wrong with the file."""
    if not path.is_file():
        return [], []
    where = path.name
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        return [], [f"{where}: not valid JSON ({error})"]
    if not isinstance(entries, list):
        return [], [f"{where}: a list of entries is expected"]
    declared: list[Declared] = []
    problems: list[str] = []
    for number, entry in enumerate(entries, start=1):
        at = f"{where}, entry {number}"
        if not isinstance(entry, dict) or set(entry) != {"ecosystem", "name", "license", "reason"}:
            problems.append(f"{at}: the keys ecosystem, name, license, and reason are expected")
            continue
        values = {
            key: value.strip() if isinstance(value, str) else "" for key, value in entry.items()
        }
        at = f"{where}, entry {number} ({values['name'] or 'no name'})"
        if values["ecosystem"] not in ("python", "npm"):
            problems.append(f"{at}: the ecosystem is python or npm")
            continue
        if not values["name"] or not values["license"]:
            problems.append(f"{at}: name and license are needed")
            continue
        if len(values["reason"]) < 20:
            problems.append(f"{at}: an exception needs a reason (a sentence that says why)")
            continue
        key = (values["ecosystem"], normalized(values["name"]))
        if any((d.ecosystem, normalized(d.name)) == key for d in declared):
            problems.append(f"{at}: declared twice")
            continue
        declared.append(Declared(**values))
    return declared, problems


def apply_declared(packages: list[Package], declared: list[Declared], where: str) -> list[str]:
    """Give the packages without a settled license their declared one. Returns what is wrong with
    the declarations: one for a package that does not exist, or that needs none."""
    problems = []
    by_key = {(p.ecosystem, normalized(p.name)): p for p in packages}
    for entry in declared:
        package = by_key.get((entry.ecosystem, normalized(entry.name)))
        if package is None:
            problems.append(
                f"{where}: {entry.ecosystem} package {entry.name} is in no lock file; "
                "remove the outdated exception"
            )
        elif package.license is not None and not package.problems:
            problems.append(
                f"{where}: {package.label} needs no exception, its license is settled "
                f"({package.license}, from the {package.source}); remove the exception"
            )
        else:
            package.license = entry.license
            package.source = f"declared in {where}"
            package.problems = []
    return problems


def license_problems(packages: list[Package]) -> list[str]:
    """One line for every package whose license is unsettled or not allowed."""
    problems = []
    for package in packages:
        problems += [f"{package.label}: {error}" for error in package.errors]
        if package.errors:
            continue
        if package.problems:
            reasons = "; ".join(package.problems)
            problems.append(
                f"{package.label}: the license is not settled: {reasons}. If the license is "
                f"known, declare it with a reason in {EXCEPTIONS_FILE}."
            )
            continue
        for violation in violations(package.license):
            problems.append(f"{package.label}: license {package.license!r}: {violation}")
    return problems


# --- Packages with compiled parts -------------------------------------------------------------


@dataclass(frozen=True)
class Assessment:
    name: str
    examined: str  # the version the assessment was made for
    contains: str  # what the wheels carry
    assessment: str
    libraries: tuple[str, ...]  # shared libraries bundled on Linux x86-64 (NAME.libs)
    bundled: tuple[tuple[str, str, str], ...]  # (component, license, how it is part of the wheel)


def load_assessments(path: Path) -> tuple[list[Assessment], list[str]]:
    if not path.is_file():
        return [], [f"{path.name} is missing"]
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assessments: list[Assessment] = []
    problems: list[str] = []
    for entry in data.get("package", []):
        name = str(entry.get("name", ""))
        texts = {
            key: str(entry.get(key, "")).strip() for key in ("examined", "contains", "assessment")
        }
        if not name or not all(texts.values()):
            problems.append(
                f"{path.name}: package {name or '(no name)'}: name, examined, contains, and "
                "assessment are needed"
            )
            continue
        if any(a.name == name for a in assessments):
            problems.append(f"{path.name}: package {name} is assessed twice")
            continue
        bundled = tuple(
            (str(b.get("component", "")), str(b.get("license", "")), str(b.get("how", "")))
            for b in entry.get("bundled", [])
        )
        if any(not component or not spdx for component, spdx, _ in bundled):
            problems.append(
                f"{path.name}: package {name}: a bundled part needs component and license"
            )
        libraries = tuple(sorted(str(library) for library in entry.get("libraries", [])))
        assessments.append(Assessment(name, **texts, libraries=libraries, bundled=bundled))
    return assessments, problems


_WHEEL = re.compile(r"-(?P<python>[^-]+)-(?P<abi>[^-]+)-(?P<platform>[^-]+)\.whl$")


def is_binary(package: Package) -> bool:
    """Whether the package can carry compiled parts: the lock file has a platform-specific wheel
    of it, or no wheel at all. A package without a wheel is installed from its source
    distribution, and building that can compile code, so it needs an assessment as well."""
    if package.ecosystem != "python":
        return False
    if not package.wheels:
        return True
    platforms = [m.group("platform") for w in package.wheels if (m := _WHEEL.search(w))]
    return any(tag != "any" for tag in platforms)


def bundled_libraries(package: Package) -> list[str]:
    """The shared libraries an installed wheel bundles next to the package (the directory
    NAME.libs that auditwheel writes), without the hash in their file names."""
    if package.directory is None:
        return []
    directory = package.directory / f"{package.name.replace('-', '_')}.libs"
    if not directory.is_dir():
        return []
    return sorted(re.sub(r"-[0-9a-f]{8}(?=\.so)", "", path.name) for path in directory.iterdir())


def on_linux_x86_64() -> bool:
    return sys.platform == "linux" and platform.machine() in ("x86_64", "AMD64")


def binary_problems(
    packages: list[Package],
    assessments: list[Assessment],
    compare_libraries: bool | None = None,
) -> list[str]:
    """What is wrong between the Python packages with compiled parts and their assessments."""
    if compare_libraries is None:
        compare_libraries = on_linux_x86_64()
    problems = []
    by_name = {normalized(a.name): a for a in assessments}
    python = {normalized(p.name): p for p in packages if p.ecosystem == "python"}
    for name, assessment in by_name.items():
        if name not in python:
            problems.append(
                f"{BINARY_FILE}: {assessment.name} is not in uv.lock; remove the assessment"
            )
        elif not is_binary(python[name]):
            problems.append(
                f"{BINARY_FILE}: {assessment.name} has only wheels without compiled parts in "
                "uv.lock (no platform-specific wheel); remove the assessment"
            )
    for name, package in python.items():
        if not is_binary(package):
            continue
        found = by_name.get(name)
        if found is None:
            if package.wheels:
                problems.append(
                    f"{package.label} has wheels with compiled parts, but no assessment in "
                    f"{BINARY_FILE}: examine what its wheels bundle and add one"
                )
            else:
                problems.append(
                    f"{package.label} has no wheel in uv.lock, only a source distribution, which "
                    f"can compile code when it is installed, but no assessment in {BINARY_FILE}: "
                    "examine what a build of it compiles and bundles and add one"
                )
            continue
        if package.strict and found.examined != package.version:
            problems.append(
                f"{package.label}: the assessment in {BINARY_FILE} was made for version "
                f"{found.examined}: examine the wheels of the new version and update it"
            )
        if compare_libraries and package.installed:
            libraries = bundled_libraries(package)
            if tuple(libraries) != found.libraries:
                added = sorted(set(libraries) - set(found.libraries))
                gone = sorted(set(found.libraries) - set(libraries))
                problems.append(
                    f"{package.label}: the bundled shared libraries differ from the assessment "
                    f"in {BINARY_FILE} (new: {', '.join(added) or 'none'}; gone: "
                    f"{', '.join(gone) or 'none'})"
                )
    return problems


# --- Everything -------------------------------------------------------------------------------


@dataclass
class State:
    """The dependencies of the repository under `root` and what is wrong with them."""

    root: Path
    packages: list[Package]
    declared: list[Declared]
    assessments: list[Assessment]
    problems: list[str]


def collect(
    root: Path = ROOT, find: Finder | None = None, compare_libraries: bool | None = None
) -> State:
    """The dependencies of the repository under `root`. `find` looks up an installed Python
    package (default: in the environment that runs this); `compare_libraries` says whether the
    bundled shared libraries are compared with the assessments (default: on Linux x86-64)."""
    packages = python_packages(root, find) + npm_packages(root)
    declared, problems = load_declared(root / EXCEPTIONS_FILE)
    problems += apply_declared(packages, declared, EXCEPTIONS_FILE)
    problems += license_problems(packages)
    assessments, more = load_assessments(root / BINARY_FILE)
    problems += more
    problems += binary_problems(packages, assessments, compare_libraries)
    return State(root, packages, declared, assessments, problems)


def check(
    root: Path = ROOT, find: Finder | None = None, compare_libraries: bool | None = None
) -> list[str]:
    """Every finding: licenses, declarations, assessments, fonts, and the generated documents."""
    import dependencies  # here, because it builds on this module

    state = collect(root, find, compare_libraries)
    problems = list(state.problems)
    problems += dependencies.font_problems(root)
    if not problems:
        # The documents can only be compared when the state they are written from is sound
        problems += dependencies.outdated(state)
    return problems


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="License check of every dependency.")
    parser.add_argument(
        "--root",
        type=Path,
        default=ROOT,
        help="the repository to check (default: the one this script is in)",
    )
    args = parser.parse_args(argv)
    root: Path = args.root.resolve()
    problems = check(root)
    for problem in problems:
        print(problem)
    if problems:
        print(f"check_licenses: {len(problems)} finding(s)", file=sys.stderr)
        return 1
    state = collect(root)
    counts = {
        group: sum(1 for package in state.packages if package.group == group)
        for group in (RUNTIME, POSTGRES, BUNDLE, DEV)
    }
    print(
        "check_licenses: every license is allowed and the documents are current "
        f"({counts[RUNTIME]} Python packages at runtime, {counts[POSTGRES]} more with the extra "
        f"postgres, {counts[BUNDLE]} browser packages in the bundle, {counts[DEV]} packages for "
        "development only)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
