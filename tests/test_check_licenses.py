"""Tests for scripts/check_licenses.py and scripts/dependencies.py.

Most tests run on a small repository built in a temporary directory: a lock file of Python
packages, a lock file of browser packages with the installed packages, declared licenses,
assessments of the packages with compiled parts, the fonts, and the generated documents. It
passes the check as it is built; every test then breaks one thing and expects the check to name
it. The licenses in these tests that are not allowed are examples.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import check_licenses
import dependencies
import pytest
from check_licenses import Installed, violations

ROOT = Path(__file__).resolve().parents[1]

# --- License expressions --------------------------------------------------------------------


@pytest.mark.parametrize(
    "expression",
    [
        "MIT",
        "mit",
        "Apache-2.0",
        "MIT OR SSPL-1.0",  # a choice: one allowed license is enough
        "SSPL-1.0 OR MIT",
        "MIT AND Apache-2.0",
        "(MIT OR BUSL-1.1) AND Apache-2.0",
        "MIT OR SSPL-1.0 AND BUSL-1.1",  # AND binds stronger than OR
        "BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0",
        "GPL-2.0+",  # the same as GPL-2.0-or-later
        "((MIT))",
        "mit OR apache-2.0",  # identifiers in any case
    ],
)
def test_allowed_expressions(expression: str) -> None:
    assert violations(expression) == []


@pytest.mark.parametrize(
    "expression",
    [
        "SSPL-1.0",
        "BUSL-1.1",
        "Proprietary",
        "UNLICENSED",
        "UNKNOWN",
        "MIT AND SSPL-1.0",  # both apply, so both have to be allowed
        "SSPL-1.0 AND MIT",
        "SSPL-1.0 OR BUSL-1.1",
        "(MIT OR Apache-2.0) AND BUSL-1.1",
        "SSPL-1.0 OR MIT AND BUSL-1.1",
        "GPL-3.0-only",  # not on the list: no dependency needs it
        "LGPL-3.0+",  # LGPL-3.0-or-later is not on the list, LGPL-3.0-only is
        "MIT+",  # MIT-or-later is not a license on the list
        "mit+",
        "MIT+ OR SSPL-1.0",
        "MIT or Apache-2.0",  # operators are upper case only
        "MIT and Apache-2.0",
        "MIT Or Apache-2.0",
        "SSPL-1.0 or MIT",
        "Apache-2.0 with LLVM-exception",
        "MIT License",  # free text
        "see LICENSE file",
        "MIT OR",
        "OR MIT",
        "MIT AND (Apache-2.0",
        "MIT Apache-2.0",
        "MIT WITH",
        "MIT/Apache-2.0",
        "",
        "   ",
        None,
    ],
)
def test_expressions_that_are_not_allowed(expression: str | None) -> None:
    assert violations(expression) != []


def test_an_exception_after_with_has_to_be_on_its_list() -> None:
    expression = "Apache-2.0 WITH LLVM-exception"
    assert violations(expression) == ["the exception LLVM-exception is not on the list"]
    allowed = frozenset({"LLVM-exception"})
    assert violations(expression, exceptions=allowed) == []
    # The exception does not make a license allowed that is not
    assert violations("SSPL-1.0 WITH LLVM-exception", exceptions=allowed) != []
    assert violations(f"MIT AND {expression}", exceptions=allowed) == []
    assert violations(f"MIT AND {expression}") != []
    assert violations(f"MIT OR {expression}") == []


def test_the_message_names_the_license_that_is_not_allowed() -> None:
    assert violations("MIT AND SSPL-1.0") == ["SSPL-1.0 is not on the list of allowed licenses"]
    assert violations(None) == ["no license"]
    assert "not an SPDX license expression" in violations("MIT License")[0]
    # Deliberately so: `MIT+` is read as MIT-or-later, which is not on the list, and an operator
    # in lower case is not an operator
    assert violations("MIT+") == ["MIT+ is not on the list of allowed licenses"]
    assert "not an SPDX license expression (unexpected 'or')" in violations("MIT or SSPL-1.0")[0]
    assert "not an SPDX license expression (unexpected 'and')" in violations("MIT and MIT")[0]


def test_the_list_holds_no_license_that_no_dependency_needs() -> None:
    """The list of allowed licenses is the smallest one that covers the repository."""
    state = check_licenses.collect(ROOT)
    used = {
        token.lower().removesuffix("+")
        for package in state.packages
        for token in check_licenses.tokens(package.license or "") or []
    }
    used.add("ofl-1.1")  # the fonts
    assert {spdx for spdx in check_licenses.ALLOWED if spdx.lower() not in used} == set()


# --- The license in the metadata of a Python package ----------------------------------------

MIT = "License :: OSI Approved :: MIT License"
APACHE = "License :: OSI Approved :: Apache Software License"
BSD = "License :: OSI Approved :: BSD License"
PROPRIETARY = "License :: Other/Proprietary License"
GPL3 = "License :: OSI Approved :: GNU General Public License v3 (GPLv3)"
GPL = "License :: OSI Approved :: GNU General Public License (GPL)"
LGPL3_PLUS = "License :: OSI Approved :: GNU Lesser General Public License v3 or later (LGPLv3+)"
PSF = "License :: OSI Approved :: Python Software Foundation License"
ZERO_BSD = "License :: OSI Approved :: Zero-Clause BSD (0BSD)"
CC0 = "License :: CC0 1.0 Universal (CC0 1.0) Public Domain Dedication"
PUBLIC_DOMAIN = "License :: Public Domain"


@pytest.mark.parametrize(
    ("metadata", "strict", "expected"),
    [
        ({"License-Expression": ["MIT"]}, True, "MIT"),
        ({"License-Expression": ["BUSL-1.1"]}, True, "BUSL-1.1"),
        (
            {"License-Expression": ["MIT"], "Classifier": [MIT], "License": ["MIT License"]},
            True,
            "MIT",
        ),
        (
            {"License-Expression": ["MIT OR Apache-2.0"], "Classifier": [MIT, APACHE]},
            True,
            "MIT OR Apache-2.0",
        ),
        ({"License-Expression": ["BSD-3-Clause"], "Classifier": [BSD]}, True, "BSD-3-Clause"),
        # Every statement counts: a classifier that does not agree with the expression or with
        # the License field leaves the license unsettled, for any group
        ({"License-Expression": ["BUSL-1.1"], "Classifier": [MIT], "License": ["MIT"]}, True, None),
        ({"License-Expression": ["MIT"], "Classifier": [APACHE]}, True, None),
        ({"License-Expression": ["MIT"], "Classifier": [APACHE]}, False, None),
        ({"License-Expression": ["MIT"], "Classifier": [MIT, APACHE]}, True, None),
        ({"License-Expression": ["MIT"], "Classifier": [BSD]}, True, None),
        ({"License": ["MIT"], "Classifier": [BSD]}, True, None),
        ({"License": ["MIT"], "Classifier": [APACHE]}, True, None),
        # A classifier that is not known here, next to a statement that is clear
        ({"License": ["MIT"], "Classifier": [PROPRIETARY]}, True, None),
        ({"License": ["MIT"], "Classifier": [PROPRIETARY]}, False, None),
        ({"License": ["MIT"], "Classifier": [GPL3]}, True, None),
        ({"License": ["MIT"], "Classifier": [MIT, GPL3]}, True, None),
        ({"License-Expression": ["MIT"], "Classifier": [PROPRIETARY]}, True, None),
        ({"License-Expression": ["MIT"], "Classifier": [GPL3]}, True, None),
        ({"Classifier": [MIT, PROPRIETARY]}, True, None),
        ({"Classifier": [MIT, PROPRIETARY]}, False, None),
        ({"Classifier": [PROPRIETARY]}, True, None),
        ({"Classifier": [PUBLIC_DOMAIN]}, True, None),
        # A known classifier names its license, allowed or not (the list decides that)
        ({"Classifier": [GPL3]}, True, "GPL-3.0-only"),
        ({"Classifier": [MIT, GPL3]}, True, None),
        ({"Classifier": [MIT, GPL3]}, False, "GPL-3.0-only OR MIT"),
        (
            {"License-Expression": ["LGPL-3.0-or-later"], "Classifier": [LGPL3_PLUS]},
            True,
            ("LGPL-3.0-or-later"),
        ),
        ({"License-Expression": ["MIT"], "Classifier": [LGPL3_PLUS]}, True, None),
        ({"Classifier": [ZERO_BSD]}, True, "0BSD"),
        ({"Classifier": [CC0]}, True, "CC0-1.0"),
        ({"Classifier": [GPL]}, True, None),  # which version?
        ({"License": ["GPL-2.0-or-later"], "Classifier": [GPL]}, True, "GPL-2.0-or-later"),
        ({"License": ["MIT"], "Classifier": [GPL]}, True, None),
        # A single word that is no SPDX identifier, as old metadata write it, is free text: it
        # neither settles the license nor contradicts a classifier
        ({"License": ["UNKNOWN"], "Classifier": [MIT]}, True, "MIT"),
        ({"License": ["PSF"], "Classifier": [PSF]}, True, "PSF-2.0"),
        ({"License": ["Apache"], "Classifier": [APACHE]}, True, "Apache-2.0"),
        ({"License": ["BSD"], "Classifier": [BSD]}, True, None),  # two or three clauses?
        ({"License": ["UNKNOWN"]}, True, None),
        ({"License": ["UNKNOWN"], "Classifier": [MIT, APACHE]}, True, None),
        # A single word that is an SPDX identifier is an expression and still counts
        ({"License": ["GPL-3.0-only"], "Classifier": [MIT]}, True, None),
        ({"License": ["SSPL-1.0"], "Classifier": [MIT]}, True, None),
        ({"License": ["mit"], "Classifier": [APACHE]}, True, None),
        ({"Classifier": [MIT]}, True, "MIT"),
        ({"Classifier": [MIT, "License :: OSI Approved"]}, True, "MIT"),
        ({"Classifier": [MIT], "License": ["MIT License"]}, True, "MIT"),
        ({"License": ["BSD-3-Clause"]}, True, "BSD-3-Clause"),
        ({"License": ["BSD-3-Clause"], "Classifier": [BSD]}, True, "BSD-3-Clause"),
        ({"License": ["SSPL-1.0"]}, True, "SSPL-1.0"),
        # Two classifiers: unsettled for a runtime package, a choice for a development package
        ({"Classifier": [MIT, APACHE]}, True, None),
        ({"Classifier": [MIT, APACHE]}, False, "Apache-2.0 OR MIT"),
        # A License field that contradicts the classifier does not count
        ({"Classifier": [MIT, APACHE], "License": ["MIT"]}, True, None),
        ({"Classifier": [BSD]}, True, None),  # two or three clauses?
        ({"Classifier": [BSD]}, False, None),
        ({"License": ["Some terms\nin several lines"]}, True, None),
        ({"License": ["Apache License"]}, True, None),
        ({}, True, None),
        ({}, False, None),
    ],
)
def test_the_license_of_the_metadata(
    metadata: dict[str, list[str]], strict: bool, expected: str | None
) -> None:
    found, source, problem = check_licenses.metadata_license(metadata, strict)
    assert found == expected
    assert bool(problem) == (expected is None)
    assert bool(source) == (expected is not None)


def test_every_known_classifier_names_a_license_by_its_spdx_identifier() -> None:
    from packaging.licenses import canonicalize_license_expression

    known = {**check_licenses.CLASSIFIERS, **check_licenses.VAGUE_CLASSIFIERS}
    for classifier, licenses in known.items():
        assert classifier.startswith("License :: "), classifier
        assert classifier not in check_licenses.NEUTRAL_CLASSIFIERS, classifier
        for spdx in [licenses] if isinstance(licenses, str) else sorted(licenses):
            assert canonicalize_license_expression(spdx) == spdx, (classifier, spdx)


def test_a_single_word_is_an_expression_only_if_it_is_an_spdx_identifier() -> None:
    for word in ("UNKNOWN", "PSF", "Apache", "BSD", "GPL", "Proprietary"):
        assert check_licenses.unknown_word(word), word
    for text in (
        "MIT",
        "mit",
        "GPL-3.0-only",
        "SSPL-1.0",
        "GPL-2.0+",
        "MIT OR UNKNOWN",
        "MIT License",
    ):
        assert not check_licenses.unknown_word(text), text


# --- A small repository -----------------------------------------------------------------------

LOCK = """\
version = 1

[manifest]
members = ["manypens", "manypens-core", "manypens-draw", "manypens-workspace"]

[[package]]
name = "manypens-workspace"
version = "0.1.0"
source = { virtual = "." }
dependencies = [{ name = "manypens" }]

[package.optional-dependencies]
postgres = [{ name = "manypens", extra = ["postgres"] }]

[package.dev-dependencies]
dev = [{ name = "tool" }, { name = "alpha" }]

[[package]]
name = "manypens"
version = "0.1.0"
source = { editable = "packages/suite" }
dependencies = [{ name = "manypens-core" }, { name = "manypens-draw" }]

[package.optional-dependencies]
postgres = [{ name = "manypens-core", extra = ["postgres"] }]

[[package]]
name = "manypens-core"
version = "0.1.0"
source = { editable = "packages/core" }
dependencies = [
    { name = "alpha" },
    { name = "winonly", marker = "sys_platform == 'win32'" },
]

[package.optional-dependencies]
postgres = [{ name = "driver", extra = ["binary"] }]

[[package]]
name = "manypens-draw"
version = "0.1.0"
source = { editable = "packages/draw" }
dependencies = [{ name = "manypens-core" }, { name = "native" }]

[[package]]
name = "alpha"
version = "1.0"
source = { registry = "https://example.org/simple" }
dependencies = [{ name = "beta" }]
wheels = [{ url = "https://example.org/alpha-1.0-py3-none-any.whl" }]

[[package]]
name = "beta"
version = "2.0"
source = { registry = "https://example.org/simple" }
wheels = [{ url = "https://example.org/beta-2.0-py3-none-any.whl" }]

[[package]]
name = "native"
version = "3.0"
source = { registry = "https://example.org/simple" }
wheels = [
    { url = "https://example.org/native-3.0-cp312-abi3-manylinux_2_28_x86_64.whl" },
    { url = "https://example.org/native-3.0-cp312-abi3-win_amd64.whl" },
]

[[package]]
name = "winonly"
version = "4.0"
source = { registry = "https://example.org/simple" }
wheels = [{ url = "https://example.org/winonly-4.0-py3-none-any.whl" }]

[[package]]
name = "driver"
version = "5.0"
source = { registry = "https://example.org/simple" }
wheels = [{ url = "https://example.org/driver-5.0-py3-none-any.whl" }]

[package.optional-dependencies]
binary = [{ name = "driver-binary" }]

[[package]]
name = "driver-binary"
version = "5.0"
source = { registry = "https://example.org/simple" }
wheels = [{ url = "https://example.org/driver_binary-5.0-cp312-cp312-manylinux_2_28_x86_64.whl" }]

[[package]]
name = "tool"
version = "6.0"
source = { registry = "https://example.org/simple" }
wheels = [{ url = "https://example.org/tool-6.0-py3-none-any.whl" }]
"""
PYPROJECT = """\
[project]
name = "manypens-core"
classifiers = [
    "Programming Language :: Python :: 3",
    "Programming Language :: Python :: 3.12",
    "Programming Language :: Python :: 3.13",
]
"""
NPM_LOCK: dict[str, Any] = {
    "name": "app-web",
    "lockfileVersion": 3,
    "packages": {
        "": {"name": "app-web", "license": "AGPL-3.0-or-later"},
        "node_modules/draw": {
            "version": "1.2.3",
            "license": "MIT",
            "dependencies": {"@scope/shapes": "^0.1.0", "react": "^19.0.0"},
        },
        "node_modules/react": {"version": "19.0.0", "license": "MIT"},
        "node_modules/@scope/shapes": {"version": "0.1.0", "license": "ISC"},
        "node_modules/bundler": {"version": "9.0.0", "license": "MIT", "dev": True},
        "node_modules/bundler-win32": {
            "version": "9.0.0",
            "license": "MPL-2.0",
            "dev": True,
            "optional": True,
        },
    },
}
# The sources of the parts of the web interface: the shell imports the shapes and the shared
# package react, the tool imports draw, which needs both; react comes from the shell
WEB_SOURCES = {
    "web/src/main.ts": 'import { shapes } from "@scope/shapes";\nimport React from "react";\n',
    "web/src/main.test.ts": 'import { expect } from "bundler";\n',
    "web/src/shared-modules.ts": 'export const SHARED_PACKAGES = ["react"] as const;\n',
    "web/draw/index.tsx": 'import { draw } from "draw";\nimport "./local";\n',
}
DECLARED = [
    {
        "ecosystem": "python",
        "name": "winonly",
        "license": "BSD-3-Clause",
        "reason": "Only installed on Windows; the license file of its wheel is this license.",
    }
]
ASSESSMENTS = """\
[[package]]
name = "native"
examined = "3.0"
contains = "One extension module."
assessment = "Nothing third-party is bundled."

[[package]]
name = "driver-binary"
examined = "5.0"
contains = "One extension module and a client library."
assessment = "The client library is under a permissive license."
libraries = ["libclient.so.5"]
bundled = [{ component = "libclient 5", license = "MIT", how = "shared library" }]
"""
# What is installed: name -> (version, metadata)
INSTALLED: dict[str, tuple[str, dict[str, list[str]]]] = {
    "alpha": ("1.0", {"License-Expression": ["MIT"]}),
    "beta": ("2.0", {"Classifier": [APACHE]}),
    "native": ("3.0", {"License-Expression": ["MIT OR Apache-2.0"]}),
    "driver": ("5.0", {"License-Expression": ["LGPL-3.0-only"]}),
    "driver-binary": ("5.0", {"License-Expression": ["LGPL-3.0-only"]}),
    "tool": ("6.0", {"Classifier": [MIT, APACHE]}),
}


class Repository:
    """A small repository in a directory, with what is installed for it."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.site = root / "site-packages"
        self.installed = {
            name: (version, dict(meta)) for name, (version, meta) in INSTALLED.items()
        }
        (root / "scripts").mkdir()
        (root / "docs").mkdir()
        (root / "web").mkdir()
        (root / "uv.lock").write_text(LOCK, encoding="utf-8")
        for package in ("core", "draw", "projects", "suite"):
            (root / "packages" / package).mkdir(parents=True)
        (root / dependencies.CLASSIFIERS_FILE).write_text(PYPROJECT, encoding="utf-8")
        for file, source in WEB_SOURCES.items():
            (root / file).parent.mkdir(parents=True, exist_ok=True)
            (root / file).write_text(source, encoding="utf-8")
        self.npm_lock = json.loads(json.dumps(NPM_LOCK))
        self.write_npm_lock()
        for path, entry in NPM_LOCK["packages"].items():
            if path and not entry.get("optional"):
                self.install_npm(path, entry["version"], entry["license"])
        self.write_declared(DECLARED)
        (root / check_licenses.BINARY_FILE).write_text(ASSESSMENTS, encoding="utf-8")
        shutil.copytree(
            ROOT / "assets" / "fonts",
            root / "assets" / "fonts",
            ignore=shutil.ignore_patterns("*.ttf"),
        )
        for file, *_ in dependencies.FONTS:  # the content of a font does not matter here
            (root / "assets" / "fonts" / file).write_bytes(b"")
        for name, (version, _) in self.installed.items():
            self.license_file(name, version).write_text(f"License of {name}\n", encoding="utf-8")
        libraries = self.site / "driver_binary.libs"
        libraries.mkdir()
        (libraries / "libclient-0a1b2c3d.so.5").write_bytes(b"")

    def write_npm_lock(self) -> None:
        text = json.dumps(self.npm_lock, indent=2)
        (self.root / "web" / "package-lock.json").write_text(text, encoding="utf-8")

    def install_npm(self, path: str, version: str, spdx: str | None) -> None:
        directory = self.root / "web" / path
        directory.mkdir(parents=True, exist_ok=True)
        manifest = {
            "name": path.rsplit("node_modules/", 1)[-1],
            "version": version,
            "license": spdx,
        }
        (directory / "package.json").write_text(json.dumps(manifest), encoding="utf-8")
        (directory / "LICENSE").write_text(f"License of {manifest['name']}\n", encoding="utf-8")

    def write_declared(self, entries: Any) -> None:
        text = json.dumps(entries, indent=2)
        (self.root / check_licenses.EXCEPTIONS_FILE).write_text(text, encoding="utf-8")

    def license_file(self, name: str, version: str) -> Path:
        info = self.site / f"{name.replace('-', '_')}-{version}.dist-info"
        (info / "licenses").mkdir(parents=True, exist_ok=True)
        return info / "licenses" / "LICENSE"

    def find(self, name: str) -> Installed | None:
        if name not in self.installed:
            return None
        version, metadata = self.installed[name]
        info = self.site / f"{name.replace('-', '_')}-{version}.dist-info"
        files = sorted(path for path in info.rglob("*") if path.is_file()) if info.is_dir() else []
        metadata = {"License-File": ["LICENSE"], **metadata} if files else metadata
        return Installed(version, metadata, [*files, info / "METADATA"], info)

    def state(self) -> check_licenses.State:
        return check_licenses.collect(self.root, self.find)

    def problems(self) -> list[str]:
        """What the whole check finds, with the bundled libraries compared as on Linux."""
        return check_licenses.check(self.root, self.find, compare_libraries=True)

    def write_documents(self) -> None:
        state = self.state()
        assert state.problems == []
        for name, content in dependencies.documents(state).items():
            (self.root / name).write_text(content, encoding="utf-8")

    def replace(self, file: str, old: str, new: str) -> None:
        path = self.root / file
        text = path.read_text(encoding="utf-8")
        assert old in text, (file, old)
        path.write_text(text.replace(old, new), encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Repository:
    repository = Repository(tmp_path)
    repository.write_documents()
    return repository


def one(problems: list[str], *parts: str) -> None:
    """Exactly one finding, and it contains every part."""
    assert len(problems) == 1, problems
    for part in parts:
        assert part in problems[0], problems[0]


def test_the_small_repository_passes(repo: Repository) -> None:
    assert repo.problems() == []


def test_the_groups_of_the_packages(repo: Repository) -> None:
    groups = {(p.ecosystem, p.name): p.group for p in repo.state().packages}
    assert groups == {
        ("python", "alpha"): "runtime",  # also a development dependency: the runtime counts
        ("python", "beta"): "runtime",  # needed by alpha
        ("python", "native"): "runtime",
        ("python", "winonly"): "runtime",
        ("python", "driver"): "postgres",
        ("python", "driver-binary"): "postgres",  # by the extra of the driver
        ("python", "tool"): "dev",
        ("npm", "draw"): "bundle",
        ("npm", "@scope/shapes"): "bundle",
        ("npm", "react"): "bundle",
        ("npm", "bundler"): "dev",
        ("npm", "bundler-win32"): "dev",
    }
    conditions = {p.name: p.condition for p in repo.state().packages if p.condition}
    assert conditions == {"winonly": "sys_platform == 'win32'"}


def test_every_package_that_is_distributed_is_attributed_to_the_packages_of_manypens_it_is_in(
    repo: Repository,
) -> None:
    """A Python package belongs to the package of ManyPens that installs it, not to one that only
    gets it through another (manypens-draw gets alpha through manypens-core). A browser package
    belongs to every bundle that holds it, except that the bundle of a tool takes the shared
    packages from the shell (react). The suite installs everything and holds nothing itself."""
    attributed = {(p.ecosystem, p.name): p.packages for p in repo.state().packages}
    core, draw = ("manypens-core",), ("manypens-draw",)
    assert attributed == {
        ("python", "alpha"): core,
        ("python", "beta"): core,
        ("python", "winonly"): core,
        ("python", "driver"): core,
        ("python", "driver-binary"): core,
        ("python", "native"): draw,
        ("python", "tool"): (),
        ("npm", "@scope/shapes"): ("manypens-core", "manypens-draw"),
        ("npm", "draw"): draw,
        ("npm", "react"): core,
        ("npm", "bundler"): (),
        ("npm", "bundler-win32"): (),
    }


def test_a_browser_package_that_no_part_of_the_web_interface_bundles(repo: Repository) -> None:
    """A package of the bundle that no source imports, directly or through another package, is in
    no bundle: either it is not needed, or a part of the web interface is missing from PARTS."""
    repo.npm_lock["packages"]["node_modules/curves"] = {"version": "2.0.0", "license": "MIT"}
    repo.write_npm_lock()
    repo.install_npm("node_modules/curves", "2.0.0", "MIT")
    one(repo.problems(), "npm package curves 2.0.0 (bundle)", "no part of the web interface")


def test_the_imports_of_a_part_leave_out_tests_relative_modules_and_subpaths(
    repo: Repository,
) -> None:
    (repo.root / "web" / "draw" / "extra.ts").write_text(
        'import x from "@scope/shapes/sub";\nexport { y } from "draw/z";\n'
        'const z = await import("react");\n',
        encoding="utf-8",
    )
    assert check_licenses.part_imports(repo.root, "web/draw") == {"@scope/shapes", "draw", "react"}
    assert check_licenses.part_imports(repo.root, "web/src") == {"@scope/shapes", "react"}
    assert check_licenses.shared_packages(repo.root) == {"react"}


# A license that is not allowed, or none, wherever it comes in


@pytest.mark.parametrize("spdx", ["SSPL-1.0", "BUSL-1.1", "Proprietary"])
def test_a_runtime_package_under_a_license_that_is_not_allowed(repo: Repository, spdx: str) -> None:
    repo.installed["beta"] = ("2.0", {"License-Expression": [spdx]})
    one(repo.problems(), "python package beta 2.0 (runtime)", f"{spdx} is not on the list")


def test_a_package_of_the_extra_under_a_license_that_is_not_allowed(repo: Repository) -> None:
    repo.installed["driver"] = ("5.0", {"License-Expression": ["SSPL-1.0"]})
    one(repo.problems(), "python package driver 5.0 (postgres)", "SSPL-1.0 is not on the list")


def test_a_development_package_under_a_license_that_is_not_allowed(repo: Repository) -> None:
    repo.installed["tool"] = ("6.0", {"License-Expression": ["BUSL-1.1"]})
    one(repo.problems(), "python package tool 6.0 (dev)", "BUSL-1.1 is not on the list")


def test_and_needs_every_license_and_or_needs_one(repo: Repository) -> None:
    repo.installed["alpha"] = ("1.0", {"License-Expression": ["MIT AND SSPL-1.0"]})
    one(repo.problems(), "python package alpha 1.0", "SSPL-1.0 is not on the list")
    repo.installed["alpha"] = ("1.0", {"License-Expression": ["MIT OR SSPL-1.0"]})
    repo.write_documents()  # the license shown in the documents changed
    assert repo.problems() == []


@pytest.mark.parametrize("metadata", [{}, {"License": ["UNKNOWN"]}, {"Classifier": [BSD]}])
def test_a_runtime_package_without_a_license(
    repo: Repository, metadata: dict[str, list[str]]
) -> None:
    repo.installed["alpha"] = ("1.0", metadata)
    problems = repo.problems()
    assert len(problems) == 1, problems
    assert "python package alpha 1.0 (runtime)" in problems[0]
    assert "not settled" in problems[0] or "not on the list" in problems[0]


def test_a_development_package_without_a_license(repo: Repository) -> None:
    repo.installed["tool"] = ("6.0", {})
    one(repo.problems(), "python package tool 6.0 (dev)", "the metadata names no license")


def test_several_classifiers_settle_nothing_for_a_runtime_package(repo: Repository) -> None:
    assert repo.problems() == []  # tool, a development package, has two
    repo.installed["alpha"] = ("1.0", {"Classifier": [MIT, APACHE]})
    one(repo.problems(), "python package alpha 1.0", "several license classifiers")


@pytest.mark.parametrize("package", ["alpha", "driver", "driver-binary", "tool"])
@pytest.mark.parametrize("classifier", [PROPRIETARY, GPL3, APACHE])
def test_a_classifier_that_contradicts_the_stated_license(
    repo: Repository, package: str, classifier: str
) -> None:
    """A clear License field does not hide another statement of the same package."""
    version = repo.installed[package][0]
    for stated in ({"License": ["MIT"]}, {"License-Expression": ["MIT"]}):
        repo.installed[package] = (version, stated | {"Classifier": [classifier]})
        one(repo.problems(), f"python package {package} {version}", "license classifier")


def test_a_contradiction_in_the_metadata_needs_a_declared_license(repo: Repository) -> None:
    repo.installed["alpha"] = ("1.0", {"License": ["MIT"], "Classifier": [PROPRIETARY]})
    one(repo.problems(), "python package alpha 1.0 (runtime)", "Other/Proprietary License")
    reason = "The classifier is a mistake of the package; its license file is the MIT license."
    declared = {"ecosystem": "python", "name": "alpha", "license": "MIT", "reason": reason}
    repo.write_declared([*DECLARED, declared])
    assert repo.state().problems == []


def test_the_packages_of_the_extra_are_checked_as_strictly_as_the_runtime_packages(
    repo: Repository,
) -> None:
    # Several classifiers: a choice for a development package, nothing settled for the extra
    for package in ("driver", "driver-binary"):
        repo.installed[package] = ("5.0", {"Classifier": [MIT, APACHE]})
        one(repo.problems(), f"python package {package} 5.0 (postgres)", "several license")
        repo.installed[package] = ("5.0", {"License-Expression": ["LGPL-3.0-only"]})
    # No license at all, and a package that is not installed
    repo.installed["driver"] = ("5.0", {})
    one(repo.problems(), "python package driver 5.0 (postgres)", "the metadata names no license")
    del repo.installed["driver"]
    one(repo.problems(), "python package driver 5.0 (postgres)", "it is not installed here")


def test_an_update_of_a_package_of_the_extra_needs_a_new_look_at_its_wheels(
    repo: Repository,
) -> None:
    text = (repo.root / "scripts" / "binary_packages.toml").read_text(encoding="utf-8")
    assert 'examined = "5.0"' in text
    (repo.root / "scripts" / "binary_packages.toml").write_text(
        text.replace('examined = "5.0"', 'examined = "4.9"'), encoding="utf-8"
    )
    one(repo.problems(), "driver-binary", "5.0", "4.9")


def test_a_package_that_is_not_installed_needs_a_declared_license(repo: Repository) -> None:
    del repo.installed["beta"]
    one(repo.problems(), "python package beta 2.0", "it is not installed here")


def test_another_installed_version_is_not_taken_for_the_locked_one(repo: Repository) -> None:
    repo.installed["beta"] = ("2.1", {"License-Expression": ["MIT"]})
    one(repo.problems(), "python package beta 2.0", "version 2.1 is installed instead")


def test_a_browser_package_in_the_bundle_under_a_license_that_is_not_allowed(
    repo: Repository,
) -> None:
    repo.npm_lock["packages"]["node_modules/draw"]["license"] = "BUSL-1.1"
    repo.write_npm_lock()
    repo.install_npm("node_modules/draw", "1.2.3", "BUSL-1.1")
    one(repo.problems(), "npm package draw 1.2.3 (bundle)", "BUSL-1.1 is not on the list")


def test_a_browser_package_for_development_under_a_license_that_is_not_allowed(
    repo: Repository,
) -> None:
    repo.npm_lock["packages"]["node_modules/bundler-win32"]["license"] = "SSPL-1.0"
    repo.write_npm_lock()
    one(repo.problems(), "npm package bundler-win32 9.0.0 (dev)", "SSPL-1.0 is not on the list")


@pytest.mark.parametrize("path", ["node_modules/draw", "node_modules/bundler"])
def test_a_browser_package_without_a_license(repo: Repository, path: str) -> None:
    del repo.npm_lock["packages"][path]["license"]
    repo.write_npm_lock()
    problems = repo.problems()
    assert problems, path
    assert "package-lock.json names no license" in problems[0]


def test_the_installed_browser_package_has_to_match_the_lock_file(repo: Repository) -> None:
    repo.install_npm("node_modules/draw", "1.2.3", "SSPL-1.0")
    one(repo.problems(), "npm package draw 1.2.3 (bundle)", "'SSPL-1.0'", "says otherwise")
    repo.install_npm("node_modules/draw", "1.2.4", "MIT")
    one(repo.problems(), "npm package draw 1.2.3 (bundle)", "version 1.2.4")


def test_a_browser_package_of_the_bundle_has_to_be_installed(repo: Repository) -> None:
    shutil.rmtree(repo.root / "web" / "node_modules" / "draw")
    one(repo.problems(), "npm package draw 1.2.3 (bundle)", "npm ci")


# Declared licenses


def test_a_declared_license_settles_what_the_metadata_does_not(repo: Repository) -> None:
    repo.installed["alpha"] = ("1.0", {})
    reason = "The metadata names no license; the license file of the package is the MIT license."
    declared = {"ecosystem": "python", "name": "alpha", "license": "MIT", "reason": reason}
    repo.write_declared([*DECLARED, declared])
    assert repo.state().problems == []
    package = next(p for p in repo.state().packages if p.name == "alpha")
    assert (package.license, package.source) == (
        "MIT",
        "declared in scripts/license_exceptions.json",
    )


def test_a_declared_license_has_to_be_allowed_as_well(repo: Repository) -> None:
    repo.write_declared([DECLARED[0] | {"license": "SSPL-1.0"}])
    one(repo.problems(), "python package winonly 4.0", "SSPL-1.0 is not on the list")


@pytest.mark.parametrize("reason", ["", "   ", "ok", None])
def test_an_exception_without_a_reason(repo: Repository, reason: str | None) -> None:
    repo.write_declared([DECLARED[0] | {"reason": reason}])
    problems = repo.problems()
    assert any("an exception needs a reason" in problem for problem in problems), problems
    # and the package stays without a license
    assert any("python package winonly 4.0" in problem for problem in problems), problems


def test_an_exception_for_a_package_that_is_gone(repo: Repository) -> None:
    gone = DECLARED[0] | {"name": "removed-long-ago"}
    repo.write_declared([*DECLARED, gone])
    one(repo.problems(), "removed-long-ago is in no lock file", "remove the outdated exception")
    # The ecosystem counts: a Python package of that name is not a browser package
    repo.write_declared([*DECLARED, DECLARED[0] | {"ecosystem": "npm"}])
    one(repo.problems(), "npm package winonly is in no lock file")


def test_an_exception_for_a_package_whose_license_is_settled(repo: Repository) -> None:
    """An exception must not replace what the metadata says: a change of the license of the
    package would go unnoticed."""
    entry = DECLARED[0] | {"name": "beta", "license": "MIT"}
    repo.write_declared([*DECLARED, entry])
    one(repo.problems(), "python package beta 2.0", "needs no exception")
    repo.installed["beta"] = ("2.0", {"License-Expression": ["SSPL-1.0"]})
    problems = repo.problems()
    assert any("SSPL-1.0 is not on the list" in problem for problem in problems), problems


@pytest.mark.parametrize(
    "entries",
    [
        {"python": DECLARED[0]},
        [DECLARED[0] | {"comment": "one key too many"}],
        [{key: value for key, value in DECLARED[0].items() if key != "license"}],
        [DECLARED[0] | {"ecosystem": "cargo"}],
        [DECLARED[0] | {"license": ""}],
        [DECLARED[0], DECLARED[0]],
        ["winonly"],
    ],
)
def test_a_malformed_file_of_exceptions(repo: Repository, entries: Any) -> None:
    repo.write_declared(entries)
    assert any("license_exceptions.json" in problem for problem in repo.problems())


def test_a_file_of_exceptions_that_is_not_json(repo: Repository) -> None:
    (repo.root / check_licenses.EXCEPTIONS_FILE).write_text("[{", encoding="utf-8")
    assert any("not valid JSON" in problem for problem in repo.problems())


# Packages with compiled parts


def test_a_new_package_with_compiled_parts_needs_an_assessment(repo: Repository) -> None:
    repo.replace("uv.lock", "beta-2.0-py3-none-any.whl", "beta-2.0-cp312-cp312-win_amd64.whl")
    one(repo.problems(), "python package beta 2.0", "compiled parts", "no assessment")
    # For a development package as well
    repo.replace("uv.lock", "beta-2.0-cp312-cp312-win_amd64.whl", "beta-2.0-py3-none-any.whl")
    repo.replace("uv.lock", "tool-6.0-py3-none-any.whl", "tool-6.0-py3-none-macosx_11_0_arm64.whl")
    one(repo.problems(), "python package tool 6.0 (dev)", "no assessment")


def test_a_package_with_only_a_source_distribution_needs_an_assessment(repo: Repository) -> None:
    # Without a wheel the package is built when it is installed, and that build can compile code
    sdist = 'sdist = { url = "https://example.org/beta-2.0.tar.gz" }'
    repo.replace(
        "uv.lock", 'wheels = [{ url = "https://example.org/beta-2.0-py3-none-any.whl" }]', sdist
    )
    one(
        repo.problems(),
        "python package beta 2.0 (runtime)",
        "only a source distribution",
        "no assessment",
    )
    # An assessment settles it, and the documents say that there is no wheel
    with (repo.root / check_licenses.BINARY_FILE).open("a", encoding="utf-8") as file:
        file.write(
            '\n[[package]]\nname = "beta"\nexamined = "2.0"\ncontains = "Pure Python code."\n'
            'assessment = "A build of it compiles nothing."\n'
        )
    problems = repo.problems()
    assert problems, "the documents are outdated now"
    assert all("not current" in problem or "outdated" in problem for problem in problems), problems
    repo.write_documents()
    assert repo.problems() == []
    document = (repo.root / "docs" / "dependencies.md").read_text(encoding="utf-8")
    assert "### beta 2.0\n" in document
    assert "no wheel, only a source distribution" in document


def test_an_update_of_a_runtime_package_needs_a_new_look_at_its_wheels(repo: Repository) -> None:
    repo.replace("uv.lock", 'name = "native"\nversion = "3.0"', 'name = "native"\nversion = "3.1"')
    repo.installed["native"] = ("3.1", INSTALLED["native"][1])
    repo.license_file("native", "3.1").write_text("License of native\n", encoding="utf-8")
    one(repo.problems(), "python package native 3.1", "was made for version 3.0")


def test_an_assessment_of_a_package_that_is_gone_or_has_no_compiled_parts(repo: Repository) -> None:
    extra = '\n[[package]]\nname = "{}"\nexamined = "1"\ncontains = "x"\nassessment = "y"\n'
    path = repo.root / check_licenses.BINARY_FILE
    path.write_text(ASSESSMENTS + extra.format("removed-long-ago"), encoding="utf-8")
    one(repo.problems(), "removed-long-ago is not in uv.lock")
    path.write_text(ASSESSMENTS + extra.format("alpha"), encoding="utf-8")
    one(repo.problems(), "alpha has only wheels without compiled parts")
    path.write_text(ASSESSMENTS + extra.format("native"), encoding="utf-8")
    one(repo.problems(), "native is assessed twice")


def test_an_incomplete_assessment(repo: Repository) -> None:
    repo.replace(check_licenses.BINARY_FILE, 'assessment = "Nothing third-party is bundled."\n', "")
    problems = repo.problems()
    assert any("assessment are needed" in problem for problem in problems), problems
    assert any("native 3.0" in p and "no assessment" in p for p in problems), problems


def test_the_bundled_libraries_have_to_be_the_assessed_ones(repo: Repository) -> None:
    libraries = repo.site / "driver_binary.libs"
    assert check_licenses.bundled_libraries(
        next(p for p in repo.state().packages if p.name == "driver-binary")
    ) == ["libclient.so.5"]  # without the hash in the file name
    (libraries / "libcrypto-11223344.so.1.1").write_bytes(b"")
    one(repo.problems(), "python package driver-binary 5.0", "new: libcrypto.so.1.1; gone: none")
    (libraries / "libcrypto-11223344.so.1.1").unlink()
    (libraries / "libclient-0a1b2c3d.so.5").rename(libraries / "libclient-0a1b2c3d.so.6")
    one(repo.problems(), "new: libclient.so.6; gone: libclient.so.5")
    # Elsewhere than on Linux x86-64 the wheels differ, so the libraries are not compared
    assert check_licenses.check(repo.root, repo.find, compare_libraries=False) == []


def test_the_repository_has_no_package_with_compiled_parts_without_an_assessment() -> None:
    """Against the lock file alone, so it holds on every platform and Python version."""
    state = check_licenses.collect(ROOT)
    binary = {p.name for p in state.packages if check_licenses.is_binary(p)}
    assert {"pillow", "psycopg-binary", "resvg-py", "pycrdt", "argon2-cffi-bindings"} <= binary
    assert binary == {assessment.name for assessment in state.assessments}
    assert check_licenses.binary_problems(state.packages, state.assessments, False) == []
    document = (ROOT / "docs" / "dependencies.md").read_text(encoding="utf-8")
    for package in state.packages:
        if package.name in binary:
            assert f"\n### {package.name} {package.version}\n" in document, package.name


# Fonts


def test_a_font_that_is_not_listed(repo: Repository) -> None:
    (repo.root / "assets" / "fonts" / "New-Regular.ttf").write_bytes(b"")
    one(repo.problems(), "assets/fonts/New-Regular.ttf is not in the list of fonts")


def test_a_font_or_license_text_that_is_missing(repo: Repository) -> None:
    (repo.root / "assets" / "fonts" / "fallback" / "OFL.txt").unlink()
    one(repo.problems(), "assets/fonts/fallback/OFL.txt is listed", "missing")


def test_a_license_text_of_a_font_that_is_not_the_open_font_license(repo: Repository) -> None:
    (repo.root / "assets" / "fonts" / "OFL.txt").write_text(
        "All rights reserved.\n", encoding="utf-8"
    )
    one(repo.problems(), "assets/fonts/OFL.txt is not the text of the SIL OPEN FONT LICENSE")


def test_the_fonts_of_the_repository_are_listed_with_their_license_texts() -> None:
    assert dependencies.font_problems(ROOT) == []
    fonts = ROOT / "assets" / "fonts"
    assert {file for file, *_ in dependencies.FONTS} == {
        path.relative_to(fonts).as_posix() for path in fonts.rglob("*.ttf")
    }
    for file, _, notice, text, _ in dependencies.FONTS:
        content = (fonts / text).read_text(encoding="utf-8")
        listed, _, own = notice.partition("; the font file itself says: ")
        assert listed.removeprefix("Copyright ").split(",")[0][-20:] in content, (notice, text)
        # The copyright notice in the font file: the listed one, or it is quoted in addition
        names = (fonts / file).read_bytes()
        holder = (own or listed).removeprefix("Copyright ").removeprefix("(c) ")
        holder = holder.removeprefix("2014, ").split(". ")[0]
        assert holder.encode("utf-16-be") in names, (file, holder)
    # The fallback fonts are carried by manypens-draw, which renders PNG images
    assert "Copyright 2022 Google LLC. All Rights Reserved." in (
        ROOT / dependencies.NOTICES["manypens-draw"]
    ).read_text(encoding="utf-8")
    assert "Copyright 2022 Google LLC. All Rights Reserved." not in (
        ROOT / dependencies.NOTICES["manypens-core"]
    ).read_text(encoding="utf-8")


# Ported code


# The SHA-256 checksums of the two texts of V8, taken from the files of V8 13.6 that they quote
# (the comment at the top of src/base/ieee754.cc without its comment marks, and LICENSE.v8 without
# its last line end): a text changed here and carried into the header of the port and into the
# documents stays consistent among them, and only this comparison notices that it is no longer the
# one of the source.
V8_NOTICE_SHA256 = "7f33494a0e02ec850a6052f30af972bcdf548923a546514b0c78c8b685d33e89"
V8_LICENSE_SHA256 = "d94b380e51facbf323d9311a0ddde3b1327610ee8ec21a050288123246f9b1ca"


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_the_texts_of_v8_are_those_of_its_files() -> None:
    assert sha256(dependencies.V8_NOTICE) == V8_NOTICE_SHA256
    assert sha256(dependencies.V8_LICENSE) == V8_LICENSE_SHA256


def test_the_ported_code_keeps_its_notice_and_the_documents_carry_it(repo: Repository) -> None:
    """The sine and cosine in the port of rough.js are a port of code of V8, which V8 adapted from
    fdlibm. The notice of that file of V8 asks to be preserved: the header of the port carries it
    line for line as the notices do, and the notices carry the license of the V8 project with
    it."""
    port = (ROOT / dependencies.PORTED_FILE).read_text(encoding="utf-8")
    header = port[: port.index("\nfrom __future__ import annotations\n")]
    assert all(line.startswith("#") for line in header.splitlines())
    notice = dependencies.V8_NOTICE
    assert header.count("\n".join(f"# {line}".rstrip() for line in notice.splitlines())) == 1
    assert "Copyright (C) 1993 by Sun Microsystems, Inc. All rights reserved." in notice
    assert "provided that this notice\nis preserved." in notice
    assert notice.endswith("Copyright 2016 the V8 project authors. All rights reserved.")
    assert dependencies.V8_LICENSE.startswith("Copyright 2006-2011, the V8 project authors.")
    # In the documents of this repository, and in those written for another one
    in_the_wheel = dependencies.PORTED_IN_WHEEL
    assert dependencies.PORTED_FILE.endswith(f"/src/{in_the_wheel}")
    for root in (ROOT, repo.root):
        core = (root / dependencies.NOTICES["manypens-core"]).read_text(encoding="utf-8")
        assert "V8" not in core
        notices = (root / dependencies.NOTICES["manypens-draw"]).read_text(encoding="utf-8")
        contained = notices[: notices.index("\n## Part 2: ")]
        assert f"`{in_the_wheel}`" in contained
        assert contained.count(dependencies.fenced(notice)) == 1
        assert contained.count(dependencies.fenced(dependencies.V8_LICENSE)) == 1
        document = (root / dependencies.LIST).read_text(encoding="utf-8")
        section = document[document.index("\n## Ported code\n") :]
        section = section[: section.index("\n## ", 1)]
        wheel = f"(`{in_the_wheel}` in the wheel of `manypens-draw`)"
        assert f"`{dependencies.PORTED_FILE}` {wheel}" in section
        assert "provided that the notice is preserved" in section


# The generated documents


def test_the_documents_name_every_package_with_version_and_license(repo: Repository) -> None:
    document = (repo.root / dependencies.LIST).read_text(encoding="utf-8")
    for row in (
        "| alpha | 1.0 | MIT |  |",
        "| beta | 2.0 | Apache-2.0 |  | `manypens-core` |",
        "| winonly | 4.0 | BSD-3-Clause (declared) | `sys_platform == 'win32'` | `manypens-core` |",
        "| driver-binary | 5.0 | LGPL-3.0-only |  | `manypens-core` |",
        "| tool | 6.0 | Apache-2.0 OR MIT |  |",
        "| draw | 1.2.3 | MIT | `manypens-draw` |",
        "| @scope/shapes | 0.1.0 | ISC | `manypens-core`, `manypens-draw` |",
        "| react | 19.0.0 | MIT | `manypens-core` |",
        "| alpha | 1.0 | MIT |  | `manypens-core` |",
        "| native | 3.0 | MIT OR Apache-2.0 |  | `manypens-draw` |",
        "| bundler-win32 | 9.0.0 | MPL-2.0 |",
        "| libclient 5 | MIT | shared library |",
    ):
        assert row in document, row
    assert "wheels for CPython 3.12, 3.13; Linux (glibc), Windows" in document  # native, abi3
    assert "wheels for CPython 3.12 (none for 3.13); Linux (glibc)" in document  # driver-binary
    core = (repo.root / dependencies.NOTICES["manypens-core"]).read_text(encoding="utf-8")
    draw = (repo.root / dependencies.NOTICES["manypens-draw"]).read_text(encoding="utf-8")
    for text in ("License of alpha", "License of driver", "License of @scope/shapes"):
        assert text in core, text
    for heading in ("### alpha 1.0", "### winonly 4.0", "### driver-binary 5.0", "### react 19"):
        assert heading in core, heading
    for text in ("License of draw", "License of @scope/shapes", "License of native"):
        assert text in draw, text
    # Each package names what it contains and installs itself, not what another package brings
    for heading in ("### draw 1.2.3", "### native 3.0"):
        assert heading in draw, heading
        assert heading not in core, heading
    for heading in ("### alpha 1.0", "### react 19.0.0", "### driver 5.0"):
        assert heading not in draw, heading
    assert "## Part 1: contained in the package manypens-core" in core
    assert "## Part 2: Python packages installed together with manypens-draw" in draw
    assert "Only installed where `sys_platform == 'win32'`." in core
    for notices in (core, draw):
        assert "SIL OPEN FONT LICENSE" in notices
        assert "Indian Type Foundry" in notices
        # Development packages are not distributed and not installed with the package
        assert "tool 6.0" not in notices
        assert "bundler" not in notices
        assert str(repo.root) not in document + notices


def test_the_documents_say_that_they_describe_the_locked_versions(repo: Repository) -> None:
    """pip does not read uv.lock: it resolves the requirements itself and can install newer
    versions than the ones that were checked, so the documents say which versions they cover."""
    for root in (ROOT, repo.root):
        document = " ".join((root / dependencies.LIST).read_text(encoding="utf-8").split())
        introduction = document[: document.index(" ## ")]
        assert "describe the versions in the lock files" in introduction
        assert "`uv.lock`" in introduction
        assert "`web/package-lock.json`" in introduction
        assert "can install newer versions of the Python packages" in introduction
        installed = document[document.index(" ## Python packages installed with ManyPens") :]
        installed = installed[: installed.index(" | Package |")]
        assert "the versions of `uv.lock`" in installed
        assert "can install newer ones" in installed
        for file in dependencies.NOTICES.values():
            notices = " ".join((root / file).read_text(encoding="utf-8").split())
            installed = notices[notices.index(" ## Part 2: ") :]
            # up to the first package; a package that installs none of its own has none
            first = installed.find(" ### ")
            installed = installed[:first] if first >= 0 else installed
            assert "the versions of `uv.lock`" in installed, file
            assert "can install newer ones" in installed, file


def test_the_same_state_gives_the_same_bytes(repo: Repository) -> None:
    first, second = dependencies.documents(repo.state()), dependencies.documents(repo.state())
    assert first == second
    for name, content in first.items():
        assert (repo.root / name).read_bytes() == content.encode("utf-8"), name


Change = Callable[[Repository], None]
LIST, CORE_NOTICES, DRAW_NOTICES = (
    dependencies.LIST,
    dependencies.NOTICES["manypens-core"],
    dependencies.NOTICES["manypens-draw"],
)


def _new_version(repo: Repository) -> None:
    repo.replace("uv.lock", 'name = "beta"\nversion = "2.0"', 'name = "beta"\nversion = "2.1"')
    repo.installed["beta"] = ("2.1", INSTALLED["beta"][1])
    repo.license_file("beta", "2.1").write_text("License of beta\n", encoding="utf-8")


def _new_license(repo: Repository) -> None:
    repo.installed["beta"] = ("2.0", {"License-Expression": ["MIT"]})


def _new_python_package(repo: Repository) -> None:
    more = (
        '\n[[package]]\nname = "gamma"\nversion = "7.0"\n'
        'source = { registry = "https://example.org/simple" }\n'
        'wheels = [{ url = "https://example.org/gamma-7.0-py3-none-any.whl" }]\n'
    )
    repo.replace(
        "uv.lock",
        'dependencies = [{ name = "beta" }]',
        'dependencies = [{ name = "beta" }, { name = "gamma" }]',
    )
    (repo.root / "uv.lock").write_text(
        (repo.root / "uv.lock").read_text(encoding="utf-8") + more, encoding="utf-8"
    )
    repo.installed["gamma"] = ("7.0", {"License-Expression": ["MIT"]})
    repo.license_file("gamma", "7.0").write_text("License of gamma\n", encoding="utf-8")


def _new_browser_package(repo: Repository) -> None:
    """A new package that the package draw needs, and so the bundle of the tool."""
    repo.npm_lock["packages"]["node_modules/curves"] = {"version": "2.0.0", "license": "MIT"}
    repo.npm_lock["packages"]["node_modules/draw"]["dependencies"]["curves"] = "^2.0.0"
    repo.write_npm_lock()
    repo.install_npm("node_modules/curves", "2.0.0", "MIT")


def _new_browser_version(repo: Repository) -> None:
    repo.npm_lock["packages"]["node_modules/bundler"]["version"] = "9.0.1"
    repo.write_npm_lock()


def _new_browser_license(repo: Repository) -> None:
    repo.npm_lock["packages"]["node_modules/draw"]["license"] = "ISC"
    repo.write_npm_lock()
    repo.install_npm("node_modules/draw", "1.2.3", "ISC")


def _new_license_text(repo: Repository) -> None:
    repo.license_file("alpha", "1.0").write_text("Other terms of alpha\n", encoding="utf-8")


def _package_removed_from_the_list(repo: Repository) -> None:
    repo.replace(dependencies.LIST, "| beta | 2.0 | Apache-2.0 |  | `manypens-core` |\n", "")


def _text_removed_from_the_notices(repo: Repository) -> None:
    repo.replace(DRAW_NOTICES, "License of draw", "")


def _edited_by_hand(repo: Repository) -> None:
    repo.replace(dependencies.LIST, "| draw | 1.2.3 | MIT |", "| draw | 1.2.3 | Apache-2.0 |")


@pytest.mark.parametrize(
    ("change", "outdated"),
    [
        (_new_version, [LIST, CORE_NOTICES]),  # beta comes with manypens-core
        (_new_license, [LIST, CORE_NOTICES]),
        (_new_python_package, [LIST, CORE_NOTICES]),
        (_new_browser_package, [LIST, DRAW_NOTICES]),  # in the bundle of the tool only
        (_new_browser_version, [LIST]),  # a development package is not in the notices
        (_new_browser_license, [LIST, DRAW_NOTICES]),
        (_new_license_text, [CORE_NOTICES]),
        (_package_removed_from_the_list, [LIST]),
        (_text_removed_from_the_notices, [DRAW_NOTICES]),
        (_edited_by_hand, [LIST]),
    ],
    ids=lambda value: value.__name__.strip("_") if callable(value) else None,
)
def test_documents_that_are_not_current(
    repo: Repository, change: Change, outdated: list[str]
) -> None:
    change(repo)
    problems = repo.problems()
    assert len(problems) == len(outdated), problems
    for name, problem in zip(outdated, problems, strict=True):
        assert problem.startswith(f"{name} is not current"), problem
    repo.write_documents()
    assert repo.problems() == []


@pytest.mark.parametrize("linux_x86_64", [True, False], ids=["on Linux x86-64", "elsewhere"])
def test_off_linux_x86_64_a_document_that_is_not_current_names_where_it_is_compared(
    repo: Repository, monkeypatch: pytest.MonkeyPatch, linux_x86_64: bool
) -> None:
    """The license texts of the installed packages can differ between platforms: outside Linux
    x86-64, the message says that the documents are written and compared there."""
    monkeypatch.setattr(check_licenses, "on_linux_x86_64", lambda: linux_x86_64)
    _edited_by_hand(repo)
    hint = (
        " (This is not Linux x86-64: the license texts of the packages installed here can "
        "differ, and the documents are written and compared on Linux x86-64.)"
    )
    problems = repo.problems()
    one(problems, f"{dependencies.LIST} is not current")
    problem = problems[0]
    if linux_x86_64:
        assert problem.endswith(f"write it with {dependencies.COMMAND}"), problem
    else:
        assert problem.endswith(f"write it with {dependencies.COMMAND}{hint}"), problem


def test_a_document_that_is_missing(repo: Repository) -> None:
    (repo.root / DRAW_NOTICES).unlink()
    one(repo.problems(), f"{DRAW_NOTICES} is missing")


def test_a_runtime_package_without_a_license_file_cannot_be_in_the_notices(
    repo: Repository,
) -> None:
    shutil.rmtree(repo.license_file("alpha", "1.0").parent)
    one(repo.problems(), "python package alpha 1.0", "no license file")


def test_a_fence_is_longer_than_the_backticks_in_a_text() -> None:
    assert dependencies.fenced("plain") == "```text\nplain\n```"
    assert dependencies.fenced("a ``` b").startswith("````text\n")
    assert dependencies.clean("a  \r\nb\t\n\n\f\n") == "a\nb"


# The command line


def test_the_command_fails_with_the_findings_and_passes_without(
    repo: Repository, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(check_licenses, "installed_package", repo.find)
    monkeypatch.setattr(check_licenses, "on_linux_x86_64", lambda: True)
    assert check_licenses.main(["--root", str(repo.root)]) == 0
    assert "every license is allowed" in capsys.readouterr().out
    repo.npm_lock["packages"]["node_modules/draw"]["license"] = "SSPL-1.0"
    repo.write_npm_lock()
    repo.install_npm("node_modules/draw", "1.2.3", "SSPL-1.0")
    assert check_licenses.main(["--root", str(repo.root)]) == 1
    captured = capsys.readouterr()
    assert "npm package draw 1.2.3 (bundle)" in captured.out
    assert "1 finding(s)" in captured.err


def test_every_license_of_the_repository_is_allowed() -> None:
    """The licenses, the declared licenses, and the assessments of this repository. Whether the
    generated documents are current is checked by the section `licenses` of scripts/test.sh, on
    the platform they are written on."""
    assert (ROOT / "web" / "node_modules").is_dir(), "run npm ci in web/"
    state = check_licenses.collect(ROOT)
    assert state.problems == []
    assert {d.name for d in state.declared} >= {"resvg-py", "uvloop"}
    strict = [p for p in state.packages if p.strict]
    assert len(strict) > 50
    assert all(p.license for p in state.packages)


def test_the_sections_and_the_job_run_the_check() -> None:
    script = (ROOT / "scripts" / "test.sh").read_text(encoding="utf-8")
    assert "ALL_SECTIONS=(lint unit web e2e proxy install licenses docs clean)" in script
    assert "run uv run --no-sync python scripts/check_licenses.py" in script
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "- run: scripts/test.sh licenses" in workflow
    # The section fails with the check: the check is the last command of its subshell, which stops
    # at a failing command, nothing catches its exit code, and section_ran counts it
    # (tests/test_test_script.py runs the script with a failing check)
    start = script.index("if selected licenses; then\n")
    section = script[start : script.index("\nfi\n", start)].splitlines()
    assert section[-3:] == [
        "        run uv run --no-sync python scripts/check_licenses.py",
        "    )",
        "    section_ran licenses",
    ]
    assert "        set -e" in section
    assert not any("||" in line for line in section if "check_licenses" in line), section
