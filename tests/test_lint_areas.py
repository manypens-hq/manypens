"""The lint section of scripts/test.sh checks the code listed in scripts/areas.sh.

The browser tests in tests/e2e are carried-over code: linted and formatted as ruff-baseline.toml
says, excluded from the stricter configuration in pyproject.toml. The sources of the packages are
formatted with ruff format and held to the stricter rules, its line length, and the security rules
of ruff.
"""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUFF = Path(sys.executable).with_name("ruff")
FORMAT_STEP = (
    "run uv run --no-sync ruff format --check --config ruff-baseline.toml"
    ' "${BASELINE_FORMAT_PATHS[@]}"'
)


def format_paths() -> list[str]:
    """BASELINE_FORMAT_PATHS as scripts/areas.sh sets it."""
    out = subprocess.run(
        ["bash", "-c", 'source scripts/areas.sh && printf "%s\\n" "${BASELINE_FORMAT_PATHS[@]}"'],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return out.split()


def lint_section() -> str:
    script = (ROOT / "scripts" / "test.sh").read_text(encoding="utf-8")
    start = script.index("if selected lint; then\n")
    return script[start : script.index("\nfi\n", start)]


def check_format(cwd: Path, paths: list[str]) -> subprocess.CompletedProcess[str]:
    """The format check of the lint section, run in `cwd`."""
    return subprocess.run(
        [str(RUFF), "format", "--check", "--config", str(ROOT / "ruff-baseline.toml"), *paths],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_lint_section_checks_the_format_of_the_browser_tests() -> None:
    assert "tests/e2e" in format_paths()
    assert FORMAT_STEP in lint_section()


def test_an_unformatted_browser_test_fails_the_check(tmp_path: Path) -> None:
    e2e = tmp_path / "tests" / "e2e"
    e2e.mkdir(parents=True)
    test = e2e / "test_example.py"
    test.write_text("def test_example( ):\n    assert  1 == 1\n", encoding="utf-8")
    r = check_format(tmp_path, format_paths())
    assert r.returncode == 1
    assert "tests/e2e/test_example.py" in r.stdout
    test.write_text("def test_example():\n    assert 1 == 1\n", encoding="utf-8")
    r = check_format(tmp_path, format_paths())
    assert r.returncode == 0, r.stdout + r.stderr


SOURCE_STEP = (
    'run uv run --no-sync ruff check --extend-select S --ignore "$SOURCE_LINT_IGNORES" \\\n'
    '            "${SOURCE_LINT_PATHS[@]}"'
)
SOURCE_FORMAT_STEP = 'run uv run --no-sync ruff format --check "${SOURCE_LINT_PATHS[@]}"'


def areas(name: str) -> list[str]:
    """The value of the variable `name` (a list or a single value) as scripts/areas.sh sets it."""
    out = subprocess.run(
        ["bash", "-c", f'source scripts/areas.sh && printf "%s\\n" "${{{name}[@]}}"'],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return out.split()


def check_sources(cwd: Path) -> subprocess.CompletedProcess[str]:
    """The check of the sources in the lint section, run in `cwd` with the configuration of the
    repository."""
    return subprocess.run(
        [
            str(RUFF),
            "check",
            "--config",
            str(ROOT / "pyproject.toml"),
            "--extend-select",
            "S",
            "--ignore",
            *areas("SOURCE_LINT_IGNORES"),
            *areas("SOURCE_LINT_PATHS"),
        ],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_sources_of_every_package_are_checked_with_the_strict_and_the_security_rules() -> None:
    packages = sorted(p.name for p in (ROOT / "packages").iterdir() if (p / "src").is_dir())
    assert sorted(areas("SOURCE_LINT_PATHS")) == [f"packages/{p}/src" for p in packages]
    assert SOURCE_STEP in lint_section()
    assert not {"packages/core/src", "packages/draw/src"} & set(areas("BASELINE_LINT_PATHS"))


@pytest.mark.parametrize(
    ("code", "rule"),
    [
        ("import subprocess\n\nsubprocess.run('ls', shell=True)\n", "S602"),
        ("x = {}\nfound = 'a' in x.keys()\n", "SIM118"),
        ("text = '" + "a" * 100 + "'\n", "E501"),
    ],
    ids=["a security finding", "a finding of the strict rules", "a line over the limit"],
)
def test_a_finding_in_the_sources_fails_the_check(tmp_path: Path, code: str, rule: str) -> None:
    source = tmp_path / "packages" / "core" / "src" / "example.py"
    source.parent.mkdir(parents=True)
    for package in ("draw", "projects"):
        (tmp_path / "packages" / package / "src").mkdir(parents=True)
    source.write_text(code, encoding="utf-8")
    r = check_sources(tmp_path)
    assert r.returncode == 1
    assert rule in r.stdout
    source.write_text("text = '" + "a" * 80 + "'\nassert text\n", encoding="utf-8")
    r = check_sources(tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr


def check_source_format(cwd: Path) -> subprocess.CompletedProcess[str]:
    """The format check of the sources in the lint section, run in `cwd` with the configuration of
    the repository."""
    return subprocess.run(
        [
            str(RUFF),
            "format",
            "--check",
            "--config",
            str(ROOT / "pyproject.toml"),
            *areas("SOURCE_LINT_PATHS"),
        ],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_lint_section_checks_the_format_of_the_sources() -> None:
    assert SOURCE_FORMAT_STEP in lint_section()


def test_an_unformatted_source_fails_the_format_check(tmp_path: Path) -> None:
    source = tmp_path / "packages" / "draw" / "src" / "example.py"
    source.parent.mkdir(parents=True)
    for package in ("core", "projects"):
        (tmp_path / "packages" / package / "src").mkdir(parents=True)
    source.write_text("def example( ):\n    return  1\n", encoding="utf-8")
    r = check_source_format(tmp_path)
    assert r.returncode == 1
    assert "packages/draw/src/example.py" in r.stdout
    source.write_text("def example():\n    return 1\n", encoding="utf-8")
    r = check_source_format(tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
