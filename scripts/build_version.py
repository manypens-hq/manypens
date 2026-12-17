#!/usr/bin/env python3
"""Derive the version of a build of the packages and the image, and the tags of the image.

    build_version.py [--root DIR] [--write] edge
    build_version.py [--root DIR] [--write] pr NUMBER
    build_version.py [--root DIR] [--write] tag TAG
    build_version.py [--root DIR] promote TAG --published FILE

The workflow Packages (.github/workflows/packages.yml) builds the wheels, the source distributions,
and the Docker image in four channels. The packages of ManyPens (packages/*/: manypens-core,
manypens-draw, manypens-projects, the suite manypens) share one version: the pyproject.toml of each
says it, and each pins the others it needs to exactly that version (manypens-core==X.Y.Z), so that
the packages of one version are only ever installed together. That version stays the source of every
release; the channels that are not a release get a development version that is derived when they are
built and never committed:

    channel  started by                  version                  image tags
    pr       a push to a pull request    X.Y.Z.devN+prP.gHASH     pr-P, pr-P-HASH
    edge     a push to main              X.Y.Z.devN+gHASH         edge
    rc       the tag vX.Y.ZrcK           X.Y.ZrcK                 X.Y.ZrcK
    stable   the tag vX.Y.Z              X.Y.Z                    X.Y.Z-candidate

pr-P moves to the newest push of the pull request; pr-P-HASH stays with its commit, so that every
image of a pull request keeps a tag that names it.

The image of a release is pushed as X.Y.Z-candidate only. It gets its tags X.Y.Z and latest when
the GitHub release of the tag is published, after the upload to the package index: `promote TAG`
says which. FILE holds the tags of the GitHub releases that are published and not marked as
pre-releases, one per line (the workflow asks the API for them when it runs). The release has to
be one of them, or nothing is promoted: a run that is started again (Re-run jobs) gets the event
of the first run, even after the release was turned back into a draft, marked as a pre-release,
or deleted. "latest" goes to the release only if no newer release is published. A tag alone does
not count: a newer tag whose release is not published (or never will be) does not keep "latest"
from the release that is published now, and a fix of an older release gets its own tag alone.

"pyproject.toml" below means the files of all packages, which have to agree: a version line that
differs between them, or a pin to another version than the one of its file, is refused.

For pr and edge, X.Y.Z is the release of pyproject.toml, or the one after it (the last number
raised by one) once the tag of that release exists: a development version of a release that is
out would sort before it. N is the number of commits since the newest release tag (vX.Y.Z, a
release candidate does not count) that HEAD contains, or of all commits without one, so a later
commit of main gets a higher version. A repository without any release tag is refused: in a clone
without its tags (git fetch --tags fetches them) the version would be lower than the releases
that are out. HASH is the first 12 hex digits of the commit (HEAD), P the
number of the pull request. The part after "+" is a local version label (PEP 440): it tells the
builds of the same N apart and keeps them from ever looking like a release.

A tag builds the version it names, and it has to be a tag of the commit that is checked out
(HEAD). vX.Y.Z has to be the version of pyproject.toml, exactly; a release is never built from a
commit whose pyproject.toml says something else. vX.Y.ZrcK is accepted when pyproject.toml says
X.Y.Z (the release the candidate is for) or exactly X.Y.ZrcK. Any other tag is refused. `promote`
takes only a release tag vX.Y.Z, with the same checks.

Every derived version is a valid PEP 440 version in its normalized form. A release candidate is
refused once its release or a newer one is out. A development version is higher than the newest
release tag in the history of HEAD (on main the newest release, on the branch of a fix of an older
release the newest of that line); it sorts before the release candidates of the same X.Y.Z, as
PEP 440 orders them.

The output is one line per value, for $GITHUB_OUTPUT:

    channel=edge
    version=0.1.1.dev3+g0123456789ab
    docker_tags=edge
    packages=manypens manypens-core manypens-draw manypens-projects
    files=manypens-0.1.1.dev3+g0123456789ab-py3-none-any.whl manypens-0.1.1.dev3+g... (and so on)

packages names the packages of the work tree (sorted), files the wheel and the source
distribution that the build of each has (sorted as `LC_ALL=C sort` sorts them): the files that
the workflow expects, nothing more and nothing less. promote builds nothing and says neither.

Without --write nothing is written. With it the version is put into the pyproject.toml of every
package in the work tree, unless it is there already: into the one line `version = "..."` of the
table [project], and into every pin to a package of ManyPens (PIN); nothing else of the files
changes. scripts/check_package.py --build-version VERSION accepts exactly that change when it
compares the packages with the commit (with_version below is the change both use). uv.lock is not
written: it keeps the version of the commit, which the build does not read. On an error nothing
is written, and the exit code is 1 (2 for wrong usage, and for --write with promote, which builds
nothing).

The script needs the history and the tags of the repository: a shallow clone is refused (in a
workflow, check out with fetch-depth: 0).
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = "pyproject.toml"
PACKAGES = "packages/*/pyproject.toml"  # the packages of ManyPens, which share the version
HASH_DIGITS = 12
_NUMBER = r"(?:0|[1-9]\d*)"
RELEASE = re.compile(rf"(?P<release>{_NUMBER}\.{_NUMBER}\.{_NUMBER})")
CANDIDATE = re.compile(rf"{RELEASE.pattern}rc(?P<candidate>{_NUMBER})")
# The one line of pyproject.toml that holds the version of the project
VERSION_LINE = re.compile(r'^version = "(?P<version>[^"\n]*)"$', re.MULTILINE)
TABLE = re.compile(r"^\[[^\n]*\]$", re.MULTILINE)
# A requirement of exactly one version of a package of ManyPens, as a string of pyproject.toml:
# "manypens-core==0.4.0", "manypens-core[postgres]==0.4.0"
PIN = re.compile(r'"(?P<name>manypens(?:-[a-z]+)*(?:\[[a-z,-]+\])?)==(?P<version>[^";\s]*)"')
# Variables that point Git at another repository than the directory it is asked about
GIT_VARIABLES = (
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_CEILING_DIRECTORIES",
)  # fmt: skip


class VersionError(Exception):
    """No version can be derived: exit code 1."""


@dataclass(frozen=True)
class Build:
    channel: str
    version: str
    docker_tags: tuple[str, ...]

    def lines(self) -> list[str]:
        return [
            f"channel={self.channel}",
            f"version={self.version}",
            f"docker_tags={' '.join(self.docker_tags)}",
        ]


def release_of(text: str) -> tuple[int, int, int]:
    x, y, z = (int(part) for part in text.split("."))
    return x, y, z


def version_line(text: str) -> re.Match[str]:
    """The line `version = "..."` of the table [project]: exactly one in the file, and in that
    table."""
    found = list(VERSION_LINE.finditer(text))
    if len(found) != 1:
        raise VersionError(f'{PYPROJECT} has {len(found)} lines `version = "..."`, expected one')
    tables = [(m.start(), m.group()) for m in TABLE.finditer(text)]
    table = [name for start, name in tables if start < found[0].start()]
    if not table or table[-1] != "[project]":
        raise VersionError(f'the line `version = "..."` of {PYPROJECT} is not in [project]')
    return found[0]


def with_version(text: str, version: str) -> str:
    """The text of a pyproject.toml with its version line and its pins to the other packages of
    ManyPens set to `version`, and nothing else changed. A pin has to name the version of the file
    before the change."""
    line = version_line(text)
    for pin in PIN.finditer(text):
        if pin["version"] != line["version"]:
            raise VersionError(
                f"{PYPROJECT} pins {pin['name']}=={pin['version']}, but its version is "
                f"{line['version']}: the packages of ManyPens pin each other to their own version"
            )
    changed = f'{text[: line.start()]}version = "{version}"{text[line.end() :]}'
    return PIN.sub(lambda pin: f'"{pin["name"]}=={version}"', changed)


def package_files(root: Path) -> list[Path]:
    """The pyproject.toml of every package of ManyPens in `root`."""
    files = sorted(root.glob(PACKAGES))
    if not files:
        raise VersionError(f"{root} has no package ({PACKAGES})")
    return files


def package_names(root: Path) -> list[str]:
    """The names of the packages of ManyPens in `root`, sorted."""
    names = []
    for file in package_files(root):
        try:
            names.append(tomllib.loads(file.read_text(encoding="utf-8"))["project"]["name"])
        except (OSError, tomllib.TOMLDecodeError, KeyError) as exc:
            raise VersionError(f"{file} names no package: {exc}") from exc
    return sorted(names)


def distribution_files(names: Sequence[str], version: str) -> list[str]:
    """The wheel and the source distribution of each package in `version`, sorted: the file names
    a build backend gives them (the name normalized with underscores, PEP 427 and PEP 625)."""
    files = []
    for name in names:
        stem = re.sub(r"[-_.]+", "_", name).lower()
        files += [f"{stem}-{version}-py3-none-any.whl", f"{stem}-{version}.tar.gz"]
    return sorted(files)


class Repository:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._environment = {k: v for k, v in os.environ.items() if k not in GIT_VARIABLES}

    def git(self, *args: str) -> str:
        try:
            run = subprocess.run(
                ["git", "-C", str(self.root), *args],
                capture_output=True,
                text=True,
                check=False,
                env=self._environment,
            )
        except OSError as exc:
            raise VersionError(f"git cannot be run: {exc}") from exc
        if run.returncode != 0:
            said = (run.stderr.strip().splitlines() or ["no answer"])[0]
            raise VersionError(f"git {' '.join(args)} failed in {self.root}: {said}")
        return run.stdout.strip()

    def check_history(self) -> None:
        if self.git("rev-parse", "--is-shallow-repository") != "false":
            raise VersionError(
                f"{self.root} is a shallow clone: the version needs the whole history and the "
                "tags (in a workflow: fetch-depth: 0)"
            )

    def head(self) -> str:
        return self.git("rev-parse", "HEAD")

    def tags(self, *, merged: bool) -> list[str]:
        args = ["tag", "--list", "v*"] + (["--merged", "HEAD"] if merged else [])
        return [tag for tag in self.git(*args).splitlines() if tag]

    def commits_since(self, tag: str | None) -> int:
        return int(self.git("rev-list", "--count", f"{tag}..HEAD" if tag else "HEAD"))


def releases(tags: Sequence[str]) -> dict[tuple[int, int, int], str]:
    """The release tags (vX.Y.Z) by their release."""
    found = {}
    for tag in tags:
        match = RELEASE.fullmatch(tag.removeprefix("v")) if tag.startswith("v") else None
        if match:
            found[release_of(match["release"])] = tag
    return found


def project_version(root: Path) -> str:
    """The version of the packages: the same in every pyproject.toml, and every pin names it."""
    versions = {}
    for file in package_files(root):
        name = file.relative_to(root).as_posix()
        try:
            text = file.read_text(encoding="utf-8")
            version = version_line(text)["version"]
            with_version(text, version)  # the pins
        except OSError as exc:
            raise VersionError(f"{file} cannot be read: {exc}") from exc
        except VersionError as exc:
            raise VersionError(f"{name}: {exc}") from exc
        versions[name] = version
    if len(set(versions.values())) > 1:
        described = ", ".join(f"{name} says {version}" for name, version in versions.items())
        raise VersionError(f"the packages have different versions: {described}")
    return next(iter(versions.values()))


def derive(
    repository: Repository,
    channel: str,
    argument: str | None,
    published: Sequence[str] = (),
) -> Build:
    """The version and the image tags of a build of HEAD in `channel` (edge, pr, or tag), or the
    tags the image of a release gets when it is published (promote); `published`: the tags of the
    published releases, for promote."""
    repository.check_history()
    project = project_version(repository.root)
    released = releases(repository.tags(merged=False))
    newest = max(released, default=None)

    if channel in ("tag", "promote"):
        tag = argument or ""
        if tag not in repository.tags(merged=False):
            raise VersionError(f"{tag!r} is not a tag of the repository")
        if repository.git("rev-parse", f"refs/tags/{tag}^{{commit}}") != repository.head():
            raise VersionError(f"the tag {tag} is not the commit that is checked out (HEAD)")
        stable = RELEASE.fullmatch(tag[1:]) if tag.startswith("v") else None
        candidate = CANDIDATE.fullmatch(tag[1:]) if tag.startswith("v") else None
        if stable:
            if project != stable.group():
                raise VersionError(
                    f"the tag {tag} is not the version of {PYPROJECT} ({project}): a release is "
                    f"built from a commit whose {PYPROJECT} has its version"
                )
            if channel == "tag":
                # Its tags X.Y.Z and latest come when the release is published (promote)
                return Build("stable", project, (f"{project}-candidate",))
            if tag not in published:
                raise VersionError(
                    f"the release of the tag {tag} is not among the published releases (a draft, "
                    "a pre-release, or deleted): nothing to promote"
                )
            newest_published = max(releases(published), default=None)
            if newest_published is not None and release_of(project) < newest_published:
                # A fix of an older release: "latest" stays with the newest one
                return Build("stable", project, (project,))
            return Build("stable", project, (project, "latest"))
        if channel == "promote":
            raise VersionError(f"the tag {tag!r} is not a release (vX.Y.Z): nothing to promote")
        if candidate:
            version = candidate.group()
            if project not in (candidate["release"], version):
                raise VersionError(
                    f"the tag {tag} is a release candidate of {candidate['release']}, but "
                    f"{PYPROJECT} says {project} (expected {candidate['release']} or {version})"
                )
            if newest is not None and release_of(candidate["release"]) <= newest:
                raise VersionError(
                    f"the tag {tag} is a release candidate of {candidate['release']}, but the "
                    f"tag {released[newest]} is out already"
                )
            return Build("rc", version, (version,))
        raise VersionError(
            f"the tag {tag!r} is neither a release (vX.Y.Z) nor a release candidate (vX.Y.ZrcN)"
        )

    base = RELEASE.match(project)
    if base is None or not (base.group() == project or CANDIDATE.fullmatch(project)):
        raise VersionError(
            f"{PYPROJECT} says {project}: a development version is derived from X.Y.Z or X.Y.ZrcN"
        )
    if newest is None:
        raise VersionError(
            f"{repository.root} has no release tag (vX.Y.Z): a development version is counted "
            "from the newest release, so without the tags it would be too low (git fetch --tags)"
        )
    release = release_of(base["release"])
    if release in released:
        release = (release[0], release[1], release[2] + 1)
    # The newest release in the history of HEAD: on main the newest of all, on the branch of a
    # fix of an older release the newest of that line
    since = max(releases(repository.tags(merged=True)), default=None)
    if since is not None and release <= since:
        raise VersionError(
            f"{PYPROJECT} says {project}, but the tag {released[since]} is newer: a "
            "development version has to be higher than the newest release"
        )
    commits = repository.commits_since(released[since] if since is not None else None)
    digits = repository.head()[:HASH_DIGITS]
    if not re.fullmatch(rf"[0-9a-f]{{{HASH_DIGITS}}}", digits):
        raise VersionError(f"HEAD is not a commit id: {digits!r}")
    public = f"{release[0]}.{release[1]}.{release[2]}.dev{commits}"
    if channel == "edge":
        return Build("edge", f"{public}+g{digits}", ("edge",))
    if channel == "pr":
        if argument is None or not re.fullmatch(r"[1-9]\d*", argument):
            raise VersionError(f"the number of the pull request is not a number: {argument!r}")
        tags = (f"pr-{argument}", f"pr-{argument}-{digits}")
        return Build("pr", f"{public}+pr{argument}.g{digits}", tags)
    raise VersionError(f"unknown channel {channel!r}")


def write(root: Path, version: str) -> list[str]:
    """Put `version` into the pyproject.toml of every package; the files that changed. Every file
    is changed in memory first, so that an error writes none of them."""
    changes = []
    for file in package_files(root):
        text = file.read_text(encoding="utf-8")
        changed = with_version(text, version)
        if changed != text:
            changes.append((file, changed))
    for file, changed in changes:
        file.write_text(changed, encoding="utf-8")
    return [file.relative_to(root).as_posix() for file, _ in changes]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Derive the version of a build and the tags of its image."
    )
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="the repository")
    parser.add_argument(
        "--write",
        action="store_true",
        help="put the version into the pyproject.toml of the packages",
    )
    channels = parser.add_subparsers(dest="channel", required=True, metavar="CHANNEL")
    channels.add_parser("edge", help="a push to main")
    channels.add_parser("pr", help="a push to a pull request").add_argument("number")
    channels.add_parser("tag", help="a tag vX.Y.Z or vX.Y.ZrcN").add_argument("tag")
    promote = channels.add_parser("promote", help="the tags of the image of a published release")
    promote.add_argument("tag", help="vX.Y.Z")
    promote.add_argument(
        "--published",
        type=Path,
        required=True,
        help="a file with the tags of the published releases that are not pre-releases",
    )
    args = parser.parse_args(argv)
    if args.write and args.channel == "promote":
        parser.error("--write builds a version; promote builds nothing")
    root = args.root.resolve()
    argument = getattr(args, "number", None) or getattr(args, "tag", None)
    try:
        published: list[str] = []
        if args.channel == "promote":
            try:
                published = args.published.read_text(encoding="utf-8").split()
            except OSError as exc:
                raise VersionError(f"{args.published} cannot be read: {exc}") from exc
        build = derive(Repository(root), args.channel, argument, published)
        if args.write:
            for name in write(root, build.version):
                print(f"build_version: {name} now says {build.version}", file=sys.stderr)
    except VersionError as exc:
        print(f"build_version: error: {exc}", file=sys.stderr)
        return 1
    for line in build.lines():
        print(line)
    if args.channel != "promote":
        try:
            names = package_names(root)
        except VersionError as exc:
            print(f"build_version: error: {exc}", file=sys.stderr)
            return 1
        print(f"packages={' '.join(names)}")
        print(f"files={' '.join(distribution_files(names, build.version))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
