"""Nothing in the repository uploads the package to a package index.

The workflow Packages (.github/workflows/packages.yml) builds, checks, and attests the wheel and
the source distribution and attaches them to the GitHub release of a tag; a maintainer uploads
exactly these files to the package index by hand (the development guide, "A release"). Checked
here, without a network: no workflow (composite actions included), no script, and no code or
configuration in the root of the repository runs an upload tool or names the upload address of a
package index. The documentation is checked by tests/test_docs_match_code.py, which allows the
upload commands of a release only in their one place.

`uploads` finds the commands; the lists below show what it takes for an upload and what not.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"

# A command or an action that uploads a package to an index
# (options, each with or without a value, may stand between the tool and its subcommand; a tool in
# a variable counts by the subcommand)
OPTIONS = r"(?:\s+-\S+(?:[ \t]+[^-\s]\S*)?)*?"
UPLOADERS = re.compile(
    rf"\btwine\S*{OPTIONS}\s+upload\b"
    rf"|\buv(?:@\S+)?{OPTIONS}\s+publish\b"
    rf"|\b(?:flit|poetry|hatch|pdm|maturin|npm|pnpm|yarn){OPTIONS}\s+(?:publish|upload)\b"
    r"|gh-action-pypi-publish|\bsetup\.py\s+upload\b"
    r"|\$\{?\w+\}?\s+(?:upload|publish)\b"
)
# The upload address of a package index, of the real one or of its test instance
UPLOAD_ADDRESS = re.compile(r"upload\.pypi\.org|pypi\.org/legacy")
CONTINUED = re.compile(r"\\\r?\n[ \t]*")  # a command that goes on in the next line


def triggers(workflow: dict[str, Any]) -> Any:
    # YAML 1.1 (PyYAML) reads the key `on` as the boolean true
    return workflow["on"] if "on" in workflow else workflow.get(True)


def strings(node: Any, path: tuple[Any, ...] = ()) -> Iterator[tuple[tuple[Any, ...], str]]:
    """(path, text) for every key and every value of the workflow that is a string."""
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str):
                yield (*path, key), key
            yield from strings(value, (*path, key))
    elif isinstance(node, list):
        for number, value in enumerate(node):
            yield from strings(value, (*path, number))
    elif isinstance(node, str):
        yield path, node


def uploads(text: str) -> list[str]:
    """Every command or action in `text` that uploads a package, and every mention of an upload
    address of a package index. A command that goes on in the next line is read as one line."""
    text = CONTINUED.sub(" ", text)
    return [m.group() for m in UPLOADERS.finditer(text)] + UPLOAD_ADDRESS.findall(text)


def test_nothing_uploads_a_package() -> None:
    """No workflow and no script uploads to a package index."""
    workflows = sorted(WORKFLOWS.glob("*.y*ml"))
    assert WORKFLOWS / "packages.yml" in workflows
    assert len(workflows) >= 4
    # Everything under .github (composite actions too), the scripts, the code and configuration
    # in the root of the repository and of each package (the build hooks), and the scripts of
    # the web interface. The documentation is checked with its own tests.
    others = [p for p in (ROOT / ".github").rglob("*") if p.is_file()]
    others += [p for p in (ROOT / "scripts").rglob("*") if p.is_file() and p.suffix != ".pyc"]
    code = {".py", ".toml", ".cfg", ".ini", ".sh", ".json", ".yml", ".yaml", ".mk", ""}
    others += [p for p in ROOT.iterdir() if p.is_file() and p.suffix in code]
    others += [p for p in (ROOT / "packages").glob("*/*") if p.is_file() and p.suffix in code]
    others += [ROOT / "web" / "package.json"]
    assert {
        WORKFLOWS / "ci.yml",
        WORKFLOWS / "packages.yml",
        ROOT / "packages" / "core" / "hatch_build.py",
        ROOT / "pyproject.toml",
    } <= set(others)
    for path in sorted(others):
        found = uploads(path.read_text(encoding="utf-8", errors="replace"))
        assert found == [], f"{path.relative_to(ROOT)}: {found}"


@pytest.mark.parametrize(
    "line",
    [
        "      - run: uvx twine upload dist/*",
        "      - run: uvx twine==7.0.0 upload dist/*",
        "      - run: python -m twine upload --repository pypi dist/*",
        "      - run: uvx twine --no-color upload dist/*",
        "      - run: uv publish",
        "      - run: uv  publish --token x",
        "      - uses: pypa/gh-action-pypi-publish@release/v1",
        "      - run: hatch publish",
        "      - run: poetry publish --build",
        "      - run: npm publish",
        "      - run: python setup.py upload",
        "      - run: uv --quiet publish",
        "      - run: uv --color never publish",
        "      - run: uvx uv@0.11.32 publish",
        "      - run: hatch -v publish",
        "      - run: poetry -n publish",
        "      - run: uvx twine \\\n          upload dist/*",
        "      - run: uvx twine==7.0.0 \\\n          --verbose \\\n          upload dist/*",
        "      - run: T=twine; uvx $T upload dist/*",
        "      - run: uvx ${TOOL} upload dist/*",
        "      - run: maturin upload dist/*",
        "      - run: maturin publish",
        "      - run: curl -F content=@dist/x.whl https://test.pypi.org/legacy/",
        "upload:\n\ttwine upload dist/*",
        "          repository-url: https://upload.pypi.org/legacy/",
        "          TWINE_REPOSITORY_URL: https://pypi.org/legacy/",
    ],
)
def test_an_upload_is_recognized(line: str) -> None:
    assert uploads(line) != []


@pytest.mark.parametrize(
    "line",
    [
        "      - run: uvx twine==7.0.0 check --strict dist/*",
        "      - run: uv build --wheel --out-dir dist",
        "      - uses: actions/upload-artifact@" + "0" * 40,
        "      - run: uv sync --locked",
        "      - run: gh release upload v1.2.3 dist/SHA256SUMS",
        "# the published package",
        "pip download --no-deps --index-url https://test.pypi.org/simple/ manypens==0.1.0",
        "pip download --no-deps --index-url https://test.pypi.org/simple/ --dest ~/trial manypens",
    ],
)
def test_other_commands_are_not_taken_for_an_upload(line: str) -> None:
    assert uploads(line) == []


def test_every_workflow_that_builds_or_tests_has_a_time_limit_for_every_job() -> None:
    """The time limits of ci.yml, docs.yml, and audit.yml are checked value by value in
    tests/test_ci_workflow.py, those of packages.yml and images-cleanup.yml in
    tests/test_package_workflows.py. Here: no workflow that checks out the repository has a job
    without a limit."""
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        for name, job in workflow["jobs"].items():
            if any("actions/checkout@" in str(step.get("uses", "")) for step in job["steps"]):
                assert isinstance(job.get("timeout-minutes"), int), f"{path.name}: job {name}"
