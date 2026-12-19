# Path lists shared by scripts/test.sh and the continuous integration.
#
# Lint: carried-over Python code is linted with ruff-baseline.toml
# (BASELINE_LINT_PATHS). New code is held to the lint configuration in
# pyproject.toml. To hold an area to the strict lint rules as well, drop it
# from BASELINE_LINT_PATHS and from extend-exclude in pyproject.toml. The
# sources of the packages are formatted with `ruff format` and held to the
# strict rules and the security rules (SOURCE_LINT_PATHS).
#
# scripts/check_clean.py needs no list: it checks the whole repository (every
# tracked file and every untracked file that is not ignored), so a new file is
# checked as soon as it exists.
#
# shellcheck shell=bash disable=SC2034

# Helper modules shared by the Python tests.
TEST_HELPER_MODULES=(
    tests/board_tools.py tests/channel_attacks.py tests/conftest.py
    tests/image_compare.py tests/leftovers.py tests/mcp_client.py
    tests/png_compare.py tests/svg_safety.py tests/yenc.py
)

# Python code linted with ruff-baseline.toml instead of the strict rules.
BASELINE_LINT_PATHS=(
    tests/unit tests/e2e "${TEST_HELPER_MODULES[@]}" scripts/load_test.py
)

# The sources of all packages: formatted with `ruff format`, held to the strict
# lint rules and the line length of pyproject.toml, and to the security rules of
# ruff (S), with asserts allowed (SOURCE_LINT_IGNORES). pyproject.toml excludes
# them from the checks of the whole repository; test.sh passes them to ruff
# explicitly.
SOURCE_LINT_PATHS=(packages/core/src packages/draw/src packages/projects/src)
SOURCE_LINT_IGNORES=S101

# Carried-over Python code that is formatted as ruff-baseline.toml says
# (line length 120) and checked with `ruff format --check` against it. The rest
# of the carried-over code in BASELINE_LINT_PATHS is not formatted yet.
BASELINE_FORMAT_PATHS=(tests/e2e)

# Python code that is also checked with the security rules of ruff (S): Projects, which was written
# to them from its start. In its tests, asserts, subprocesses, and SQL built for their own
# throwaway databases are allowed (SECURITY_TEST_IGNORES).
SECURITY_LINT_PATHS=(packages/projects/src/manypens/projects)
SECURITY_LINT_TEST_PATHS=(tests/projects)
SECURITY_TEST_IGNORES=S101,S603,S607,S608
