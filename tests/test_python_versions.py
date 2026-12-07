"""The Python versions ManyPens names are the ones the continuous integration tests.

The classifiers in pyproject.toml name every Python version the package supports. The full run of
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

import yaml

ROOT = Path(__file__).resolve().parents[1]
CI = ROOT / ".github" / "workflows" / "ci.yml"
# The matrix value of a job that differs between the full and the slim run:
# ${{ fromJSON(github.event_name == 'workflow_dispatch' && '[full]' || '[slim]') }}
SIZES = re.compile(
    r"^\$\{\{ fromJSON\(github\.event_name == 'workflow_dispatch' && '(\[[^']*\])' "
    r"\|\| '(\[[^']*\])'\) \}\}$"
)


def classified() -> list[str]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    prefix = "Programming Language :: Python :: "
    found = [c.removeprefix(prefix) for c in project["classifiers"] if c.startswith(prefix)]
    return [v for v in found if re.fullmatch(r"3\.\d+", v)]


def minimum() -> str:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    found = re.fullmatch(r">=(3\.\d+)", project["requires-python"])
    assert found, project["requires-python"]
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
