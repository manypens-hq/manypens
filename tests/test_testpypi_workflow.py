"""The workflow TestPyPI uploads the package to the test instance of the package index, and
nothing in the repository uploads it anywhere else.

.github/workflows/testpypi.yml builds the wheel and the source distribution and uploads both to
TestPyPI. Checked here, without a network: it runs only by hand; the one address in it is the
upload address of TestPyPI, and the real index is not named at all; the token is a secret that
only the upload step gets, as an environment variable, while the step that stops a run without the
token only learns whether it is set; no text of a command is put together from an expression; the
input "dry_run" keeps the upload from running; the wheel is built with the command of the
installation test; the permissions, the time limit, and the pinned actions are those of the other
workflows. And no other workflow and no script uploads a package.

`problems` returns what is wrong with the text of the workflow. Each rule is tried on the real
workflow with one thing changed (CHANGES): a rule that no change breaks would check nothing.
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
TESTPYPI = WORKFLOWS / "testpypi.yml"
CI = WORKFLOWS / "ci.yml"
INSTALL_TEST = ROOT / "scripts" / "install_test.py"

UPLOAD_URL = "https://test.pypi.org/legacy/"
SECRET = "TESTPYPI_TOKEN"
TOKEN = f"${{{{ secrets.{SECRET} }}}}"
TOKEN_IS_SET = f"${{{{ secrets.{SECRET} != '' }}}}"
NOT_A_DRY_RUN = "${{ !inputs.dry_run }}"
LIMIT_MIN = 10  # the job takes about three minutes
URL = re.compile(r"""[a-zA-Z][a-zA-Z\d+.-]*://[^\s"'`<>)]*""")
# The real index, by any of its host names (the test instance is test.pypi.org)
REAL_INDEX = re.compile(r"(?<!test\.)pypi\.org|pythonhosted\.org|upload\.pypi", re.IGNORECASE)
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
# The step that unpacks the built packages and checks what is in them
CHECK = "uv run --no-project python scripts/check_package.py --require-tree dist/"
TWINE = re.compile(r"\S*twine\S*")
TWINE_VERSION = "twine==7.0.0"  # the one version of twine that checks and uploads
PINNED_TWINE = re.compile(r"twine==\d+\.\d+\.\d+")
PINNED_ACTION = re.compile(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}")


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


def problems(text: str) -> list[str]:
    """What is wrong with the workflow `text`; empty for the workflow as it has to be."""
    found: list[str] = []
    workflow = yaml.safe_load(text)

    # Only by hand, with the input that keeps the upload from running
    on = triggers(workflow)
    if not isinstance(on, dict) or set(on) != {"workflow_dispatch"}:
        found.append(f"triggers: {on!r}")
    else:
        inputs = (on["workflow_dispatch"] or {}).get("inputs") or {}
        dry_run = inputs.get("dry_run") or {}
        if set(inputs) != {"dry_run"} or dry_run.get("type") != "boolean":
            found.append(f"inputs: {inputs!r}")
        if dry_run.get("default") is not False:
            found.append("dry_run is not false by default")

    # Permissions: reading the repository at most, and the default is not relied on
    if workflow.get("permissions") not in ({"contents": "read"}, {}):
        found.append(f"permissions: {workflow.get('permissions')!r}")
    if (workflow.get("defaults") or {}).get("run", {}).get("shell") != "bash":
        found.append("the shell of the steps is not bash (-e -o pipefail)")

    jobs = workflow.get("jobs") or {}
    if len(jobs) != 1:
        return [*found, f"jobs: {sorted(jobs)}"]
    steps: list[dict[str, Any]] = []
    for name, job in jobs.items():
        if job.get("timeout-minutes") != LIMIT_MIN:
            found.append(f"job {name}: time limit {job.get('timeout-minutes')!r}")
        if job.get("runs-on") != "ubuntu-latest":
            found.append(f"job {name}: runs on {job.get('runs-on')!r}")
        if "permissions" in job and job["permissions"] not in ({"contents": "read"}, {}):
            found.append(f"job {name}: permissions {job['permissions']!r}")
        if set(job) & {"continue-on-error", "container", "services", "environment", "secrets"}:
            found.append(f"job {name}: keys {sorted(job)}")
        steps += job.get("steps") or []

    # The addresses: the upload address of the test instance and nothing else, comments included
    for url in URL.findall(text):
        if url != UPLOAD_URL:
            found.append(f"address: {url}")
    for match in REAL_INDEX.finditer(text):
        line = text.count("\n", 0, match.start()) + 1
        found.append(f"line {line} names the real index: {match.group()}")
    for forbidden in ("--skip-existing", "TWINE_REPOSITORY", "UV_PUBLISH", ".pypirc"):
        if forbidden in text:
            found.append(f"{forbidden} is in the workflow")

    # The secret: the token itself only in the environment of the upload step; whether it is set,
    # in the environment of a step; nowhere else, in no other form
    token_steps: list[int] = []
    asking_steps: list[int] = []
    for path, value in strings(workflow):
        if not re.search(r"\bsecrets\b", value):
            continue
        in_step_env = (
            len(path) == 6
            and path[0] == "jobs"
            and path[2:3] + path[4:5]
            == (
                "steps",
                "env",
            )
        )
        if in_step_env and value == TOKEN:
            token_steps.append(path[3])
        elif in_step_env and value == TOKEN_IS_SET:
            asking_steps.append(path[3])
        else:
            found.append(f"secrets at {'.'.join(map(str, path))}: {value!r}")

    uploading = [n for n, step in enumerate(steps) if uploads(str(step.get("run", "")))]
    building = [n for n, step in enumerate(steps) if "uv build" in str(step.get("run", ""))]
    if len(uploading) != 1:
        found.append(f"upload steps: {uploading}")
    if token_steps != uploading:
        found.append(f"the token is in the environment of the steps {token_steps}")
    for number, step in enumerate(steps):
        run = str(step.get("run", ""))
        where = f"step {number + 1}"
        if "${{" in run:
            found.append(f"{where}: an expression inside the text of the command")
        if re.search(r"set\s+[-+]\w*x|xtrace|bash\s+-\w*x", run) or "shell" in step:
            found.append(f"{where}: traces its commands, or has a shell of its own")
        if "continue-on-error" in step:
            found.append(f"{where}: continue-on-error")
        if "uses" in step and not PINNED_ACTION.fullmatch(step["uses"]):
            found.append(f"{where}: {step['uses']} is not pinned by its commit")
        for name in step.get("env") or {}:
            if name.startswith("TWINE_") and (number not in uploading or name not in ENVIRONMENT):
                found.append(f"{where}: environment variable {name}")
        for tool in TWINE.findall(run):
            if not PINNED_TWINE.fullmatch(tool):
                found.append(f"{where}: {tool} without its version")
        if step.get("if") not in (None, NOT_A_DRY_RUN):
            found.append(f"{where}: condition {step['if']!r}")

    # The upload: one command, to the upload address, only without dry_run
    for number in uploading:
        step = steps[number]
        if step["run"].strip() != UPLOAD:
            found.append(f"the upload command: {step['run']!r}")
        if step.get("if") != NOT_A_DRY_RUN:
            found.append(f"the upload step runs with the condition {step.get('if')!r}")
        if step.get("env") != ENVIRONMENT:
            found.append(f"the environment of the upload step: {sorted(step.get('env') or {})}")

    # A run without the token stops before anything is built
    if len(asking_steps) != 1:
        found.append(f"steps that ask whether the token is set: {asking_steps}")
    for number in asking_steps:
        step = steps[number]
        run = str(step.get("run", ""))
        (variable,) = (name for name, value in step["env"].items() if value == TOKEN_IS_SET)
        if not re.search(rf'if \[ "\${variable}" != "true" \]; then\n(?:.*\n)*?\s*exit 1\n', run):
            found.append("the step that asks for the token does not stop the run")
        if not re.search(rf"::error::.*{SECRET}", run):
            found.append("the step that asks for the token does not name the secret")
        if step.get("if") != NOT_A_DRY_RUN:
            found.append(f"the step that asks for the token: condition {step.get('if')!r}")
        if not building or number > min(building) or any("uses" in s for s in steps[:number]):
            found.append("the step that asks for the token is not the first one")

    # No upload of a package that was not unpacked and checked: one step, between the build and
    # the upload, on the directory that is uploaded, in every run, and with the comparison with
    # the commit
    checking = [n for n, step in enumerate(steps) if "check_package" in str(step.get("run", ""))]
    if len(checking) != 1:
        found.append(f"steps that check the unpacked packages: {checking}")
    for number in checking:
        step = steps[number]
        if str(step.get("run", "")).strip() != CHECK:
            found.append(f"the check of the unpacked packages: {step.get('run')!r}")
        if set(step) - {"name", "run"}:
            found.append(f"the check of the unpacked packages has {sorted(set(step) - {'run'})}")
        if not building or number < max(building):
            found.append("the unpacked packages are checked before they are built")
        if not uploading or number > min(uploading):
            found.append("the unpacked packages are checked after the upload")

    # Built as the installation test builds, checked, and the SHA-256 written, before the upload
    all_runs = "\n".join(str(step.get("run", "")) for step in steps[: min(uploading, default=0)])
    for needed in (
        "uv build --wheel --out-dir dist\n",
        "uv build --sdist --out-dir dist\n",
        " check --strict ",
        "sha256sum ",
        '"$GITHUB_STEP_SUMMARY"',
        'grep -qxF "Version: $version"',
        'grep -qxF "Metadata-Version: 2.4"',
    ):
        if needed not in all_runs:
            found.append(f"before the upload: no {needed.strip()!r}")
    if set(PINNED_TWINE.findall(text)) != {TWINE_VERSION}:
        found.append(f"versions of twine: {sorted(set(PINNED_TWINE.findall(text)))}")
    return found


# The environment and the command of the upload step, as a whole: twine reads the user name and the
# password from the environment, so the token is on no command line
ENVIRONMENT = {"TWINE_USERNAME": "__token__", "TWINE_PASSWORD": TOKEN}
UPLOAD = (
    f"uvx {TWINE_VERSION} upload --non-interactive --disable-progress-bar "
    f"--repository-url {UPLOAD_URL} dist/*"
)


def test_the_workflow_uploads_to_testpypi_only_and_keeps_the_token_out_of_sight() -> None:
    assert problems(TESTPYPI.read_text(encoding="utf-8")) == []


# One change to the workflow per rule: (what it breaks, the text, what it becomes)
CHANGES = [
    ("a push starts it", "on:\n  workflow_dispatch:", "on:\n  push:\n  workflow_dispatch:"),
    (
        "a schedule starts it",
        "on:\n  workflow_dispatch:",
        'on:\n  schedule:\n    - cron: "0 0 * * *"\n  workflow_dispatch:',
    ),
    ("a pull request starts it", "on:\n  workflow_dispatch:", "on:\n  pull_request:"),
    ("dry_run by default", "        default: false", "        default: true"),
    (
        "another input",
        "      dry_run:\n",
        "      repository:\n        type: string\n      dry_run:\n",
    ),
    ("permission to write", "permissions:\n  contents: read", "permissions:\n  contents: write"),
    ("one more permission", "  contents: read\n", "  contents: read\n  id-token: write\n"),
    ("no permissions", "permissions:\n  contents: read\n", ""),
    (
        "permission of the job",
        "    runs-on: ubuntu-latest\n",
        "    runs-on: ubuntu-latest\n    permissions:\n      contents: write\n",
    ),
    ("no time limit", f"    timeout-minutes: {LIMIT_MIN}\n", ""),
    ("another time limit", f"    timeout-minutes: {LIMIT_MIN}\n", "    timeout-minutes: 360\n"),
    ("the real index", UPLOAD_URL + " dist", "https://upload.pypi.org/legacy/ dist"),
    ("the real index, old address", UPLOAD_URL + " dist", "https://pypi.org/legacy/ dist"),
    ("another index", UPLOAD_URL + " dist", "https://packages.example.org/legacy/ dist"),
    ("no address: the default of twine", f" --repository-url {UPLOAD_URL}", ""),
    (
        "a second address",
        f" --repository-url {UPLOAD_URL}",
        f" --repository-url {UPLOAD_URL} --repository-url https://upload.pypi.org/legacy/",
    ),
    ("a repository by name", f"--repository-url {UPLOAD_URL}", "--repository pypi"),
    (
        "the address from the environment",
        "          TWINE_USERNAME: __token__\n",
        "          TWINE_USERNAME: __token__\n          TWINE_REPOSITORY_URL: https://example.org/\n",
    ),
    (
        "the real index in a comment",
        "# It only runs by hand",
        "# See pypi.org.\n# It only runs by hand",
    ),
    ("existing files skipped", " --non-interactive", " --non-interactive --skip-existing"),
    (
        "a second upload",
        "        run: uvx twine==",
        "        run: |\n          uv publish\n          uvx twine==",
    ),
    (
        "another upload step",
        "      - name: Upload to TestPyPI\n",
        "      - run: uv publish dist/*\n      - name: Upload to TestPyPI\n",
    ),
    (
        "the token on the command line",
        " --non-interactive",
        " --non-interactive -p ${{ secrets.TESTPYPI_TOKEN }}",
    ),
    (
        "the token in the check step",
        "TOKEN_IS_SET: ${{ secrets.TESTPYPI_TOKEN != '' }}",
        "TOKEN_IS_SET: ${{ secrets.TESTPYPI_TOKEN }}",
    ),
    (
        "the token for the whole job",
        "    timeout-minutes: 10\n",
        "    timeout-minutes: 10\n    env:\n      TWINE_PASSWORD: ${{ secrets.TESTPYPI_TOKEN }}\n",
    ),
    (
        "the token for the whole workflow",
        "defaults:\n",
        "env:\n  TOKEN: ${{ secrets.TESTPYPI_TOKEN }}\n\ndefaults:\n",
    ),
    (
        "the token for an action",
        "          persist-credentials: false\n",
        "          persist-credentials: false\n          token: ${{ secrets.TESTPYPI_TOKEN }}\n",
    ),
    (
        "every secret",
        "TWINE_PASSWORD: ${{ secrets.TESTPYPI_TOKEN }}",
        "TWINE_PASSWORD: ${{ toJSON(secrets) }}",
    ),
    (
        "another secret",
        "TWINE_PASSWORD: ${{ secrets.TESTPYPI_TOKEN }}",
        "TWINE_PASSWORD: ${{ secrets.PYPI_TOKEN }}",
    ),
    ("the token in another variable", "TWINE_PASSWORD: ${{ secrets", "PASSWORD: ${{ secrets"),
    (
        "an input inside a command",
        '[ "$DRY_RUN" = "true" ]',
        '[ "${{ inputs.dry_run }}" = "true" ]',
    ),
    (
        "commands traced",
        "          uv build --wheel",
        "          set -x\n          uv build --wheel",
    ),
    (
        "commands traced, with other options",
        "          uv build --wheel",
        "          set -eux\n          uv build --wheel",
    ),
    (
        "a shell that traces",
        "        run: uvx twine==",
        "        shell: bash -x {0}\n        run: uvx twine==",
    ),
    (
        "the upload in a dry run too",
        "        if: ${{ !inputs.dry_run }}\n        env:\n          TWINE_USERNAME",
        "        env:\n          TWINE_USERNAME",
    ),
    (
        "the upload on another condition",
        "        if: ${{ !inputs.dry_run }}\n        env:\n          TWINE_USERNAME",
        "        if: ${{ always() }}\n        env:\n          TWINE_USERNAME",
    ),
    (
        "a failed upload tolerated",
        "        run: uvx twine==",
        "        continue-on-error: true\n        run: uvx twine==",
    ),
    (
        "no step that asks for the token",
        "          TOKEN_IS_SET: ${{ secrets.TESTPYPI_TOKEN != '' }}\n",
        "          TOKEN_IS_SET: 'true'\n",
    ),
    (
        "an empty token does not stop the run",
        "            exit 1\n          fi\n      - uses: actions/checkout",
        "          fi\n      - uses: actions/checkout",
    ),
    (
        "the message does not name the secret",
        "::error::The repository secret TESTPYPI_TOKEN is",
        "::error::A secret is",
    ),
    (
        "an action by its tag",
        "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
        "actions/checkout@v7",
    ),
    ("twine without a version", "uvx twine==7.0.0 check", "uvx twine check"),
    ("another version of twine", "twine==7.0.0", "twine==6.2.0"),
    ("two versions of twine", "uvx twine==7.0.0 check", "uvx twine==6.2.0 check"),
    (
        "the wheel built another way",
        "uv build --wheel --out-dir dist",
        "uv build --wheel --no-build-isolation --out-dir dist",
    ),
    ("no source distribution", "          uv build --sdist --out-dir dist\n", ""),
    ("the description not checked", " check --strict ", " check "),
    ("the version not checked", 'grep -qxF "Version: $version"', "true"),
    ("the metadata version not checked", 'grep -qxF "Metadata-Version: 2.4"', "true"),
    (
        "the unpacked packages not checked",
        "      - name: Check the unpacked packages\n        run: " + CHECK + "\n",
        "",
    ),
    (
        "the check of the packages tolerated",
        "        run: " + CHECK,
        "        run: " + CHECK + " || true",
    ),
    (
        "the check of the packages may fail",
        "        run: " + CHECK,
        "        continue-on-error: true\n        run: " + CHECK,
    ),
    (
        "the check of the packages only in some runs",
        "        run: " + CHECK,
        "        if: ${{ !inputs.dry_run }}\n        run: " + CHECK,
    ),
    (
        "the packages not compared with the commit",
        "check_package.py --require-tree dist/",
        "check_package.py --no-tree dist/",
    ),
    (
        "the comparison with the commit not required",
        "check_package.py --require-tree dist/",
        "check_package.py dist/",
    ),
    (
        "another directory checked than uploaded",
        "check_package.py --require-tree dist/",
        "check_package.py --require-tree build/",
    ),
    ("only the wheel checked", "--require-tree dist/", "--require-tree dist/*.whl"),
    (
        "an upload that goes on in the next line",
        "        run: " + CHECK,
        "        run: |\n          uvx twine \\\n            upload dist/*\n          " + CHECK,
    ),
    ("no SHA-256", "sha256sum -- *", "ls"),
    ("no summary", ' >> "$GITHUB_STEP_SUMMARY"', ""),
    (
        "a second job",
        "jobs:\n",
        "jobs:\n  other:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n"
        "    steps:\n      - run: 'true'\n",
    ),
]


@pytest.mark.parametrize(
    ("change", "old", "new"), CHANGES, ids=[change for change, _, _ in CHANGES]
)
def test_a_changed_workflow_is_refused(change: str, old: str, new: str) -> None:
    text = TESTPYPI.read_text(encoding="utf-8")
    assert text.count(old) >= 1, f"{change}: the workflow no longer has {old!r}"
    assert problems(text.replace(old, new, 1)) != [], change


def test_the_token_check_comes_first_and_the_upload_last() -> None:
    workflow = yaml.safe_load(TESTPYPI.read_text(encoding="utf-8"))
    (job,) = workflow["jobs"].values()
    steps = job["steps"]
    assert list(steps[0]["env"].values()) == [TOKEN_IS_SET]
    assert steps[-1]["run"] == UPLOAD
    moved = TESTPYPI.read_text(encoding="utf-8")
    first = moved[
        moved.index("      - name: Stop without the token") : moved.index("      - uses:")
    ]
    late = moved.replace(first, "").replace(
        "      - name: Check the names", first + "      - name: Check the names"
    )
    assert yaml.safe_load(late)["jobs"]["upload"]["steps"][4]["name"] == "Stop without the token"
    assert problems(late) == ["the step that asks for the token is not the first one"]


def test_the_wheel_is_built_with_the_command_of_the_installation_test() -> None:
    script = INSTALL_TEST.read_text(encoding="utf-8")
    assert '["uv", "build", "--wheel", "--out-dir", out]' in script
    text = TESTPYPI.read_text(encoding="utf-8")
    assert "          uv build --wheel --out-dir dist\n" in text


def test_the_actions_are_those_of_the_ci() -> None:
    """The same actions at the same commits, and the same Python and Node.js as the job of CI that
    runs the installation test."""
    (job,) = yaml.safe_load(TESTPYPI.read_text(encoding="utf-8"))["jobs"].values()
    install = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]["install"]

    def setup(steps: list[dict[str, Any]]) -> list[tuple[str, Any]]:
        return [(step["uses"], step.get("with")) for step in steps if "uses" in step]

    assert setup(job["steps"]) == setup(install["steps"])
    assert len(setup(job["steps"])) == 3


def uploads(text: str) -> list[str]:
    """Every command or action in `text` that uploads a package, and every mention of an upload
    address of a package index. A command that goes on in the next line is read as one line."""
    text = CONTINUED.sub(" ", text)
    return [m.group() for m in UPLOADERS.finditer(text)] + UPLOAD_ADDRESS.findall(text)


def test_the_packages_are_checked_between_the_build_and_the_upload() -> None:
    text = TESTPYPI.read_text(encoding="utf-8")
    (job,) = yaml.safe_load(text)["jobs"].values()
    runs = [str(step.get("run", "")).strip() for step in job["steps"]]
    assert max(n for n, run in enumerate(runs) if "uv build" in run) < runs.index(CHECK)
    assert runs.index(CHECK) < runs.index(UPLOAD) == len(runs) - 1
    step = "      - name: Check the unpacked packages\n        run: " + CHECK + "\n"
    assert text.count(step) == 1
    without = text.replace(step, "")
    assert problems(without + step) == ["the unpacked packages are checked after the upload"]
    early = without.replace("      - name: Build the wheel", step + "      - name: Build the wheel")
    assert problems(early) == ["the unpacked packages are checked before they are built"]


def test_nothing_else_uploads_a_package() -> None:
    """No other workflow and no script uploads to a package index; this workflow does once."""
    workflows = sorted(WORKFLOWS.glob("*.y*ml"))
    assert TESTPYPI in workflows
    assert len(workflows) >= 4
    # Everything under .github (composite actions too), the scripts, the code and configuration
    # in the root of the repository (the build hook, a Makefile), and the scripts of the web
    # interface. The documentation is checked with its own tests.
    others = [p for p in (ROOT / ".github").rglob("*") if p.is_file() and p != TESTPYPI]
    others += [p for p in (ROOT / "scripts").rglob("*") if p.is_file() and p.suffix != ".pyc"]
    code = {".py", ".toml", ".cfg", ".ini", ".sh", ".json", ".yml", ".yaml", ".mk", ""}
    others += [p for p in ROOT.iterdir() if p.is_file() and p.suffix in code]
    others += [ROOT / "web" / "package.json"]
    assert {WORKFLOWS / "ci.yml", ROOT / "hatch_build.py", ROOT / "pyproject.toml"} <= set(others)
    for path in sorted(others):
        found = uploads(path.read_text(encoding="utf-8", errors="replace"))
        assert found == [], f"{path.relative_to(ROOT)}: {found}"
    assert uploads(TESTPYPI.read_text(encoding="utf-8")) == [
        f"{TWINE_VERSION} upload",
        "pypi.org/legacy",
    ]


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
        "# the published package",
        "pip download --no-deps --index-url https://test.pypi.org/simple/ manypens==0.1.0",
    ],
)
def test_other_commands_are_not_taken_for_an_upload(line: str) -> None:
    assert uploads(line) == []


def test_every_workflow_that_builds_or_tests_has_a_time_limit_for_every_job() -> None:
    """The time limits of ci.yml and docs.yml are checked value by value in
    tests/test_ci_workflow.py; this one is checked above. Here: no workflow that checks out the
    repository has a job without a limit."""
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        for name, job in workflow["jobs"].items():
            if any("actions/checkout@" in str(step.get("uses", "")) for step in job["steps"]):
                assert isinstance(job.get("timeout-minutes"), int), f"{path.name}: job {name}"
