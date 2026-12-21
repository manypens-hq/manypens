"""The rules of the workflows that build and publish the packages and the image, and of the image.

.github/workflows/packages.yml builds the wheel, the source distribution, and the Docker image for
the channels pr, edge, rc, and stable, and tags the image of a release when the release is
published; .github/workflows/images-cleanup.yml deletes the images of closed pull requests.
Checked here, without a network:

- in every workflow: each action is pinned by its commit, with its version in a comment, and is
  on the list of approved actions (APPROVED: commit, version, license); no secret but the token
  of the run; no pull_request_target, except the
  switched-off workflow of the contributor license agreement (cla.yml); no permission to write on
  the level of a workflow, and on the level of a job only where WRITES allows it: packages only in
  the jobs that push or tag an image and in the cleanup, contents only in the job that creates the
  release (and in cla.yml);
- for packages.yml: the triggers, which event builds which channel and which tags of the image
  (a release only its candidate X.Y.Z-candidate; X.Y.Z and "latest" when it is published), no
  job for a pull request of a fork, the time limits, the order of the steps (the packages are
  checked by scripts/check_package.py before they are kept), that the image of each platform is
  built on a runner of that platform without emulation, from the checked wheel (SHA256SUMS
  checked), started and checked (scripts/check_image.sh) before the login, and pushed by its
  digest with the configuration that was tested; that the index of the channel lists exactly the
  tested images and is attested; that a published release is tagged on its checked candidate
  without a new build; how the token reaches the registry, and the release;
- for images-cleanup.yml: its triggers, permissions, and command;
- the Dockerfile: every base image pinned by its digest, Node.js and uv only in the stages of the
  build, the dependencies with their hashes, the user, the volume, the port, the health check;
- the entrypoint of the image (run with a stand-in for `manypens`) and the example
  docker-compose.yml.

Each rule is tried on the real file with one thing changed (CHANGES): a rule that no change breaks
would check nothing. The test that no workflow uploads to a package index is in
tests/test_package_uploads.py; the digests of the images of the workflows are checked in
tests/test_ci_workflow.py.
"""

from __future__ import annotations

import ipaddress
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from test_ci_workflow import PINNED
from test_package_uploads import strings, triggers, uploads

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
PACKAGES = WORKFLOWS / "packages.yml"
CLEANUP = WORKFLOWS / "images-cleanup.yml"
DOCKERFILE = ROOT / "Dockerfile"
ENTRYPOINT = ROOT / "docker" / "entrypoint.sh"
COMPOSE = ROOT / "docs" / "examples" / "docker-compose.yml"

# The actions the workflows may use: (commit, version, license). Each commit is the one of the tag
# of its version; the license is the one of the repository of the action at that commit.
APPROVED = {
    "actions/checkout": (
        "3d3c42e5aac5ba805825da76410c181273ba90b1",
        "v7.0.1",
        "MIT",
    ),
    "actions/setup-node": (
        "949feb2413d6458794dcd2491c4babbbce0c15c1",
        "v7.1.0",
        "MIT",
    ),
    "astral-sh/setup-uv": (
        "1db35dd8eee11c5894872e0b383ae6c406cf738d",
        "v10.4.0",
        "MIT",
    ),
    "actions/upload-artifact": (
        "cf430e030ddbb5b0abf93d22962f4752f3646cd9",
        "v7.0.2",
        "MIT",
    ),
    "actions/download-artifact": (
        "9000827ccba6bdab643e8b6fd33ac0654aef8333",
        "v8.0.2",
        "MIT",
    ),
    "actions/attest": (
        "1e69f48acb82d1966a394da916b4c1698aa569d6",
        "v4.2.2",
        "MIT",
    ),
    "contributor-assistant/github-action": (
        "ca4a40a7d1004f18d9960b404b97e5f30a505a08",
        "v2.6.1",
        "Apache-2.0",
    ),
}
# Licenses that allow the use in the workflows of an AGPL project, without conditions on it
LICENSES = {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC"}
USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(?P<ref>\S+)(?:[ \t]+#[ \t]*(?P<comment>\S+))?[ \t]*$")
# The secrets each workflow may name besides the token of the run: none
SECRETS: dict[str, set[str]] = {}
TOKEN_OF_THE_RUN = "GITHUB_TOKEN"
PULL_REQUEST_TARGET = {"cla.yml"}
# The permissions to write, by workflow and job: nowhere else
WRITES = {
    "packages.yml": {
        "platform": {"packages"},
        "publish": {"packages", "id-token", "attestations"},
        "release": {"contents"},
        "promote": {"packages"},
    },
    "images-cleanup.yml": {"prune": {"packages"}},
    # Switched off until the agreement is in effect (tests/test_contribution_policy.py)
    "cla.yml": {"cla": {"actions", "contents", "pull-requests", "statuses"}},
}

# packages.yml
IMAGE_NAME = "ghcr.io/manypens-hq/manypens"
OWN_BRANCH = "github.event.pull_request.head.repo.full_name == github.repository"
OWN_REPOSITORY = "github.repository == 'manypens-hq/manypens'"
OWN_EVENT = f"(github.event_name != 'pull_request' || {OWN_BRANCH})"
CONDITIONS = {
    "build": f"github.event_name != 'release' && {OWN_EVENT}",
    "platform": f"github.event_name != 'release' && {OWN_EVENT}",
    "publish": (
        "github.event_name != 'workflow_dispatch' && github.event_name != 'release' && "
        f"{OWN_REPOSITORY} && {OWN_EVENT}"
    ),
    "release": f"github.event_name == 'push' && github.ref_type == 'tag' && {OWN_REPOSITORY}",
    "promote": (
        f"github.event_name == 'release' && !github.event.release.prerelease && {OWN_REPOSITORY}"
    ),
}
PERMISSIONS = {
    "build": {"contents": "read"},
    "platform": {"contents": "read", "packages": "write"},
    "publish": {
        "contents": "read",
        "packages": "write",
        "id-token": "write",
        "attestations": "write",
    },
    "release": {"contents": "write"},
    "promote": {"contents": "read", "packages": "write", "attestations": "read"},
}
LIMITS = {"build": 20, "platform": 25, "publish": 10, "release": 10, "promote": 10}
NEEDS = {
    "build": None,
    "platform": "build",
    "publish": ["build", "platform"],
    "release": ["build", "publish"],
    "promote": None,
}
# One queue for all runs of promote, whatever the tag: the published releases are read and latest
# is set by one run at a time, and a waiting run is not cancelled by the running one
CONCURRENCY = {"promote": {"group": "packages-promote", "cancel-in-progress": False}}
# Each platform on a runner of its own kind, without emulation
RUNNERS = {"platform": "${{ matrix.runner }}"}
PLATFORMS = [
    {"platform": "linux/amd64", "arch": "amd64", "runner": "ubuntu-24.04"},
    {"platform": "linux/arm64", "arch": "arm64", "runner": "ubuntu-24.04-arm"},
]
COMMIT = "${{ github.event.pull_request.head.sha || github.sha }}"
VERSION = "${{ steps.version.outputs.version }}"
BUILT_VERSION = "${{ needs.build.outputs.version }}"
CHECK = (
    'uv run --no-project python scripts/check_package.py --require-tree --build-version "$VERSION"'
    " dist/"
)
DERIVE_ENV = {
    "EVENT": "${{ github.event_name }}",
    "REF_TYPE": "${{ github.ref_type }}",
    "REF_NAME": "${{ github.ref_name }}",
    "PULL_REQUEST": "${{ github.event.pull_request.number }}",
}
FROM_THE_WHEEL = (
    "--build-arg WHEEL_SOURCE=dist",
    '--build-context "dist=$RUNNER_TEMP/wheel"',
    'cp dist/*.whl dist/SHA256SUMS "$RUNNER_TEMP/wheel/"',
    "--provenance=false --sbom=false",
)
CHECK_ARTIFACT = "(cd dist && sha256sum --check --strict SHA256SUMS)"
# The files of the artifact: exactly those the job build names (build_version.py), and SHA256SUMS
ARTIFACT_FILES = (
    'expected="SHA256SUMS $FILES "\n',
    """if [ "$(ls dist | LC_ALL=C sort | tr '\\n' ' ')" != "$expected" ]; then\n""",
)
BUILT_FILES = "${{ needs.build.outputs.files }}"


def artifact_check_problems(job: str, step: dict[str, Any]) -> list[str]:
    """The check of the downloaded artifact: the files the job build names, and their sums."""
    found = []
    if step.get("env") != {"FILES": BUILT_FILES}:
        found.append(f"{job}: the check of the artifact gets {step.get('env')!r}")
    run = str(step.get("run", ""))
    found += [
        f"{job}: the check of the artifact lacks {part!r}"
        for part in ARTIFACT_FILES
        if part not in run
    ]
    return found


def load(text: str) -> dict[str, Any]:
    workflow: dict[str, Any] = yaml.safe_load(text)
    return workflow


def steps_of(job: dict[str, Any]) -> list[dict[str, Any]]:
    return list(job.get("steps") or [])


def runs(job: dict[str, Any]) -> str:
    return "\n".join(str(step.get("run", "")) for step in steps_of(job))


def index(steps: list[dict[str, Any]], match: Callable[[dict[str, Any]], bool]) -> int:
    """The position of the first step that matches; -1 for none."""
    return next((n for n, step in enumerate(steps) if match(step)), -1)


def uses(name: str) -> Callable[[dict[str, Any]], bool]:
    return lambda step: str(step.get("uses", "")).startswith(f"{name}@")


def running(part: str) -> Callable[[dict[str, Any]], bool]:
    return lambda step: part in str(step.get("run", ""))


# --- Every workflow ------------------------------------------------------------------------------


def common_problems(name: str, text: str) -> list[str]:
    """What is wrong with any workflow: actions, secrets, triggers, permissions."""
    found: list[str] = []
    workflow = load(text)
    for number, line in enumerate(text.splitlines(), start=1):
        match = USES.match(line)
        if match is None:
            if re.search(r"\buses:", line):
                found.append(f"line {number}: uses in another form: {line.strip()!r}")
            continue
        action, _, commit = match["ref"].partition("@")
        if action not in APPROVED:
            found.append(f"line {number}: {action} is not an approved action")
            continue
        approved, version, license = APPROVED[action]
        if commit != approved:
            found.append(f"line {number}: {action} at {commit}, approved is {approved}")
        if match["comment"] != version:
            found.append(f"line {number}: {action} without the comment {version}")
        if license not in LICENSES:
            found.append(f"line {number}: {action} has the license {license}")

    allowed = {TOKEN_OF_THE_RUN} | SECRETS.get(name, set())
    for path, value in strings(workflow):
        for mention in re.finditer(r"\bsecrets\b(\.(\w+))?", value):
            if mention[2] not in allowed:
                found.append(f"{'.'.join(map(str, path))}: {value!r}")

    on = triggers(workflow) or {}
    if "pull_request_target" in on and name not in PULL_REQUEST_TARGET:
        found.append("pull_request_target")
    if "workflow_run" in on:
        found.append("workflow_run")
    if workflow.get("permissions") not in ({}, {"contents": "read"}):
        found.append(f"permissions of the workflow: {workflow.get('permissions')!r}")
    for job_name, job in (workflow.get("jobs") or {}).items():
        permissions = job.get("permissions", {})
        if not isinstance(permissions, dict):
            found.append(f"job {job_name}: permissions {permissions!r}")
            continue
        writes = {scope for scope, level in permissions.items() if level == "write"}
        if writes - WRITES.get(name, {}).get(job_name, set()):
            found.append(f"job {job_name}: writes {sorted(writes)}")
        if "secrets" in job:
            found.append(f"job {job_name}: hands secrets on")
    return found


@pytest.mark.parametrize("workflow", sorted(WORKFLOWS.glob("*.y*ml")), ids=lambda p: p.name)
def test_every_workflow_keeps_the_rules_for_actions_secrets_and_permissions(
    workflow: Path,
) -> None:
    assert common_problems(workflow.name, workflow.read_text(encoding="utf-8")) == []


def test_the_approved_actions_are_those_in_use() -> None:
    used = set()
    for workflow in WORKFLOWS.glob("*.y*ml"):
        for line in workflow.read_text(encoding="utf-8").splitlines():
            if match := USES.match(line):
                used.add(match["ref"].partition("@")[0])
    assert used == set(APPROVED)
    for commit, version, license in APPROVED.values():
        assert re.fullmatch(r"[0-9a-f]{40}", commit)
        assert re.fullmatch(r"v\d+\.\d+\.\d+", version)
        assert license in LICENSES


COMMON_CHANGES = [
    (
        "an action by its tag",
        "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
        "actions/checkout@v7",
    ),
    (
        "an action at another commit",
        "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9",
        "actions/upload-artifact@" + "0" * 40,
    ),
    (
        "an action without its version",
        "9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8.0.2",
        "9000827ccba6bdab643e8b6fd33ac0654aef8333",
    ),
    ("another version in the comment", "# v4.2.2", "# v4.2.1"),
    (
        "an action that is not approved",
        "      - uses: actions/attest@",
        "      - uses: docker/login-action@"
        + "0" * 40
        + " # v4.0.0\n      - uses: actions/attest@",
    ),
    (
        "an action from a docker image",
        "      - name: Log out of the registry\n",
        "      - uses: docker://alpine:3.21\n      - name: Log out of the registry\n",
    ),
    ("a secret", "TOKEN: ${{ github.token }}", "TOKEN: ${{ secrets.GHCR_TOKEN }}"),
    ("every secret", "TOKEN: ${{ github.token }}", "TOKEN: ${{ toJSON(secrets) }}"),
    ("a secret by index", "TOKEN: ${{ github.token }}", "TOKEN: ${{ secrets['GHCR_TOKEN'] }}"),
    (
        "a token of a package index",
        "TOKEN: ${{ github.token }}",
        "TOKEN: ${{ secrets.PYPI_TOKEN }}",
    ),
    ("pull_request_target", "on:\n  pull_request:\n", "on:\n  pull_request_target:\n"),
    ("workflow_run", "on:\n", "on:\n  workflow_run:\n    workflows: [CI]\n"),
    ("permissions to write for the workflow", "permissions: {}\n", "permissions: write-all\n"),
    (
        "packages for the job build",
        "    permissions:\n      contents: read\n    outputs:",
        "    permissions:\n      contents: read\n      packages: write\n    outputs:",
    ),
    (
        "contents for a job that pushes",
        "      contents: read\n      packages: write\n",
        "      contents: write\n      packages: write\n",
    ),
    (
        "attestations for the job promote",
        "      packages: write\n      attestations: read\n",
        "      packages: write\n      attestations: write\n",
    ),
    (
        "every permission for a job",
        "    permissions:\n      contents: write\n",
        "    permissions: write-all\n",
    ),
    (
        "actions for the release",
        "    permissions:\n      contents: write\n",
        "    permissions:\n      contents: write\n      actions: write\n",
    ),
]


@pytest.mark.parametrize(
    ("change", "old", "new"), COMMON_CHANGES, ids=[change for change, _, _ in COMMON_CHANGES]
)
def test_a_changed_workflow_breaks_a_rule_for_every_workflow(
    change: str, old: str, new: str
) -> None:
    text = PACKAGES.read_text(encoding="utf-8")
    assert text.count(old) >= 1, f"{change}: the workflow no longer has {old!r}"
    assert common_problems(PACKAGES.name, text.replace(old, new, 1)) != [], change


def test_the_exceptions_hold_only_for_their_workflow() -> None:
    cla = (WORKFLOWS / "cla.yml").read_text(encoding="utf-8")
    assert common_problems("other.yml", cla) == [
        "pull_request_target",
        "job cla: writes ['actions', 'contents', 'pull-requests', 'statuses']",
    ]


# --- packages.yml --------------------------------------------------------------------------------


def package_problems(text: str) -> list[str]:
    """What is wrong with packages.yml."""
    found: list[str] = []
    workflow = load(text)
    on = triggers(workflow)
    expected_on = {
        "pull_request": {"types": ["opened", "synchronize", "reopened", "ready_for_review"]},
        "push": {"branches": ["main"], "tags": ["v*"]},
        "release": {"types": ["published"]},
        "workflow_dispatch": None,
    }
    if on != expected_on:
        found.append(f"triggers: {on!r}")
    concurrency = workflow.get("concurrency") or {}
    if concurrency.get("cancel-in-progress") != "${{ github.ref_type != 'tag' }}":
        found.append(f"concurrency: {concurrency!r}")
    if "${{ github.ref }}" not in str(concurrency.get("group")):
        found.append(f"concurrency group: {concurrency.get('group')!r}")
    if (workflow.get("defaults") or {}).get("run", {}).get("shell") != "bash":
        found.append("the shell of the steps is not bash (-e -o pipefail)")
    environment = workflow.get("env") or {}
    if set(environment) != {"IMAGE_NAME", "BUILDKIT_IMAGE"}:
        found.append(f"environment: {sorted(environment)}")
    if environment.get("IMAGE_NAME") != IMAGE_NAME:
        found.append(f"IMAGE_NAME: {environment.get('IMAGE_NAME')!r}")
    if not PINNED.fullmatch(str(environment.get("BUILDKIT_IMAGE"))):
        found.append("BUILDKIT_IMAGE is not pinned by its digest")
    # Every image is built on a runner of its own platform: no emulation, and no build of two
    # platforms at once.
    if re.search(r"qemu|binfmt|--privileged", text, re.IGNORECASE):
        found.append("emulation of another platform")
    if re.search(r"--platform[ =]+\S*,", text):
        found.append("a build of more than one platform")

    jobs = workflow.get("jobs") or {}
    if set(jobs) != set(LIMITS):
        return [*found, f"jobs: {sorted(jobs)}"]
    for name, job in jobs.items():
        if job.get("if") != CONDITIONS[name]:
            found.append(f"job {name}: condition {job.get('if')!r}")
        if job.get("permissions") != PERMISSIONS[name]:
            found.append(f"job {name}: permissions {job.get('permissions')!r}")
        if job.get("timeout-minutes") != LIMITS[name]:
            found.append(f"job {name}: time limit {job.get('timeout-minutes')!r}")
        if job.get("needs") != NEEDS[name]:
            found.append(f"job {name}: needs {job.get('needs')!r}")
        if job.get("runs-on") != RUNNERS.get(name, "ubuntu-latest"):
            found.append(f"job {name}: runs on {job.get('runs-on')!r}")
        if job.get("concurrency") != CONCURRENCY.get(name):
            found.append(f"job {name}: concurrency {job.get('concurrency')!r}")
        keys = {"continue-on-error", "container", "services", "environment", "strategy"}
        if name == "platform":
            keys.discard("strategy")
        if set(job) & keys:
            found.append(f"job {name}: keys {sorted(job)}")
        commands = runs(job)
        if "buildx build" in commands and name != "platform":
            found.append(f"job {name}: builds an image")
        if "imagetools create" in commands and name not in {"publish", "promote"}:
            found.append(f"job {name}: tags an image")
        if "gh release list" in commands and name != "promote":
            found.append(f"job {name}: decides latest outside the queue of promote")
        for number, step in enumerate(steps_of(job), start=1):
            where = f"job {name}, step {number}"
            run = str(step.get("run", ""))
            if "${{" in run:
                found.append(f"{where}: an expression inside the text of the command")
            if re.search(r"set\s+[-+]\w*x|xtrace|bash\s+-\w*x", run) or "shell" in step:
                found.append(f"{where}: traces its commands, or has a shell of its own")
            if "continue-on-error" in step:
                found.append(f"{where}: continue-on-error")
            if "if" in step and STEP_CONDITIONS.get((name, label(step))) != step["if"]:
                found.append(f"{where}: a step with a condition: {step['if']!r}")
            if (
                uses("actions/checkout")(step)
                and (step.get("with") or {}).get("persist-credentials") is not False
            ):
                found.append(f"{where}: the checkout keeps the token")
            for variable, value in (step.get("env") or {}).items():
                if "github.token" in str(value) and (name, variable) not in TOKENS:
                    found.append(f"{where}: the token in {variable}")
            for literal in (":latest", ":edge", ":pr-", "--tag manypens:", "docker push", "--push"):
                if literal in run and not (literal == "--tag manypens:" and name == "platform"):
                    found.append(f"{where}: {literal}")
        token_steps = [
            (name, variable)
            for step in steps_of(job)
            for variable, value in (step.get("env") or {}).items()
            if "github.token" in str(value)
        ]
        if token_steps != [token for token in TOKENS if token[0] == name]:
            found.append(f"job {name}: the token in {token_steps}")
    if "github.token" in str(workflow.get("env")) or any(
        "github.token" in str(job.get("env")) for job in jobs.values()
    ):
        found.append("the token for a whole job or the workflow")

    found += build_problems(jobs["build"])
    found += platform_problems(jobs["platform"])
    found += publish_problems(jobs["publish"])
    found += release_problems(jobs["release"])
    found += promote_problems(jobs["promote"])
    return found


# Who may push: the jobs run only in manypens-hq/manypens, never for a pull request of a fork,
# and only where the event publishes something (not a manual run, which is a dry run).
PUBLISHING = f"github.event_name != 'workflow_dispatch' && {OWN_REPOSITORY}"
# The steps that have a condition: in the job of a platform the login, the push, and the digest
# for the job publish are left out in a dry run; every logout runs even when a step before failed.
STEP_CONDITIONS = {
    ("platform", "Log in to the registry"): PUBLISHING,
    ("platform", "Push the tested image by its digest"): PUBLISHING,
    ("platform", "actions/upload-artifact"): PUBLISHING,
    ("platform", "Log out of the registry"): "always()",
    ("publish", "Log out of the registry"): "always()",
    ("promote", "Log out of the registry"): "always()",
}
# The variables that get the token of the run, in this order: the logins to the registry, the
# release, and in promote the list of the published releases, the login, and the check of the
# attestation of the candidate
TOKENS = [
    ("platform", "TOKEN"),
    ("publish", "TOKEN"),
    ("release", "GH_TOKEN"),
    ("promote", "GH_TOKEN"),
    ("promote", "TOKEN"),
    ("promote", "GH_TOKEN"),
]
PUBLISHED = (
    'gh release list --repo "$GITHUB_REPOSITORY" --exclude-drafts --exclude-pre-releases \\\n'
    "  --limit 1000 --json tagName --jq '.[].tagName' > \"$RUNNER_TEMP/published\"\n"
    'python3 scripts/build_version.py promote "$TAG" --published "$RUNNER_TEMP/published" '
    '| tee -a "$GITHUB_OUTPUT"'
)
LOGIN = 'printf \'%s\' "$TOKEN" | docker login ghcr.io --username "$ACTOR" --password-stdin'
RELEASE_TAG = "${{ github.event.release.tag_name }}"


def label(step: dict[str, Any]) -> str:
    """The name of a step, or the action it uses."""
    return str(step.get("name") or str(step.get("uses", "")).partition("@")[0])


def login_problems(job: str, step: dict[str, Any]) -> list[str]:
    found = []
    if step.get("env") != {"TOKEN": "${{ github.token }}", "ACTOR": "${{ github.actor }}"}:
        found.append(f"{job}: the environment of the login {step.get('env')!r}")
    if str(step.get("run", "")).strip() != LOGIN:
        found.append(f"{job}: the token does not reach the registry on standard input")
    return found


def missing(job: str, what: str, run: str, parts: tuple[str, ...]) -> list[str]:
    return [f"{job}: {what} lacks {part!r}" for part in parts if part not in run]


def build_problems(job: dict[str, Any]) -> list[str]:
    found = []
    steps = steps_of(job)
    checkout = steps[0] if steps else {}
    if not uses("actions/checkout")(checkout) or checkout.get("with") != {
        "ref": COMMIT,
        "fetch-depth": 0,
        "persist-credentials": False,
    }:
        found.append(f"build: the checkout {checkout!r}")
    derive = index(steps, lambda step: step.get("id") == "version")
    if derive < 0 or steps[derive].get("env") != DERIVE_ENV:
        found.append("build: the step that derives the version, or its environment")
    else:
        found += missing(
            "build",
            "the version",
            steps[derive]["run"],
            (
                'if [ "$REF_TYPE" = "tag" ]; then\n  set -- tag "$REF_NAME"\n',
                'elif [ "$EVENT" = "pull_request" ]; then\n  set -- pr "$PULL_REQUEST"\n',
                "else\n  set -- edge\nfi\n",
                'scripts/build_version.py --write "$@" | tee -a "$GITHUB_OUTPUT"',
            ),
        )
    outputs = job.get("outputs") or {}
    if outputs != {
        key: "${{ steps.version.outputs." + key + " }}"
        for key in ("channel", "version", "docker_tags", "packages", "files")
    }:
        found.append(f"build: outputs {outputs!r}")

    built = index(steps, running("uv build --all-packages --sdist --out-dir dist"))
    named = index(steps, running("check --strict"))
    checked = [n for n, step in enumerate(steps) if "check_package" in str(step.get("run", ""))]
    summed = index(steps, running("sha256sum -- *.whl *.tar.gz > SHA256SUMS"))
    kept = index(steps, uses("actions/upload-artifact"))
    if index(steps, running("uv build --all-packages --wheel --out-dir dist")) < 0 or built < 0:
        found.append("build: the wheels and the source distributions are not built into dist")
    if named >= 0:
        if steps[named].get("env") != {
            "VERSION": VERSION,
            "PACKAGES": "${{ steps.version.outputs.packages }}",
            "FILES": "${{ steps.version.outputs.files }}",
        }:
            found.append(f"build: the check of the names gets {steps[named].get('env')!r}")
        found += missing(
            "build",
            "the check of the names",
            str(steps[named]["run"]),
            (
                "for file in packages/*/pyproject.toml; do\n",
                'if [ "$project" != "$VERSION" ]; then\n',
                """if [ "$(ls dist | LC_ALL=C sort | tr '\\n' ' ')" != "$FILES " ]; then\n""",
                "for name in $PACKAGES; do\n",
                '! grep -qxF "Version: $VERSION" "$metadata" '
                '|| ! grep -qxF "Name: $name" "$metadata"',
                'grep -qxF "Metadata-Version: 2.4" "$metadata"',
                "uvx twine==7.0.0 check --strict dist/*.whl dist/*.tar.gz",
            ),
        )
    if len(checked) != 1 or str(steps[checked[0]].get("run")).strip() != CHECK:
        found.append(f"build: the check of the packages {[steps[n].get('run') for n in checked]}")
    elif steps[checked[0]].get("env") != {"VERSION": VERSION}:
        found.append("build: the check of the packages does not get the version")
    order = [derive, built, named, *checked[:1], summed, kept]
    if min(order) < 0 or order != sorted(order) or kept != len(steps) - 1:
        found.append(f"build: the steps are not in the order derive, build, check, keep: {order}")
    if kept >= 0:
        artifact = steps[kept].get("with") or {}
        if artifact.get("name") != "packages" or artifact.get("path") != "dist/":
            found.append(f"build: the artifact {artifact!r}")
        if artifact.get("retention-days") != "${{ github.ref_type == 'tag' && 90 || 14 }}":
            found.append(f"build: the artifact is kept {artifact.get('retention-days')!r}")
    if "docker" in runs(job):
        found.append("build: an image in the job of the packages")
    return found


def platform_problems(job: dict[str, Any]) -> list[str]:
    """The image of one platform: built from the checked wheel, started, then pushed."""
    found = []
    if job.get("strategy") != {"matrix": {"include": PLATFORMS}}:
        found.append(f"platform: the platforms and their runners {job.get('strategy')!r}")
    steps = steps_of(job)
    checkout = steps[0] if steps else {}
    if not uses("actions/checkout")(checkout) or checkout.get("with") != {
        "ref": COMMIT,
        "persist-credentials": False,
    }:
        found.append(f"platform: the checkout {checkout!r}")
    downloaded = index(steps, uses("actions/download-artifact"))
    checked = index(steps, running(CHECK_ARTIFACT))
    builder = index(steps, running("docker buildx create"))
    built = index(steps, running("--load --tag manypens:checked"))
    started = index(steps, running("scripts/check_image.sh"))
    login = index(steps, running("docker login ghcr.io"))
    pushed = index(steps, running("push-by-digest=true"))
    logout = index(steps, running("docker logout ghcr.io"))
    kept = index(steps, uses("actions/upload-artifact"))
    order = [downloaded, checked, builder, built, started, login, pushed, logout, kept]
    if min(order) < 0 or order != sorted(order):
        return [
            *found,
            f"platform: the steps are not in the order check, build, start, log in, push: {order}",
        ]
    if steps[downloaded].get("with") != {"name": "packages", "path": "dist"}:
        found.append("platform: the files are not those of the artifact of the job build")
    found += artifact_check_problems("platform", steps[checked])
    found += missing(
        "platform",
        "the builder",
        str(steps[builder]["run"]),
        ('--driver docker-container --driver-opt "image=$BUILDKIT_IMAGE"',),
    )
    build = steps[built]
    if build.get("env") != {
        "VERSION": BUILT_VERSION,
        "REVISION": COMMIT,
        "PLATFORM": "${{ matrix.platform }}",
    }:
        found.append(f"platform: the environment of the build {build.get('env')!r}")
    found += missing(
        "platform",
        "the build",
        str(build["run"]),
        (
            *FROM_THE_WHEEL,
            '--platform "$PLATFORM" ',
            '--build-arg "SOURCE_DATE_EPOCH=$(git log -1 --format=%ct)"',
            ' > "$RUNNER_TEMP/build-arguments"\n',
            '--metadata-file "$RUNNER_TEMP/tested.json"',
        ),
    )
    start = steps[started]
    if str(start["run"]).strip() != 'bash scripts/check_image.sh manypens:checked "$VERSION"':
        found.append(f"platform: the image is started with {start['run']!r}")
    if start.get("env") != {"VERSION": BUILT_VERSION}:
        found.append("platform: the start does not get the version")
    found += login_problems("platform", steps[login])
    push = steps[pushed]
    if push.get("env") != {"PLATFORM": "${{ matrix.platform }}", "ARCH": "${{ matrix.arch }}"}:
        found.append(f"platform: the environment of the push {push.get('env')!r}")
    run = str(push["run"])
    found += missing(
        "platform",
        "the push",
        run,
        (
            'mapfile -t arguments < "$RUNNER_TEMP/build-arguments"\n'
            'docker buildx build "${arguments[@]}" \\\n',
            '--output "type=image,name=$IMAGE_NAME,push-by-digest=true,name-canonical=true,'
            'push=true"',
            'tested="$(jq -r \'."containerimage.config.digest"\' "$RUNNER_TEMP/tested.json")"',
            'config="$(jq -r \'."containerimage.config.digest"\' "$RUNNER_TEMP/pushed.json")"',
            'for value in "$tested" "$config" "$digest"; do\n'
            '  if ! [[ "$value" =~ ^sha256:[0-9a-f]{64}$ ]]; then',
            'if [ "$config" != "$tested" ]; then',
            'manifest="$(docker buildx imagetools inspect --raw "$IMAGE_NAME@$digest")"',
            'if [ "$(jq -r .config.digest <<< "$manifest")" != "$tested" ]; then',
            'echo "$PLATFORM $digest $tested" > "$RUNNER_TEMP/digest/$ARCH"',
        ),
    )
    if "--tag" in run or run.count("exit 1") != 3:
        found.append("platform: the push has a tag, or a check that does not end the job")
    if steps[kept].get("with") != {
        "name": "digest-${{ matrix.arch }}",
        "path": "${{ runner.temp }}/digest/",
        "if-no-files-found": "error",
        "retention-days": 1,
    }:
        found.append(f"platform: the digest for the job publish {steps[kept].get('with')!r}")
    for step in (steps[login], push, steps[kept]):
        if step.get("if") != PUBLISHING:
            found.append(f"platform: {label(step)} without the condition of publishing")
    return found


def publish_problems(job: dict[str, Any]) -> list[str]:
    """The index of the two tested platform images, with the tags of the channel."""
    found = []
    steps = steps_of(job)
    packages = index(steps, lambda step: (step.get("with") or {}).get("name") == "packages")
    checked = index(steps, running(CHECK_ARTIFACT))
    digests = index(steps, lambda step: (step.get("with") or {}).get("pattern") == "digest-*")
    login = index(steps, running("docker login ghcr.io"))
    pushed = index(steps, lambda step: step.get("id") == "push")
    logout = index(steps, running("docker logout ghcr.io"))
    attested = [n for n, step in enumerate(steps) if uses("actions/attest")(step)]
    order = [packages, checked, digests, login, pushed, logout, *attested]
    if min(order) < 0 or order != sorted(order) or len(attested) != 2:
        return [f"publish: the steps are not in the order check, tag, attest: {order}"]
    if steps[packages].get("with") != {"name": "packages", "path": "dist"}:
        found.append("publish: the files are not those of the artifact of the job build")
    found += artifact_check_problems("publish", steps[checked])
    if not uses("actions/download-artifact")(steps[digests]) or steps[digests].get("with") != {
        "pattern": "digest-*",
        "path": "digests",
        "merge-multiple": True,
    }:
        found.append(f"publish: the digests of the platforms {steps[digests].get('with')!r}")
    found += login_problems("publish", steps[login])
    push = steps[pushed]
    if push.get("env") != {"TAGS": "${{ needs.build.outputs.docker_tags }}"}:
        found.append(f"publish: the environment of the index {push.get('env')!r}")
    run = str(push["run"])
    found += missing(
        "publish",
        "the index",
        run,
        (
            'if ! [[ "$tag" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$ ]]; then',
            'arguments+=(--tag "$IMAGE_NAME:$tag")',
            'for arch in amd64 arm64; do\n  read -r platform digest _ < "digests/$arch"\n',
            'if [ "$platform" != "linux/$arch" ] || ! [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]',
            'sources=("$IMAGE_NAME@${expected[0]#* }" "$IMAGE_NAME@${expected[1]#* }")',
            '.platform.os + "/" + .platform.architecture + " " + .digest',
            'if [ "$listed" != "${expected[0]},${expected[1]}" ]; then',
            'docker buildx imagetools create --dry-run "${sources[@]}" '
            '| check_index "to be pushed"\n'
            'docker buildx imagetools create "${arguments[@]}" "${sources[@]}"\n',
            'docker buildx imagetools inspect --raw "$IMAGE_NAME@$index" | check_index "$index"',
            'if [ "$found" != "$index" ]; then',
            'echo "digest=$index" >> "$GITHUB_OUTPUT"',
        ),
    )
    if run.count("--tag") != 1 or run.count("imagetools create") != 2:
        found.append("publish: a tag that is not one of the channel, or another index")
    image_attestation = steps[attested[0]].get("with")
    if image_attestation != {
        "subject-name": "${{ env.IMAGE_NAME }}",
        "subject-digest": "${{ steps.push.outputs.digest }}",
        "push-to-registry": False,
    }:
        found.append(f"publish: the attestation of the image {image_attestation!r}")
    file_attestation = steps[attested[1]].get("with")
    if file_attestation != {"subject-checksums": "dist/SHA256SUMS"}:
        found.append(f"publish: the attestation of the files {file_attestation!r}")
    return found


def release_problems(job: dict[str, Any]) -> list[str]:
    found = []
    steps = steps_of(job)
    downloaded = index(steps, uses("actions/download-artifact"))
    checked = index(steps, running(CHECK_ARTIFACT))
    created = index(steps, running("gh release create"))
    order = [downloaded, checked, created]
    if min(order) < 0 or order != sorted(order):
        return [f"release: the steps are not in the order check, create: {order}"]
    found += artifact_check_problems("release", steps[checked])
    step = steps[created]
    if step.get("env") != {
        "GH_TOKEN": "${{ github.token }}",
        "TAG": "${{ github.ref_name }}",
        "CHANNEL": "${{ needs.build.outputs.channel }}",
        "VERSION": BUILT_VERSION,
        "FILES": BUILT_FILES,
    }:
        found.append(f"release: the environment {step.get('env')!r}")
    run = str(step["run"])
    found += missing(
        "release",
        "the release",
        run,
        (
            "rc) kind=(--prerelease --latest=false) ;;",
            "stable) kind=(--draft) ;;",
            "    exit 1\n    ;;\nesac\n",
            'python3 scripts/release_notes.py "$VERSION" > "$RUNNER_TEMP/notes.md"',
            'gh release create "$TAG" --repo "$GITHUB_REPOSITORY" --verify-tag "${kind[@]}"',
            'read -r -a files <<< "$FILES"\n',
            '"${files[@]/#/dist/}" dist/SHA256SUMS\n',
        ),
    )
    if run.count("--latest") != 1 or run.count("--draft") != 1 or run.count("--prerelease") != 1:
        found.append("release: another kind of release")
    return found


def promote_problems(job: dict[str, Any]) -> list[str]:
    """The tags of a published release on its checked candidate, without a new build."""
    found = []
    steps = steps_of(job)
    checkout = steps[0] if steps else {}
    if not uses("actions/checkout")(checkout) or checkout.get("with") != {
        "ref": RELEASE_TAG,
        "fetch-depth": 0,
        "persist-credentials": False,
    }:
        found.append(f"promote: the checkout {checkout!r}")
    decided = index(steps, lambda step: step.get("id") == "tags")
    login = index(steps, running("docker login ghcr.io"))
    candidate = index(steps, lambda step: step.get("id") == "candidate")
    tagged = index(steps, running("imagetools create"))
    logout = index(steps, running("docker logout ghcr.io"))
    order = [decided, login, candidate, tagged, logout]
    if min(order) < 1 or order != sorted(order):
        return [*found, f"promote: the steps are not in the order decide, check, tag: {order}"]
    decide = steps[decided]
    if decide.get("env") != {"GH_TOKEN": "${{ github.token }}", "TAG": RELEASE_TAG}:
        found.append(f"promote: the environment of the decision {decide.get('env')!r}")
    if str(decide["run"]).strip() != PUBLISHED:
        found.append(f"promote: the tags are decided with {decide.get('run')!r}")
    found += login_problems("promote", steps[login])
    check = steps[candidate]
    if check.get("env") != {
        "GH_TOKEN": "${{ github.token }}",
        "TAG": RELEASE_TAG,
        "VERSION": "${{ steps.tags.outputs.version }}",
    }:
        found.append(f"promote: the environment of the check {check.get('env')!r}")
    run = str(check["run"])
    found += missing(
        "promote",
        "the check of the candidate",
        run,
        (
            'candidate="$IMAGE_NAME:$VERSION-candidate"',
            'revision="$(git rev-parse HEAD)"',
            '"$(jq -r .mediaType <<< "$manifest")" != "application/vnd.oci.image.index.v1+json"',
            'if [ "$platforms" != "linux/amd64 linux/arm64" ]; then',
            "for platform in linux/amd64 linux/arm64; do",
            '.version"\' <<< "$labels")" != "$VERSION" ]',
            '.revision"\' <<< "$labels")" != "$revision" ]',
            '\ngh attestation verify "oci://$IMAGE_NAME@$digest" --repo "$GITHUB_REPOSITORY" \\\n'
            '  --signer-workflow "$GITHUB_REPOSITORY/.github/workflows/packages.yml" \\\n'
            '  --source-ref "refs/tags/$TAG" --source-digest "$revision" '
            "--deny-self-hosted-runners\n"
            'echo "digest=$digest" >> "$GITHUB_OUTPUT"\n',
        ),
    )
    if run.count("exit 1") != 4:
        found.append("promote: a check of the candidate that does not end the job")
    tag = steps[tagged]
    if tag.get("env") != {
        "VERSION": "${{ steps.tags.outputs.version }}",
        "TAGS": "${{ steps.tags.outputs.docker_tags }}",
        "DIGEST": "${{ steps.candidate.outputs.digest }}",
    }:
        found.append(f"promote: the environment of the tags {tag.get('env')!r}")
    run = str(tag["run"])
    found += missing(
        "promote",
        "the tags",
        run,
        (
            'if [ "$tag" != "$VERSION" ] && [ "$tag" != "latest" ]; then',
            'docker buildx imagetools create "${arguments[@]}" "$IMAGE_NAME@$DIGEST"\n',
            'if [ "$found" != "$DIGEST" ]; then',
        ),
    )
    if run.count("--tag") != 1 or run.count("imagetools create") != 1:
        found.append("promote: a tag that is not one of the release, or another image")
    return found


def test_the_package_workflow_keeps_its_rules() -> None:
    assert package_problems(PACKAGES.read_text(encoding="utf-8")) == []


PUSH_STEP = "      - name: Push the tested image by its digest\n"
START_STEP = "      - name: Start the image and check it\n"
PACKAGE_CHANGES = [
    ("a push to any branch", "    branches: [main]\n", ""),
    ("a push of any tag", '    tags: ["v*"]\n', '    tags: ["*"]\n'),
    (
        "a schedule",
        "  workflow_dispatch:\n",
        '  workflow_dispatch:\n  schedule:\n    - cron: "0 0 * * *"\n',
    ),
    (
        "an input",
        "  workflow_dispatch:\n",
        "  workflow_dispatch:\n    inputs:\n      publish:\n        type: boolean\n",
    ),
    ("a closed pull request", "ready_for_review]", "ready_for_review, closed]"),
    ("a release created", "    types: [published]\n", "    types: [published, created]\n"),
    ("no release", "  release:\n    types: [published]\n", ""),
    (
        "a tag run cancelled",
        "cancel-in-progress: ${{ github.ref_type != 'tag' }}",
        "cancel-in-progress: true",
    ),
    (
        "one group for all",
        "group: packages-${{ github.event_name }}-${{ github.ref }}",
        "group: packages",
    ),
    (
        "another image name",
        "IMAGE_NAME: ghcr.io/manypens-hq/manypens",
        "IMAGE_NAME: ghcr.io/someone/manypens",
    ),
    (
        "BuildKit by its tag",
        "@sha256:baf6138eb8c37644800c7c913fba051e840ebb9ba13eaf92d92ef9a1712d0b4c",
        "",
    ),
    (
        "emulation",
        "      - name: Set up the builder\n",
        "      - name: Emulate the other platform\n"
        "        run: docker run --rm tonistiigi/binfmt --install all\n"
        "      - name: Set up the builder\n",
    ),
    ("both platforms in one build", '--platform "$PLATFORM"', "--platform linux/amd64,linux/arm64"),
    ("an emulated runner", "runner: ubuntu-24.04-arm\n", "runner: ubuntu-24.04\n"),
    ("another runner", "runner: ubuntu-24.04\n", "runner: ubuntu-latest\n"),
    (
        "one platform left out",
        "          - platform: linux/arm64\n",
        "          - platform: linux/386\n",
    ),
    (
        "a runner of no platform",
        "    runs-on: ${{ matrix.runner }}\n",
        "    runs-on: ubuntu-latest\n",
    ),
    (
        "a matrix for the packages",
        "    timeout-minutes: 20\n",
        "    timeout-minutes: 20\n    strategy: {}\n",
    ),
    (
        "the build for forks",
        f"    if: github.event_name != 'release' && (github.event_name != 'pull_request' || "
        f"{OWN_BRANCH})\n    runs-on: ubuntu-latest\n",
        "    if: github.event_name != 'release'\n    runs-on: ubuntu-latest\n",
    ),
    (
        "a platform for forks",
        f"    if: github.event_name != 'release' && (github.event_name != 'pull_request' || "
        f"{OWN_BRANCH})\n    strategy:",
        "    if: github.event_name != 'release'\n    strategy:",
    ),
    (
        "the image for forks",
        f"{OWN_REPOSITORY} && (github.event_name != 'pull_request' || {OWN_BRANCH})",
        OWN_REPOSITORY,
    ),
    (
        "the image in a dry run",
        "if: github.event_name != 'workflow_dispatch' && github.event_name",
        "if: github.event_name",
    ),
    (
        "the image in a fork",
        f"github.event_name != 'release' && {OWN_REPOSITORY}",
        "github.event_name != 'release'",
    ),
    (
        "a release for a branch",
        "if: github.event_name == 'push' && github.ref_type == 'tag'",
        "if: github.event_name == 'push'",
    ),
    (
        "a pre-release promoted",
        "if: github.event_name == 'release' && !github.event.release.prerelease && ",
        "if: github.event_name == 'release' && ",
    ),
    (
        "a promotion in a fork",
        f"!github.event.release.prerelease && {OWN_REPOSITORY}",
        "!github.event.release.prerelease",
    ),
    ("the release without the image", "    needs: [build, publish]\n", "    needs: build\n"),
    ("the index without the platforms", "    needs: [build, platform]\n", "    needs: build\n"),
    ("a platform without the build", "    needs: build\n", ""),
    ("no time limit", "    timeout-minutes: 25\n", ""),
    ("another time limit", "    timeout-minutes: 20\n", "    timeout-minutes: 360\n"),
    ("the merge commit", f"          ref: {COMMIT}\n", ""),
    ("without the history", "          fetch-depth: 0\n", ""),
    (
        "the checkout keeps the token",
        "          fetch-depth: 0\n          persist-credentials: false\n",
        "          fetch-depth: 0\n",
    ),
    ("a branch name in a command", 'set -- tag "$REF_NAME"', "set -- tag ${{ github.ref_name }}"),
    (
        "the head of a pull request in a command",
        'echo "::error::A tag',
        'echo "${{ github.head_ref }}::error::A tag',
    ),
    ("a pull request as edge", 'set -- pr "$PULL_REQUEST"', "set -- edge"),
    ("a tag as edge", 'set -- tag "$REF_NAME"', "set -- edge"),
    ("the version not written", 'build_version.py --write "$@"', 'build_version.py "$@"'),
    ("the version not handed on", ' | tee -a "$GITHUB_OUTPUT"', ""),
    ("the packages not checked", "        run: " + CHECK + "\n", "        run: 'true'\n"),
    ("the check tolerated", "        run: " + CHECK, "        run: " + CHECK + " || true"),
    (
        "the check may fail",
        "        run: " + CHECK,
        "        continue-on-error: true\n        run: " + CHECK,
    ),
    ("the check without the build version", ' --build-version "$VERSION"', ""),
    ("the check without the commit", "--require-tree --build-version", "--no-tree --build-version"),
    (
        "the check after the artifact",
        "      - uses: actions/upload-artifact",
        "      - name: Check later\n"
        "        env:\n"
        f"          VERSION: {VERSION}\n"
        f"        run: {CHECK}\n"
        "      - uses: actions/upload-artifact",
    ),
    ("the artifact kept for long", "${{ github.ref_type == 'tag' && 90 || 14 }}", "90"),
    (
        "another artifact",
        "          name: packages\n          path: dist/\n",
        "          name: packages\n          path: .\n",
    ),
    (
        "an image in the job of the packages",
        "      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2\n"
        "        with:\n          name: packages\n",
        "      - name: Build an image\n        run: docker build .\n"
        "      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2\n"
        "        with:\n          name: packages\n",
    ),
    (
        "the files of another run",
        "          name: packages\n          path: dist\n",
        "          name: packages\n          path: dist\n          run-id: 1\n",
    ),
    (
        "the files not checked before the image",
        "          (cd dist && sha256sum --check --strict SHA256SUMS)\n"
        "      - name: Set up the builder\n",
        "      - name: Set up the builder\n",
    ),
    ("a builder of another BuildKit", '--driver-opt "image=$BUILDKIT_IMAGE"', ""),
    (
        "the image from the sources",
        "--build-arg WHEEL_SOURCE=dist --build-context",
        "--build-context",
    ),
    (
        "the sums not given to the image",
        'cp dist/*.whl dist/SHA256SUMS "$RUNNER_TEMP/wheel/"',
        'cp dist/*.whl "$RUNNER_TEMP/wheel/"',
    ),
    (
        "only one package built",
        "uv build --all-packages --wheel --out-dir dist",
        "uv build --wheel --out-dir dist",
    ),
    (
        "any files in the artifact",
        'expected="SHA256SUMS $FILES "',
        "expected=\"SHA256SUMS $(ls dist | grep -v SHA256SUMS | tr '\\n' ' ')\"",
    ),
    (
        "the files of the artifact not named by the build",
        "          FILES: ${{ needs.build.outputs.files }}\n        run: |\n          expected=",
        "          FILES: manypens.whl\n        run: |\n          expected=",
    ),
    (
        "any files built",
        """if [ "$(ls dist | LC_ALL=C sort | tr '\\n' ' ')" != "$FILES " ]; then""",
        "if false; then",
    ),
    (
        "the name of a package not checked",
        '|| ! grep -qxF "Name: $name" "$metadata"',
        "",
    ),
    (
        "a package of another version",
        'if [ "$project" != "$VERSION" ]; then',
        "if false; then",
    ),
    (
        "twine on the wheels alone",
        "check --strict dist/*.whl dist/*.tar.gz",
        "check --strict dist/*.whl",
    ),
    ("provenance of buildx", " --provenance=false --sbom=false \\\n", " \\\n"),
    (
        "another time in the configuration",
        ' \\\n            --build-arg "SOURCE_DATE_EPOCH=$(git log -1 --format=%ct)"',
        "",
    ),
    (
        "the image not started",
        'run: bash scripts/check_image.sh manypens:checked "$VERSION"',
        "run: 'true'",
    ),
    (
        "the start tolerated",
        'run: bash scripts/check_image.sh manypens:checked "$VERSION"',
        'run: bash scripts/check_image.sh manypens:checked "$VERSION" || true',
    ),
    (
        "the login before the start",
        START_STEP,
        "      - name: Log in early\n        if: false\n        run: docker login ghcr.io\n"
        + START_STEP,
    ),
    (
        "the push before the start",
        START_STEP,
        "      - name: Push early\n        run: echo push-by-digest=true\n" + START_STEP,
    ),
    (
        "a push in a dry run",
        PUSH_STEP + "        if: github.event_name != 'workflow_dispatch' && ",
        PUSH_STEP + "        if: ",
    ),
    (
        "a push with other arguments",
        'mapfile -t arguments < "$RUNNER_TEMP/build-arguments"\n'
        '          docker buildx build "${arguments[@]}" \\\n',
        'docker buildx build --platform "$PLATFORM" \\\n',
    ),
    ("a push with a tag", "push-by-digest=true,name-canonical=true,push=true", "push=true"),
    ("a push from the build", "--load --tag manypens:checked", "--push --tag manypens:checked"),
    ("the configuration not compared", 'if [ "$config" != "$tested" ]; then', "if false; then"),
    (
        "the pushed manifest not compared",
        'if [ "$(jq -r .config.digest <<< "$manifest")" != "$tested" ]; then',
        "if false; then",
    ),
    (
        "a check that goes on",
        '            echo "::error::Not a digest: $value"\n              exit 1\n',
        '            echo "::error::Not a digest: $value"\n',
    ),
    ("the digest kept for long", "          retention-days: 1\n", "          retention-days: 90\n"),
    (
        "the digest of a platform not handed on",
        "          name: digest-${{ matrix.arch }}\n",
        "          name: digest\n",
    ),
    ("the index from other digests", "          pattern: digest-*\n", "          pattern: '*'\n"),
    (
        "a build in the job publish",
        "      - name: Put the platforms together\n",
        "      - name: Build again\n"
        "        run: docker buildx build --push .\n"
        "      - name: Put the platforms together\n",
    ),
    ("the platforms not checked", 'if [ "$platform" != "linux/$arch" ] || ', "if "),
    (
        "the index not checked before",
        '"${sources[@]}" | check_index "to be pushed"',
        '"${sources[@]}"',
    ),
    ("the index not checked after", ' | check_index "$index"', ""),
    (
        "any listed image",
        'if [ "$listed" != "${expected[0]},${expected[1]}" ]; then',
        "if false; then",
    ),
    ("a tag not of the index", 'if [ "$found" != "$index" ]; then', "if false; then"),
    ("a tag of any form", '[[ "$tag" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$ ]]', '[[ -n "$tag" ]]'),
    (
        "a fixed tag",
        'arguments+=(--tag "$IMAGE_NAME:$tag")',
        'arguments+=(--tag "$IMAGE_NAME:$tag" --tag "$IMAGE_NAME:latest")',
    ),
    ("tags from elsewhere", "TAGS: ${{ needs.build.outputs.docker_tags }}", "TAGS: edge latest"),
    (
        "the token on the command line",
        'printf \'%s\' "$TOKEN" | docker login ghcr.io --username "$ACTOR" --password-stdin',
        'docker login ghcr.io --username "$ACTOR" --password "$TOKEN"',
    ),
    (
        "the token for the job",
        "    timeout-minutes: 25\n",
        "    timeout-minutes: 25\n    env:\n      TOKEN: ${{ github.token }}\n",
    ),
    (
        "the token in the build",
        "          PULL_REQUEST: ${{ github.event.pull_request.number }}\n",
        "          PULL_REQUEST: ${{ github.event.pull_request.number }}\n"
        "          GH_TOKEN: ${{ github.token }}\n",
    ),
    (
        "the token in the start",
        START_STEP + "        env:\n",
        START_STEP + "        env:\n          GH_TOKEN: ${{ github.token }}\n",
    ),
    (
        "an attestation in the registry",
        "          push-to-registry: false\n",
        "          push-to-registry: true\n",
    ),
    (
        "no attestation of the files",
        f"      - uses: actions/attest@{APPROVED['actions/attest'][0]} # v4.2.2\n"
        "        with:\n"
        "          subject-checksums: dist/SHA256SUMS\n",
        "",
    ),
    (
        "an attestation that may be left out",
        "        with:\n          subject-checksums: dist/SHA256SUMS\n",
        "        if: false\n        with:\n          subject-checksums: dist/SHA256SUMS\n",
    ),
    (
        "a release candidate as latest",
        "rc) kind=(--prerelease --latest=false) ;;",
        "rc) kind=(--prerelease) ;;",
    ),
    ("a release published at once", "stable) kind=(--draft) ;;", "stable) kind=() ;;"),
    (
        "a release for any channel",
        "            stable) kind=(--draft) ;;\n"
        "            *)\n"
        '              echo "::error::A tag of the channel $CHANNEL gets no release"\n'
        "              exit 1\n"
        "              ;;\n",
        "            *) kind=(--draft) ;;\n",
    ),
    (
        "more files in the release",
        '"${files[@]/#/dist/}" dist/SHA256SUMS',
        "dist/* dist/SHA256SUMS",
    ),
    ("a release without the tag checked", " --verify-tag ", " "),
    (
        "a second release",
        '            "${files[@]/#/dist/}"',
        '            "${files[@]/#/dist/}" --draft',
    ),
    ("the release at another commit", f"          ref: {RELEASE_TAG}\n", ""),
    (
        "a queue per tag",
        "      group: packages-promote\n",
        "      group: packages-promote-${{ github.event.release.tag_name }}\n",
    ),
    (
        "a queue per ref",
        "      group: packages-promote\n",
        "      group: promote-${{ github.ref }}\n",
    ),
    (
        "a waiting promotion cancelled",
        "      cancel-in-progress: false\n",
        "      cancel-in-progress: true\n",
    ),
    (
        "no queue",
        "    concurrency:\n      group: packages-promote\n      cancel-in-progress: false\n",
        "",
    ),
    (
        "a queue for another job",
        "    timeout-minutes: 25\n",
        "    timeout-minutes: 25\n    concurrency:\n      group: packages-promote\n",
    ),
    (
        "latest decided outside the queue",
        "      - name: Create the release\n",
        "      - name: List the releases\n"
        "        run: gh release list --exclude-drafts --json tagName\n"
        "      - name: Create the release\n",
    ),
    (
        "the tags of the release not decided",
        'python3 scripts/build_version.py promote "$TAG" --published "$RUNNER_TEMP/published"',
        'echo "docker_tags=$TAG latest"',
    ),
    ("latest by the tags", '--published "$RUNNER_TEMP/published"', "--published /dev/null"),
    ("drafts as published", " --exclude-drafts", ""),
    ("pre-releases as published", " --exclude-pre-releases", ""),
    ("only the newest releases", "--limit 1000", "--limit 30"),
    (
        "a candidate of any name",
        'candidate="$IMAGE_NAME:$VERSION-candidate"',
        'candidate="$IMAGE_NAME:edge"',
    ),
    (
        "a candidate of one platform",
        'if [ "$platforms" != "linux/amd64 linux/arm64" ]; then',
        "if false; then",
    ),
    (
        "a candidate of another version",
        '<<< "$labels")" != "$VERSION" ]',
        '<<< "$labels")" = "none" ]',
    ),
    (
        "a candidate of another commit",
        'revision="$(git rev-parse HEAD)"',
        'revision="$(git rev-parse main)"',
    ),
    (
        "a candidate not attested",
        "          gh attestation verify ",
        "          echo gh attestation verify ",
    ),
    (
        "an attestation of any workflow",
        '\\\n            --signer-workflow "$GITHUB_REPOSITORY/.github/workflows/packages.yml" ',
        "",
    ),
    ("an attestation of any tag", '--source-ref "refs/tags/$TAG" ', ""),
    ("an attestation of a runner of anyone", " --deny-self-hosted-runners", ""),
    (
        "a release tag of any kind",
        'if [ "$tag" != "$VERSION" ] && [ "$tag" != "latest" ]; then',
        "if false; then",
    ),
    ("the candidate rebuilt", '"$IMAGE_NAME@$DIGEST"\n', '"$IMAGE_NAME:$VERSION-candidate"\n'),
    ("a tag not of the candidate", 'if [ "$found" != "$DIGEST" ]; then', "if false; then"),
    (
        "a pre-release with the tags of a release",
        "TAGS: ${{ steps.tags.outputs.docker_tags }}",
        "TAGS: ${{ github.event.release.tag_name }} latest",
    ),
]


@pytest.mark.parametrize(
    ("change", "old", "new"), PACKAGE_CHANGES, ids=[change for change, _, _ in PACKAGE_CHANGES]
)
def test_a_changed_package_workflow_is_refused(change: str, old: str, new: str) -> None:
    text = PACKAGES.read_text(encoding="utf-8")
    assert text.count(old) >= 1, f"{change}: the workflow no longer has {old!r}"
    changed = text.replace(old, new, 1)
    assert package_problems(changed) + common_problems(PACKAGES.name, changed) != [], change


def test_the_package_workflow_uploads_nothing_to_a_package_index() -> None:
    assert uploads(PACKAGES.read_text(encoding="utf-8")) == []
    assert uploads(CLEANUP.read_text(encoding="utf-8")) == []


# --- scripts/check_image.sh: the start of every image before its push ----------------------------

IMAGE_CHECKS = (
    "set -euo pipefail\n",
    'name="${3:-manypens}"\nport="${4:-8100}"\n',
    'docker run --detach --name "$name" --volume "$name-data:/data" '
    '--publish "127.0.0.1:$port:8100" "$image"\n',
    'if [ "$status" != "healthy" ]; then\n    fail ',
    'curl --fail --silent --show-error "http://127.0.0.1:$port/api/health"\n',
    'if [ "$(docker exec "$name" manypens --version)" != "$version" ]; then\n    fail ',
    'PACKAGES="manypens manypens-core manypens-draw manypens-projects"\nTOOLS="draw projects"\n',
    "for package in $PACKAGES; do\n",
    'if [ "$found" != "$version" ]; then\n        fail ',
    '"http://127.0.0.1:$port/api/tools" | jq -r \'[.tools[].name] | sort | join(" ")\')"\n',
    'if [ "$tools" != "$TOOLS" ]; then\n    fail ',
    'if [ "$(docker exec "$name" id -u)" != "10001" ]; then\n    fail ',
    'docker stop --timeout 10 "$name"\n',
    'if [ "$code" != "0" ]; then\n    fail ',
    'fail() {\n    echo "::error::$1"\n    exit 1\n}\n',
)


def image_check_problems(text: str) -> list[str]:
    found = [f"lacks {part!r}" for part in IMAGE_CHECKS if part not in text]
    if not text.startswith("#!/usr/bin/env bash\n") or "|| true" in text:
        found.append("not a script that stops at the first failure")
    return found


def test_every_image_is_started_and_checked_before_it_is_pushed() -> None:
    script = ROOT / "scripts" / "check_image.sh"
    assert image_check_problems(script.read_text(encoding="utf-8")) == []
    assert script.stat().st_mode & 0o111 == 0o111


IMAGE_CHECK_CHANGES = [
    (
        "a container that never got healthy",
        'if [ "$status" != "healthy" ]',
        'if [ "$status" = "none" ]',
    ),
    ("the health not asked", "curl --fail --silent", "curl --silent"),
    ("any version", '"$(docker exec "$name" manypens --version)" != "$version"', "false"),
    ("any user", '"$(docker exec "$name" id -u)" != "10001"', "false"),
    ("a package of any version", 'if [ "$found" != "$version" ]; then', "if false; then"),
    ("the whiteboard missing", 'TOOLS="draw projects"', 'TOOLS="projects"'),
    ("Projects missing", 'TOOLS="draw projects"', 'TOOLS="draw"'),
    ("the suite missing", 'PACKAGES="manypens manypens-core', 'PACKAGES="manypens-core'),
    ("any tools", 'if [ "$tools" != "$TOOLS" ]; then', "if false; then"),
    ("a stop that kills", "docker stop --timeout 10", "docker kill"),
    ("any exit code", 'if [ "$code" != "0" ]; then', 'if [ "$code" = "none" ]; then'),
    ("a failure that goes on", '    echo "::error::$1"\n    exit 1\n', '    echo "::error::$1"\n'),
    (
        "a failure tolerated",
        'docker stop --timeout 10 "$name"',
        'docker stop --timeout 10 "$name" || true',
    ),
    ("reachable from elsewhere", '--publish "127.0.0.1:$port:8100"', '--publish "$port:8100"'),
    ("another default port", 'port="${4:-8100}"', 'port="${4:-80}"'),
    ("another default name", 'name="${3:-manypens}"', 'name="${3:-check}"'),
    (
        "the health of another port",
        '"http://127.0.0.1:$port/api/health"',
        "http://127.0.0.1:8100/api/health",
    ),
]


@pytest.mark.parametrize(
    ("change", "old", "new"),
    IMAGE_CHECK_CHANGES,
    ids=[change for change, _, _ in IMAGE_CHECK_CHANGES],
)
def test_a_changed_check_of_the_image_is_refused(change: str, old: str, new: str) -> None:
    text = (ROOT / "scripts" / "check_image.sh").read_text(encoding="utf-8")
    assert text.count(old) >= 1, f"{change}: the script no longer has {old!r}"
    assert image_check_problems(text.replace(old, new, 1)) != [], change


@pytest.mark.parametrize(
    ("port", "accepted"),
    [
        ("1", True),
        ("8100", True),
        ("65535", True),
        ("65536", False),
        ("70000", False),
        ("99999", False),
        ("0", False),
        ("08100", False),
        ("-1", False),
        ("8100x", False),
        ("123456", False),
    ],
)
def test_the_port_of_the_check_of_the_image_is_one_from_1_to_65535(
    tmp_path: Path, port: str, accepted: bool
) -> None:
    """A port outside 1 to 65535 is wrong usage (exit code 2) before any container starts. Docker
    is a stand-in that writes down its arguments and stops the script."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "docker-calls"
    docker = bin_dir / "docker"
    docker.write_text(f'#!/bin/sh\necho "$*" >> "{calls}"\nexit 3\n')
    docker.chmod(0o755)
    done = subprocess.run(
        ["bash", str(ROOT / "scripts" / "check_image.sh"), "manypens:checked", "1.2.3", "c", port],
        env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=False,
    )
    if accepted:
        assert done.returncode == 3, done.stderr
        assert f"--publish 127.0.0.1:{port}:8100 " in calls.read_text()
    else:
        assert (done.returncode, done.stderr) == (2, f"check_image: not a port: {port}\n")
        assert not calls.exists()


# --- The channels: which event builds which version and which tags -------------------------------


def command(job: str, step_id: str) -> str:
    (step,) = [
        step
        for step in load(PACKAGES.read_text(encoding="utf-8"))["jobs"][job]["steps"]
        if step.get("id") == step_id
    ]
    return str(step["run"])


DERIVE = ("build", "version")
PROMOTE = ("promote", "tags")


@pytest.fixture
def checkout(tmp_path: Path) -> Callable[..., dict[str, str]]:
    """A repository with the script, a release, a release candidate, and a later commit; and a
    function that runs a step of the workflow there as the workflow runs it: the step that derives
    the version (default), or with `promote=True` the step that decides the tags of a published
    release, with `at` the tag it checks out and PUBLISHED the published releases that `gh` lists.
    `uv` and `python3` stand for the Python of this test; the release v0.2.0 is tagged when a step
    names it."""
    root = tmp_path / "checkout"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "build_version.py").write_bytes(
        (ROOT / "scripts" / "build_version.py").read_bytes()
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "uv").write_text(f'#!/bin/sh\nshift 3\nexec "{sys.executable}" "$@"\n')
    (bin_dir / "python3").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    # `gh release list` answers with the tags in PUBLISHED, one per line
    (bin_dir / "gh").write_text('#!/bin/sh\nfor tag in $PUBLISHED; do echo "$tag"; done\n')
    for program in ("uv", "python3", "gh"):
        (bin_dir / program).chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "Ada Example",
        "GIT_AUTHOR_EMAIL": "ada@example.com",
        "GIT_COMMITTER_NAME": "Ada Example",
        "GIT_COMMITTER_EMAIL": "ada@example.com",
    }

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(root), *args], env=env, check=True, capture_output=True)

    def commit(version: str, tag: str | None = None) -> None:
        # Two packages, one of which pins the other, as the packages of ManyPens do
        for name, pins in (("manypens-core", ""), ("manypens", f'"manypens-core=={version}"')):
            package = root / "packages" / name.removeprefix("manypens-")
            package.mkdir(parents=True, exist_ok=True)
            (package / "pyproject.toml").write_text(
                f'[project]\nname = "{name}"\nversion = "{version}"\ndependencies = [{pins}]\n'
            )
        git("add", "-A")
        git("commit", "--quiet", "--allow-empty", "-m", f"version {version}")
        if tag:
            git("tag", tag)

    git("init", "--quiet", "--initial-branch", "main")
    commit("0.1.0", "v0.1.0")
    commit("0.2.0", "v0.2.0rc1")

    def run(promote: bool = False, at: str = "main", **variables: str) -> dict[str, str]:
        output = tmp_path / "output"
        output.write_text("")
        if "v0.2.0" in (variables.get("REF_NAME"), variables.get("TAG")):
            git("tag", "--force", "v0.2.0", "main")
        git("checkout", "--quiet", at)
        try:
            done = subprocess.run(
                ["bash", "-e", "-o", "pipefail", "-c", command(*PROMOTE if promote else DERIVE)],
                cwd=root,
                env={
                    **env,
                    "GITHUB_OUTPUT": str(output),
                    "RUNNER_TEMP": str(tmp_path),
                    "GITHUB_REPOSITORY": "manypens-hq/manypens",
                    "PULL_REQUEST": "",
                    **variables,
                },
                capture_output=True,
                text=True,
                check=True,
            )
        finally:
            git("checkout", "--quiet", "packages")
            git("checkout", "--quiet", "main")
        values = dict(line.split("=", 1) for line in output.read_text().splitlines())
        assert done.stdout.splitlines() == output.read_text().splitlines()
        return values

    return run


def test_each_event_builds_its_channel_and_a_release_only_its_candidate(
    checkout: Callable[..., dict[str, str]],
) -> None:
    events = {
        "a pull request": {
            "EVENT": "pull_request",
            "REF_TYPE": "branch",
            "REF_NAME": "5/merge",
            "PULL_REQUEST": "5",
        },
        "a push to main": {"EVENT": "push", "REF_TYPE": "branch", "REF_NAME": "main"},
        "a manual run": {"EVENT": "workflow_dispatch", "REF_TYPE": "branch", "REF_NAME": "main"},
        "a release candidate": {"EVENT": "push", "REF_TYPE": "tag", "REF_NAME": "v0.2.0rc1"},
        "a release": {"EVENT": "push", "REF_TYPE": "tag", "REF_NAME": "v0.2.0"},
    }
    built = {name: checkout(**variables) for name, variables in events.items()}
    pull_request = built.pop("a pull request")
    assert pull_request["channel"] == "pr"
    assert re.fullmatch(r"0\.2\.0\.dev1\+pr5\.g[0-9a-f]{12}", pull_request["version"])
    commit = pull_request["version"][-12:]
    assert pull_request["docker_tags"] == f"pr-5 pr-5-{commit}"
    assert pull_request["packages"] == "manypens manypens-core"
    version = pull_request["version"]
    assert pull_request["files"].split() == [
        f"manypens-{version}-py3-none-any.whl",
        f"manypens-{version}.tar.gz",
        f"manypens_core-{version}-py3-none-any.whl",
        f"manypens_core-{version}.tar.gz",
    ]
    assert {name: (b["channel"], b["docker_tags"]) for name, b in built.items()} == {
        "a push to main": ("edge", "edge"),
        "a manual run": ("edge", "edge"),
        "a release candidate": ("rc", "0.2.0rc1"),
        "a release": ("stable", "0.2.0-candidate"),
    }
    assert re.fullmatch(r"0\.2\.0\.dev1\+g[0-9a-f]{12}", built["a push to main"]["version"])
    assert built["a release candidate"]["version"] == "0.2.0rc1"
    assert built["a release"]["version"] == "0.2.0"


def test_a_published_release_gets_its_tags_and_latest_only_as_the_newest_published(
    checkout: Callable[..., dict[str, str]],
) -> None:
    newest = checkout(promote=True, TAG="v0.2.0", PUBLISHED="v0.1.0 v0.2.0")
    assert (newest["version"], newest["docker_tags"]) == ("0.2.0", "0.2.0 latest")
    older = checkout(promote=True, at="v0.1.0", TAG="v0.1.0", PUBLISHED="v0.1.0 v0.2.0")
    assert (older["version"], older["docker_tags"]) == ("0.1.0", "0.1.0")
    # The tag v0.2.0 exists, but its release is not published
    alone = checkout(promote=True, at="v0.1.0", TAG="v0.1.0", PUBLISHED="v0.1.0")
    assert (alone["version"], alone["docker_tags"]) == ("0.1.0", "0.1.0 latest")
    # A run started again after the release was turned back into a draft, marked as a
    # pre-release, or deleted: `gh release list` no longer lists it, and no tag is decided
    with pytest.raises(subprocess.CalledProcessError) as withdrawn:
        checkout(promote=True, TAG="v0.2.0", PUBLISHED="v0.1.0")
    assert "not among the published releases" in withdrawn.value.stderr
    assert "docker_tags" not in withdrawn.value.stdout
    with pytest.raises(subprocess.CalledProcessError) as refused:
        checkout(promote=True, at="v0.2.0rc1", TAG="v0.2.0rc1", PUBLISHED="v0.1.0")
    assert "nothing to promote" in refused.value.stderr


# --- images-cleanup.yml --------------------------------------------------------------------------


def cleanup_problems(text: str) -> list[str]:
    found = []
    workflow = load(text)
    on = triggers(workflow)
    if set(on or {}) != {"pull_request", "schedule", "workflow_dispatch"}:
        return [f"triggers: {on!r}"]
    if on["pull_request"] != {"types": ["closed"]}:
        found.append(f"pull_request: {on['pull_request']!r}")
    if len(on["schedule"]) != 1:
        found.append(f"schedule: {on['schedule']!r}")
    inputs = (on["workflow_dispatch"] or {}).get("inputs") or {}
    if inputs != {
        "dry_run": {
            "description": "Only list what would be deleted",
            "type": "boolean",
            "default": False,
        }
    }:
        found.append(f"inputs: {inputs!r}")
    if workflow.get("permissions") != {}:
        found.append(f"permissions of the workflow: {workflow.get('permissions')!r}")
    if (workflow.get("concurrency") or {}).get("cancel-in-progress") is not False:
        found.append("a run may be cancelled")
    jobs = workflow.get("jobs") or {}
    if set(jobs) != {"prune"}:
        return [*found, f"jobs: {sorted(jobs)}"]
    job = jobs["prune"]
    if job.get("permissions") != {
        "contents": "read",
        "packages": "write",
        "pull-requests": "read",
    }:
        found.append(f"permissions: {job.get('permissions')!r}")
    if (
        job.get("if")
        != f"{OWN_REPOSITORY} && (github.event_name != 'pull_request' || {OWN_BRANCH})"
    ):
        found.append(f"condition: {job.get('if')!r}")
    if job.get("timeout-minutes") != 10:
        found.append(f"time limit: {job.get('timeout-minutes')!r}")
    steps = steps_of(job)
    if len(steps) != 2 or steps[0].get("with") != {
        "ref": "${{ github.event.repository.default_branch }}",
        "persist-credentials": False,
    }:
        return [*found, "the script of the default branch is not the one that runs"]
    step = steps[1]
    if step.get("env") != {
        "GITHUB_TOKEN": "${{ github.token }}",
        "DRY_RUN": "${{ inputs.dry_run }}",
    }:
        found.append(f"environment: {step.get('env')!r}")
    run = str(step.get("run", ""))
    for part in (
        "apply=(--apply)\n",
        'if [ "$DRY_RUN" = "true" ]; then apply=(); fi\n',
        "python3 scripts/prune_images.py --owner manypens-hq --package manypens \\\n",
        '--repository "$GITHUB_REPOSITORY" "${apply[@]}"',
    ):
        if part not in run:
            found.append(f"the command lacks {part!r}")
    if "${{" in run or "continue-on-error" in step or "|| true" in run:
        found.append("the command")
    return found


def test_the_cleanup_workflow_keeps_its_rules() -> None:
    assert cleanup_problems(CLEANUP.read_text(encoding="utf-8")) == []


CLEANUP_CHANGES = [
    ("more permissions", "      pull-requests: read\n", "      pull-requests: write\n"),
    ("permissions for every job", "permissions: {}\n", "permissions:\n  packages: write\n"),
    (
        "a fork",
        f" && (github.event_name != 'pull_request' || {OWN_BRANCH})",
        "",
    ),
    (
        "the script of the pull request",
        "          ref: ${{ github.event.repository.default_branch }}\n",
        "",
    ),
    ("a dry run by default", "        default: false\n", "        default: true\n"),
    ("never deleting", "          apply=(--apply)\n", "          apply=()\n"),
    ("a failure tolerated", '"${apply[@]}"', '"${apply[@]}" || true'),
    (
        "another trigger",
        "  pull_request:\n    types: [closed]\n",
        "  pull_request:\n    types: [closed]\n  push:\n",
    ),
    (
        "an input in the command",
        'if [ "$DRY_RUN" = "true" ]',
        'if [ "${{ inputs.dry_run }}" = "true" ]',
    ),
]


@pytest.mark.parametrize(
    ("change", "old", "new"), CLEANUP_CHANGES, ids=[change for change, _, _ in CLEANUP_CHANGES]
)
def test_a_changed_cleanup_workflow_is_refused(change: str, old: str, new: str) -> None:
    text = CLEANUP.read_text(encoding="utf-8")
    assert text.count(old) >= 1, f"{change}: the workflow no longer has {old!r}"
    changed = text.replace(old, new, 1)
    assert cleanup_problems(changed) + common_problems(CLEANUP.name, changed) != [], change


# --- The Dockerfile, the entrypoint, the example for Compose -------------------------------------

STAGE = re.compile(r"^FROM (?:--platform=\$BUILDPLATFORM )?(?P<image>\S+) AS (?P<name>[\w-]+)$")


def stages(text: str) -> dict[str, str]:
    """The text of every stage by its name, the line FROM included."""
    found: dict[str, str] = {}
    name = ""
    for line in text.splitlines():
        if line.startswith("FROM "):
            match = STAGE.fullmatch(line)
            name = match["name"] if match else f"unnamed {len(found)}"
            found[name] = ""
        if name:
            found[name] += line + "\n"
    return found


def dockerfile_problems(text: str) -> list[str]:
    found = []
    head = text.split("\nFROM ", 1)[0]
    arguments = dict(re.findall(r"^ARG (\w+)=(\S*)$", head, re.MULTILINE))
    images = {name: value for name, value in arguments.items() if name.endswith("_IMAGE")}
    if set(images) != {"PYTHON_IMAGE", "NODE_IMAGE", "UV_IMAGE"}:
        found.append(f"base images: {sorted(images)}")
    for name, value in images.items():
        if not PINNED.fullmatch(value):
            found.append(f"{name} is not pinned by its digest: {value}")
    if arguments.get("WHEEL_SOURCE") != "tree":
        found.append("the wheel does not come from the sources by default")
    by_name = stages(text)
    for name, stage in by_name.items():
        match = STAGE.fullmatch(stage.splitlines()[0])
        image = match["image"] if match else ""
        if image not in {
            "${PYTHON_IMAGE}",
            "${NODE_IMAGE}",
            "${UV_IMAGE}",
            "wheel-${WHEEL_SOURCE}",
        }:
            found.append(f"stage {name}: FROM {stage.splitlines()[0]!r}")
    if list(by_name)[-1:] != ["runtime"]:
        return [*found, f"the last stage is not the image: {list(by_name)}"]
    for name, stage in by_name.items():
        if "--from=node" in stage and name != "wheel-tree":
            found.append(f"stage {name}: Node.js")
        if "--from=uv" in stage and name != "wheel-tree":
            found.append(f"stage {name}: uv")
    runtime = by_name["runtime"]
    for part in (
        "FROM ${PYTHON_IMAGE} AS runtime\n",
        "COPY --from=venv /opt/manypens /opt/manypens\n",
        "USER 10001:10001\n",
        "VOLUME /data\n",
        "EXPOSE 8100\n",
        "MP_DATA_DIR=/data",
        "MP_HOST=0.0.0.0",
        "HEALTHCHECK ",
        "urlopen('http://127.0.0.1:%s/api/health' % (os.environ.get('MP_PORT') or '8100')",
        'org.opencontainers.image.source="https://github.com/manypens-hq/manypens"',
        'org.opencontainers.image.licenses="AGPL-3.0-or-later"',
        'org.opencontainers.image.version="${VERSION}"',
        'org.opencontainers.image.revision="${REVISION}"',
        'ENTRYPOINT ["manypens-entrypoint"]\n',
    ):
        if part not in runtime:
            found.append(f"the image lacks {part!r}")
    if runtime.count("COPY --from=") != 1:
        found.append("the image takes more than the virtual environment from the build")
    venv = by_name.get("venv", "")
    for part in (
        "COPY --from=wheel /wheel/ /tmp/wheel/",
        "pip install --require-hashes --only-binary :all: -r /tmp/requirements.txt",
        "pip install --no-deps /tmp/wheel/*.whl",
        "pip check",
    ):
        if part not in venv:
            found.append(f"the virtual environment lacks {part!r}")
    export = by_name.get("requirements", "")
    for part in ('"--frozen"', '"--no-dev"', '"--extra", "postgres"', '"--no-emit-workspace"'):
        if part not in export:
            found.append(f"the dependencies are not exported with {part}")
    # uv.lock describes the workspace: every package of it has to be there for the export
    for package in sorted((ROOT / "packages").glob("*/pyproject.toml")):
        directory = package.parent.relative_to(ROOT).as_posix()
        if f"COPY {directory}/pyproject.toml {directory}/\n" not in export:
            found.append(f"the export lacks {directory}/pyproject.toml")
    if "uv build --all-packages --wheel --out-dir /wheel" not in by_name.get("wheel-tree", ""):
        found.append("the wheels of the sources are not those of every package")
    dist = by_name.get("wheel-dist", "")
    for part in (
        "COPY --from=dist / /wheel/",
        '[ -f SHA256SUMS ] || { echo "The build context dist has no SHA256SUMS" >&2; exit 1; }',
        "SHA256SUMS) ;;",
        '*.whl) grep -q "  $file\\$" SHA256SUMS \\\n                || { echo',
        '*) echo "The build context dist has to hold only wheels and SHA256SUMS',
        "sha256sum --check --strict --ignore-missing SHA256SUMS",
    ):
        if part not in dist:
            found.append(f"the wheels of the build context are not checked with {part!r}")
    if "wheel-${WHEEL_SOURCE} AS wheel\n" not in text:
        found.append("the wheel is not chosen by WHEEL_SOURCE")
    return found


def test_the_dockerfile_keeps_its_rules() -> None:
    assert dockerfile_problems(DOCKERFILE.read_text(encoding="utf-8")) == []


DOCKERFILE_CHANGES = [
    (
        "Python by its tag",
        "python:3.13.18-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7",
        "python:3.13.18-slim-trixie",
    ),
    ("Node.js by its digest alone", "node:24.23.0-trixie-slim@", "node@"),
    (
        "uv by its tag",
        "@sha256:df4cae8f3a96d175e2e5f992e597550000edbe78fdc2594d5cd8de1a217f504c",
        "",
    ),
    ("an image in a FROM", "FROM ${PYTHON_IMAGE} AS runtime", "FROM python:3.13-slim AS runtime"),
    (
        "another base image",
        "ARG WHEEL_SOURCE=tree",
        "ARG BASE_IMAGE=debian:13\nARG WHEEL_SOURCE=tree",
    ),
    ("the checked wheel not the default", "ARG WHEEL_SOURCE=tree", "ARG WHEEL_SOURCE=dist"),
    (
        "Node.js in the image",
        "COPY --from=venv /opt/manypens /opt/manypens\n",
        "COPY --from=venv /opt/manypens /opt/manypens\n"
        "COPY --from=node /usr/local/bin/node /usr/local/bin/node\n",
    ),
    (
        "uv in the image",
        "COPY --from=venv /opt/manypens /opt/manypens\n",
        "COPY --from=venv /opt/manypens /opt/manypens\nCOPY --from=uv /uv /usr/local/bin/uv\n",
    ),
    ("as root", "USER 10001:10001\n", ""),
    ("no volume", "VOLUME /data\n", ""),
    ("no health check", "%s/api/health'", "%s/'"),
    ("the health check on another port", "os.environ.get('MP_PORT')", "os.environ.get('PORT')"),
    ("no hashes", " --require-hashes", ""),
    ("sources compiled", " --only-binary :all:", ""),
    ("the dependencies not checked", "\n    && /opt/manypens/bin/pip check", ""),
    ("the development tools", '"--no-dev", ', ""),
    ("the lock not frozen", '"--frozen", ', ""),
    (
        "the sums of the wheels not checked",
        "sha256sum --check --strict --ignore-missing SHA256SUMS",
        "true",
    ),
    ("a wheel not in SHA256SUMS", 'grep -q "  $file\\$" SHA256SUMS', "true"),
    ("other files", '*) echo "The build context dist has to hold only', '*) true; echo "'),
    ("no SHA256SUMS", "[ -f SHA256SUMS ] ||", "true ||"),
    ("the workspace exported", '"--no-emit-workspace"', '"--no-emit-project"'),
    ("a package missing in the export", "COPY packages/draw/pyproject.toml packages/draw/\n", ""),
    ("one package from the sources", "RUN uv build --all-packages --wheel", "RUN uv build --wheel"),
    (
        "no source of the image",
        'org.opencontainers.image.source="https://github.com/manypens-hq/manypens" \\\n',
        "",
    ),
]


@pytest.mark.parametrize(
    ("change", "old", "new"),
    DOCKERFILE_CHANGES,
    ids=[change for change, _, _ in DOCKERFILE_CHANGES],
)
def test_a_changed_dockerfile_is_refused(change: str, old: str, new: str) -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert text.count(old) >= 1, f"{change}: the Dockerfile no longer has {old!r}"
    assert dockerfile_problems(text.replace(old, new, 1)) != [], change


# A call of init before the server is marked: init then says what to do in the image
SERVER_FOLLOWS = " (the server follows)"
ENTRYPOINT_CASES = [
    ((), "", [f"init{SERVER_FOLLOWS}", "serve"]),
    (("serve", "--port", "9000"), "", [f"init{SERVER_FOLLOWS}", "serve --port 9000"]),
    (("migrate",), "", ["init", "migrate"]),
    (("init", "--help"), "", ["init --help"]),
    (("search", "rebuild"), "", ["search rebuild"]),
    (("--version",), "", ["--version"]),
    (("printf", "%s", "as given"), "as given", []),
]


def entrypoint(tmp_path: Path, *arguments: str, **variables: str) -> tuple[int, str, list[str]]:
    """Run the entrypoint with a stand-in for `manypens` that writes down how it was called: the
    exit code, the output, and the calls of `manypens`. Only the programs of the system are on the
    path besides it, so that no other `serve` or `migrate` can stand in."""
    calls = tmp_path / "calls"
    calls.write_text("")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "manypens").write_text(
        f'#!/bin/sh\necho "$*${{MANYPENS_SERVER_FOLLOWS:+{SERVER_FOLLOWS}}}" >> "$CALLS"\n'
        'if [ "$1" = init ] && [ -n "${FAIL_INIT:-}" ]; then exit 3; fi\n'
    )
    (bin_dir / "manypens").chmod(0o755)
    done = subprocess.run(
        [str(ENTRYPOINT), *arguments],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "CALLS": str(calls), **variables},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    return done.returncode, done.stdout, calls.read_text().splitlines()


@pytest.mark.parametrize(
    ("arguments", "output", "calls"),
    ENTRYPOINT_CASES,
    ids=["nothing", "serve", "migrate", "init", "search", "an option", "another program"],
)
def test_the_entrypoint_initializes_before_the_server_and_runs_anything_else_as_given(
    tmp_path: Path, arguments: tuple[str, ...], output: str, calls: list[str]
) -> None:
    assert entrypoint(tmp_path, *arguments) == (0, output, calls)


def test_the_server_does_not_start_when_the_data_directory_cannot_be_initialized(
    tmp_path: Path,
) -> None:
    assert entrypoint(tmp_path, FAIL_INIT="1") == (3, "", [f"init{SERVER_FOLLOWS}"])
    assert entrypoint(tmp_path, "migrate", FAIL_INIT="1") == (3, "", ["init"])


def test_the_entrypoint_is_the_one_of_the_image() -> None:
    text = ENTRYPOINT.read_text(encoding="utf-8")
    assert text.startswith("#!/bin/sh\n")
    assert "set -eu\n" in text
    # exec: the stop signal reaches the server, not a shell that waits for it
    assert '        exec manypens "$@"\n' in text
    assert ENTRYPOINT.stat().st_mode & 0o111 == 0o111
    assert "COPY docker/entrypoint.sh /usr/local/bin/manypens-entrypoint\n" in DOCKERFILE.read_text(
        encoding="utf-8"
    )


def test_the_build_context_leaves_out_what_never_belongs_into_an_image() -> None:
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    for pattern in (
        ".git",
        ".venv",
        ".env",
        ".env.*",
        "dist",
        "**/node_modules",
        "packages/core/src/manypens/static",
        "packages/draw/src/manypens/draw/static",
        "**/manypens.toml",
        "**/*.sqlite3",
        "**/*.pem",
        "**/*.key",
        ".dev",
    ):
        assert pattern in ignored, pattern
    assert not [line for line in ignored if line.startswith("!")]


def test_the_example_for_compose_binds_to_this_machine_and_names_the_image() -> None:
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    (service,) = compose["services"].values()
    assert service["image"] == f"{IMAGE_NAME}:${{MANYPENS_TAG:-latest}}"
    assert service["ports"] == ["127.0.0.1:8100:8100"]
    assert [volume.split(":")[1] for volume in service["volumes"]] == ["/data"]
    environment = service["environment"]
    assert environment["MP_BASE_URL"].startswith("https://")
    # The one trusted proxy is the gateway of the network, through which the reverse proxy on
    # this machine reaches the container; another container in the network is not trusted.
    (network,) = compose["networks"]["default"]["ipam"]["config"]
    gateway = ipaddress.ip_address(network["gateway"])
    assert gateway in ipaddress.ip_network(network["subnet"])
    assert environment["MP_TRUSTED_PROXIES"] == str(gateway)
