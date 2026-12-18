#!/usr/bin/env python3
"""Check the built packages of ManyPens before they are uploaded.

    check_package.py [--root DIR] [--require-tree | --no-tree] [--build-version VERSION]
                     [--rules DIR] PATH...

PATH is a wheel (.whl), a source distribution (.tar.gz), or a directory that
holds them and nothing else (for example dist/; files whose names start with
a dot do not count). Every package is unpacked into a temporary
directory and what was unpacked is checked: a package is uploaded as it is, so
what counts is what is in it, not what the build was meant to put there.

Every package of the repository (packages/<name>/, with its pyproject.toml:
manypens-core, manypens-draw, manypens-projects, the suite manypens) is built from its own
directory and checked against its own build configuration; a package is
recognized by its name. A package that is not one of the repository is a
finding.

Exit codes: 0 = every package is clean, 1 = findings, 2 = wrong usage (no
package, an unknown kind of file, an archive that cannot be read).

The checks
----------

1. The repository. The files of a package are compared with the commit that
   is checked out (HEAD) in the repository of this script, or in --root:

   - The source distribution holds exactly the files of the commit in the
     directory of its package, with the content of the commit, and in
     addition PKG-INFO, the built web interface, the copies, the description
     when it is outside the directory (as README.md), and the .gitignore of
     the repository, which hatchling always packs. The copies are files of the
     commit outside the directory that the build hook puts into the package
     ([tool.hatch.build.hooks.custom] copies: the schema and the fonts of
     Draw); they are compared with their sources. Nothing else: no untracked
     or ignored file, no file with changes that are not committed, and no
     file of the commit is missing. A package built from a work tree that is
     not clean is found this way.
   - The wheel holds the files of the commit that the build configuration
     puts into it ([tool.hatch.build.targets.wheel] in pyproject.toml: the
     package, the paths of force-include, and the copies), with the content
     of the commit, and in addition the built web interface and its
     .dist-info directory.

   Without a Git work tree (a package that was downloaded, a copy of the
   sources without their history, a repository Git refuses to read) this
   check is skipped, and the output says so. Before an upload that is not
   enough: with --require-tree the script stops with exit code 2 when it
   cannot compare. With --no-tree the check is left out on purpose, and the
   output says so as well. Use --no-tree for a package that was built from a
   work tree with changes on purpose, as the installation test builds one.

   --build-version VERSION is for the packages of a channel that is not a
   release (scripts/build_version.py): they are built from the commit with
   one change, the line `version = "..."` and the pins to the other packages
   of ManyPens in the pyproject.toml of every package set to VERSION
   (build_version.py --write). The comparison then takes for these files the
   content of the commit with exactly that change, byte for byte; every
   other difference, in these files too, stays a finding. The option needs
   the comparison (not with --no-tree).

2. The built web interface (PARTS: the directories that hatch_build.py fills
   with a fresh build, which are ignored in the work tree; each part belongs
   to one package) holds only what the build writes, in the wheel and in the
   source distribution of its package:

   - the files with fixed names (index.html; draw.js and draw.css;
     projects.js, projects.css, and start-prompt.json, the texts of the start
     prompt of Projects in every language) and the manifest the build writes
     (MANIFEST, build.manifest of Vite);
   - in assets/ and chunks/ only files with a hashed name, of a kind the build
     writes (ASSET_SUFFIXES; no source maps), each listed in the manifest and
     named, by its whole name, by a file of the bundle that is reached from
     the files with fixed names; one that is not a script or a style sheet (a
     font, an image) is a copy of the file of the commit that the manifest
     names as its source;
   - copies of the public files of the commit (web/public/), byte for byte.
     Vite copies that directory as it is, with whatever lies in it: a file
     there that is untracked or ignored is found here.

   Anything else in these directories is a finding. Without the comparison
   with the commit the copies cannot be checked: then only the kinds of files
   that are public files today (PUBLIC_SUFFIXES) are accepted, and the output
   says how many files were not compared.

3. The wheel holds nothing but the package and its .dist-info directory with
   METADATA, WHEEL, RECORD, entry_points.txt (if the package has scripts or
   entry points), and the license files of pyproject.toml; no tests,
   scripts, source maps, sources of the web interface, or files of the
   development (WHEEL_ONLY_PACKAGE). The wheel of the suite holds no package
   at all, only its .dist-info directory.

4. No package holds a file that never belongs into one (NEVER): databases,
   .env files, keys and certificates, the configuration file of an instance,
   compiled Python files, leftovers of editors and operating systems, backups,
   directories of tools. No member of an archive is a link or leaves its
   directory. No file is larger than MAX_FILE_BYTES, no package larger than
   MAX_PACKAGE_BYTES: an outlier in size is usually a file that got in by
   accident.

5. The hygiene check (scripts/check_clean.py) runs over the unpacked content,
   with the rule sets it would load for the repository (the built-in ones and
   those named with --rules or in CHECK_CLEAN_RULES) and its allow list:

   - over the source distribution and the wheel with every file under the
     path it has in the repository (src/manypens/... of the source
     distribution and manypens/... of the wheel as
     packages/<name>/src/manypens/..., the copies, the paths of
     force-include and the license files under their sources), so that the
     allow list applies to the same files; the metadata are checked under
     their own names, except RECORD, which lists the names of the files and
     their hashes.

   The scripts and style sheets the build of the web interface generates
   (draw.js, draw.css, and those with hashed names, see point 2), and the
   files it writes from the texts of the interface (start-prompt.json), are
   checked in both with the rules that are not about the language: they
   bundle the German translation and the code of other projects in minified
   form, where the rules for German text and German path names report
   translations and chance matches. The HTML page (index.html) bundles neither and is checked
   with all rules. Everything else applies to them too: embedded provenance
   data, files that are not valid UTF-8, and every additional rule. Every
   other file in the directories of the built interface is checked with all
   rules.

6. The version: the name of the file (the normalized name of the package with
   underscores), the directory inside it, and Name and Version of its
   metadata agree, all packages have the same version, the metadata have
   METADATA_VERSION (the one the pinned build backend writes), every
   requirement of another package of ManyPens (Requires-Dist) names exactly
   that version (==VERSION), and, when the packages are compared with the
   repository, the version is the one of pyproject.toml, or VERSION of
   --build-version.

The output names every package with its size and SHA-256, so that the files
that were checked can be recognized as the files that are uploaded.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import email.parser
import fnmatch
import hashlib
import json
import os
import posixpath
import re
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import check_clean
from build_version import VersionError, with_version

REPO_ROOT = Path(__file__).resolve().parent.parent
METADATA_VERSION = "2.4"
MAX_FILE_BYTES = 6 * 1024 * 1024  # the largest file today is the color emoji font of about 4.8 MiB
MAX_PACKAGE_BYTES = 16 * 1024 * 1024  # the source distribution today has about 7.3 MiB

# Files and directories that never belong into a package, matched against every part of a path
# (fnmatch, case ignored), with what they are
NEVER = {
    "a database": ("*.sqlite", "*.sqlite3", "*.db", "*.db-journal", "*-wal", "*-shm", "*.dump"),
    "a file with settings of one machine": (".env", ".env.*", "manypens.toml", ".netrc", ".pypirc"),
    "a key or certificate": (
        "*.pem", "*.key", "*.crt", "*.cer", "*.der", "*.p12", "*.pfx", "*.jks",
        "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*",
    ),
    "compiled Python": ("__pycache__", "*.pyc", "*.pyo"),
    "a leftover of an editor or operating system": (
        ".DS_Store", "._*", "Thumbs.db", "desktop.ini", ".idea", ".vscode", "*.swp", "*.swo",
        "*~", ".#*", "#*#",
    ),
    "a backup or leftover of a merge": ("*.bak", "*.orig", "*.rej", "*.old", "*.tmp", "*.log"),
    "a directory of a tool": (
        ".git", ".venv", "venv", "node_modules", ".dev", ".mypy_cache", ".pytest_cache",
        ".ruff_cache", ".tox", "test-results", "playwright-report", "htmlcov", ".coverage",
    ),
}  # fmt: skip
NEVER_EXCEPT = (".env.example",)  # a template without values
# What a wheel does not hold besides (the source distribution holds the whole repository)
WHEEL_ONLY_PACKAGE = {
    "a test": ("tests", "test", "test_*.py", "*_test.py", "conftest.py", "*.spec.ts", "*.test.ts"),
    "a script": ("scripts", "*.sh", "*.bash", "*.ps1", "*.bat"),
    "a source map": ("*.map",),
    "a source of the web interface": ("*.ts", "*.tsx", "*.jsx", "*.scss"),
    "a file of the development": (
        "pyproject.toml", "uv.lock", "package.json", "package-lock.json", "tsconfig*.json",
        "hatch_build.py", ".gitignore", ".gitattributes", ".editorconfig", ".github", "docs",
        "Makefile", "*.toml", "*.lock",
    ),
}  # fmt: skip


@dataclass(frozen=True)
class Part:
    """A part of the built web interface (web/scripts/build.mjs and the Vite configurations): the
    package of ManyPens that carries it, its directory in the repository, the files with fixed
    names the build writes, the directory whose files the build copies as they are (publicDir
    of Vite), if it has one, and those of the files with fixed names that the build writes from the
    texts of the interface in every language."""

    package: str
    directory: str
    entries: tuple[str, ...]
    public: str | None
    texts: tuple[str, ...] = ()


PARTS = (
    Part("manypens-core", "packages/core/src/manypens/static", ("index.html",), "web/public"),
    Part("manypens-draw", "packages/draw/src/manypens/draw/static", ("draw.js", "draw.css"), None),
    Part(
        "manypens-projects",
        "packages/projects/src/manypens/projects/static",
        ("projects.js", "projects.css", "start-prompt.json"),
        None,
        texts=("start-prompt.json",),
    ),
)
# The packages of ManyPens, each in its directory with its pyproject.toml
PACKAGES = "packages/*/pyproject.toml"
# Where the build hook puts the built parts and the copies in a source distribution, relative to
# the directory of the package, and the name under which it carries a description from outside
# that directory (hatch_build.py)
SOURCE_PACKAGE = "src/manypens"
README = "README.md"
# A requirement of a package of ManyPens in the metadata: its name and what follows it
MANYPENS_REQUIREMENT = re.compile(
    r"(?P<name>manypens(?:[-_.][a-z]+)*)\s*(?:\[[^\]]*\])?\s*(?P<rest>.*)"
)
# A file with a hashed name, as the build writes them: assets/name-hash.suffix, chunks/name-hash.js
HASHED_DIRECTORIES = ("assets/", "chunks/")  # nothing else is in them
HASHED = re.compile(r"(?:assets|chunks)/[\w.@-]+-[\w-]{8}\.[a-z\d]+")
ASSET_SUFFIXES = (".js", ".css", ".ttf", ".woff", ".woff2", ".svg", ".png")
BUNDLE_SUFFIXES = (".js", ".css", ".html")  # text the build generates
GENERATED_SUFFIXES = (".js", ".css")  # the minified bundle, see point 5 above
# The manifest every build of a part writes (build.manifest of Vite, web/scripts/build.mjs): the
# files with hashed names, and for a copied file its source, relative to the root of the build
MANIFEST = ".vite/manifest.json"
VITE_ROOT = "web"
# The kinds of files web/public holds; without a commit to compare with, nothing else is accepted
PUBLIC_SUFFIXES = (".png", ".ico", ".svg", ".webmanifest", ".js")
# Variables that point Git at another repository than the directory it is asked about
GIT_VARIABLES = (
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_CEILING_DIRECTORIES",
)  # fmt: skip
DIST_INFO_FILES = ("METADATA", "WHEEL", "RECORD")
ENTRY_POINTS = "entry_points.txt"  # of a package with scripts or entry points
# The rules of the hygiene check that are about the language; see point 5 above
LANGUAGE_RULES = frozenset(
    {check_clean.RULE_GERMAN_CHARS, check_clean.RULE_GERMAN_WORDS, check_clean.RULE_GERMAN_PATH}
)
WHEEL_NAME = re.compile(r"(?P<name>[A-Za-z\d_.]+)-(?P<version>[A-Za-z\d_.!+]+)(-[^-]+){3}\.whl")
SDIST_NAME = re.compile(r"(?P<name>[A-Za-z\d_.]+)-(?P<version>[A-Za-z\d_.!+]+)\.tar\.gz")


class UsageError(Exception):
    """Nothing could be checked: exit code 2."""


@dataclass(frozen=True)
class Finding:
    package: str
    member: str
    message: str

    def format(self) -> str:
        where = f"{self.package}: {self.member}" if self.member else self.package
        return f"{where}: {self.message}"


def normalized(name: str) -> str:
    """A name of a package as the package index compares them (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).lower()


@dataclass(frozen=True)
class Config:
    """What the pyproject.toml of one package of ManyPens says about it. Every path is a path in
    the repository: the package is built from its directory (packages/<name>), and takes the built
    web interface, the copies, and a description from outside that directory through the build
    hook (hatch_build.py, [tool.hatch.build.hooks.custom])."""

    name: str
    version: str
    directory: str  # packages/<name>
    license_files: tuple[str, ...]  # relative to the directory
    packages: tuple[str, ...]  # source directories of the wheel: packages/core/src/manypens
    wheel_excluded: tuple[str, ...]
    force_include: tuple[tuple[str, str], ...]  # (path in the repository, path in the wheel)
    built: tuple[str, ...]  # the directories of the built web interface
    copies: tuple[tuple[str, str], ...]  # (where the package carries it, the file it copies)
    readme: str | None  # the description, when it is outside the directory (README.md then)
    parts: tuple[Part, ...]
    entry_points: bool  # whether it has scripts or entry points (entry_points.txt)

    @classmethod
    def read(cls, root: Path, file: Path) -> Config:
        directory = file.parent.relative_to(root).as_posix()
        source = f"{directory}/{SOURCE_PACKAGE}"
        try:
            with file.open("rb") as f:
                data = tomllib.load(f)
            project = data["project"]
            hatch = data["tool"]["hatch"]
            targets = hatch["build"]["targets"]
            wheel, sdist = targets.get("wheel", {}), targets.get("sdist", {})
            hook = hatch["build"].get("hooks", {}).get("custom", {})
            readme = str(hook["readme"]).strip("/") if "readme" in hook else None
            config = cls(
                name=str(project["name"]),
                version=str(project["version"]),
                directory=directory,
                license_files=tuple(project.get("license-files", ())),
                packages=tuple(
                    f"{directory}/{str(p).strip('/')}" for p in wheel.get("packages", ())
                ),
                wheel_excluded=_anchored(wheel.get("exclude", ()), file, directory),
                force_include=tuple(
                    (f"{directory}/{str(source).strip('/')}", str(target).strip("/"))
                    for source, target in wheel.get("force-include", {}).items()
                ),
                built=tuple(f"{source}/{str(path).strip('/')}" for path in hook.get("built", {})),
                copies=tuple(
                    (f"{source}/{str(path).strip('/')}", str(origin).strip("/"))
                    for path, origin in hook.get("copies", {}).items()
                ),
                readme=readme if readme and not readme.startswith(directory + "/") else None,
                parts=(),
                entry_points=bool(project.get("scripts") or project.get("entry-points")),
            )
            config = dataclasses.replace(
                config, parts=tuple(part for part in PARTS if part.package == config.name)
            )
            excluded = set(_anchored(sdist.get("exclude", ()), file, directory))
        except (OSError, tomllib.TOMLDecodeError, KeyError, TypeError, AttributeError) as exc:
            raise UsageError(f"{file}: the build configuration cannot be read: {exc!r}") from exc
        if set(config.built) != {part.directory for part in config.parts}:
            raise UsageError(
                f"{file}: the build hook builds {sorted(config.built)}, but the parts of the "
                f"built web interface of {config.name} are "
                f"{sorted(part.directory for part in config.parts)}"
            )
        # Every file the hook carries is in a directory the source distribution leaves out of the
        # directory of the package, and every such directory holds one
        carried = {*config.built, *(target for target, _ in config.copies)}
        if not all(_under(path, sorted(excluded)) for path in carried) or not all(
            any(_under(path, [directory]) for path in carried) for directory in excluded
        ):
            raise UsageError(
                f"{file}: the source distribution excludes {sorted(excluded)}, but the build hook "
                f"puts {sorted(carried)} into it"
            )
        return config

    @classmethod
    def read_all(cls, root: Path) -> dict[str, Config]:
        """The configuration of every package of the repository, by its normalized name."""
        files = sorted(root.glob(PACKAGES))
        if not files:
            raise UsageError(f"{root}: no package of ManyPens ({PACKAGES})")
        configs = [cls.read(root, file) for file in files]
        return {normalized(config.name): config for config in configs}

    def is_built(self, path: str) -> bool:
        return _under(path, self.built)

    @property
    def dist_info_files(self) -> tuple[str, ...]:
        """The files of the .dist-info directory the build writes, besides the license files."""
        return (*DIST_INFO_FILES, *((ENTRY_POINTS,) if self.entry_points else ()))

    @property
    def file_name(self) -> str:
        """The name in the file names of the packages (the normalized name with underscores)."""
        return normalized(self.name).replace("-", "_")

    def copied_from(self, path: str) -> str | None:
        """The file of the repository a copy that the package carries at `path` comes from."""
        for target, origin in self.copies:
            if path == target or path.startswith(target + "/"):
                return origin + path[len(target) :]
        return None

    def _copied_to(self, path: str) -> str | None:
        """Where the package carries a copy of the file `path` of the repository."""
        for target, origin in self.copies:
            if path == origin or path.startswith(origin + "/"):
                return target + path[len(origin) :]
        return None

    def _in_package(self, path: str) -> str | None:
        for package in self.packages:
            if path.startswith(package + "/"):
                return f"{PurePosixPath(package).name}/{path[len(package) + 1 :]}"
        return None

    def in_wheel(self, path: str) -> str | None:
        """Where a file of the repository is in the wheel, or None if it is not part of it."""
        copy = self._copied_to(path)
        if copy is not None:
            return self._in_package(copy)
        for source, target in self.force_include:
            if path == source or path.startswith(source + "/"):
                return target + path[len(source) :]
        if _under(path, self.wheel_excluded):
            return None
        return self._in_package(path)

    def in_source_distribution(self, path: str) -> str | None:
        """Where a file of the repository is in the source distribution, or None."""
        copy = self._copied_to(path)
        if copy is not None:
            return copy[len(self.directory) + 1 :]
        if path == self.readme:
            return README
        if path == ".gitignore":
            return path  # hatchling packs the one at the top of the repository
        if not path.startswith(self.directory + "/") or self.is_built(path):
            return None
        if self.copied_from(path) is not None:
            return None
        return path[len(self.directory) + 1 :]

    def in_repository(self, member: str, kind: str, dist_info: str) -> str | None:
        """The path in the repository of a file of a package: where its content comes from, and
        the name the allow list of the hygiene check knows it by. None for a file that is in no
        place the build configuration fills."""
        if kind == "sdist":
            if member == "PKG-INFO":
                return member
            if member == README and self.readme is not None:
                return self.readme
            if member == ".gitignore":
                return member
            path = f"{self.directory}/{member}"
            return self.copied_from(path) or path
        if member.startswith(f"{dist_info}/licenses/"):
            return f"{self.directory}/{member[len(dist_info) + len('/licenses/') :]}"
        if member.startswith(f"{dist_info}/"):
            return member
        for source, target in self.force_include:
            if member == target or member.startswith(target + "/"):
                return source + member[len(target) :]
        for package in self.packages:
            top = PurePosixPath(package).name
            if member.startswith(top + "/"):
                path = f"{package}/{member[len(top) + 1 :]}"
                return self.copied_from(path) or path
        return None


def _anchored(patterns: Sequence[str], file: Path, directory: str) -> tuple[str, ...]:
    """Exclusions of the build as directories of the repository: only paths anchored at the
    directory of the package are understood."""
    for pattern in patterns:
        if not pattern.startswith("/") or set(pattern) & set("*?[]!"):
            raise UsageError(
                f"{file}: exclude pattern {pattern!r} is not a path from the package directory"
            )
    return tuple(f"{directory}/{pattern.strip('/')}" for pattern in patterns)


def _under(path: str, directories: Sequence[str]) -> bool:
    return any(path == d or path.startswith(d + "/") for d in directories)


@dataclass(frozen=True)
class Tree:
    """The files of the commit that is checked out: path -> id of the blob."""

    commit: str
    blobs: dict[str, str]

    @classmethod
    def read(cls, root: Path) -> Tree | str:
        """The tree of HEAD in `root`, or the reason why there is none to compare with."""

        environment = {k: v for k, v in os.environ.items() if k not in GIT_VARIABLES}

        def git(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                ["git", "-C", str(root), *args],
                capture_output=True,
                text=True,
                check=False,
                env=environment,
            )

        try:
            top = git("rev-parse", "--show-toplevel")
        except OSError:
            return "git is not installed"
        if top.returncode != 0:
            said = (top.stderr.strip().splitlines() or ["no answer"])[0]
            return f"{root} is not a Git work tree, or Git refuses to read it ({said})"
        if Path(top.stdout.strip()).resolve() != root.resolve():
            return f"{root} is not the root of a Git work tree"
        head = git("rev-parse", "HEAD")
        if head.returncode != 0:
            return f"{root} has no commit"
        listing = git("ls-tree", "-r", "-z", "HEAD")
        if listing.returncode != 0:
            return f"git ls-tree failed in {root}: {listing.stderr.strip()}"
        blobs = {}
        for entry in filter(None, listing.stdout.split("\0")):
            described, path = entry.split("\t", 1)
            _mode, kind, blob = described.split()
            if kind == "blob":
                blobs[path] = blob
        return cls(head.stdout.strip(), blobs)

    def _id(self, data: bytes) -> str:
        some = next(iter(self.blobs.values()), "")
        digest = hashlib.sha1 if len(some) == 40 else hashlib.sha256  # the ids of Git
        return digest(b"blob %d\0" % len(data) + data).hexdigest()

    def same(self, path: str, data: bytes) -> bool:
        return self._id(data) == self.blobs[path]

    def replaced(self, path: str, data: bytes) -> Tree:
        """The same tree with `data` as the content of `path`."""
        return Tree(self.commit, {**self.blobs, path: self._id(data)})


def blob_content(root: Path, blob: str) -> bytes:
    """The content of a blob of the repository in `root`."""
    environment = {k: v for k, v in os.environ.items() if k not in GIT_VARIABLES}
    run = subprocess.run(
        ["git", "-C", str(root), "cat-file", "blob", blob],
        capture_output=True,
        check=False,
        env=environment,
    )
    if run.returncode != 0:
        said = run.stderr.decode("utf-8", errors="replace").strip()
        raise UsageError(f"git cat-file failed in {root}: {said}")
    return run.stdout


def with_build_version(tree: Tree, root: Path, version: str) -> Tree:
    """The tree of the commit as the build of `version` changed it: the pyproject.toml of every
    package with its version line and its pins set to `version` (scripts/build_version.py
    --write), and nothing else."""
    files = sorted(path for path in tree.blobs if fnmatch.fnmatchcase(path, PACKAGES))
    if not files:
        raise UsageError(f"the commit {tree.commit[:12]} has no package ({PACKAGES})")
    for file in files:
        original = blob_content(root, tree.blobs[file])
        try:
            changed = with_version(original.decode("utf-8"), version).encode("utf-8")
        except (UnicodeDecodeError, VersionError) as exc:
            raise UsageError(f"--build-version: {file} of the commit: {exc}") from exc
        tree = tree.replaced(file, changed)
    return tree


@dataclass
class Package:
    """One package, unpacked: its files as they are named in the archive, without the directory
    of a source distribution, and the directory they were unpacked into."""

    file: Path
    kind: str  # "wheel" or "sdist"
    name: str
    version: str
    directory: Path
    files: list[str] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    # The files the build of the web interface generated, by their paths in the repository
    generated: set[str] = field(default_factory=set)

    def report(self, member: str, message: str) -> None:
        self.findings.append(Finding(self.file.name, member, message))

    def read(self, member: str) -> bytes:
        return (self.directory / member).read_bytes()

    @property
    def dist_info(self) -> str:
        return f"{self.name}-{self.version}.dist-info"


def packages_of(paths: Sequence[str]) -> list[Path]:
    found: list[Path] = []
    for given in paths:
        path = Path(given)
        if path.is_dir():
            entries = sorted(p for p in path.iterdir() if not p.name.startswith("."))
            inside = [p for p in entries if p.is_file() and p.name.endswith((".whl", ".tar.gz"))]
            if not inside:
                raise UsageError(f"{path}: no wheel (.whl) and no source distribution (.tar.gz)")
            if inside != entries:
                names = ", ".join(p.name for p in entries if p not in inside)
                raise UsageError(
                    f"{path}: holds more than packages ({names}): an upload of everything in the "
                    "directory would take it along"
                )
            found += inside
        elif not path.is_file():
            raise UsageError(f"{path}: no such file or directory")
        elif path.name.endswith((".whl", ".tar.gz")):
            found.append(path)
        else:
            raise UsageError(f"{path}: neither a wheel (.whl) nor a source distribution (.tar.gz)")
    if len({p.resolve() for p in found}) != len(found):
        raise UsageError("a package is named twice")
    return found


def _unsafe(member: str) -> bool:
    path = PurePosixPath(member)
    return path.is_absolute() or ".." in path.parts or "\\" in member or not path.parts


def unpack(file: Path, into: Path) -> Package:
    """Unpack a package. An archive that cannot be read is a UsageError; a member that is not a
    plain file inside the archive's own directory is a finding and is not unpacked."""
    into.mkdir(parents=True)
    wheel, sdist = WHEEL_NAME.fullmatch(file.name), SDIST_NAME.fullmatch(file.name)
    if wheel:
        package = Package(file, "wheel", wheel["name"], wheel["version"], into)
        try:
            with zipfile.ZipFile(file) as archive:
                broken = archive.testzip()
                if broken is not None:
                    raise UsageError(f"{file}: the archive is damaged at {broken}")
                for info in archive.infolist():
                    if info.is_dir():
                        continue
                    link = (info.external_attr >> 16) & 0o170000 == 0o120000
                    if _unsafe(info.filename) or link:
                        package.report(info.filename, "a link, or a path that leaves the archive")
                        continue
                    target = into / info.filename
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(archive.read(info))
                    package.files.append(info.filename)
        except (zipfile.BadZipFile, OSError, EOFError, RuntimeError) as exc:
            raise UsageError(f"{file}: not a readable wheel: {exc}") from exc
    elif sdist:
        package = Package(file, "sdist", sdist["name"], sdist["version"], into)
        top = f"{package.name}-{package.version}/"
        try:
            with tarfile.open(file, "r:gz") as archive:
                for member in archive.getmembers():
                    if member.isdir():
                        continue
                    if not member.isfile() or _unsafe(member.name):
                        package.report(member.name, "a link, or a path that leaves the archive")
                        continue
                    if not member.name.startswith(top):
                        package.report(member.name, f"outside the directory {top}")
                        continue
                    source = archive.extractfile(member)
                    assert source is not None
                    target = into / member.name[len(top) :]
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(source.read())
                    package.files.append(member.name[len(top) :])
        except (tarfile.TarError, OSError, EOFError) as exc:
            raise UsageError(f"{file}: not a readable source distribution: {exc}") from exc
    else:
        raise UsageError(f"{file}: the file name is not the name of a wheel or source distribution")
    if not package.files:
        raise UsageError(f"{file}: the archive holds no file")
    package.files.sort()
    return package


def _kind_of(member: str, kinds: dict[str, tuple[str, ...]]) -> str | None:
    for part in PurePosixPath(member).parts:
        if part in NEVER_EXCEPT:
            continue
        for kind, patterns in kinds.items():
            if any(fnmatch.fnmatchcase(part.lower(), pattern.lower()) for pattern in patterns):
                return kind
    return None


def check_content(package: Package, config: Config) -> None:
    """Points 3 and 4: what a package never holds, what a wheel does not hold, and the sizes."""
    size = package.file.stat().st_size
    if size > MAX_PACKAGE_BYTES:
        package.report("", f"{size} bytes, more than {MAX_PACKAGE_BYTES}")
    for member in package.files:
        kind = _kind_of(member, NEVER)
        if kind is not None:
            package.report(member, f"{kind}: never part of a package")
        length = (package.directory / member).stat().st_size
        if length > MAX_FILE_BYTES:
            package.report(member, f"{length} bytes, more than {MAX_FILE_BYTES}")
    if package.kind != "wheel":
        return
    info = package.dist_info
    tops = {PurePosixPath(p).name for p in config.packages}
    for member in package.files:
        top, _, rest = member.partition("/")
        if top == info:
            licenses = {f"licenses/{name}" for name in config.license_files}
            if rest not in config.dist_info_files and rest not in licenses:
                package.report(member, f"not expected in {info}")
        elif top not in tops:
            package.report(member, f"outside the package ({', '.join(sorted(tops))}) and {info}")
        elif kind := _kind_of(rest, WHEEL_ONLY_PACKAGE):
            package.report(member, f"{kind}: not part of a wheel")
    for name in (*config.dist_info_files, *(f"licenses/{n}" for n in config.license_files)):
        if f"{info}/{name}" not in package.files:
            package.report(f"{info}/{name}", "is missing")


def check_tree(package: Package, config: Config, tree: Tree) -> None:
    """Point 1: the files of the package are the files of the commit."""
    commit = tree.commit[:12]
    members = set(package.files)
    expected = {}
    if package.kind == "sdist":
        for path in tree.blobs:
            target = config.in_source_distribution(path)
            if target is not None:
                expected[target] = path
        generated = {"PKG-INFO"}
    else:
        for path in tree.blobs:
            target = config.in_wheel(path)
            if target is not None:
                expected[target] = path
        for name in config.license_files:
            expected[f"{package.dist_info}/licenses/{name}"] = f"{config.directory}/{name}"
        generated = {f"{package.dist_info}/{name}" for name in config.dist_info_files}
    origin = origins(package, config)
    for member in sorted(members):
        if member in generated or config.is_built(origin[member]):
            continue
        if member not in expected:
            package.report(
                member,
                f"not a file of the commit {commit}: untracked, ignored, or not committed",
            )
        elif expected[member] not in tree.blobs:
            package.report(member, f"{expected[member]} is not a file of the commit {commit}")
        elif not tree.same(expected[member], package.read(member)):
            package.report(
                member,
                f"differs from {expected[member]} of the commit {commit}: built from a work tree "
                "with changes that are not committed",
            )
    for member in sorted(set(expected) - members):
        package.report(member, f"is missing ({expected[member]} of the commit {commit})")
    for member in sorted(generated - members):
        package.report(member, "is missing")


def read_manifest(package: Package, member: str) -> tuple[dict[str, str | None], list[str]]:
    """The files a manifest of the build names (MANIFEST): file -> the source it was copied from
    (the path in the repository, for a file that is no script or style sheet), and what is wrong
    with the manifest."""
    try:
        data = json.loads(package.read(member).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return {}, [f"not a manifest of the build: {exc}"]
    if not isinstance(data, dict):
        return {}, ["not a manifest of the build: an object of entries is expected"]
    listed: dict[str, str | None] = {}
    problems: list[str] = []
    for key, entry in sorted(data.items()):
        if not isinstance(entry, dict) or not isinstance(entry.get("file"), str):
            problems.append(f"the entry {key!r} names no file")
            continue
        names = [entry["file"]]
        for field_name in ("css", "assets"):
            values = entry.get(field_name, [])
            if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                problems.append(f"the entry {key!r}: {field_name} is not a list of files")
                continue
            names += values
        source = entry.get("src")
        copied = None
        if isinstance(source, str) and not entry["file"].endswith(BUNDLE_SUFFIXES):
            copied = posixpath.normpath(posixpath.join(VITE_ROOT, source))
        for name in names:
            if copied is not None and name == entry["file"]:
                listed[name] = copied
            else:
                listed.setdefault(name, None)
    return listed, problems


def _named_in(text: str, rel: str) -> bool:
    """Whether `text` names the file `rel` by its whole name: a name that is only the end of a
    longer one (x-hash.js in index-hash.js) does not count."""
    name = re.escape(PurePosixPath(rel).name)
    return re.search(rf"(?<![\w.@-]){name}(?![\w.@-])", text) is not None


def origins(package: Package, config: Config) -> dict[str, str]:
    """Every file of a package by its path in the repository (Config.in_repository), or by its
    name in the package when it is in no place the build configuration fills."""
    return {
        member: config.in_repository(member, package.kind, package.dist_info) or member
        for member in package.files
    }


def check_built(package: Package, config: Config, tree: Tree | None) -> int:
    """Point 2: the directories of the built web interface hold what the build writes and
    nothing else. Fills package.generated; returns the number of files that could not be compared
    with the public files of a commit."""
    origin = origins(package, config)
    commit = tree.commit[:12] if tree is not None else ""
    not_compared = 0
    for part in config.parts:
        prefix = part.directory + "/"
        files = {path[len(prefix) :]: m for m, path in origin.items() if path.startswith(prefix)}
        for entry in (*part.entries, MANIFEST):
            if entry not in files:
                package.report(f"{part.directory}/{entry}", "the built web interface is missing")
        # The manifest of the build names every file with a hashed name that it wrote
        listed: dict[str, str | None] = {}
        if MANIFEST in files:
            listed, problems = read_manifest(package, files[MANIFEST])
            for problem in problems:
                package.report(files[MANIFEST], problem)
            for rel in sorted(listed):
                if rel in part.entries:
                    continue
                if not (HASHED.fullmatch(rel) and rel.endswith(ASSET_SUFFIXES)):
                    package.report(
                        files[MANIFEST],
                        f"names {rel}, which the build of the interface never writes",
                    )
                elif rel not in files:
                    package.report(f"{part.directory}/{rel}", "named by the manifest, but missing")
        # The bundle: the files with fixed names, and what they name, and what that names
        hashed = {
            rel
            for rel in files
            if HASHED.fullmatch(rel) and rel.endswith(ASSET_SUFFIXES) and rel in listed
        }
        reached = {entry for entry in part.entries if entry in files}
        unread = sorted(reached)
        while unread:
            rel = unread.pop()
            if not rel.endswith(BUNDLE_SUFFIXES):
                continue
            text = package.read(files[rel]).decode("utf-8", errors="replace")
            named = {other for other in hashed - reached if _named_in(text, other)}
            reached |= named
            unread += sorted(named)
        # The scripts and style sheets the build generated; the HTML page is checked as a whole
        package.generated |= {prefix + rel for rel in reached if rel.endswith(GENERATED_SUFFIXES)}
        package.generated |= {prefix + rel for rel in part.texts if rel in files}
        for rel, member in sorted(files.items()):
            if rel in part.entries or rel == MANIFEST:
                continue
            if rel.startswith(HASHED_DIRECTORIES):
                if not (HASHED.fullmatch(rel) and rel.endswith(ASSET_SUFFIXES)):
                    package.report(
                        member, "not a kind of file the build of the web interface writes"
                    )
                elif rel not in listed:
                    package.report(member, "not a file the manifest of the build names")
                elif rel not in reached:
                    package.report(member, "not named by any file of the built web interface")
                elif tree is not None and not rel.endswith(BUNDLE_SUFFIXES):
                    source = listed[rel]
                    if source is None:
                        package.report(member, "the manifest of the build names no source for it")
                    elif source not in tree.blobs:
                        package.report(
                            member, f"its source {source} is not a file of the commit {commit}"
                        )
                    elif not tree.same(source, package.read(member)):
                        package.report(
                            member, f"differs from its source {source} of the commit {commit}"
                        )
                continue
            source = f"{part.public}/{rel}" if part.public is not None else None
            if source is None:
                package.report(member, "not a file the build of the web interface writes")
            elif tree is None:
                if rel.endswith(PUBLIC_SUFFIXES):
                    not_compared += 1
                else:
                    package.report(member, "not a kind of file the built web interface holds")
            elif source not in tree.blobs:
                package.report(
                    member,
                    f"{source} is not a file of the commit {commit}: untracked, ignored, or not "
                    "committed",
                )
            elif not tree.same(source, package.read(member)):
                package.report(member, f"differs from {source} of the commit {commit}")
    return not_compared


def metadata_of(package: Package) -> tuple[str, Any] | None:
    member = "PKG-INFO" if package.kind == "sdist" else f"{package.dist_info}/METADATA"
    if member not in package.files:
        return None
    raw = package.read(member).decode("utf-8", errors="replace")
    return member, email.parser.Parser().parsestr(raw, headersonly=True)


def check_version(
    package: Package, config: Config, expected: str | None, source: str = "pyproject.toml says"
) -> None:
    """Point 6: file name, directory, and metadata agree; the metadata version is the pinned one;
    the version is `expected` (`source` names where it comes from)."""
    found = metadata_of(package)
    if found is None:
        package.report("", "has no metadata (PKG-INFO, or METADATA in the .dist-info directory)")
        return
    member, metadata = found
    if package.name != config.file_name:
        package.report(
            "", f"the file is named {package.name}, expected {config.file_name} ({config.name})"
        )
    if metadata["Name"] != config.name:
        package.report(member, f"Name: {metadata['Name']}, expected {config.name}")
    if metadata["Version"] != package.version:
        package.report(
            member, f"Version: {metadata['Version']}, but the file name says {package.version}"
        )
    if metadata["Metadata-Version"] != METADATA_VERSION:
        package.report(
            member,
            f"Metadata-Version: {metadata['Metadata-Version']}, expected {METADATA_VERSION} "
            "(the build backend pinned in pyproject.toml writes it)",
        )
    for requirement in metadata.get_all("Requires-Dist") or []:
        match = MANYPENS_REQUIREMENT.fullmatch(requirement.strip())
        if match is None:
            continue
        pin, _, _ = match["rest"].partition(";")
        if pin.replace(" ", "") != f"=={package.version}":
            package.report(
                member,
                f"Requires-Dist: {requirement}: a package of ManyPens requires the others in "
                f"exactly its own version (=={package.version})",
            )
    if expected is not None and package.version != expected:
        package.report("", f"version {package.version}, but {source} {expected}")


@contextlib.contextmanager
def _no_repository_above(directory: Path) -> Iterator[None]:
    """Keep Git from finding a repository for `directory`: the hygiene check lists the files of a
    directory outside a work tree itself, every one of them, which is what the unpacked content
    needs even if the temporary directory lies inside a repository or the environment names one
    (GIT_DIR, as in a hook of Git)."""
    before = {name: os.environ.get(name) for name in GIT_VARIABLES}
    for name in GIT_VARIABLES:
        os.environ.pop(name, None)
    os.environ["GIT_CEILING_DIRECTORIES"] = str(directory.resolve())
    try:
        yield
    finally:
        for name, value in before.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def check_hygiene(
    package: Package, config: Config, allow: Sequence[check_clean.AllowEntry], work: Path
) -> None:
    """Point 5: the hygiene check over the unpacked content, in the layout of the repository."""
    root, members = work / "layout", {}
    origin = origins(package, config)
    for member in package.files:
        if member == f"{package.dist_info}/RECORD":
            continue  # names, which are checked as the paths they are, and hashes
        path = origin[member]
        if _unsafe(path) or path in members:
            path = member
        members[path] = member
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(package.read(member))
    with _no_repository_above(work):
        hits = check_clean.scan_files(root, [], allow)
    for hit in hits:
        if hit.path in package.generated and hit.rule in LANGUAGE_RULES:
            continue
        # A finding in the name of a directory is reported under the directory
        member = members.get(hit.path, hit.path)
        package.report(f"{member}:{hit.line}:{hit.column}", f"{hit.rule}: {hit.text}")


def sha256(file: Path) -> str:
    digest = hashlib.sha256()
    with file.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def check(
    files: Sequence[Path],
    root: Path,
    *,
    compare: bool,
    required: bool,
    rules: Path | None,
    build_version: str | None = None,
) -> int:
    if build_version is not None and not compare:
        raise UsageError("--build-version needs the comparison with the commit (not --no-tree)")
    configs = Config.read_all(root)
    try:
        extension = check_clean.configured_extension(rules, root)
        check_clean.use_extension(extension)
        allow = check_clean.default_allow_list()
    except check_clean.ConfigError as exc:
        raise UsageError(f"hygiene check: {exc}") from exc
    rule_sets = [check_clean.BUILT_IN] + ([extension.name] if extension is not None else [])
    print(f"check_package: rule sets of the hygiene check: {', '.join(rule_sets)}")

    tree: Tree | None = None
    if not compare:
        print("check_package: not compared with the repository (--no-tree)")
    else:
        read = Tree.read(root)
        if isinstance(read, str) and required:
            raise UsageError(
                f"the packages cannot be compared with a commit: {read} (--require-tree)"
            )
        if isinstance(read, str):
            print(f"check_package: not compared with the repository: {read}")
        else:
            tree = read
            print(f"check_package: compared with the commit {tree.commit} of {root}")
            if build_version is not None:
                tree = with_build_version(tree, root, build_version)
                print(
                    "check_package: with the version and the pins of the pyproject.toml of the "
                    f"packages set to {build_version} (--build-version)"
                )

    findings: list[Finding] = []
    versions: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="check-package-") as temporary:
        for number, file in enumerate(files):
            work = Path(temporary) / str(number)
            package = unpack(file, work / "unpacked")
            size = file.stat().st_size
            print(f"{sha256(file)}  {file.name}  ({size} bytes, {len(package.files)} files)")
            versions[file.name] = package.version
            config = configs.get(normalized(package.name))
            if config is None:
                names = ", ".join(sorted(c.name for c in configs.values()))
                findings.append(
                    Finding(file.name, "", f"not a package of this repository ({names})")
                )
                continue
            if build_version is not None:
                check_version(package, config, build_version, "the build version is")
            else:
                check_version(package, config, config.version if tree is not None else None)
            check_content(package, config)
            if tree is not None:
                check_tree(package, config, tree)
            not_compared = check_built(package, config, tree)
            if not_compared:
                print(
                    f"check_package: {file.name}: {not_compared} file(s) of the built web "
                    "interface not compared with the public files of a commit"
                )
            check_hygiene(package, config, allow, work)
            findings += package.findings
    if len(set(versions.values())) > 1:
        described = ", ".join(f"{name}: {version}" for name, version in versions.items())
        findings.append(Finding("the packages", "", f"have different versions ({described})"))

    for finding in findings:
        print(finding.format())
    if findings:
        print(f"check_package: {len(findings)} finding(s) in {len(files)} package(s)")
        return 1
    print(f"check_package: {len(files)} package(s) clean")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Unpack wheels and source distributions and check what is in them."
    )
    parser.add_argument("paths", nargs="+", help="packages, or directories that hold them")
    parser.add_argument(
        "--root",
        type=Path,
        default=REPO_ROOT,
        help="the repository the packages were built from (default: the one of this script)",
    )
    how = parser.add_mutually_exclusive_group()
    how.add_argument(
        "--require-tree",
        action="store_true",
        help="exit with 2 if the packages cannot be compared with the commit (before an upload)",
    )
    how.add_argument(
        "--no-tree",
        action="store_true",
        help="do not compare the packages with the commit that is checked out",
    )
    parser.add_argument(
        "--build-version",
        metavar="VERSION",
        default=None,
        help=(
            "the packages were built from the commit with the version of pyproject.toml set to "
            "VERSION (scripts/build_version.py --write): expect VERSION, and accept exactly that "
            "change of pyproject.toml"
        ),
    )
    parser.add_argument(
        "--rules",
        type=Path,
        default=None,
        help=(
            "directory with additional rules of the hygiene check, outside the repository "
            f"(default: ${check_clean.RULES_ENV})"
        ),
    )
    args = parser.parse_args(argv)
    try:
        files = packages_of(args.paths)
        return check(
            files,
            args.root.resolve(),
            compare=not args.no_tree,
            required=args.require_tree,
            rules=args.rules,
            build_version=args.build_version,
        )
    except UsageError as exc:
        print(f"check_package: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
