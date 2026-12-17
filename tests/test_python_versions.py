"""The Python versions ManyPens names are the ones the continuous integration tests.

The classifiers in the pyproject.toml of every package (packages/*/) name every Python version
the packages support, the same in each. The full run of
the continuous integration (workflow_dispatch) runs the installation test (on Linux, and on macOS if
asked for) with each of them, and with no other, and the Python tests with the oldest and the newest
of them; the slim run (push, pull request) runs both with the oldest one alone, the minimum of
requires-python. (Which databases the Python tests use with which version:
tests/test_ci_workflow.py.)
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
CI = ROOT / ".github" / "workflows" / "ci.yml"
# The matrix value of a job that differs between the full and the slim run:
# ${{ fromJSON(github.event_name == 'workflow_dispatch' && '[full]' || '[slim]') }}
SIZES = re.compile(
    r"^\$\{\{ fromJSON\(github\.event_name == 'workflow_dispatch' && '(\[[^']*\])' "
    r"\|\| '(\[[^']*\])'\) \}\}$"
)


def projects() -> list[dict[str, Any]]:
    """The [project] tables of the packages, which all name the same Python versions."""
    return [
        tomllib.loads(path.read_text(encoding="utf-8"))["project"]
        for path in sorted((ROOT / "packages").glob("*/pyproject.toml"))
    ]


def classified() -> list[str]:
    prefix = "Programming Language :: Python :: "
    per_package = []
    for project in projects():
        found = [c.removeprefix(prefix) for c in project["classifiers"] if c.startswith(prefix)]
        per_package.append([v for v in found if re.fullmatch(r"3\.\d+", v)])
    assert per_package
    assert all(found == per_package[0] for found in per_package), per_package
    return per_package[0]


def minimum() -> str:
    required = {project["requires-python"] for project in projects()}
    assert len(required) == 1, required
    (only,) = required
    found = re.fullmatch(r">=(3\.\d+)", only)
    assert found, only
    return found.group(1)


def sizes(job: str) -> tuple[list[str], list[str]]:
    """The Python versions of a job in the full and in the slim run."""
    matrix = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"][job]["strategy"]["matrix"]
    value = matrix["python-version"]
    if isinstance(value, list):  # a job of the full run alone
        return [str(v) for v in value], []
    found = SIZES.fullmatch(value)
    assert found, value
    return yaml.safe_load(found.group(1)), yaml.safe_load(found.group(2))


def key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def test_the_full_run_tests_every_classified_version_and_the_slim_run_the_oldest() -> None:
    versions = classified()
    assert versions == sorted(versions, key=key)
    assert versions[0] == minimum() == "3.12"
    assert "3.14" in versions
    full, slim = sizes("install")
    assert full == versions
    assert slim == [minimum()]
    # The Python tests: the oldest and the newest version (the ones between run in the installation
    # test)
    full, slim = sizes("unit")
    assert full == [versions[0], versions[-1]]
    assert slim == [minimum()]
    macos, only_full = sizes("install-macos")
    assert macos == versions
    assert only_full == []


def test_the_sizes_of_a_matrix_are_read_as_they_are_written() -> None:
    value = (
        "${{ fromJSON(github.event_name == 'workflow_dispatch' && '[\"3.12\", \"3.13\"]' "
        "|| '[\"3.12\"]') }}"
    )
    found = SIZES.fullmatch(value)
    assert found
    assert (yaml.safe_load(found.group(1)), yaml.safe_load(found.group(2))) == (
        ["3.12", "3.13"],
        ["3.12"],
    )
