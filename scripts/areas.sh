# Path lists shared by scripts/test.sh and the continuous integration.
#
# Lint: carried-over Python code is linted with ruff-baseline.toml
# (BASELINE_LINT_PATHS). New code is held to the lint configuration in
# pyproject.toml. To hold an area to the strict lint rules as well, drop it
# from BASELINE_LINT_PATHS and from extend-exclude in pyproject.toml.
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
    src tests/unit tests/e2e "${TEST_HELPER_MODULES[@]}" scripts/load_test.py
)

# Carried-over Python code that is formatted as ruff-baseline.toml says
# (line length 120) and checked with `ruff format --check` against it. The rest
# of the carried-over code in BASELINE_LINT_PATHS is not formatted yet.
BASELINE_FORMAT_PATHS=(tests/e2e)

# New modules under src/ (excluded as a whole in pyproject.toml) that are held to
# the strict lint rules as well: test.sh passes them to ruff explicitly.
STRICT_SRC_PATHS=(
    src/manypens/extensions.py src/manypens/core/registry.py
    src/manypens/core/migrations src/manypens/draw/tool.py
    src/manypens/draw/migrations src/manypens/core/interfaces.py
    src/manypens/draw/pages.py src/manypens/core/events.py
    src/manypens/core/adminlog.py src/manypens/core/images.py
    src/manypens/core/quotas.py src/manypens/core/signin.py
    src/manypens/core/providers.py src/manypens/draw/events.py
    src/manypens/core/cleanup.py src/manypens/draw/guide.py
    src/manypens/core/shutdown.py src/manypens/core/oauth.py
    src/manypens/core/values.py src/manypens/draw/unused.py
    src/manypens/core/wsframes.py src/manypens/draw/previews.py
)
