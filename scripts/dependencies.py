#!/usr/bin/env python3
"""Write the dependency documents from the current state of the repository.

docs/dependencies.md
    Every dependency with version and license: the Python packages of uv.lock,
    the browser packages of web/package-lock.json, the fonts; the list of
    allowed licenses with the reason for each; the declared licenses; and the
    assessment of every package whose wheels carry compiled parts, or that
    the lock file names only as a source distribution.

packages/<name>/THIRD_PARTY_NOTICES.md
    For every package of ManyPens with a wheel of files (manypens-core,
    manypens-draw, manypens-projects; NOTICES): the license texts and copyright
    notices of everything that is distributed in its wheel (the browser
    packages in its part of the web interface, the fonts, the code that was
    ported from another project) and of the packages that pip installs with
    it. Its wheel and its source distribution carry the file (license-files in
    its pyproject.toml).

The data comes from scripts/check_licenses.py (licenses from the metadata of
the installed packages), scripts/license_exceptions.json (declared licenses),
and scripts/binary_packages.toml (assessments). The same input gives the same
bytes. Because the license texts are read from the installed packages, run
this on Linux x86-64 with everything installed: uv sync --locked --extra
postgres, and npm ci in web/.

Usage:
    dependencies.py            write both documents
    dependencies.py --check    exit 1 if a document is not what would be written
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path

import check_licenses
from check_licenses import BUNDLE, DEV, POSTGRES, RUNTIME, Assessment, Package, State

LIST = "docs/dependencies.md"
# The notices of each package of ManyPens that carries third-party material. The suite carries none:
# it holds no files.
NOTICES = {
    "manypens-core": "packages/core/THIRD_PARTY_NOTICES.md",
    "manypens-draw": "packages/draw/THIRD_PARTY_NOTICES.md",
    "manypens-projects": "packages/projects/THIRD_PARTY_NOTICES.md",
}
# The packages whose part of the web interface bundles no code of other projects (their bundle
# takes React and the rest from the shell at runtime), and that carry no fonts: what part 1 of
# their notices says instead of the lists
NO_THIRD_PARTY_CODE = {
    "manypens-projects": (
        "Nothing: its part of the built web interface (`manypens/projects/static`) bundles no "
        "code of other projects (it takes React and the parts of the shell from the shell of "
        "`manypens-core` at runtime), and it carries no fonts."
    ),
}
COMMAND = "uv run python scripts/dependencies.py"

# The fonts under assets/fonts: (file, name and version from the font's name table, copyright
# notice, license text, use). The wheel of manypens-draw carries them as manypens/draw/fonts; the
# shell of the web interface, in the wheel of manypens-core, carries the first three (WEB_FONTS) in
# its bundle.
FONTS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "Kalam-Regular.ttf",
        "Kalam Regular 2.001",
        "Copyright (c) 2014, Indian Type Foundry",
        "OFL.txt",
        "the handwriting font of Draw, in the web interface and in rendered PNG images",
    ),
    (
        "SchibstedGrotesk-Variable.ttf",
        "Schibsted Grotesk 1.100",
        "Copyright 2023 The Schibsted-Grotesk Project Authors",
        "OFL-SchibstedGrotesk.txt",
        "the font of the web interface",
    ),
    (
        "GeistMono-Variable.ttf",
        "Geist Mono 1.900",
        "Copyright (c) 2023 Vercel, in collaboration with basement.studio; the font file itself "
        "says: Copyright 2024 The Geist Project Authors",
        "OFL-GeistMono.txt",
        "the monospace font of the web interface (identifiers, key prefixes, times, and counts)",
    ),
    (
        "fallback/NotoSans-Regular.ttf",
        "Noto Sans Regular 2.015",
        "Copyright 2022 The Noto Project Authors",
        "fallback/OFL.txt",
        "fallback in rendered PNG images for characters the handwriting font lacks",
    ),
    (
        "fallback/NotoSansSymbols-Regular.ttf",
        "Noto Sans Symbols Regular 2.003",
        "Copyright 2022 The Noto Project Authors",
        "fallback/OFL.txt",
        "fallback in rendered PNG images (symbols)",
    ),
    (
        "fallback/NotoSansSymbols2-Regular.ttf",
        "Noto Sans Symbols 2 Regular 2.008",
        "Copyright 2022 The Noto Project Authors",
        "fallback/OFL.txt",
        "fallback in rendered PNG images (symbols)",
    ),
    (
        "fallback/NotoSansMath-Regular.ttf",
        "Noto Sans Math Regular 3.000",
        "Copyright 2022 The Noto Project Authors; the font file itself says: Copyright 2022 "
        "Google LLC. All Rights Reserved.",
        "fallback/OFL.txt",
        "fallback in rendered PNG images (mathematical signs)",
    ),
    (
        "fallback/NotoColorEmoji-Regular.ttf",
        "Noto Color Emoji Regular 2.055",
        "Copyright 2022 Google Inc.",
        "fallback/OFL.txt",
        "fallback in rendered PNG images (emoji, in color; COLRv1, without the SVG table of the "
        "font as published)",
    ),
)
WEB_FONTS = 3
OFL_TITLE = "SIL OPEN FONT LICENSE Version 1.1"

# Code of ManyPens that was ported from a project that is no package of a lock file: the sine and
# cosine in the port of rough.js. They are a port of code of V8, which V8 adapted from fdlibm.
# V8_NOTICE is the notice at the top of that file of V8 (src/base/ieee754.cc), V8_LICENSE the
# license of the V8 project (its file LICENSE.v8), both word for word. The header of PORTED_FILE
# carries the notice as well; tests/test_check_licenses.py compares the two.
PORTED_FILE = "packages/draw/src/manypens/draw/rough.py"
CLASSIFIERS_FILE = "packages/core/pyproject.toml"
PORTED_IN_WHEEL = "manypens/draw/rough.py"  # where the wheel of manypens-draw carries it
PORTED_FROM = "V8 13.6 (`src/base/ieee754.cc`)"
V8_NOTICE = """\
The following is adapted from fdlibm (http://www.netlib.org/fdlibm).

====================================================
Copyright (C) 1993 by Sun Microsystems, Inc. All rights reserved.

Developed at SunSoft, a Sun Microsystems, Inc. business.
Permission to use, copy, modify, and distribute this
software is freely granted, provided that this notice
is preserved.
====================================================

The original source code covered by the above license above has been
modified significantly by Google Inc.
Copyright 2016 the V8 project authors. All rights reserved."""
V8_LICENSE = """\
Copyright 2006-2011, the V8 project authors. All rights reserved.
Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are
met:

    * Redistributions of source code must retain the above copyright
      notice, this list of conditions and the following disclaimer.
    * Redistributions in binary form must reproduce the above
      copyright notice, this list of conditions and the following
      disclaimer in the documentation and/or other materials provided
      with the distribution.
    * Neither the name of Google Inc. nor the names of its
      contributors may be used to endorse or promote products derived
      from this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
"AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
OWNER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE."""


def font_problems(root: Path) -> list[str]:
    """What is wrong with the fonts: a file under assets/fonts that is neither a listed font nor
    a license text, a listed file that is missing, or a license text that is not the OFL 1.1."""
    fonts = root / "assets" / "fonts"
    problems = []
    known = {file for file, *_ in FONTS} | {text for *_, text, _ in FONTS}
    present = {p.relative_to(fonts).as_posix() for p in fonts.rglob("*") if p.is_file()}
    for file in sorted(present - known):
        problems.append(
            f"assets/fonts/{file} is not in the list of fonts (FONTS in scripts/dependencies.py): "
            "add it with its copyright notice and license text"
        )
    for file in sorted(known - present):
        problems.append(f"assets/fonts/{file} is listed in scripts/dependencies.py but missing")
    for text in sorted({text for *_, text, _ in FONTS} & present):
        content = (fonts / text).read_text(encoding="utf-8")
        if OFL_TITLE not in " ".join(content.split()):
            problems.append(f"assets/fonts/{text} is not the text of the {OFL_TITLE}")
    return problems


# --- Reading ----------------------------------------------------------------------------------


def clean(text: str) -> str:
    """A license text as it is written into a document: Unix line ends, no trailing white space,
    no form feeds, no empty lines at the start and the end."""
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").replace("\f", "").split("\n")]
    return "\n".join(lines).strip("\n")


def read(path: Path) -> str:
    return clean(path.read_bytes().decode("utf-8", errors="replace"))


def fenced(text: str) -> str:
    """The text as a code block; the fence is longer than any run of backticks in it."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


def supported_pythons(root: Path) -> list[tuple[int, int]]:
    """The Python versions the classifiers of manypens-core name: every package of ManyPens
    supports the versions of the package they all install."""
    text = (root / CLASSIFIERS_FILE).read_text(encoding="utf-8")
    project = tomllib.loads(text)["project"]
    found = []
    for classifier in project.get("classifiers", []):
        match = re.fullmatch(r"Programming Language :: Python :: (\d+)\.(\d+)", classifier)
        if match:
            found.append((int(match.group(1)), int(match.group(2))))
    return sorted(found)


def _wheel_tags(wheel: str) -> tuple[list[str], list[str], str] | None:
    match = re.search(r"-([^-]+)-([^-]+)-([^-]+)\.whl$", wheel)
    if match is None:
        return None
    return match.group(1).split("."), match.group(2).split("."), match.group(3)


def wheel_pythons(package: Package, versions: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The Python versions among `versions` that the lock file has a wheel for."""
    covered = set()
    for wheel in package.wheels:
        tags = _wheel_tags(wheel)
        if tags is None:
            continue
        pythons, abis, _ = tags
        for version in versions:
            exact = f"cp{version[0]}{version[1]}"
            for python in pythons:
                if python == exact or python in ("py3", f"py{version[0]}"):
                    covered.add(version)
                stable = re.fullmatch(r"cp(\d)(\d+)", python)
                if (
                    stable
                    and any(abi.startswith("abi3") for abi in abis)
                    and (int(stable.group(1)), int(stable.group(2))) <= version
                ):
                    covered.add(version)
    return sorted(covered)


def wheel_platforms(package: Package) -> list[str]:
    names = {
        "manylinux": "Linux (glibc)",
        "musllinux": "Linux (musl)",
        "macosx": "macOS",
        "win": "Windows",
    }
    found = set()
    for wheel in package.wheels:
        tags = _wheel_tags(wheel)
        if tags is None:
            continue
        for prefix, name in names.items():
            if any(part.startswith(prefix) for part in tags[2].split(".")):
                found.add(name)
    return [name for name in names.values() if name in found]


# --- docs/dependencies.md ---------------------------------------------------------------------


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(_cell(cell) for cell in row) + " |" for row in rows]
    return lines


def _of(state: State, ecosystem: str, group: str) -> list[Package]:
    return [p for p in state.packages if p.ecosystem == ecosystem and p.group == group]


def _license(package: Package) -> str:
    declared = " (declared)" if package.source.startswith("declared") else ""
    return f"{package.license}{declared}"


def _package_rows(packages: list[Package], condition: bool, by: bool = False) -> list[list[str]]:
    """A row per package: name, version, license, and if asked the condition it is installed
    under and the packages of ManyPens that install or bundle it."""
    rows = []
    for package in packages:
        row = [package.name, package.version, _license(package)]
        if condition:
            row.append(f"`{package.condition}`" if package.condition else "")
        if by:
            row.append(", ".join(f"`{name}`" for name in package.packages))
        rows.append(row)
    return rows


def _assessment(
    package: Package, assessment: Assessment, versions: list[tuple[int, int]]
) -> list[str]:
    lines = [f"### {package.name} {package.version}", ""]
    covered = wheel_pythons(package, versions)
    missing = [version for version in versions if version not in covered]
    pythons = ", ".join(f"{major}.{minor}" for major, minor in covered)
    wheels = f"wheels for CPython {pythons}" if covered else "no wheel for a supported Python"
    if missing:
        wheels += " (none for " + ", ".join(f"{a}.{b}" for a, b in missing) + ")"
    lines.append(f"- License of the package: {_license(package)}")
    if package.wheels:
        lines.append(f"- In the lock file: {wheels}; {', '.join(wheel_platforms(package))}")
    else:
        lines.append(
            "- In the lock file: no wheel, only a source distribution (built when installed)"
        )
    if assessment.examined != package.version:
        lines.append(f"- Examined in version {assessment.examined}")
    lines.append(f"- Contains: {' '.join(assessment.contains.split())}")
    lines.append("")
    if assessment.bundled:
        lines += _table(("Bundled", "License", "How"), assessment.bundled)
        lines.append("")
    lines += [f"Assessment: {' '.join(assessment.assessment.split())}", ""]
    return lines


INTRODUCTION = f"""\
# Dependencies and licenses

This file is generated: `{COMMAND}` writes it from `uv.lock`,
`web/package-lock.json`, the metadata of the installed packages, and the data
files next to the script. `scripts/check_licenses.py` (the section `licenses`
of `scripts/test.sh` and the job "Licenses" of the continuous integration)
fails when a license is not on the list below, when a package with compiled
parts has no assessment, or when this file is not current. Do not edit it by
hand.

ManyPens is licensed under `AGPL-3.0-or-later`. This file records which
third-party software it builds on, under which licenses, and why these
licenses fit together with the license of ManyPens. It is a record of what was
checked and of the reasoning, written with care; it is not legal advice. The
license texts are in the third-party notices of each package:
[`manypens-core`](../packages/core/THIRD_PARTY_NOTICES.md),
[`manypens-draw`](../packages/draw/THIRD_PARTY_NOTICES.md), and
[`manypens-projects`](../packages/projects/THIRD_PARTY_NOTICES.md).

What is distributed and what is not: ManyPens comes as packages (wheel and
source distribution each): `manypens-core`, the platform, contains its code
and the shell of the web interface with the browser packages it bundles;
`manypens-draw`, the whiteboard, contains its code, the bundle of its
interface with the browser packages in it, and the fonts;
`manypens-projects`, the tool for projects, missions, and tasks, contains its
code and the bundle of its interface, which bundles no browser packages; the
suite `manypens` contains no files and installs all three. The tables below say which
package carries or installs what. A part of the code of Draw was ported from
another project; see [Ported code](#ported-code). No package contains the
Python packages it depends on: `pip` downloads those from the package index
when ManyPens is installed, each under its own license. They are listed and
checked here all the same, because an installation runs them together.

The lists, the licenses, and the assessments below describe the versions in
the lock files: `uv.lock` for the Python packages, `web/package-lock.json` for
the browser packages. The web interface in the packages is built with exactly
the versions of `web/package-lock.json`. `pip install manypens` does not read
`uv.lock`: it resolves the requirements of the packages itself and can install
newer versions of the Python packages than the ones listed here. Only the
locked versions were checked."""

OTHER_NOTES = """\
## Notes on single requirements

- `opentelemetry-api>=1.44,!=1.46.0` in `packages/core/pyproject.toml`: ManyPens does not
  use the package itself, FastAPI's telemetry does. With `opentelemetry-api` 1.46.0 every
  request of a FastAPI before 0.165.2 fails with a `TypeError`; `opentelemetry-api` 1.46.1
  and FastAPI 0.165.2 both fix that, so only that one version is left out. The requirement
  has nothing to do with licenses (Apache-2.0 in every version).
- `psycopg[binary]` is only installed with the extra `postgres`. SQLite needs no driver package."""


def render_list(state: State) -> str:
    versions = supported_pythons(state.root)
    runtime = _of(state, "python", RUNTIME)
    postgres = _of(state, "python", POSTGRES)
    bundle = _of(state, "npm", BUNDLE)
    lines = [INTRODUCTION, ""]

    lines += ["## Allowed licenses", ""]
    lines += [
        "The list is the smallest one that covers the dependencies. A license comes onto it when "
        "a dependency needs it, together with the reason why it is compatible. Licenses that "
        "only occur inside wheels with compiled parts are named in the assessments further down.",
        "",
    ]
    for title, licenses, reason in check_licenses.FAMILIES:
        used = sorted(
            {p.name for p in state.packages if set(_identifiers(p.license)) & set(licenses)}
        )
        names = ", ".join(f"`{spdx}`" for spdx in licenses)
        lines += [f"**{title}** ({names}). {reason}", ""]
        if not used and "OFL-1.1" not in licenses:
            lines += ["No dependency uses a license of this group at the moment.", ""]

    lines += ["## Declared licenses", ""]
    lines += [
        "For these packages the metadata does not settle the license, or the package is not "
        "installed on the platform the check runs on. Their license is declared in "
        f"`{check_licenses.EXCEPTIONS_FILE}` and checked against the list like every other.",
        "",
    ]
    lines += _table(
        ("Package", "License", "Reason"),
        [(d.name, d.license, d.reason) for d in sorted(state.declared, key=lambda d: d.name)],
    )
    lines.append("")

    lines += [f"## Python packages installed with ManyPens ({len(runtime)})", ""]
    lines += [
        "What `pip install manypens` installs, on any platform and Python version, in the "
        "versions of `uv.lock`; pip resolves the requirements itself and can install newer ones. "
        "A condition says where a package is installed if not everywhere. The last column names "
        "the packages of ManyPens that require it themselves; `manypens-draw` installs "
        "`manypens-core` and with it what that one requires.",
        "",
    ]
    header = ("Package", "Version", "License", "Only if", "Installed by")
    lines += _table(header, _package_rows(runtime, True, by=True))
    lines.append("")
    lines += [f"## Python packages of the extra `postgres` ({len(postgres)})", ""]
    lines += [
        'What `pip install "manypens[postgres]"` (or `"manypens-core[postgres]"`) installs in '
        "addition.",
        "",
    ]
    lines += _table(header, _package_rows(postgres, True, by=True))
    lines.append("")

    lines += [f"## Browser packages in the bundled web interface ({len(bundle)})", ""]
    lines += [
        "The production dependencies of `web/package.json` with everything they need. The build "
        "bundles them into the parts of the web interface: the shell, which the wheel of "
        "`manypens-core` carries (`manypens/static`), and the bundle of Draw, which the wheel of "
        "`manypens-draw` carries (`manypens/draw/static`). A part bundles what its sources "
        "import; the bundle of Draw takes the packages the shell provides (React, Yjs, and their "
        "protocols) from the shell. The last column names the packages whose part bundles it. "
        "The build minifies the bundles and keeps no license comments, so the license texts of "
        "these packages travel in the file `THIRD_PARTY_NOTICES.md` of each package, which its "
        "wheel and its source distribution carry as a license file.",
        "",
    ]
    lines += _table(
        ("Package", "Version", "License", "Bundled in"), _package_rows(bundle, False, by=True)
    )
    lines.append("")

    lines += ["## Fonts", ""]
    lines += [
        "The fonts are in `assets/fonts`; the wheel of `manypens-draw` carries them, with their "
        "license texts, as `manypens/draw/fonts`, and the shell of the web interface, in the "
        f"wheel of `manypens-core`, carries the first {WEB_FONTS} in its bundle. "
        "All are under the SIL Open Font License 1.1 (`OFL-1.1`). None of the license texts "
        "declares a Reserved Font Name.",
        "",
    ]
    lines += _table(
        ("Font", "Copyright", "File", "License text", "Use"),
        [
            (name, notice, f"`assets/fonts/{file}`", f"`assets/fonts/{text}`", use)
            for file, name, notice, text, use in FONTS
        ],
    )
    lines.append("")
    lines += [
        "The logo and the icons of ManyPens (`web/public/`, `web/src/brand.css`) are part of the "
        "project, not third-party material. The [trademark notice](../TRADEMARKS.md) says how the "
        "name, the logo, and the icons may be used; the wheels and the source distributions of "
        "`manypens-core` and `manypens-draw` carry it next to the license.",
        "",
    ]
    lines += ["## Ported code", ""]
    lines += [
        f"`{PORTED_FILE}` (`{PORTED_IN_WHEEL}` in the wheel of `manypens-draw`) draws the shapes "
        "of a rendered PNG image. It is a port to Python of the browser packages `roughjs` and "
        "`hachure-fill`, which are listed above. One part of it comes from a project that is "
        "not a package of a lock file: its sine and cosine. The server computes them as the "
        "JavaScript engine V8 does, so that a shape in a rendered PNG image has the strokes it "
        f"has in the browser. They are a port to Python of code of {PORTED_FROM}, which V8 "
        "adapted from fdlibm of Sun Microsystems.",
        "",
        "- fdlibm: the notice of Sun Microsystems grants the permission to use, copy, modify, and "
        "distribute the software, provided that the notice is preserved. The file carries the "
        "notice in its header.",
        "- The changes of V8: the license of the V8 project (its file `LICENSE.v8`) permits "
        "redistribution and use in source and binary forms, with or without modification, "
        "provided that the copyright notice, the list of conditions, and the disclaimer are "
        "kept, and that the name of Google and the names of the contributors are not used to "
        "endorse or promote a product without permission.",
        "",
        "Both ask for nothing but to keep their notices and, in the second case, not to use the "
        "names, as the permissive licenses above do; neither has a condition that the AGPL "
        f"forbids to add. Both texts are in the [notices of `manypens-draw`]"
        f"(../{NOTICES['manypens-draw']}), which its wheel and its "
        "source distribution carry.",
        "",
    ]

    lines += ["## Packages with compiled parts", ""]
    lines += [
        "Wheels with compiled parts can carry third-party libraries that the license of the "
        "package does not name. For every such package of `uv.lock` the wheels were examined: "
        "the wheels for CPython 3.12 (or the wheel for the stable ABI) were downloaded from the "
        "package index, checked against the hashes of the lock file, and unpacked; looked at "
        "were the compiled files, the bundled libraries, the license files and software bills "
        "of materials (SBOM) in the wheel, and version strings in the libraries. A package that "
        "the lock file names only as a source distribution needs an assessment as well: it is "
        "built when it is installed, and that build can compile code. The wheels for "
        "the other supported Python versions of the same release come from the same build. For "
        "the packages that ManyPens installs, with the extra `postgres` as well, an assessment "
        "covers the wheels for every platform the lock file names: Linux with glibc and with "
        "musl on every processor architecture, macOS, Windows, and others where there are "
        "wheels. A wheel takes the libraries it bundles from the system it is built on, so "
        "their versions can differ between platforms; an assessment names where they do. For "
        "the packages of development and tests, which are not distributed, it covers the "
        "wheels for Linux x86-64, macOS arm64, and Windows x86-64.",
        "",
        "Several wheels for Linux with musl bundle the runtime library of GCC, `libgcc_s` "
        "(`uharfbuzz` also `libstdc++`), because the C library musl does not provide it. It is "
        "under GPL-3.0-or-later WITH GCC-exception-3.1. The GPL version 3 and the AGPL version 3 "
        "may be combined (section 13 of each), so it is compatible. The exception covers "
        "programs compiled with GCC, not the library file itself: who redistributes such a "
        "wheel has to carry the text of the GPL and offer the source of GCC, which the wheels "
        "do not carry. ManyPens distributes no wheel of these packages, and its Docker image "
        "installs the wheels for Linux with glibc.",
        "",
        "The "
        f"assessments are kept in `{check_licenses.BINARY_FILE}`; the check fails when a package "
        "with compiled parts has none, when one of the packages below is updated without a new "
        "look at its wheels, or when the shared libraries in an installed Linux wheel differ "
        "from the ones recorded.",
        "",
        "Supported Python versions: "
        + ", ".join(f"{major}.{minor}" for major, minor in versions)
        + ".",
        "",
    ]
    by_name = {check_licenses.normalized(a.name): a for a in state.assessments}
    binary = [p for p in state.packages if p.ecosystem == "python" and check_licenses.is_binary(p)]
    for package in binary:
        if package.group != DEV:
            lines += _assessment(
                package, by_name[check_licenses.normalized(package.name)], versions
            )
    lines += ["## Packages with compiled parts, development only", ""]
    lines += [
        "These packages are used to develop and test ManyPens. They are neither distributed "
        "with it nor installed by it.",
        "",
    ]
    for package in binary:
        if package.group == DEV:
            lines += _assessment(
                package, by_name[check_licenses.normalized(package.name)], versions
            )

    python_dev = _of(state, "python", DEV)
    npm_dev = _of(state, "npm", DEV)
    lines += [f"## Python packages for development and tests only ({len(python_dev)})", ""]
    lines += _table(("Package", "Version", "License", "Only if"), _package_rows(python_dev, True))
    lines.append("")
    lines += [f"## Browser packages for development and tests only ({len(npm_dev)})", ""]
    lines += [
        "Build and test tools (Vite, Vitest, TypeScript, and what they need, including the "
        "optional packages for other platforms). None of them ends up in the bundle.",
        "",
    ]
    lines += _table(("Package", "Version", "License"), _package_rows(npm_dev, False))
    lines += ["", OTHER_NOTES]
    return "\n".join(lines) + "\n"


def _identifiers(expression: str | None) -> list[str]:
    return [t for t in check_licenses.tokens(expression or "") or [] if t not in "()"]


# --- THIRD_PARTY_NOTICES.md -------------------------------------------------------------------

NOTICES_INTRODUCTION = """\
# Third-party notices of {package}

{package} is licensed under the GNU Affero General Public License, version 3
or later (`LICENSE`). {relation}
under their own licenses. This file carries their license texts and copyright
notices. It is generated (`{command}`); the list with versions and the
reasoning on the licenses is in `docs/dependencies.md` of the repository.

Part 1 covers what the package {package} itself contains. Part 2 covers the
Python packages that `pip` installs together with it; they are not part of
{package}, and each of them carries its license itself."""


class _Texts:
    """Writes each license text once: a later package with the same text refers to the first."""

    def __init__(self) -> None:
        self.first: dict[str, str] = {}

    def block(self, title: str, name: str, text: str) -> list[str]:
        if text in self.first:
            return [f"{name}: the same text as for {self.first[text]} above.", ""]
        self.first[text] = title
        return [f"{name}:", "", fenced(text), ""]


def _file_name(path: Path) -> str:
    """The name of a license file as its package has it: for a Python package the path below
    its metadata directory (without the directory `licenses`), otherwise the file name."""
    parts = path.parts
    info = max((i for i, part in enumerate(parts) if part.endswith(".dist-info")), default=None)
    if info is None:
        return path.name
    below = parts[info + 1 :]
    return "/".join(below[1:] if below[0] == "licenses" and len(below) > 1 else below)


def _notice(package: Package, texts: _Texts) -> list[str]:
    title = f"{package.name} {package.version}"
    lines = [f"### {title}", "", f"License: {_license(package)}", ""]
    if not package.installed:
        lines += [
            f"Only installed where `{package.condition}`."
            if package.condition
            else "Not installed on the platform this file is generated on.",
            "The package carries its license text itself.",
            "",
        ]
        return lines
    if not package.license_files:
        lines += ["The package carries no license file.", ""]
        return lines
    for path in package.license_files:
        lines += texts.block(title, f"`{_file_name(path)}`", read(path))
    return lines


def render_notices(state: State, name: str) -> str:
    """The third-party notices of the package of ManyPens called `name`."""
    texts = _Texts()
    draw = name == "manypens-draw"
    tool = name != "manypens-core"  # a tool installs manypens-core along
    # A package that contains nothing of other projects only builds on them
    relation = (
        "It builds on third-party software"
        if name in NO_THIRD_PARTY_CODE
        else "It contains and builds on third-party software and fonts"
    )
    lines = [NOTICES_INTRODUCTION.format(package=name, command=COMMAND, relation=relation), ""]
    lines += [f"## Part 1: contained in the package {name}", ""]
    if name in NO_THIRD_PARTY_CODE:
        lines += [NO_THIRD_PARTY_CODE[name], ""]
        return _python_part(state, name, tool, texts, lines)
    where = "`manypens/draw/static`" if draw else "`manypens/static`"
    lines += [
        f"Its part of the built web interface ({where}) contains code of the browser packages "
        "that follow. After them come the fonts"
        + (" and the code that was ported from another project." if draw else "."),
        "",
    ]
    for package in _of(state, "npm", BUNDLE):
        if name in package.packages:
            lines += _notice(package, _Texts())  # every text in full
    lines += ["### Fonts", ""]
    fonts = FONTS if draw else FONTS[:WEB_FONTS]
    lines += [
        (
            "The package contains these fonts (`manypens/draw/fonts`), all under the SIL Open "
            "Font License, Version 1.1."
            if draw
            else "The shell of the web interface contains these fonts in its bundle, all under "
            "the SIL Open Font License, Version 1.1."
        ),
        "",
    ]
    by_text: dict[str, list[str]] = {}
    for file, title, notice, text, _ in fonts:
        by_text.setdefault(text, []).append(f"- {title} (`{Path(file).name}`): {notice}")
    for text, named in by_text.items():
        lines += [*named, "", fenced(read(state.root / "assets" / "fonts" / text)), ""]
    if draw:
        lines += ["### Ported code: sine and cosine of V8", ""]
        lines += [
            f"`{PORTED_IN_WHEEL}` computes sine and cosine with a port to Python of "
            f"code of {PORTED_FROM}, which V8 adapted from fdlibm. The notice at the top of that "
            "file of V8, which the port carries in its header:",
            "",
            fenced(V8_NOTICE),
            "",
            "The license of the V8 project (`LICENSE.v8`):",
            "",
            fenced(V8_LICENSE),
            "",
        ]
    return _python_part(state, name, tool, texts, lines)


def _python_part(state: State, name: str, tool: bool, texts: _Texts, lines: list[str]) -> str:
    """Part 2 of the notices of `name`, after the lines of part 1: the Python packages pip
    installs with it."""
    lines += [f"## Part 2: Python packages installed together with {name}", ""]
    extra = (
        f'the ones marked with "extra postgres" only with `pip install "{name}[postgres]"` (or '
        '`pip install "manypens[postgres]"`)'
    )
    lines += [
        f"`pip install {name}` installs these packages from the package index"
        + (
            "; it also installs `manypens-core`, whose notices cover the packages that one "
            "installs. "
            if tool
            else f"; {extra}. "
        )
        + "Wheels with compiled parts can bundle further libraries; where a wheel carries their "
        "license texts, they are part of its license file below, and `docs/dependencies.md` "
        "lists them. The packages are listed in the versions of `uv.lock`, the versions this "
        "file is written from; pip resolves the requirements itself and can install newer ones, "
        "which carry their own license files.",
        "",
    ]
    for package in [*_of(state, "python", RUNTIME), *_of(state, "python", POSTGRES)]:
        if name not in package.packages:
            continue
        entry = _notice(package, texts)
        if package.group == POSTGRES:
            entry[2] += " (extra postgres)"
        lines += entry
    return "\n".join(lines).rstrip("\n") + "\n"


# --- Writing and comparing --------------------------------------------------------------------


def notice_problems(state: State) -> list[str]:
    """Packages whose license text has to be in the notices but cannot be read."""
    return [
        f"{package.label}: no license file found in the installed package, so "
        "THIRD_PARTY_NOTICES.md cannot carry its license text"
        for package in state.packages
        if package.strict and package.installed and not package.license_files
    ]


def documents(state: State) -> dict[str, str]:
    return {
        LIST: render_list(state),
        **{path: render_notices(state, name) for name, path in NOTICES.items()},
    }


def outdated(state: State) -> list[str]:
    """The documents that are not what would be written from the current state."""
    problems = notice_problems(state)
    if problems:
        return problems
    for name, content in documents(state).items():
        path = state.root / name
        if not path.is_file():
            problems.append(f"{name} is missing: write it with {COMMAND}")
        elif path.read_text(encoding="utf-8") != content:
            elsewhere = (
                ""
                if check_licenses.on_linux_x86_64()
                else " (This is not Linux x86-64: the license texts of the packages installed "
                "here can differ, and the documents are written and compared on Linux x86-64.)"
            )
            problems.append(
                f"{name} is not current (a package, a version, a license, or a license text "
                f"differs from the lock files and the installed packages): write it with {COMMAND}"
                f"{elsewhere}"
            )
    return problems


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the dependency documents.")
    parser.add_argument("--check", action="store_true", help="only compare, write nothing")
    parser.add_argument("--root", type=Path, default=check_licenses.ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    state = check_licenses.collect(args.root.resolve())
    problems = state.problems + font_problems(state.root) + notice_problems(state)
    if problems:
        for problem in problems:
            print(problem)
        print("dependencies: the documents are only written from a sound state", file=sys.stderr)
        return 1
    if args.check:
        problems = outdated(state)
        for problem in problems:
            print(problem)
        return 1 if problems else 0
    for name, content in documents(state).items():
        (state.root / name).write_text(content, encoding="utf-8")
        print(f"dependencies: wrote {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
