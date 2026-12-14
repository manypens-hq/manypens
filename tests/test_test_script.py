"""scripts/test.sh itself: a failing section does not stop the run, and the end of the log names
every section that failed.

The script runs in a copy of the repository that holds only scripts/test.sh and the files it reads
(scripts/dev-env.sh, scripts/areas.sh), with stand-ins for uv, npm, and scripts/dev.sh. Each
stand-in writes its arguments to a file and fails when they match the regular expression in FAIL,
so a test can make any command of any section fail.
"""

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SECTIONS = ["lint", "unit", "web", "e2e", "proxy", "install", "licenses", "docs", "clean"]

# A stand-in: notes its name and arguments, prints the Python version when asked for it, and
# fails when its arguments match FAIL.
STAND_IN = """#!/usr/bin/env bash
echo "{name} $*" >> "$CALLS"
case "$*" in
    *"platform.python_version()"*) echo 3.12.9 ;;
    status) echo "application: running" ;;
esac
if [ -n "${{FAIL:-}}" ] && echo "{name} $*" | grep -Eq -- "$FAIL"; then
    echo "{name}: failing as asked" >&2
    exit 3
fi
exit 0
"""


@dataclass
class Run:
    code: int
    output: str
    calls: list[str]

    def ran(self, part: str) -> bool:
        return any(part in call for call in self.calls)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    for name in ("test.sh", "dev-env.sh", "areas.sh"):
        shutil.copy2(ROOT / "scripts" / name, scripts / name)
    (root / "web" / "node_modules").mkdir(parents=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for path, name in (
        (bin_dir / "uv", "uv"),
        (bin_dir / "npm", "npm"),
        (scripts / "dev.sh", "dev.sh"),
    ):
        path.write_text(STAND_IN.format(name=name), encoding="utf-8")
        path.chmod(0o755)
    # nginx for the section proxy: never run, the tests through nginx are calls of uv
    nginx = bin_dir / "nginx"
    nginx.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    nginx.chmod(0o755)
    return root


def run_script(repo: Path, *args: str, fail: str = "", **variables: str) -> Run:
    calls = repo.parent / "calls.txt"
    calls.unlink(missing_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MP_", "UV_", "VIRTUAL_ENV"))}
    env.update(
        PATH=f"{repo.parent / 'bin'}{os.pathsep}{env.get('PATH', '')}",
        CALLS=str(calls),
        FAIL=fail,
        MP_TEST_DATABASE="sqlite",
        **variables,
    )
    result = subprocess.run(
        ["bash", str(repo / "scripts" / "test.sh"), *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    lines = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
    return Run(result.returncode, result.stdout + result.stderr, lines)


def last_line(run: Run) -> str:
    return run.output.rstrip().splitlines()[-1]


def ran_every_section(run: Run) -> None:
    assert run.ran("ruff check .")  # lint
    assert run.ran("pytest -q -n 4 -m (not e2e and not proxy) and not serial")  # unit
    assert run.ran("npm test")  # web
    assert run.ran("pytest -q -n 4 -m (e2e) and not serial")  # e2e
    assert run.ran("pytest -q -m proxy")  # proxy
    assert run.ran("scripts/install_test.py")  # install
    assert run.ran("scripts/check_licenses.py")  # licenses
    assert run.ran("scripts/check_docs.py")  # docs
    assert run.ran("scripts/check_clean.py --git-log")  # clean


def test_every_section_runs_and_passes_with_stand_ins(repo: Path) -> None:
    run = run_script(repo)
    assert run.code == 0, run.output
    ran_every_section(run)
    assert last_line(run).startswith("All checks passed. (sections: " + " ".join(SECTIONS) + ", ")
    assert "python: 3.12.9" in last_line(run)


def test_a_failing_section_does_not_stop_the_sections_after_it(repo: Path) -> None:
    """The first command of the lint section and the parallel Python tests fail: every section
    runs all the same, the end of the log names both, and the exit code is 1."""
    run = run_script(
        repo, fail=r"^uv run --no-sync ruff check \.$|-m \(not e2e and not proxy\) and not serial"
    )
    assert run.code == 1, run.output
    ran_every_section(run)
    # The lint section stops at its first failing command; the serial Python tests run all the same.
    assert not run.ran("mypy")
    assert run.ran("-m (not e2e and not proxy) and serial")
    assert "test.sh: the section lint failed (exit code 3)" in run.output
    assert "test.sh: the section unit failed (exit code 3)" in run.output
    assert last_line(run).startswith("FAILED sections: lint unit (sections: ")
    assert "python: 3.12.9" in last_line(run)


@pytest.mark.parametrize("section", SECTIONS)
def test_each_failing_section_is_named_at_the_end(repo: Path, section: str) -> None:
    fail = {
        "lint": "mypy",
        "unit": r"-m \(not e2e and not proxy\) and serial",
        "web": "npm run typecheck",
        "e2e": r"-m \(e2e\) and serial",
        "proxy": "-m proxy",
        "install": "install_test.py",
        "licenses": "check_licenses.py",
        "docs": "check_docs.py",
        "clean": "check_clean.py --git-log",
    }[section]
    run = run_script(repo, fail=fail)
    assert run.code == 1, run.output
    ran_every_section(run)
    assert last_line(run).startswith(f"FAILED sections: {section} (sections: ")


def test_without_the_development_environment_its_sections_fail_and_the_others_run(
    repo: Path,
) -> None:
    run = run_script(repo, fail="^dev.sh start$")
    assert run.code == 1, run.output
    assert not run.ran("pytest -q -n 4")  # neither the Python tests nor the browser tests
    assert not run.ran("pytest -q -m proxy")
    for other in (
        "ruff check .",
        "npm test",
        "install_test.py",
        "check_licenses.py",
        "check_docs.py",
        "check_clean.py --git-log",
    ):
        assert run.ran(other), other
    assert run.output.count("test.sh: the development environment did not start") == 3
    assert last_line(run).startswith("FAILED sections: unit e2e proxy (sections: ")


def test_missing_browsers_fail_the_sections_that_open_one_before_their_tests(repo: Path) -> None:
    """scripts/check_browsers.py runs first in the sections e2e, proxy, and install, with the
    browsers each of them opens; when it fails, their tests do not run."""
    run = run_script(repo)
    check = "uv run --no-sync python scripts/check_browsers.py"
    assert run.calls.count(f"{check} chromium firefox") == 1  # e2e
    assert run.calls.count(f"{check} chromium") == 2  # proxy and install
    run = run_script(repo, fail="check_browsers.py")
    assert run.code == 1, run.output
    assert not run.ran("-m (e2e)")
    assert not run.ran("pytest -q -m proxy")
    assert not run.ran("install_test.py")
    assert last_line(run).startswith("FAILED sections: e2e proxy install (sections: ")


def test_a_failing_installation_of_the_dependencies_stops_the_run(repo: Path) -> None:
    run = run_script(repo, fail="uv sync")
    assert run.code == 1, run.output  # not the exit code of uv, which may be 2 (wrong usage)
    assert run.calls == ["uv sync --locked --extra postgres"]
    assert last_line(run) == "test.sh: the dependencies could not be installed, no section ran"


def test_without_nginx_the_proxy_section_fails_before_the_environment_starts(repo: Path) -> None:
    run = run_script(repo, "proxy", "docs", MP_NGINX_BIN="/nonexistent/nginx")
    assert run.code == 1, run.output
    assert not run.ran("dev.sh")
    assert not run.ran("pytest -q -m proxy")
    assert run.ran("check_docs.py")
    assert "test.sh: MP_NGINX_BIN (/nonexistent/nginx) is not an executable file" in run.output
    assert last_line(run).startswith("FAILED sections: proxy (sections: proxy docs, ")


def test_a_python_version_that_cannot_be_read_does_not_hide_the_result(repo: Path) -> None:
    run = run_script(repo, "docs", fail=r"platform\.python_version|check_docs\.py")
    assert run.code == 1, run.output
    assert last_line(run).startswith("FAILED sections: docs (sections: docs, ")
    assert "python: unknown" in last_line(run)


def test_only_the_named_sections_run(repo: Path) -> None:
    run = run_script(repo, "docs", "clean", fail="check_docs.py")
    assert run.code == 1, run.output
    assert not run.ran("ruff")
    assert not run.ran("dev.sh")
    assert not run.ran("npm")
    assert run.ran("check_clean.py --git-log")
    assert last_line(run).startswith("FAILED sections: docs (sections: docs clean, ")


def check_browsers(*args: str, browsers_path: Path) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, PLAYWRIGHT_BROWSERS_PATH=str(browsers_path))
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_browsers.py"), *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_the_check_of_the_browsers_names_the_missing_ones_and_how_to_install_them(
    tmp_path: Path,
) -> None:
    """Without the browsers of the locked Playwright version (an empty PLAYWRIGHT_BROWSERS_PATH),
    the check fails with the command that installs exactly the missing browsers."""
    from importlib.metadata import version

    result = check_browsers("chromium", "firefox", browsers_path=tmp_path)
    assert result.returncode == 1, result.stdout + result.stderr
    lines = result.stderr.splitlines()
    assert [line.split(":", 2)[1] for line in lines[:2]] == [
        " chromium does not launch",
        " firefox does not launch",
    ]
    assert "Executable doesn't exist" in lines[0]
    assert lines[-1] == (
        f"check_browsers.py: install the browsers of Playwright {version('playwright')} with: "
        "uv run playwright install chromium firefox"
    )
    result = check_browsers("chromium", browsers_path=tmp_path)
    assert result.stderr.splitlines()[-1].endswith("uv run playwright install chromium")


def test_the_check_of_the_browsers_knows_only_the_browsers_of_the_tests(tmp_path: Path) -> None:
    result = check_browsers("webkit", browsers_path=tmp_path)
    assert result.returncode == 2
    assert "invalid choice: 'webkit'" in result.stderr
