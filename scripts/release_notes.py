#!/usr/bin/env python3
"""Write the text of the GitHub release of a tag.

    release_notes.py [--changelog FILE] [--replaced] VERSION

The workflow Packages (.github/workflows/packages.yml) creates a GitHub release for every tag
vX.Y.Z and vX.Y.ZrcN, with the wheel and the source distribution of every package (packages/*:
the suite manypens and the packages it installs) and SHA256SUMS attached. This
script writes its text to standard output: how to install the version (the Python package and the
Docker image), how to check the attached files, and the section of the version in the changelog
(the file CHANGELOG.md of the repository), if it has one. A release candidate takes the section of
its own version, else the one of the release it is for.

A release candidate is installed from the wheels attached to its release: its release is published
at once, before its files are uploaded to the package index by hand. A release is installed from
the package index, where it is uploaded by hand before its draft is published.

The text says that the attached files were built by the workflow of the tag and how to verify
their attestation. Usually the maintainer uploads exactly these files to the package index. Only
when they cannot be taken, the maintainer uploads files of their own and replaces the attached
files of the draft with them (docs/development.md, "A release"); the attestation of the workflow
does not cover these. With --replaced the text says
instead that the attached files are the ones on the package index, with their SHA-256 sums in
SHA256SUMS. A release candidate whose files cannot be taken is replaced by the next release
candidate, with a tag of its own, so --replaced refuses a release candidate.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CHANGELOG = REPO_ROOT / "CHANGELOG.md"
REPOSITORY = "https://github.com/manypens-hq/manypens"
IMAGE = "ghcr.io/manypens-hq/manypens"
STABLE = re.compile(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)")
CANDIDATE = re.compile(rf"(?P<release>{STABLE.pattern})rc(?:0|[1-9]\d*)")
HEADING = re.compile(r"^## (?P<title>[^\n]*)$", re.MULTILINE)


def package_names(root: Path = REPO_ROOT) -> list[str]:
    """The packages of ManyPens (packages/*/pyproject.toml), sorted: the suite manypens first."""
    return sorted(
        tomllib.loads(file.read_text(encoding="utf-8"))["project"]["name"]
        for file in root.glob("packages/*/pyproject.toml")
    )


def wheel_name(package: str, version: str) -> str:
    """The file name of the wheel of a package (its name with underscores, PEP 427)."""
    return f"{re.sub(r'[-_.]+', '_', package).lower()}-{version}-py3-none-any.whl"


def section(changelog: str, version: str) -> str | None:
    """The text under the heading of `version` (`## X.Y.Z` or `## X.Y.Z - date`), up to the next
    heading of the same level; None if there is no such heading."""
    headings = list(HEADING.finditer(changelog))
    for number, heading in enumerate(headings):
        title = heading["title"].strip()
        if title == version or title.startswith(f"{version} "):
            end = headings[number + 1].start() if number + 1 < len(headings) else len(changelog)
            return changelog[heading.end() : end].strip()
    return None


def notes(
    version: str,
    changelog: str,
    *,
    replaced: bool = False,
    packages: Sequence[str] | None = None,
) -> str:
    """The text of the release of `version`; `replaced`: the attached files are the ones uploaded
    to the package index, not those of the workflow; `packages`: the packages of the release (by
    default those of the repository)."""
    candidate = CANDIDATE.fullmatch(version)
    if candidate is None and not STABLE.fullmatch(version):
        raise ValueError(f"{version!r} is neither a release nor a release candidate")
    if candidate and replaced:
        raise ValueError(
            f"{version} is a release candidate: its files are never replaced, the next release "
            "candidate takes their place"
        )
    tag = f"v{version}"
    wheels = [wheel_name(package, version) for package in packages or package_names()]
    lines = [f"ManyPens {version}", ""]
    if candidate:
        lines += [
            "**A release candidate, for trials: not for production.** Install it from the wheels "
            "attached to this release.",
            "",
        ]
    lines += ["## Install", ""]
    if candidate:
        lines += [
            "Download the wheels (`.whl`) and SHA256SUMS of this release into one directory, then:",
            "",
            "```bash",
            # shasum (of Perl) is there on macOS and on most Linux systems; sha256sum is not on
            # every macOS, so it is named below for a Linux system without Perl
            "shasum -a 256 --check --ignore-missing SHA256SUMS",
            "python3 -m venv ~/manypens-venv",
            "source ~/manypens-venv/bin/activate",
            "pip install " + " ".join(f'"./{wheel}"' for wheel in wheels),
            "```",
            "",
            "On a Linux system without `shasum` (it comes with Perl), "
            "`sha256sum --check --ignore-missing SHA256SUMS` checks the same.",
        ]
    else:
        lines += [
            "```bash",
            "python3 -m venv ~/manypens-venv",
            "source ~/manypens-venv/bin/activate",
            f'pip install "manypens=={version}"',
            "```",
        ]
    lines += [
        "",
        f"Docker image: `{IMAGE}:{version}` (linux/amd64 and linux/arm64), see "
        f"[Installation]({REPOSITORY}/blob/{tag}/docs/installation.md).",
        "",
    ]
    if replaced:
        lines.append(
            "The attached files are the ones published on the package index (PyPI); their "
            "SHA-256 sums are in SHA256SUMS."
        )
    else:
        lines.append(
            "The attached files were built and checked by the workflow of this tag. The build "
            f"provenance of each can be verified with `gh attestation verify {wheels[0]} --repo "
            "manypens-hq/manypens` (and so on for the others)."
        )
    lines += ["", "## Changes", ""]
    text = section(changelog, version)
    if text is None and candidate:
        text = section(changelog, candidate["release"])
    lines.append(text or f"See the [changelog]({REPOSITORY}/blob/{tag}/CHANGELOG.md).")
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the text of the GitHub release of a tag.")
    parser.add_argument("version", help="X.Y.Z or X.Y.ZrcN")
    parser.add_argument("--changelog", type=Path, default=CHANGELOG, help="the changelog")
    parser.add_argument(
        "--replaced",
        action="store_true",
        help="the attached files are the ones uploaded to the package index, not the workflow's",
    )
    args = parser.parse_args(argv)
    try:
        changelog = args.changelog.read_text(encoding="utf-8")
        sys.stdout.write(notes(args.version, changelog, replaced=args.replaced))
    except (OSError, ValueError) as exc:
        print(f"release_notes: error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
