"""The lint section of scripts/test.sh checks the format of the code listed in scripts/areas.sh.

The browser tests in tests/e2e are carried-over code: linted and formatted as ruff-baseline.toml
says, excluded from the stricter configuration in pyproject.toml.
"""

import subprocess
import sys
from pathlib import Path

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
