"""Check a release on the package index after its upload: every package has its wheel and its
source distribution of the version there, and the packages came in the order of the upload, the
suite manypens last.

    uv run python scripts/check_upload.py 0.4.0
    uv run python scripts/check_upload.py --index https://test.pypi.org 0.4.0.dev1

The packages are the ones of packages/*/pyproject.toml. Each package must have been uploaded
completely before the first file of the next one, so that the index never offered a package
before the packages it requires. The script reads the JSON API of the index and changes nothing;
the exit code is 0 if everything is there in that order, 1 if not, 2 for wrong usage.
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INDEX = "https://pypi.org"
SUITE = "manypens"
TIMEOUT_S = 30

# The files of a version on the index: (file name, time of the upload), None if the index does not
# have the version
Fetch = Callable[[str, str, str], list[tuple[str, datetime]] | None]


def upload_order(root: Path = ROOT) -> list[str]:
    """The names of the packages in the order of the upload: the others sorted, the suite last."""
    names = sorted(
        tomllib.loads(path.read_text(encoding="utf-8"))["project"]["name"]
        for path in root.glob("packages/*/pyproject.toml")
    )
    return [name for name in names if name != SUITE] + [SUITE]


def expected_files(name: str, version: str) -> set[str]:
    """The wheel and the source distribution of a package, as their files are named."""
    stem = name.replace("-", "_")
    return {f"{stem}-{version}-py3-none-any.whl", f"{stem}-{version}.tar.gz"}


def fetch(index: str, name: str, version: str) -> list[tuple[str, datetime]] | None:
    """The files of `version` of the package `name` on `index`, from its JSON API."""
    url = f"{index.rstrip('/')}/pypi/{urllib.parse.quote(name)}/{urllib.parse.quote(version)}/json"
    if not url.startswith("https://"):
        raise ValueError(f"the index is no HTTPS address: {index}")
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT_S) as response:
            data = json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise
    return [
        (entry["filename"], datetime.fromisoformat(entry["upload_time_iso_8601"]))
        for entry in data.get("urls", [])
    ]


def problems(
    version: str, index: str = INDEX, names: list[str] | None = None, get: Fetch | None = None
) -> tuple[list[str], list[str]]:
    """The files found, one line each in the order of the upload, and what is wrong: a package or
    a file missing, or a package whose first file came before the last file of the one before."""
    get = get or fetch
    found, wrong = [], []
    previous: tuple[str, datetime] | None = None
    for name in names or upload_order():
        files = get(index, name, version)
        if files is None:
            wrong.append(f"{name} {version} is not on the index")
            previous = None
            continue
        times = {file: time for file, time in files if file in expected_files(name, version)}
        missing = sorted(expected_files(name, version) - set(times))
        if missing:
            wrong.append(f"{name} {version} lacks {', '.join(missing)}")
        for file, time in sorted(times.items(), key=lambda item: item[1]):
            found.append(f"{time.isoformat()}  {file}")
        if not times:
            previous = None
            continue
        if previous is not None and min(times.values()) < previous[1]:
            wrong.append(f"{name} was uploaded before {previous[0]} was complete")
        previous = (name, max(times.values()))
    return found, wrong


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("version", help="the version of the release, e.g. 0.4.0 or 0.4.0rc2")
    parser.add_argument("--index", default=INDEX, help=f"the package index (default {INDEX})")
    args = parser.parse_args(argv)
    try:
        found, wrong = problems(args.version, args.index)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"check_upload: the index could not be read: {error!r}", file=sys.stderr)
        return 1
    if found:
        print("\n".join(found))
    if wrong:
        print("\n".join(f"check_upload: {line}" for line in wrong), file=sys.stderr)
        return 1
    print(
        f"check_upload: every package of {args.version} is on the index, in the order of the upload"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
