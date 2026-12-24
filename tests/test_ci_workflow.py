"""The workflows of the continuous integration pin every Docker image by its digest, as they pin
every action by its commit: a tag can be moved to another image, a digest cannot. The tag stays in
front of the digest (`name:tag@sha256:...`), so that people see which version the digest stands
for; Docker pulls by the digest alone.

Checked are the images of containers and services, actions from Docker (`docker://`), and the
environment variables whose name ends in IMAGE (for example MP_NGINX_IMAGE, which the tests through
nginx pull and run), and, in the text of each workflow, every line with an `image:` key (with or
without quotes around the value). The local containers of scripts/dev.sh use the same images as the
services of the continuous integration.

Further checked for ci.yml (the decision on the Actions minutes): the jobs its matrices start for
each event (the slim run of a push or pull request, the full run of workflow_dispatch), with the
Python tests on 3.12 and 3.15 only and PostgreSQL only with 3.12; the groups into which the Python
tests and the browser tests are split (PYTHON_GROUPS and BROWSER_GROUPS in tests/conftest.py): the
matrix runs exactly these groups, and every test module is in exactly one group of each table it
has tests for; the files whose change starts no run (the filter `paths`): exactly the Markdown
files that none of its checks, the build, or a script reads; and the time limit of every job. A
reader counts when it names the file (its path, or its name together with its directory), so the
files that checks read are named one by one, as the generated documents of the license check are
(scripts/dependencies.py); a reader that finds Markdown files by a pattern is recognized as such
and has to be listed (PATTERN_READERS).

And for docs.yml, the small workflow for the documentation: it starts for every Markdown file, it
runs the sections "docs" and "clean" of scripts/test.sh, the latter on the history of the branch,
and the tests of the section "docs" (DOCS_MODULES in tests/conftest.py) are the only readers that
may read Markdown files without a run of ci.yml, whether they name the files or find them by a
pattern. The test of scripts/dev-env.sh in zsh runs where zsh is installed for it: in the group of
the Python tests that holds its module, and on macOS.

And for every workflow: apt on a runner of Ubuntu installs nothing before scripts/apt-update.sh has
loaded the package lists of Ubuntu (on the runner, `apt-get update` now and then loads only the
other sources of the image), neither by apt-get nor through `playwright install --with-deps`; and
that script retries until the lists of Ubuntu are there, and fails with a message after its last
attempt (run here with stand-ins for apt). Before playwright installs the libraries of the browsers,
which has no time limit of its own, scripts/apt-browser-packages.sh downloads them for the same
browsers; both scripts stop an attempt that takes too long and go on with the next mirror of Ubuntu
(scripts/apt-next-mirror.sh), so that a slow mirror does not use up the time of a job.

And for audit.yml, the lookup of the locked dependencies in the databases of known
vulnerabilities: when it runs (a change of the dependencies, once a week, by hand), the version of
uv it pins, and its two commands, with no exception but the one accepted finding and without a
limit on the severity.
"""

from __future__ import annotations

import ast
import itertools
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import (
    BROWSER_GROUPS,
    DOCS_MODULES,
    PYTHON_GROUPS,
    chosen_group,
    group_of_module,
)

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
# repository[:tag]@sha256:<64 hex digits>, with the tag
PINNED = re.compile(
    r"[a-z0-9]+(?:[._/-][a-z0-9]+)*(?::[0-9]+)?(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)*"
    r":[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}@sha256:[0-9a-f]{64}"
)
# The value of an `image:` key; quotes around it are YAML, not part of the reference
IMAGE_LINE = re.compile(
    r"""^\s*-?\s*image:\s*(?:"([^"]*)"|'([^']*)'|(.*?))\s*(?:\#.*)?$""", re.MULTILINE
)
CI = ROOT / ".github" / "workflows" / "ci.yml"
DEV = ROOT / "scripts" / "dev.sh"
DEV_IMAGE = re.compile(r'^(DB_IMAGE|MAIL_IMAGE)="([^"]*)"$', re.MULTILINE)


def _env(where: str, values: dict[str, Any] | None) -> Iterator[tuple[str, str]]:
    for name, value in (values or {}).items():
        if str(name).upper().endswith("IMAGE"):
            yield f"{where}, environment variable {name}", str(value)


def _image(spec: Any) -> str:
    return str(spec if isinstance(spec, str) else (spec or {}).get("image"))


def images(workflow: dict[str, Any]) -> Iterator[tuple[str, str]]:
    """(where, reference) for every image a workflow uses."""
    yield from _env("workflow", workflow.get("env"))
    for name, job in (workflow.get("jobs") or {}).items():
        where = f"job {name}"
        yield from _env(where, job.get("env"))
        if "container" in job:
            yield f"{where}, container", _image(job["container"])
        for service, spec in (job.get("services") or {}).items():
            yield f"{where}, service {service}", _image(spec)
        for number, step in enumerate(job.get("steps") or [], start=1):
            yield from _env(f"{where}, step {number}", step.get("env"))
            uses = str(step.get("uses", ""))
            if uses.startswith("docker://"):
                yield f"{where}, step {number}", uses.removeprefix("docker://")


def unpinned(text: str) -> list[str]:
    """Every image of the workflow `text` that is not pinned by its digest, with the tag."""
    found = list(images(yaml.safe_load(text)))
    for match in IMAGE_LINE.finditer(text):
        reference = next(group for group in match.groups() if group is not None)
        found.append((f"line {text.count(chr(10), 0, match.start()) + 1}", reference))
    return [f"{where}: {ref}" for where, ref in found if not PINNED.fullmatch(ref)]


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_every_image_is_pinned_by_its_digest(workflow: Path) -> None:
    assert unpinned(workflow.read_text(encoding="utf-8")) == []


def test_the_images_of_the_ci_are_found() -> None:
    ci = ROOT / ".github" / "workflows" / "ci.yml"
    workflow = yaml.safe_load(ci.read_text(encoding="utf-8"))
    references = {reference.split(":")[0] for _, reference in images(workflow)}
    assert {"postgres", "axllent/mailpit", "nginx"} <= references


EXAMPLE = """
env:
  BUILD_IMAGE: alpine:3.21
jobs:
  test:
    container: node:24
    env:
      MP_NGINX_IMAGE: nginx:1.30.1-alpine
    services:
      db:
        image: postgres:16-alpine
      cache: redis:8@sha256:{digest}
      mail:
        image: axllent/mailpit@sha256:{digest}
    steps:
      - uses: docker://hadolint/hadolint:v2.14.0
      - env:
          STEP_IMAGE: busybox:1.37
        run: true
      - uses: docker://ghcr.io/owner/tool:1.0@sha256:{digest}
""".format(digest="0" * 64)


def test_a_tag_without_a_digest_and_a_digest_without_a_tag_are_found() -> None:
    assert unpinned(EXAMPLE) == [
        "workflow, environment variable BUILD_IMAGE: alpine:3.21",
        "job test, environment variable MP_NGINX_IMAGE: nginx:1.30.1-alpine",
        "job test, container: node:24",
        "job test, service db: postgres:16-alpine",
        f"job test, service mail: axllent/mailpit@sha256:{'0' * 64}",
        "job test, step 1: hadolint/hadolint:v2.14.0",
        "job test, step 2, environment variable STEP_IMAGE: busybox:1.37",
        "line 11: postgres:16-alpine",
        f"line 14: axllent/mailpit@sha256:{'0' * 64}",
    ]


def test_quotes_around_an_image_are_not_part_of_it() -> None:
    pinned = f"postgres:16-alpine@sha256:{'0' * 64}"
    quoted = f"""
jobs:
  test:
    services:
      double:
        image: "{pinned}"
      single:
        image: '{pinned}'  # a comment
      plain:
        image: {pinned}
"""
    assert unpinned(quoted) == []
    assert unpinned(quoted.replace(pinned, "postgres:16-alpine")) == [
        "job test, service double: postgres:16-alpine",
        "job test, service single: postgres:16-alpine",
        "job test, service plain: postgres:16-alpine",
        "line 6: postgres:16-alpine",
        "line 8: postgres:16-alpine",
        "line 10: postgres:16-alpine",
    ]


def test_the_local_containers_use_the_images_of_the_ci() -> None:
    local = dict(DEV_IMAGE.findall(DEV.read_text(encoding="utf-8")))
    assert set(local) == {"DB_IMAGE", "MAIL_IMAGE"}
    workflow = yaml.safe_load(CI.read_text(encoding="utf-8"))
    services = {ref for where, ref in images(workflow) if ", service " in where}
    for reference in local.values():
        assert PINNED.fullmatch(reference), reference
        assert reference in services, reference


# --- Matrix, triggers, and time limits of ci.yml ------------------------------------------------

EVENTS = ("push", "pull_request", "workflow_dispatch")
# The value of a matrix key that differs between the full and the slim run:
# ${{ fromJSON(github.event_name == 'workflow_dispatch' && '[full]' || '[slim]') }}
SIZES = re.compile(
    r"^\$\{\{ fromJSON\(github\.event_name == 'workflow_dispatch' && '(\[[^']*\])' "
    r"\|\| '(\[[^']*\])'\) \}\}$"
)
# The filter of a push and a pull request: every file starts a run, except the Markdown files, and
# of those again the ones that tests or scripts read (the last matching pattern wins)
PATHS = [
    "**",
    ".github/**",
    ".dockerignore",
    ".editorconfig",
    ".gitignore",
    "!**.md",
    "docs/dependencies.md",
    "docs/installation.md",
    "docs/reverse-proxy.md",
    "tests/**.md",
    "packages/*/THIRD_PARTY_NOTICES.md",
]
# The filter of docs.yml: every Markdown file, and the workflow itself
DOCS_PATHS = ["**.md", ".github/workflows/docs.yml"]
DOCS_WORKFLOW = ".github/workflows/docs.yml"
DOCS = ROOT / DOCS_WORKFLOW
# The step that installs zsh on a runner of Ubuntu, which has none, after the package lists of
# Ubuntu are loaded (scripts/apt-update.sh)
INSTALL_ZSH = "scripts/apt-update.sh zsh\nsudo apt-get install -y --no-install-recommends zsh\n"
APT_UPDATE = ROOT / "scripts" / "apt-update.sh"
APT_BROWSER_PACKAGES = ROOT / "scripts" / "apt-browser-packages.sh"
# The mirrors of a runner, as its image names them in /etc/apt/apt-mirrors.txt
MIRRORS = (
    "http://azure.archive.ubuntu.com/ubuntu/\tpriority:1\n"
    "https://archive.ubuntu.com/ubuntu/\tpriority:2\n"
    "https://security.ubuntu.com/ubuntu/\tpriority:3\n"
)
# The same after the first one was slow
NEXT_MIRROR = MIRRORS.replace("priority:1", "priority:9")


# The release the stand-ins for apt play; the tests of scripts/apt-update.sh give the script a
# file of its own in MP_OS_RELEASE that names it, whatever system they run on
RELEASE = "resolute"


# The checks of the documentation, which docs.yml runs (the section "docs" of scripts/test.sh): a
# Markdown file that only they read needs no run of ci.yml
DOCS_READERS = {"scripts/check_docs.py"} | {f"tests/{name}" for name in DOCS_MODULES}
# Mentions of a left-out file that do not make a run necessary
NOT_READ = {
    # The workflow of the contributor license agreement names it for the contributors to sign;
    # ci.yml and its filter do not concern that workflow
    "CLA.md": {".github/workflows/cla.yml"},
    # A file of that name in the examples of the hygiene check
    "README.md": {"tests/test_check_clean.py"},
}
# The README files of the packages (README.md of the repository is the one of the suite) and the
# copies of TRADEMARKS.md in the directories of the packages, with the file they are copies of.
# The build packs them whatever they say: the hook of every package names README.md and rewrites
# the links of a description, refusing nothing, and the pyproject.toml of the packages name them
# as description and license files. scripts/check_package.py names README.md as the name of a
# description in a source distribution, scripts/dependencies.py the notice in the documents it
# writes, and the tests of the packages compare the built packages with these files byte for
# byte. What they can get wrong is checked without a build by tests/test_package_description.py,
# one of the checks of docs.yml: a link that stays relative, a link to a file that does not exist,
# no .png image, no link to exactly docs/index.md (with an anchor it is another address), and a
# copy that is not the file at the top of the repository
PACKAGE_FILES = {
    f"packages/{package}/{name}"
    for package in ("core", "draw", "projects", "suite")
    for name in ("pyproject.toml", "hatch_build.py")
}
PACKAGE_TESTS = {"tests/unit/test_package.py", "tests/test_check_package.py"}
NOT_READ["README.md"] |= PACKAGE_FILES | PACKAGE_TESTS | {"scripts/check_package.py"}
NOT_READ |= {
    "packages/core/README.md": PACKAGE_FILES | PACKAGE_TESTS | {"scripts/check_package.py"},
    "packages/draw/README.md": {
        "packages/core/hatch_build.py",
        "packages/draw/hatch_build.py",
        "packages/projects/hatch_build.py",
        "packages/suite/hatch_build.py",
        "packages/draw/pyproject.toml",
        "scripts/check_package.py",
        *PACKAGE_TESTS,
    },
    "TRADEMARKS.md": {
        "packages/core/pyproject.toml",
        "packages/draw/pyproject.toml",
        "packages/projects/pyproject.toml",
    }
    | PACKAGE_TESTS,
    "packages/core/TRADEMARKS.md": {
        "packages/core/pyproject.toml",
        "packages/draw/pyproject.toml",
        "packages/projects/pyproject.toml",
        "scripts/dependencies.py",
        *PACKAGE_TESTS,
    },
    "packages/draw/TRADEMARKS.md": {
        "packages/draw/pyproject.toml",
        "scripts/dependencies.py",
        *PACKAGE_TESTS,
    },
    "packages/projects/README.md": {
        "packages/core/hatch_build.py",
        "packages/draw/hatch_build.py",
        "packages/projects/hatch_build.py",
        "packages/suite/hatch_build.py",
        "packages/projects/pyproject.toml",
        "scripts/check_package.py",
        *PACKAGE_TESTS,
    },
    "packages/projects/TRADEMARKS.md": {
        "packages/projects/pyproject.toml",
        "scripts/dependencies.py",
        *PACKAGE_TESTS,
    },
}
NOT_READ |= {
    # Named as addresses of the project (Project-URL of the package, the file `manypens init`
    # writes): nothing reads their content. That the pages exist is checked by the link check of
    # docs.yml, since README.md and the index link them
    "CHANGELOG.md": {"tests/unit/test_package.py"},
    "docs/index.md": {
        "packages/core/pyproject.toml",
        "packages/draw/pyproject.toml",
        "packages/projects/pyproject.toml",
        "packages/suite/pyproject.toml",
        "tests/unit/test_package.py",
    },
    "docs/configuration.md": {"packages/core/src/manypens/cli.py", "tests/unit/test_cli.py"},
}
NOT_READ |= {
    # A check run by hand with Docker, not by ci.yml: it runs the commands of the guide to the move
    # into the Docker image. What the guide can get wrong for it (a missing step, a changed
    # command, a quoted message of `manypens init`) is checked without Docker by
    # tests/test_docker_move_guide.py, one of the checks of docs.yml
    "docs/installation.md": {"scripts/check_docker_move.py"},
}
# The tests of the package name these files among the top-level entries of the source
# distribution, which holds every tracked file whatever it says: nothing reads their content
for path in ("CLA.md", "CONTRIBUTING.md", "ROADMAP.md", "SECURITY.md"):
    NOT_READ[path] = NOT_READ.get(path, set()) | {"tests/unit/test_package.py"}
# The text of a GitHub release, which packages.yml writes when a tag is pushed, not ci.yml: it
# takes the section of the version from the changelog (without one it links the changelog) and
# links the installation guide of the tag. Its tests read a changelog of their own and name these
# files only in the links they expect
for path in ("CHANGELOG.md", "docs/installation.md"):
    NOT_READ[path] = NOT_READ.get(path, set()) | {
        "scripts/release_notes.py",
        "tests/test_release_notes.py",
    }
# The headers of the script and of the workflow of the packages name the steps of a release in the
# development guide, whose text neither reads; the header of the audit names the section of the
# guide that describes it
NOT_READ["docs/development.md"] = {
    "scripts/release_notes.py",
    ".github/workflows/packages.yml",
    ".github/workflows/audit.yml",
    # The header of the workspace points to the section on the packages
    "pyproject.toml",
}
# Readers outside the checks of the documentation that find Markdown files by a pattern, with the
# files they find: none today. A new one is added here, and its files to the filter of ci.yml.
PATTERN_READERS: dict[str, list[str]] = {}
# A file that looks for Markdown files by a pattern instead of naming them: a glob, a find, or the
# suffix ".md" on its own as a string, whatever compares it (a suffix, endswith, endsWith in
# TypeScript, a constant used elsewhere), or as a regular expression for the suffix alone (not one
# for a named file such as README\.md), in any case
MARKDOWN_PATTERN = re.compile(
    r"""glob\([^)\n]*\.md|["'/]\*\*?\.md\b|["'`]\.md["'`]|["'/]\\\.md|(?<![\w\]])(?<!\w\))\\\.md\$|-name\s+["']?\*\.md""",
    re.IGNORECASE,
)
# The time limit of every job, in minutes. The groups of the Python tests (unit, one group per job)
# are balanced so that a job takes about 10 minutes, set-up included, and less in the run of a pull
# request; a job of the browser tests (e2e, one group) took up to about 13 minutes in Chromium and
# Firefox as measured on GitHub, and takes about 6 minutes in Chromium alone. A limit is raised when
# a job takes more than 75 % of it. The longest jobs below are rounded up to whole minutes.
LIMITS = {
    "lint": 10,
    "unit": 15,
    "web": 10,
    "e2e": 20,
    "proxy": 20,
    "install": 15,
    "install-macos": 20,
    "upgrade": 15,
    "docker-move": 20,
    "licenses": 5,
    "check-clean": 10,
}
LONGEST_PYTHON_JOB_MIN = 10
LONGEST_BROWSER_JOB_MIN = 13


def ci() -> dict[str, Any]:
    return yaml.safe_load(CI.read_text(encoding="utf-8"))


def triggers(workflow: dict[str, Any]) -> dict[str, Any]:
    # YAML 1.1 (PyYAML) reads the key `on` as the boolean true
    return workflow["on"] if "on" in workflow else workflow[True]


def values(value: Any, event: str) -> list[Any]:
    """The values of a matrix key for an event, as YAML or JSON reads them (a number stays a
    number, a quoted value a string)."""
    if isinstance(value, list):
        return list(value)
    found = SIZES.fullmatch(value)
    assert found, value
    return list(yaml.safe_load(found.group(1 if event == "workflow_dispatch" else 2)))


def same_value(left: Any, right: Any) -> bool:
    """Whether two values of a matrix are equal in type and value: "3.15" and 3.15 are not, and
    neither are 1 and True. Whether GitHub matches an entry of `exclude` whose type differs from
    the values of the matrix is not documented, so such an entry counts as matching nothing."""
    return type(left) is type(right) and left == right


def matrix_jobs(matrix: dict[str, Any], event: str) -> set[tuple[tuple[str, str], ...]]:
    """The jobs GitHub starts from `matrix` for `event`: every combination of the values of its
    keys, less the combinations that match an entry of `exclude` (in all of its keys, with
    `same_value`). The values of a job are given as text, as the name of a job shows them."""
    matrix = dict(matrix)
    exclude = matrix.pop("exclude", [])
    assert "include" not in matrix, "include is not modelled here"
    keys = sorted(matrix)
    for entry in exclude:
        assert set(entry) <= set(keys), entry
    jobs = set()
    for combination in itertools.product(*(values(matrix[key], event) for key in keys)):
        job_values = dict(zip(keys, combination, strict=True))
        if not any(
            all(same_value(job_values[k], v) for k, v in entry.items()) for entry in exclude
        ):
            jobs.add(tuple(sorted((key, str(value)) for key, value in job_values.items())))
    return jobs


def started(job: str, event: str) -> set[tuple[tuple[str, str], ...]]:
    """The jobs GitHub starts from the matrix of `job` in ci.yml for `event`."""
    return matrix_jobs(ci()["jobs"][job]["strategy"]["matrix"], event)


def without_group(jobs: set[tuple[tuple[str, str], ...]]) -> set[tuple[tuple[str, str], ...]]:
    """The jobs without their group: one entry for all the groups of a combination."""
    return {tuple(pair for pair in job if pair[0] != "group") for job in jobs}


def python_jobs(event: str) -> set[tuple[str, str]]:
    """(Python version, database) of every job of the Python tests."""
    return {(dict(job)["python-version"], dict(job)["database"]) for job in started("unit", event)}


@pytest.mark.parametrize("event", ["push", "pull_request"])
def test_the_slim_run_tests_python_3_12_on_sqlite(event: str) -> None:
    assert python_jobs(event) == {("3.12", "sqlite")}
    assert started("install", event) == {
        (("packages", packages), ("python-version", "3.12"))
        for packages in ("core", "core+draw", "core+projects", "suite")
    }
    assert without_group(started("e2e", event)) == {(("database", "sqlite"),)}


def test_the_full_run_tests_python_3_12_on_both_databases_and_3_15_on_sqlite() -> None:
    assert python_jobs("workflow_dispatch") == {
        ("3.12", "sqlite"),
        ("3.12", "postgresql"),
        ("3.15", "sqlite"),
    }
    # Python 3.13 and 3.14 in the installation test of the suite; the platform alone and with
    # Draw or Projects with 3.12
    assert started("install", "workflow_dispatch") == {
        (("packages", "suite"), ("python-version", version))
        for version in ("3.12", "3.13", "3.14", "3.15")
    } | {
        (("packages", packages), ("python-version", "3.12"))
        for packages in ("core", "core+draw", "core+projects")
    }
    assert without_group(started("e2e", "workflow_dispatch")) == {
        (("database", "postgresql"),),
        (("database", "sqlite"),),
    }


@pytest.mark.parametrize(
    ("version", "excluded"),
    [
        ('"3.15"', True),
        # Read as numbers, not as the strings of the matrix: 3.10 even becomes 3.1
        ("3.15", False),
        ("3.10", False),
    ],
)
def test_an_entry_of_exclude_matches_only_values_of_the_same_type(
    version: str, excluded: bool
) -> None:
    matrix = yaml.safe_load(
        'python-version: ["3.10", "3.15"]\n'
        "database: [postgresql, sqlite]\n"
        "group: [1, 2]\n"
        f"exclude:\n  - python-version: {version}\n    database: postgresql\n"
    )
    jobs = {
        (dict(job)["python-version"], dict(job)["database"]) for job in matrix_jobs(matrix, "push")
    }
    assert len(jobs) == 4 - excluded
    assert (("3.15", "postgresql") not in jobs) is excluded
    # A group given as a number matches the numbers of the matrix, as text it matches nothing
    assert len(matrix_jobs({**matrix, "exclude": [{"group": 1}]}, "push")) == 4
    assert len(matrix_jobs({**matrix, "exclude": [{"group": "1"}]}, "push")) == 8


@pytest.mark.parametrize("event", EVENTS)
def test_python_3_13_and_3_14_and_postgresql_beyond_3_12_are_not_in_the_python_tests(
    event: str,
) -> None:
    jobs = python_jobs(event)
    assert not {version for version, _ in jobs} & {"3.13", "3.14"}
    assert {version for version, database in jobs if database == "postgresql"} <= {"3.12"}


# --- Groups of the Python tests and the browser tests --------------------------------------------

# The job of each table, with the table of its groups
GROUP_TABLES = {"unit": PYTHON_GROUPS, "e2e": BROWSER_GROUPS}
TESTS = ROOT / "tests"


@pytest.mark.parametrize("event", EVENTS)
@pytest.mark.parametrize("job", sorted(GROUP_TABLES))
def test_every_job_of_the_tests_runs_in_every_group_of_its_table(job: str, event: str) -> None:
    """In both sizes, every combination of Python version, database, and so on runs once for
    each group of the table, 1 to the number of groups, and for no other group."""
    groups = [str(number) for number in range(1, len(GROUP_TABLES[job]) + 1)]
    jobs = started(job, event)
    assert {dict(each)["group"] for each in jobs} == set(groups)
    assert jobs == {
        tuple(sorted((*combination, ("group", group))))
        for combination in without_group(jobs)
        for group in groups
    }
    # A plain list, the same in both sizes
    assert ci()["jobs"][job]["strategy"]["matrix"]["group"] == list(range(1, len(groups) + 1))


@pytest.mark.parametrize("job", sorted(GROUP_TABLES))
def test_a_job_of_the_tests_runs_its_group_and_names_it(job: str) -> None:
    """scripts/test.sh takes the group from MP_TEST_GROUP; the name of the job shows the group
    and the number of groups."""
    spec = ci()["jobs"][job]
    assert spec["env"]["MP_TEST_GROUP"] == "${{ matrix.group }}"
    assert spec["name"].endswith(f", ${{{{ matrix.group }}}}/{len(GROUP_TABLES[job])})")


def marked(node: ast.AST, marker: str) -> bool:
    """Whether the expression or statement uses `pytest.mark.<marker>` (also with arguments)."""
    return any(
        isinstance(sub, ast.Attribute)
        and sub.attr == marker
        and isinstance(sub.value, ast.Attribute)
        and sub.value.attr == "mark"
        for sub in ast.walk(node)
    )


def kinds_of_tests(source: str) -> tuple[bool, bool]:
    """(Python tests, browser tests) of a test module, read from the markers in its source. A
    module whose `pytestmark` carries the marker "e2e" or "proxy" has only tests of that kind;
    the marker "e2e" elsewhere (on a test, a class, a parameter) means browser tests besides the
    Python tests. Read from the source rather than collected: a collection imports every test
    module and takes several seconds, and these checks run without the development environment.
    What the reading could miss, the runs of the groups find: a run with MP_TEST_GROUP stops
    when it collects a test whose module is in no group of its table (tests/conftest.py)."""
    module = ast.parse(source)
    whole = [
        node.value
        for node in module.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "pytestmark" for target in node.targets
        )
    ]
    if any(marked(value, "e2e") for value in whole):
        return False, True
    if any(marked(value, "proxy") for value in whole):
        return False, False
    return True, marked(module, "e2e")


def modules_by_kind() -> dict[str, set[str]]:
    """The test modules under tests/ (paths relative to it) with Python tests and with browser
    tests."""
    found: dict[str, set[str]] = {"unit": set(), "e2e": set()}
    for path in sorted(TESTS.rglob("test_*.py")):
        python, browser = kinds_of_tests(path.read_text(encoding="utf-8"))
        module = path.relative_to(TESTS).as_posix()
        if python:
            found["unit"].add(module)
        if browser:
            found["e2e"].add(module)
    return found


# (name, source of a test module, (Python tests, browser tests))
KINDS_OF_TESTS = [
    ("browser-module", "pytestmark = pytest.mark.e2e\ndef test_a(page): ...", (False, True)),
    (
        "browser-module-with-more-markers",
        "pytestmark = [pytest.mark.e2e, pytest.mark.skipif(True, reason='')]",
        (False, True),
    ),
    ("proxy-module", "pytestmark = pytest.mark.proxy\ndef test_a(page): ...", (False, False)),
    (
        "one-browser-test",
        "def test_a(): ...\n@pytest.mark.e2e\ndef test_b(page): ...",
        (True, True),
    ),
    (
        "browser-class",
        "@pytest.mark.e2e\nclass TestBoth:\n    def test_b(self, page): ...",
        (True, True),
    ),
    (
        "other-module-marker",
        "pytestmark = pytest.mark.skipif(True, reason='')\ndef test_a(): ...",
        (True, False),
    ),
    ("python-module", "def test_a(): ...", (True, False)),
]


@pytest.mark.parametrize(
    ("source", "kinds"),
    [(source, kinds) for _, source, kinds in KINDS_OF_TESTS],
    ids=[name for name, _, _ in KINDS_OF_TESTS],
)
def test_the_kinds_of_tests_of_a_module_are_read_from_its_markers(
    source: str, kinds: tuple[bool, bool]
) -> None:
    assert kinds_of_tests(source) == kinds


def test_every_test_module_is_in_exactly_one_group_of_each_table_it_has_tests_for() -> None:
    """Every module with Python tests is in exactly one group of PYTHON_GROUPS, every module with
    browser tests in exactly one of BROWSER_GROUPS, and the tables name no other module; no group
    is empty. The modules under tests/e2e/ hold browser tests only (those through nginx, marker
    "proxy", are in neither table: their job is not divided)."""
    found = modules_by_kind()
    for job, table in GROUP_TABLES.items():
        listed = [module for group in table for module in group]
        twice = sorted({module for module in listed if listed.count(module) > 1})
        assert twice == [], f"{job}: in more than one group"
        assert sorted(found[job] - set(listed)) == [], f"{job}: in no group"
        assert sorted(set(listed) - found[job]) == [], f"{job}: no such tests"
        assert all(table), f"{job}: an empty group"
    assert {module for module in found["unit"] if module.startswith("e2e/")} == set()
    # Both kinds in one module are found (two modules today)
    assert len(found["unit"] & found["e2e"]) >= 2
    assert len(found["unit"]) > 100
    assert len(found["e2e"]) > 50


def test_a_group_out_of_range_or_a_module_in_no_group_stops_the_run() -> None:
    """MP_TEST_GROUP must name a group of the table of the tests collected; a test of a module in
    no group stops the run instead of running in no job."""
    python, browser = len(PYTHON_GROUPS), len(BROWSER_GROUPS)
    assert chosen_group(str(python), browser=False) == python
    assert chosen_group(str(browser), browser=True) == browser
    assert chosen_group(str(max(python, browser)), browser=None) == max(python, browser)
    for value, kind in [
        ("0", False),
        (str(python + 1), False),
        (str(browser + 1), True),
        (str(max(python, browser) + 1), None),
        ("-1", False),
        ("1.0", False),
        ("one", True),
        ("\u0661", False),  # a digit, but not 0 to 9
    ]:
        with pytest.raises(pytest.UsageError, match="MP_TEST_GROUP"):
            chosen_group(value, browser=kind)
    # A module with Python tests only: in the last group of its table, in no group of the other
    module = min(PYTHON_GROUPS[-1] - set().union(*BROWSER_GROUPS))
    assert group_of_module(module, browser=False) == python
    with pytest.raises(pytest.UsageError, match=f"{module} is in no group of BROWSER_GROUPS"):
        group_of_module(module, browser=True)
    with pytest.raises(pytest.UsageError, match="in no group of PYTHON_GROUPS"):
        group_of_module("test_that_does_not_exist.py", browser=False)


def test_macos_runs_only_in_a_manual_run_when_asked_for() -> None:
    workflow = ci()
    assert workflow["jobs"]["install-macos"]["if"] == (
        "github.event_name == 'workflow_dispatch' && inputs.macos"
    )
    assert triggers(workflow)["workflow_dispatch"]["inputs"]["macos"]["default"] is False


def test_macos_runs_every_test_of_the_commands_of_a_release_in_its_shells() -> None:
    """The run on macOS selects (-k) exactly the tests that paste commands into bash and zsh,
    once, and lets none of them skip for a missing zsh or shasum."""
    steps = ci()["jobs"]["install-macos"]["steps"]
    (step,) = [step for step in steps if "test_docs_match_code.py" in str(step.get("run"))]
    assert step["if"] == "matrix.python-version == '3.12'"
    assert step["env"]["MP_TEST_ZSH"] == "required"
    assert '-k "$SHELL_TESTS"' in step["run"]
    words = step["env"]["SHELL_TESTS"].split(" or ")
    module = ast.parse((ROOT / "tests" / "test_docs_match_code.py").read_text(encoding="utf-8"))
    tests = {
        node.name: ast.unparse(node)
        for node in module.body
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
    }
    in_shells = {
        name for name, body in tests.items() if re.search(r"\b(?:shell|upload_outcome)\(", body)
    }
    selected = {name for name in tests if any(word in name for word in words)}
    assert len(in_shells) >= 8
    assert selected == in_shells


def test_the_group_with_the_test_of_dev_env_in_zsh_installs_zsh_and_requires_it() -> None:
    """tests/test_dev_env.py reads scripts/dev-env.sh in zsh, and skips that without zsh unless
    MP_TEST_ZSH=required. The job of the Python tests installs zsh and requires it in the group
    that holds the module, in both sizes, and in no other group."""
    group = group_of_module("test_dev_env.py", browser=False)
    job = ci()["jobs"]["unit"]
    condition = f"matrix.group == {group}"
    assert job["env"]["MP_TEST_ZSH"] == f"${{{{ {condition} && 'required' || '' }}}}"
    steps = job["steps"]
    (install,) = [step for step in steps if step.get("run") == INSTALL_ZSH]
    assert install["if"] == condition
    assert steps.index(install) < steps.index({"run": "scripts/test.sh unit"})
    # The other steps run in every group, the same in both sizes
    assert [step for step in steps if "if" in step] == [install]
    assert "matrix.group" not in str(job["strategy"])
    # The test itself fails without zsh when it is required
    source = (TESTS / "test_dev_env.py").read_text(encoding="utf-8")
    assert 'os.environ.get("MP_TEST_ZSH") == "required"' in source
    assert "pytest.fail(" in source


def test_macos_runs_the_test_of_dev_env_in_its_shells() -> None:
    """The run on macOS reads scripts/dev-env.sh in the zsh and the bash of macOS, once, and does
    not let the zsh case skip."""
    steps = ci()["jobs"]["install-macos"]["steps"]
    (step,) = [step for step in steps if "test_dev_env.py" in str(step.get("run"))]
    assert step["if"] == "matrix.python-version == '3.12'"
    assert step["env"]["MP_TEST_ZSH"] == "required"
    assert step["run"].endswith(" tests/test_dev_env.py -k finds_its_repository")
    module = ast.parse((TESTS / "test_dev_env.py").read_text(encoding="utf-8"))
    selected = [
        node.name
        for node in module.body
        if isinstance(node, ast.FunctionDef) and "finds_its_repository" in node.name
    ]
    assert selected == ["test_the_script_finds_its_repository_from_its_own_path"]


def test_markdown_starts_no_run_and_a_manual_run_always_runs() -> None:
    on = triggers(ci())
    assert on["push"] == {"branches": ["main"], "paths": PATHS}
    assert on["pull_request"] == {"paths": PATHS}
    assert set(on["workflow_dispatch"]) == {"inputs"}  # no filter on files


def matches(pattern: str, path: str) -> bool:
    """A pattern of a path filter of GitHub Actions: `*` within a path component, `**` across
    them."""
    assert not set(pattern) & set("?+[]!"), f"not modelled here: {pattern}"
    expression = "".join(
        ".*" if part == "**" else "[^/]*" if part == "*" else re.escape(part)
        for part in re.split(r"(\*\*|\*)", pattern)
    )
    return re.fullmatch(expression, path) is not None


def starts_a_run(patterns: list[str], path: str) -> bool:
    """Whether a change of `path` starts a run under the filter `paths`: the patterns are matched in
    order, one with "!" leaves the file out, a later one without it takes it in again; the last
    matching pattern decides, and a file no pattern matches is left out."""
    taken = False
    for pattern in patterns:
        if matches(pattern.removeprefix("!"), path):
            taken = not pattern.startswith("!")
    return taken


def tracked() -> list[str]:
    """The files of the repository: the tracked ones and the new ones that are not ignored, so
    that a new file counts from the moment it exists, before its first commit."""
    run = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return sorted({path for path in run.stdout.split("\0") if path and (ROOT / path).is_file()})


# The files that read others: code, scripts, tests, configuration (not this test and ci.yml,
# which name the files of the filter to describe it)
READERS = re.compile(
    r"^(packages|tests|scripts|web|\.github)/.*\.(py|sh|ts|tsx|js|mjs|cjs|json|toml|ya?ml|html)$"
    r"|^pyproject\.toml$"
)


def readers_of(path: str, texts: dict[str, str]) -> set[str]:
    """The files that name `path`: by its path, or (in a subdirectory) by its file name together
    with the name of its directory (as in `ROOT / "docs" / "extending.md"`)."""
    mention = re.compile(r"(?<![\w./-])" + re.escape(path) + r"(?![\w-])")
    found = {reader for reader, text in texts.items() if mention.search(text)}
    if "/" in path:
        directory, name = path.rsplit("/", 1)
        named = re.compile(r"(?<![\w.-])" + re.escape(name) + r"(?![\w-])")
        parent = re.compile(r"(?<![\w.-])" + re.escape(directory.rsplit("/", 1)[-1]) + r"(?![\w-])")
        found |= {r for r, text in texts.items() if named.search(text) and parent.search(text)}
    return found


def reader_texts(files: list[str]) -> dict[str, str]:
    return {
        reader: (ROOT / reader).read_text(encoding="utf-8", errors="replace")
        for reader in files
        if READERS.match(reader)
        and reader not in ("tests/test_ci_workflow.py", ".github/workflows/ci.yml", DOCS_WORKFLOW)
    }


def heavy_readers(path: str, texts: dict[str, str]) -> set[str]:
    """The readers of a Markdown file that make a run of ci.yml necessary: not the checks of the
    documentation, which docs.yml runs, and not the mentions in NOT_READ."""
    return readers_of(path, texts) - DOCS_READERS - NOT_READ.get(path, set())


def test_exactly_the_markdown_files_none_of_its_tests_reads_start_no_run() -> None:
    """Under the filter of ci.yml: every file that is not Markdown starts a run; a Markdown file
    starts one exactly when a test outside the checks of the documentation, the build, or a script
    reads it (the mentions in NOT_READ do not count)."""
    on = triggers(ci())
    assert on["push"]["paths"] == on["pull_request"]["paths"]
    patterns = on["push"]["paths"]
    files = tracked()
    texts = reader_texts(files)
    assert not [p for p in files if not p.endswith(".md") and not starts_a_run(patterns, p)]
    markdown = [path for path in files if path.endswith(".md")]
    read = {path for path in markdown if heavy_readers(path, texts)}
    started = {path for path in markdown if starts_a_run(patterns, path)}
    assert "docs/reverse-proxy.md" in read
    notices = {"packages/core/THIRD_PARTY_NOTICES.md", "packages/draw/THIRD_PARTY_NOTICES.md"}
    assert {"docs/dependencies.md", *notices} <= read  # the license check
    assert {"README.md", "CLA.md", "TRADEMARKS.md", "docs/extending.md"} <= set(markdown) - read
    # Every mention of a path counts as reading, also in a comment or a docstring: the safe side,
    # since a file taken for read costs a run of ci.yml at most. A mention that reads nothing goes
    # into NOT_READ, with its reason.
    assert started == read, (
        "Markdown files whose readers (outside the checks of the documentation and NOT_READ) do "
        "not match the filter of ci.yml: "
        f"{ {path: sorted(heavy_readers(path, texts)) for path in sorted(started ^ read)} }"
    )


def test_every_markdown_file_starts_the_checks_of_the_documentation() -> None:
    """docs.yml starts for every Markdown file, tracked or new, on a push to main and on a pull
    request, and runs the sections "docs" and "clean" of scripts/test.sh: the link check, the
    tests with the marker "docs", and the hygiene check of the tree and of the history of the
    branch, which the checkout holds in full."""
    workflow = yaml.safe_load(DOCS.read_text(encoding="utf-8"))
    on = triggers(workflow)
    assert on["push"] == {"branches": ["main"], "paths": DOCS_PATHS}
    assert on["pull_request"] == {"paths": DOCS_PATHS}
    assert on["workflow_dispatch"] is None  # a manual run, without a filter on files
    markdown = [path for path in tracked() if path.endswith(".md")]
    assert len(markdown) > 10
    new = ["docs/a-new-page.md", "A-NEW-FILE.md", "docs/deep/er/page.md", "tests/fixtures/new.md"]
    assert not [path for path in markdown + new if not starts_a_run(DOCS_PATHS, path)]
    assert starts_a_run(DOCS_PATHS, ".github/workflows/docs.yml")
    assert not starts_a_run(DOCS_PATHS, "packages/core/src/manypens/cli.py")
    assert not starts_a_run(DOCS_PATHS, "docs/images/diagram.png")
    assert {name: job["timeout-minutes"] for name, job in workflow["jobs"].items()} == {"docs": 10}
    assert workflow["permissions"] == {"contents": "read"}
    steps = workflow["jobs"]["docs"]["steps"]
    assert [step["run"] for step in steps if "run" in step] == [
        INSTALL_ZSH,
        "scripts/test.sh docs clean",
    ]
    # The commands of a release run in zsh as well; without zsh those tests fail here
    assert steps[-1]["env"] == {"MP_TEST_ZSH": "required"}
    # The hygiene check of the history (--git-log) reads the commits of the branch itself, not the
    # merge commit of a pull request, with the whole history, as the job check-clean of ci.yml
    (checkout,) = [step for step in steps if "actions/checkout@" in step.get("uses", "")]
    assert checkout["with"] == {
        "ref": "${{ github.event.pull_request.head.sha || github.sha }}",
        "fetch-depth": 0,
        "persist-credentials": False,
    }
    (clean,) = [s for s in ci()["jobs"]["check-clean"]["steps"] if "checkout@" in s.get("uses", "")]
    assert checkout == clean
    for step in steps:  # every action pinned by its commit, as in ci.yml
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", step.get("uses", "a/b@" + "0" * 40))
    used = {step["uses"] for step in steps if "uses" in step}
    assert used <= set(re.findall(r"uses: (\S+)", CI.read_text(encoding="utf-8")))
    script = (ROOT / "scripts" / "test.sh").read_text(encoding="utf-8")
    section = script[script.index("if selected docs; then") :].split("\nfi\n", 1)[0]
    assert "scripts/check_docs.py" in section
    assert "pytest -q -m docs " in section
    assert "dev.sh" not in section  # no development environment
    section = script[script.index("if selected clean; then") :].split("\nfi\n", 1)[0]
    assert "scripts/check_clean.py\n" in section
    assert "scripts/check_clean.py --git-log" in section
    assert "dev.sh" not in section


def test_a_run_without_sections_runs_the_documentation_and_hygiene_checks() -> None:
    """scripts/test.sh without a section runs all of ALL_SECTIONS, the local full run before a
    commit: "docs" and "clean" have to be among them, or that run leaves out what docs.yml checks.
    The list is read by bash itself, from its line in the script."""
    script = (ROOT / "scripts" / "test.sh").read_text(encoding="utf-8")
    (line,) = [line for line in script.splitlines() if line.startswith("ALL_SECTIONS=(")]
    listed = subprocess.run(
        ["bash", "-c", line + '\nprintf "%s\\n" "${ALL_SECTIONS[@]}"'],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert {"docs", "clean"} <= set(listed)
    assert '[ ${#SECTIONS[@]} -gt 0 ] || SECTIONS=("${ALL_SECTIONS[@]}")' in script.splitlines()


def test_the_checks_of_the_documentation_exist_and_carry_their_marker() -> None:
    """Every module in DOCS_MODULES is a file directly under tests/ (tests/conftest.py gives those
    the marker "docs"), and this module is one of them: a new Markdown file read by a test, or a
    new reader, is noticed in the run that a change of Markdown starts."""
    for name in DOCS_MODULES:
        assert (ROOT / "tests" / name).is_file(), name
    assert Path(__file__).name in DOCS_MODULES
    assert (ROOT / "scripts" / "check_docs.py").is_file()


def pattern_readers(texts: dict[str, str]) -> set[str]:
    """The readers that look for Markdown files by a pattern (`glob("*.md")`, a suffix, find)."""
    return {reader for reader, text in texts.items() if MARKDOWN_PATTERN.search(text)}


def test_only_the_checks_of_the_documentation_find_markdown_files_by_a_pattern() -> None:
    """A reader that names no file is not found by its mentions. Outside the checks of the
    documentation there is none, except those listed with their files, which start ci.yml."""
    files = tracked()
    texts = reader_texts(files)
    found = pattern_readers(texts)
    assert "scripts/check_docs.py" in found
    assert "tests/test_docs_match_code.py" in found
    # The hygiene check reads every file, whatever its kind, and runs in docs.yml as well; see the
    # comment in ci.yml
    assert found - DOCS_READERS == set(PATTERN_READERS)
    patterns = triggers(ci())["push"]["paths"]
    for reader, read in PATTERN_READERS.items():
        for path in files:
            if path.endswith(".md") and any(matches(pattern, path) for pattern in read):
                assert starts_a_run(patterns, path), (reader, path)


@pytest.mark.parametrize(
    "line",
    [
        'for page in DOCS.glob("*.md"):',
        'files = sorted(root.rglob("*.md"))',
        "pages = glob.glob('docs/**/*.md', recursive=True)",
        'if path.suffix == ".md":',
        'if path.suffix.lower() in (".md", ".markdown"):',
        'markdown = [p for p in files if p.endswith(".md")]',
        "find docs -name '*.md' | xargs wc",
        'include = ["/docs/*.md"]',
        'MARKDOWN = ".md"',
        "if (name.endsWith('.md')) {",
        "const suffix = `.MD`;",
        'MARKDOWN = re.compile(r"\\.md$")',
        "if (/\\.md$/i.test(name)) {",
        'STEM = re.compile(r"^(?P<stem>.+)\\.md$")',
    ],
)
def test_a_reader_by_pattern_is_recognized(line: str) -> None:
    assert pattern_readers({"reader.py": line}) == {"reader.py"}


@pytest.mark.parametrize(
    "line",
    [
        'text = (ROOT / "docs" / "extending.md").read_text()',
        'archive.extractfile(f"{NAME}/README.md").read()',
        '(out / "report.md").write_text(report)',
        "# see docs/reverse-proxy.md",
        'files = sorted(root.glob("*.json"))',
        'with pytest.raises(ValueError, match=r"^README\\.md: "):',
        'CHANGELOG = re.compile(r"^CHANGELOG\\.md$")',
        "const named = /(?:README|LICENSE)\\.md$/;",
    ],
)
def test_a_reader_by_name_is_not_taken_for_one_by_pattern(line: str) -> None:
    assert pattern_readers({"reader.py": line}) == set()


def test_the_files_with_a_dot_in_front_are_named_in_the_filter() -> None:
    """Whether `**` of a path filter matches a file or directory whose name starts with a dot is
    not documented. Every file whose path starts with a dot (the workflows above all) is therefore
    taken in by a pattern that names that first part itself."""
    patterns = triggers(ci())["push"]["paths"]
    dotted = [p for p in tracked() if p.startswith(".")]
    assert ".github/workflows/ci.yml" in dotted
    for path in dotted:
        part = path.split("/")[0]
        named = [p for p in patterns if not p.startswith("!") and p.split("/")[0] == part]
        assert any(matches(pattern, path) for pattern in named), path
    assert starts_a_run(patterns, ".github/workflows/a-new-workflow.yml")
    assert starts_a_run(patterns, ".github/dependabot.yml")
    assert not starts_a_run(patterns, ".github/PULL_REQUEST_TEMPLATE.md")


def test_the_filter_is_read_as_github_reads_it() -> None:
    """The order of the patterns of the filter, on paths that are not in the repository (yet)."""
    for path, runs in {
        "docs/a-new-page.md": False,
        "README.md": False,
        "CONTRIBUTING.md": False,
        "docs/extending.md": False,
        "docs/reverse-proxy.md": True,
        "docs/dependencies.md": True,
        "packages/core/THIRD_PARTY_NOTICES.md": True,
        "packages/a-new-package/THIRD_PARTY_NOTICES.md": True,
        "THIRD_PARTY_NOTICES.md": False,
        "docs/THIRD_PARTY_NOTICES.md": False,
        "packages/core/README.md": False,
        "docs/images/diagram.png": True,
        "docs/.gitkeep": True,
        "tests/e2e/fixtures/a-new-list.md": True,
        "packages/core/src/manypens/cli.py": True,
        ".github/workflows/ci.yml": True,
        ".dockerignore": True,
    }.items():
        assert starts_a_run(PATHS, path) is runs, path
    # The last matching pattern wins
    assert starts_a_run(["**", "!**.md"], "a.md") is False
    assert starts_a_run(["!**.md", "**"], "a.md") is True
    assert starts_a_run(["!**.md"], "a.py") is False  # no pattern takes it in


def test_the_files_read_by_tests_are_found() -> None:
    """The check above finds the readers of the Markdown files under docs/ and tests/, and the
    mentions of README.md that do not read it."""
    texts = reader_texts(tracked())
    assert "tests/test_extending_docs.py" in readers_of("docs/extending.md", texts)
    assert heavy_readers("docs/extending.md", texts) == set()
    assert "tests/nginx_proxy.py" in readers_of("docs/reverse-proxy.md", texts)
    assert "tests/e2e/test_shortcuts.py" in readers_of("tests/e2e/fixtures/shortcut_list.md", texts)
    assert readers_of("README.md", texts) - DOCS_READERS == NOT_READ["README.md"]
    assert "tests/test_package_description.py" in readers_of("README.md", texts) & DOCS_READERS
    assert heavy_readers("README.md", texts) == set()
    # The notice that the package carries as a license file: named, and its content read by no one
    assert readers_of("TRADEMARKS.md", texts) - DOCS_READERS == NOT_READ["TRADEMARKS.md"]
    # A reader that is not a check of the documentation makes a run of ci.yml necessary
    assert heavy_readers("README.md", {**texts, "tests/unit/test_new.py": '"README.md"'}) == {
        "tests/unit/test_new.py"
    }
    # The generated documents: the script that writes and compares them, and the build, which
    # packs the notices as a license file. The link check reads them too, which changes nothing
    assert "scripts/dependencies.py" in heavy_readers("docs/dependencies.md", texts)
    for package in ("core", "draw", "projects"):
        assert {"scripts/dependencies.py", f"packages/{package}/pyproject.toml"} <= heavy_readers(
            f"packages/{package}/THIRD_PARTY_NOTICES.md", texts
        )
    # A file in a subdirectory is also named by its file name and its directory, as a path is built
    # in Python; its file name alone, or the same name in another directory, is not it
    joined = {"a.py": 'DOC = ROOT / "docs" / "extending.md"'}
    assert readers_of("docs/extending.md", joined) == {"a.py"}
    assert readers_of("docs/extending.md", {"b.py": 'NAME = "extending.md"'}) == set()
    assert (
        readers_of("tests/fixtures/reference-image/README.md", {"c.toml": 'readme = "README.md"'})
        == set()
    )
    assert readers_of("README.md", {"d.py": '"tests/fixtures/reference-image/README.md"'}) == set()
    assert matches("*.md", "README.md")
    assert not matches("*.md", "docs/extending.md")
    assert matches("**.md", "docs/extending.md")
    assert matches("**.md", "README.md")
    assert matches("tests/**.md", "tests/e2e/fixtures/shortcut_list.md")


def test_the_license_check_runs_in_every_size_and_fails_with_its_findings() -> None:
    """Nothing skips the job or lets it pass with findings: no condition, no dependency on
    another job, no tolerated failure, and its command is the section alone."""
    job = ci()["jobs"]["licenses"]
    assert job["name"] == "Licenses"
    assert not {"if", "needs", "continue-on-error", "strategy"} & set(job), sorted(job)
    for step in job["steps"]:
        assert not {"if", "continue-on-error"} & set(step), step
    assert [step["run"] for step in job["steps"] if "run" in step] == ["scripts/test.sh licenses"]
    # The other jobs are not all without a condition: the rule is one of this job
    assert any("if" in other for other in ci()["jobs"].values())


def test_a_manual_run_checks_the_move_to_docker_with_the_image_of_its_work_tree() -> None:
    """scripts/check_docker_move.py runs in the full run with an image built from the checked-out
    tree, so a change of the image, its entry point or the guide that breaks the move fails it;
    nothing skips the check or lets it fail quietly."""
    job = ci()["jobs"]["docker-move"]
    assert job["if"] == "github.event_name == 'workflow_dispatch'"
    assert not {"needs", "continue-on-error", "strategy"} & set(job), sorted(job)
    for step in job["steps"]:
        assert not {"if", "continue-on-error"} & set(step), step
    runs = [step["run"] for step in job["steps"] if "run" in step]
    assert runs == [
        "uv sync --locked",
        "docker build --tag manypens:local .",
        "uv run --no-sync python scripts/check_docker_move.py manypens:local",
    ]
    assert (ROOT / "scripts" / "check_docker_move.py").is_file()


def test_every_run_checks_the_update_from_0_3_with_the_commands_of_the_guide() -> None:
    """scripts/upgrade_test.py runs in both sizes, without a condition, so a change of the
    packages or of the guide that breaks the update of an installation of 0.3 fails the run of the
    pull request; nothing skips the check or lets it fail quietly."""
    job = ci()["jobs"]["upgrade"]
    assert not {"if", "needs", "continue-on-error", "strategy"} & set(job), sorted(job)
    for step in job["steps"]:
        assert not {"if", "continue-on-error"} & set(step), step
    runs = [step["run"] for step in job["steps"] if "run" in step]
    assert runs == [
        "uv sync --locked",
        "uv run --no-sync python scripts/upgrade_test.py --python 3.12",
    ]
    assert (ROOT / "scripts" / "upgrade_test.py").is_file()


def test_every_job_has_its_time_limit() -> None:
    limits = {name: job["timeout-minutes"] for name, job in ci()["jobs"].items()}
    assert limits == LIMITS
    # The longest job of the Python tests and of the browser tests stays under 75 % of its limit
    assert LONGEST_PYTHON_JOB_MIN / limits["unit"] < 0.75
    assert LONGEST_BROWSER_JOB_MIN / limits["e2e"] < 0.75


# audit.yml: the files whose change starts the audit (the declared and the locked dependencies of
# Python and of the web interface, and the workflow itself), the version of uv it pins, and its
# commands. An exception for a finding (`--ignore <ID>` with its reason) changes the command here
# as well, on purpose.
AUDIT = ROOT / ".github" / "workflows" / "audit.yml"
AUDIT_PATHS = [
    "uv.lock",
    "pyproject.toml",
    "packages/*/pyproject.toml",
    "web/package.json",
    "web/package-lock.json",
    ".github/workflows/audit.yml",
]
AUDIT_UV = "0.13.13"
# The one accepted finding is in ImageMath of Pillow, which ManyPens does not use
AUDIT_PYTHON = "uv audit --locked --preview-features audit-command --ignore GHSA-rr9w-vmjp-9cg9"
AUDIT_WEB = "npm audit --include=dev"


def audit() -> dict[str, Any]:
    return yaml.safe_load(AUDIT.read_text(encoding="utf-8"))


def test_the_audit_runs_on_a_change_of_the_dependencies_every_week_and_by_hand() -> None:
    on = triggers(audit())
    assert set(on) == {"push", "pull_request", "schedule", "workflow_dispatch"}
    assert on["push"] == {"branches": ["main"], "paths": AUDIT_PATHS}
    assert on["pull_request"] == {"paths": AUDIT_PATHS}
    assert on["workflow_dispatch"] is None  # a manual run, without a filter on files
    # Once a week, on Monday, not on the full hour, when GitHub starts the most scheduled runs
    (schedule,) = on["schedule"]
    minute, hour, day, month, weekday = schedule["cron"].split()
    assert (day, month, weekday) == ("*", "*", "1")
    assert re.fullmatch(r"\d+", minute)
    assert 0 < int(minute) < 60
    assert re.fullmatch(r"\d+", hour)
    assert int(hour) < 24
    for path in AUDIT_PATHS:
        assert list(ROOT.glob(path)), path
        for file in ROOT.glob(path):
            assert starts_a_run(AUDIT_PATHS, str(file.relative_to(ROOT))), file
    assert starts_a_run(AUDIT_PATHS, "packages/a-new-package/pyproject.toml")
    for path in (
        "packages/core/src/manypens/cli.py",
        "packages/core/README.md",
        "web/src/App.tsx",
        "README.md",
    ):
        assert not starts_a_run(AUDIT_PATHS, path), path


def test_the_audit_fails_on_every_finding_with_the_uv_it_was_written_for() -> None:
    """Both commands read the lock files and fail on any finding: no exception but the accepted
    one, no lower limit on the severity, nothing that skips a job or tolerates its failure. uv
    is pinned, because its `uv audit` is still experimental."""
    workflow = audit()
    assert workflow["permissions"] == {"contents": "read"}
    jobs = workflow["jobs"]
    assert {name: job["timeout-minutes"] for name, job in jobs.items()} == {"python": 5, "web": 5}
    for name, job in jobs.items():
        assert not {"if", "needs", "continue-on-error", "strategy"} & set(job), name
        for step in job["steps"]:
            assert not {"if", "continue-on-error", "shell"} & set(step), (name, step)
            if "actions/checkout@" in step.get("uses", ""):
                assert step["with"] == {"persist-credentials": False}, name
    python = jobs["python"]["steps"]
    (setup,) = [step for step in python if "astral-sh/setup-uv@" in step.get("uses", "")]
    assert setup["with"] == {"version": AUDIT_UV, "enable-cache": False}
    assert [step["run"] for step in python if "run" in step] == [AUDIT_PYTHON]
    web = jobs["web"]["steps"]
    assert [(step["run"], step.get("working-directory")) for step in web if "run" in step] == [
        (AUDIT_WEB, "web")
    ]
    assert re.fullmatch(r"\d+\.\d+\.\d+", AUDIT_UV)
    # The header says why the version is pinned
    header = " ".join(AUDIT.read_text(encoding="utf-8").split("\non:", 1)[0].split())
    assert "`uv audit` is still experimental" in header


def apt_steps(job: dict[str, Any]) -> Iterator[tuple[int, str]]:
    """(index, command) of every step of a job that runs apt: apt-get, apt, or the installation of
    the libraries of the browsers by playwright (--with-deps or install-deps)."""
    for index, step in enumerate(job.get("steps") or []):
        command = str(step.get("run", ""))
        if re.search(
            r"(?<![\w/.-])apt(-get)?\s|playwright install(-deps\b| [^\n]*--with-deps)", command
        ):
            yield index, command


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_apt_installs_only_after_the_package_lists_of_ubuntu_are_loaded(workflow: Path) -> None:
    """No step calls `apt-get update` itself, and every step that installs with apt is preceded,
    in its own job, by scripts/apt-update.sh: in the same step, first, naming the packages that
    apt-get installs; or in an earlier step, for playwright, which runs apt-get itself. Between the
    two, scripts/apt-browser-packages.sh downloads the packages of the same browsers."""
    jobs = yaml.safe_load(workflow.read_text(encoding="utf-8")).get("jobs") or {}
    for name, job in jobs.items():
        steps = job.get("steps") or []
        loaded = [
            index
            for index, step in enumerate(steps)
            if str(step.get("run", "")).startswith("scripts/apt-update.sh")
        ]
        for index, command in apt_steps(job):
            where = f"{workflow.name}, job {name}, step {index + 1}"
            assert "apt-get update" not in command, where
            if command.startswith("scripts/apt-update.sh"):
                lines = command.splitlines()
                installed = [
                    line.split("--no-install-recommends", 1)[1].split()
                    for line in lines[1:]
                    if "apt-get install" in line
                ]
                assert installed, where
                for packages in installed:
                    assert set(packages) <= set(lines[0].split()[1:]), where
                assert not [line for line in lines[1:] if "apt-update.sh" in line], where
            else:
                assert "apt-get" not in command, where
                assert command.startswith("uv run --no-sync playwright install --with-deps "), where
                assert [i for i in loaded if i < index], where
                # The steps that load the lists and download the packages come right before,
                # under the same condition
                browsers = command.split("--with-deps ", 1)[1]
                assert steps[index - 2] == {"run": "scripts/apt-update.sh"}, where
                download = {"run": f"scripts/apt-browser-packages.sh {browsers}"}
                assert steps[index - 1] == download, where
                assert "if" not in steps[index], where
            assert "macos" not in str(job.get("runs-on")), where


def test_every_installation_with_apt_is_found() -> None:
    """The steps that install with apt are found where they are: zsh in the Python tests and in
    the documentation, the libraries of the browsers in the jobs with browsers; and not on macOS,
    where playwright installs the browser alone."""
    found = {
        (workflow.name, name)
        for workflow in WORKFLOWS
        for name, job in (
            yaml.safe_load(workflow.read_text(encoding="utf-8")).get("jobs") or {}
        ).items()
        if list(apt_steps(job))
    }
    assert {
        ("ci.yml", "unit"),
        ("ci.yml", "e2e"),
        ("ci.yml", "proxy"),
        ("ci.yml", "install"),
    } <= found
    assert ("docs.yml", "docs") in found
    assert ("ci.yml", "install-macos") not in found
    assert list(apt_steps({"steps": [{"run": "sudo apt-get update"}]}))
    assert list(apt_steps({"steps": [{"run": "npx playwright install-deps"}]}))
    assert list(apt_steps({"steps": [{"run": "playwright install --with-deps chromium"}]}))
    assert not list(apt_steps({"steps": [{"run": "playwright install chromium"}]}))
    assert not list(apt_steps({"steps": [{"run": "scripts/test.sh unit"}]}))


# Stand-ins for apt, which the script runs: apt-get update counts its calls and, from the call
# given in LOADED_FROM on, "loads" the sources listed in SOURCES (suite/component) and the packages
# in PACKAGES; apt-cache answers from what is loaded. sleep and sudo do nothing of their own.
FAKE_APT = {
    "apt-config": "echo \"parts='$FAKE_ROOT/apt.conf.d/'\"\n",
    "apt-get": (
        'echo "$*" >> "$FAKE_ROOT/apt-get.log"\n'
        'calls=$(wc -l < "$FAKE_ROOT/apt-get.log")\n'
        '[ "$calls" -gt "$FAILING" ] || exit 100\n'
        '[ "$calls" -ge "$LOADED_FROM" ] && touch "$FAKE_ROOT/loaded"\n'
        "exit 0\n"
    ),
    "apt-cache": (
        'echo "500 https://packages.microsoft.com/ubuntu/24.04/prod noble/main amd64 Packages"\n'
        'echo "     release o=microsoft-ubuntu-noble-prod noble,a=noble,c=main,b=amd64"\n'
        '[ "$1" = policy ] || exit 2\n'
        "shift\n"
        'if [ ! -e "$FAKE_ROOT/loaded" ]; then\n'
        '    [ "$#" -gt 0 ] && echo "  Candidate: (none)"\n'
        "    exit 0\n"
        "fi\n"
        'if [ "$#" -eq 0 ]; then\n'
        "    for source in $SOURCES; do\n"
        '        suite="${source%%/*}"; component="${source#*/}"\n'
        '        echo "     release v=26.04,o=Ubuntu,a=$suite,n=$CODENAME,l=Ubuntu,'
        'c=$component,b=amd64"\n'
        "    done\n"
        'elif [[ " $PACKAGES " == *" $1 "* ]]; then\n'
        '    echo "  Candidate: 1.0-1"\n'
        "else\n"
        '    echo "N: Unable to locate package $1"\n'
        "fi\n"
    ),
    "sleep": 'echo "$*" >> "$FAKE_ROOT/sleep.log"\n',
    # The scripts run as a user who is not root, as on a runner
    "id": "echo 1001\n",
    "sudo": 'echo "$*" >> "$FAKE_ROOT/sudo.log"\nexec "$@"\n',
    # The time is up in the first SLOW calls, which end with SLOW_CODE; the others run their command
    "timeout": (
        '[ "$1" = --kill-after=10 ] || exit 125\n'
        'echo "$2" >> "$FAKE_ROOT/timeout.log"\n'
        '[ "$(wc -l < "$FAKE_ROOT/timeout.log")" -gt "$SLOW" ] || exit "$SLOW_CODE"\n'
        "shift 2\n"
        'exec "$@"\n'
    ),
    # playwright install-deps --dry-run, as `uv run` starts it: LISTED is its answer
    "uv": (
        'echo "$*" >> "$FAKE_ROOT/uv.log"\nprintf "%s\\n" "$LISTED"\n[[ "$LISTED" != Missing* ]]\n'
    ),
}


def apt_stand_ins(tmp_path: Path) -> dict[str, str]:
    """Write the stand-ins and a list of mirrors; the environment that uses them."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in FAKE_APT.items():
        stand_in = bin_dir / name
        stand_in.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
        stand_in.chmod(0o755)
    mirrors = tmp_path / "apt-mirrors.txt"
    mirrors.write_text(MIRRORS, encoding="utf-8")
    return {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "FAKE_ROOT": str(tmp_path),
        "MP_APT_MIRRORS": str(mirrors),
        "SLOW": "0",
        "SLOW_CODE": "124",
        "FAILING": "0",
    }


def logged(tmp_path: Path, name: str) -> list[str]:
    """The calls a stand-in has noted."""
    path = tmp_path / f"{name}.log"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def run_apt_update(
    tmp_path: Path,
    *packages: str,
    loaded_from: int,
    sources: str = "{release}/main {release}/universe",
    known: str = "zsh",
    slow: int = 0,
    slow_code: int = 124,
) -> tuple[subprocess.CompletedProcess[str], list[str], list[str]]:
    """Run scripts/apt-update.sh with the stand-ins; the result, the calls of apt-get update and
    the pauses. The time limit is reached in the first `slow` attempts."""
    (tmp_path / "apt.conf.d").mkdir()
    os_release = tmp_path / "os-release"
    os_release.write_text(f'NAME="Ubuntu"\nVERSION_CODENAME={RELEASE}\n', encoding="utf-8")
    environment = apt_stand_ins(tmp_path) | {
        "SLOW": str(slow),
        "SLOW_CODE": str(slow_code),
        "LOADED_FROM": str(loaded_from),
        "SOURCES": sources.format(release=RELEASE),
        "CODENAME": RELEASE,
        "MP_OS_RELEASE": str(os_release),
        "PACKAGES": known,
    }
    result = subprocess.run(
        ["bash", str(APT_UPDATE), *packages],
        capture_output=True,
        text=True,
        env=environment,
        timeout=60,
        check=False,
    )
    return result, logged(tmp_path, "apt-get"), logged(tmp_path, "sleep")


def test_apt_update_stops_at_the_first_attempt_that_loads_the_lists_of_ubuntu(
    tmp_path: Path,
) -> None:
    result, updates, pauses = run_apt_update(tmp_path, "zsh", loaded_from=1)
    assert result.returncode == 0, result.stdout + result.stderr
    assert updates == ["update -o Acquire::Retries=3"]
    assert pauses == []
    assert "the package lists of Ubuntu are loaded" in result.stdout
    # Later calls of apt-get, as the one of playwright, retry a failed download as well
    retries = tmp_path / "apt.conf.d" / "80-retries"
    assert retries.read_text(encoding="utf-8") == 'Acquire::Retries "3";\n'


def test_apt_update_tries_again_until_the_lists_of_ubuntu_are_loaded(tmp_path: Path) -> None:
    result, updates, pauses = run_apt_update(tmp_path, "zsh", loaded_from=3)
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(updates) == 3
    assert pauses == ["10", "10"]
    missing = f"the component main of Ubuntu {RELEASE} is not among the package sources"
    assert result.stdout.count(missing) == 2
    assert result.stdout.count("the package zsh has no installation candidate") == 2


@pytest.mark.parametrize(
    ("packages", "sources", "missing"),
    [
        # The lists of Ubuntu never come: only the other source of the image is there
        (("zsh",), "", "the component main of Ubuntu {release} is not among"),
        # Only the security suite of the release is loaded, not the release itself
        (
            (),
            "{release}-security/main {release}-security/universe",
            "the component main of Ubuntu {release} is not among",
        ),
        # A part of Ubuntu is missing, which the libraries of the browsers need
        ((), "{release}/main", "the component universe of Ubuntu {release} is not among"),
        # Ubuntu is there, the package is not
        (
            ("zsh", "no-such-package"),
            "{release}/main {release}/universe",
            "the package no-such-package has no",
        ),
    ],
    ids=["no-ubuntu", "only-security", "no-universe", "no-package"],
)
def test_apt_update_fails_with_a_message_after_its_last_attempt(
    tmp_path: Path, packages: tuple[str, ...], sources: str, missing: str
) -> None:
    result, updates, pauses = run_apt_update(tmp_path, *packages, loaded_from=1, sources=sources)
    assert result.returncode == 1
    assert len(updates) == 3
    assert pauses == ["10", "10"]
    assert result.stdout.count(missing.format(release=RELEASE)) == 3
    assert (
        result.stdout.rstrip()
        .splitlines()[-1]
        .startswith(
            "::error::apt-get update did not load the package lists of Ubuntu in 3 attempts"
        )
    )
    assert "the package zsh has no" not in result.stdout


@pytest.mark.parametrize("code", [124, 137], ids=["stopped", "killed"])
def test_apt_update_leaves_a_slow_mirror(tmp_path: Path, code: int) -> None:
    """An attempt whose time is up does not count, also when old lists are there, and the next one
    loads from the next mirror."""
    (tmp_path / "loaded").touch()
    result, updates, pauses = run_apt_update(tmp_path, "zsh", loaded_from=1, slow=1, slow_code=code)
    assert result.returncode == 0, result.stdout + result.stderr
    assert logged(tmp_path, "timeout") == ["120", "120"]
    assert len(updates) == 1
    assert pauses == ["10"]
    assert "apt-get update did not end within 120 s" in result.stdout
    assert (tmp_path / "apt-mirrors.txt").read_text(encoding="utf-8") == NEXT_MIRROR


def test_apt_update_goes_on_when_only_another_source_can_be_slow(tmp_path: Path) -> None:
    """apt-get update loads the other sources of the image as well. One that hangs must not fail
    the job when the lists of Ubuntu are there, whatever mirror they come from."""
    (tmp_path / "loaded").touch()
    result, _updates, pauses = run_apt_update(tmp_path, "zsh", loaded_from=1, slow=3)
    assert result.returncode == 0, result.stdout + result.stderr
    assert logged(tmp_path, "timeout") == ["120", "120"]
    assert pauses == ["10"]
    assert result.stdout.splitlines()[-1].startswith("::warning::apt-update: ")


def test_apt_update_fails_when_it_is_too_slow_for_the_lists_of_ubuntu(tmp_path: Path) -> None:
    result, updates, pauses = run_apt_update(tmp_path, loaded_from=1, slow=3)
    assert result.returncode == 1
    assert (updates, pauses) == ([], ["10", "10"])
    assert result.stdout.count("apt-get update did not end within 120 s") == 3


# What playwright answers when packages are missing, and the call that downloads them
MISSING = "Missing system dependencies (2):\n  libavcodec62\n  libstdc++6"
DOWNLOAD = "install -y --no-install-recommends --download-only libavcodec62 libstdc++6"


def run_browser_packages(
    tmp_path: Path,
    *browsers: str,
    listed: str = MISSING,
    slow: int = 0,
    failing: int = 0,
    mirrors: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run scripts/apt-browser-packages.sh with the stand-ins."""
    environment = apt_stand_ins(tmp_path) | {
        "LISTED": listed,
        "SLOW": str(slow),
        "FAILING": str(failing),
        "LOADED_FROM": "1",
    }
    if not mirrors:
        (tmp_path / "apt-mirrors.txt").unlink()
    return subprocess.run(
        ["bash", str(APT_BROWSER_PACKAGES), *browsers],
        capture_output=True,
        text=True,
        env=environment,
        timeout=60,
        check=False,
    )


def test_the_packages_of_the_browsers_are_only_downloaded(tmp_path: Path) -> None:
    result = run_browser_packages(tmp_path, "chromium", "firefox")
    assert result.returncode == 0, result.stdout + result.stderr
    assert logged(tmp_path, "uv") == [
        "run --no-sync playwright install-deps --dry-run chromium firefox"
    ]
    assert logged(tmp_path, "apt-get") == [DOWNLOAD]
    assert logged(tmp_path, "sudo") == [f"timeout --kill-after=10 60 apt-get {DOWNLOAD}"]
    assert logged(tmp_path, "timeout") == ["60"]
    assert (tmp_path / "apt-mirrors.txt").read_text(encoding="utf-8") == MIRRORS


@pytest.mark.parametrize("mirrors", [True, False], ids=["next-mirror", "no-list-of-mirrors"])
def test_the_packages_of_the_browsers_come_from_the_next_mirror_when_one_is_slow(
    tmp_path: Path, mirrors: bool
) -> None:
    """The first mirror moves to the end of the list, once. Without a list of mirrors, the next
    attempt is a new connection to the same one."""
    result = run_browser_packages(tmp_path, "chromium", slow=2, mirrors=mirrors)
    assert result.returncode == 0, result.stdout + result.stderr
    assert logged(tmp_path, "timeout") == ["60", "120", "120"]
    assert logged(tmp_path, "apt-get") == [DOWNLOAD]
    assert "attempt 1 of 3 stopped after 60 s" in result.stdout
    assert "::warning::" not in result.stdout
    if mirrors:
        assert (tmp_path / "apt-mirrors.txt").read_text(encoding="utf-8") == NEXT_MIRROR
    else:
        assert not (tmp_path / "apt-mirrors.txt").exists()


def test_the_packages_of_the_browsers_are_left_to_the_installation_in_the_end(
    tmp_path: Path,
) -> None:
    result = run_browser_packages(tmp_path, "chromium", slow=3)
    assert result.returncode == 0, result.stdout + result.stderr
    assert logged(tmp_path, "timeout") == ["60", "120", "120"]
    assert logged(tmp_path, "apt-get") == []
    assert result.stdout.splitlines()[-1].startswith("::warning::apt-browser-packages: ")


def test_a_failed_download_goes_on_with_the_next_mirror(tmp_path: Path) -> None:
    result = run_browser_packages(tmp_path, "chromium", failing=1)
    assert result.returncode == 0, result.stdout + result.stderr
    assert logged(tmp_path, "apt-get") == [DOWNLOAD, DOWNLOAD]
    assert "attempt 1 of 3 failed (exit code 100)" in result.stdout
    assert (tmp_path / "apt-mirrors.txt").read_text(encoding="utf-8") == NEXT_MIRROR


def test_the_browsers_have_to_be_named(tmp_path: Path) -> None:
    result = run_browser_packages(tmp_path)
    assert result.returncode == 2
    assert "usage: scripts/apt-browser-packages.sh" in result.stderr
    assert logged(tmp_path, "uv") == []


def test_nothing_is_downloaded_when_every_package_is_installed(tmp_path: Path) -> None:
    result = run_browser_packages(
        tmp_path, "chromium", listed="All system dependencies are installed."
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert logged(tmp_path, "apt-get") == []


def test_an_unknown_answer_of_playwright_is_a_failure(tmp_path: Path) -> None:
    """Another wording in a new version of Playwright must not switch the time limit off unseen."""
    result = run_browser_packages(tmp_path, "chromium", listed="Something else\n  zsh")
    assert result.returncode == 1
    assert "::error::apt-browser-packages: " in result.stdout
    assert "Something else" in result.stdout
    assert logged(tmp_path, "apt-get") == []


@pytest.mark.parametrize("script", ["apt-update", "apt-browser-packages", "apt-next-mirror"])
def test_the_scripts_for_apt_are_executable(script: str) -> None:
    """The workflows and the scripts call them directly, by their path."""
    mode = subprocess.run(
        ["git", "ls-files", "--stage", f"scripts/{script}.sh"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert mode.startswith("100755 "), mode
