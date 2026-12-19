#!/usr/bin/env bash
# Run every check the continuous integration runs.
#
#   scripts/test.sh                    all sections, in this order
#   scripts/test.sh SECTION...         only the given sections
#   scripts/test.sh [SECTION...] -- ARGS   pass ARGS on to pytest
#
# A section stops at its first failing command, the run goes on with the next
# section. The end of the log names every section that failed; the exit code
# is 1 if one did, 2 for wrong usage.
#
# Sections:
#   lint     ruff (lint and format check), mypy
#   unit     Python tests without a browser
#   web      browser unit tests (Vitest), type check, production build (into a
#            temporary directory; scripts/dev.sh puts the test build into
#            packages/*/src/manypens, web/scripts/build.mjs)
#   e2e      browser tests in Chromium and Firefox (Playwright; MP_TEST_BROWSERS)
#   proxy    browser tests in Chromium through nginx, configured with the
#            example of docs/reverse-proxy.md (marker "proxy"); nginx comes
#            from MP_NGINX_BIN, the PATH, or /usr/sbin, or runs in the Docker
#            image in MP_NGINX_IMAGE; without nginx the section fails
#   install  installation test (scripts/install_test.py): builds the wheels
#            of the packages, unpacks them and checks what is in them
#            (scripts/check_package.py), installs them with pip into a fresh
#            virtual environment without Node.js (the suite manypens, or the
#            packages of MP_TEST_INSTALL_PACKAGES), runs `manypens init` and
#            `manypens serve` from there and checks the instance over HTTP
#            and in Chromium
#   licenses license check of every dependency against the list of allowed
#            licenses, the assessments of the packages with compiled parts,
#            and whether docs/dependencies.md and the THIRD_PARTY_NOTICES.md
#            of each package are current (scripts/check_licenses.py)
#   docs     the documentation: the links of the Markdown files
#            (scripts/check_docs.py) and the tests that compare the
#            documentation with the code (marker "docs", list in
#            tests/conftest.py); needs neither the development environment
#            nor a browser
#   clean    repository hygiene (scripts/check_clean.py)
#
# "unit", "e2e", and "proxy" need the development environment; it is started
# with scripts/dev.sh and, if this run started it, stopped again at the end
# (MP_TEST_KEEP_RUNNING=1 keeps it). "e2e" and "proxy" need the Playwright
# browsers: uv run playwright install chromium firefox
# "install" needs Node.js and npm to build the wheel, Chromium, and access to
# the package index for pip. Without the browsers of the locked Playwright
# version, "e2e", "proxy", and "install" fail at once and name the command that
# installs them (scripts/check_browsers.py).
#
# The tests run with the Python of the development environment, which uv
# chooses (the end of the log names its version). The continuous integration
# uses Python 3.12, the oldest supported version; UV_PYTHON=3.12 gives the
# same locally (uv installs it if it is missing). A newer local Python is fine:
# it covers the newer version.
# "licenses" needs the browser packages (npm ci in web/, done if
# web/node_modules is missing) and runs on Linux x86-64: it reads the license
# texts from the installed packages.
#
#   MP_TEST_WORKERS=4      parallel pytest workers; 1 runs everything in one
#                          process. Time-critical tests (marker "serial", list
#                          in tests/conftest.py) always run one by one afterwards.
#   MP_TEST_DB_TEMPLATE=0  migrate every test database on its own instead of
#                          copying a migrated template.
#   MP_TEST_DATABASE=sqlite
#                          run the application and the tests on SQLite instead
#                          of PostgreSQL (the default, =postgresql); no
#                          PostgreSQL is started then. The test databases are
#                          files in .dev/test-databases/.
#   MP_TEST_BROWSERS="chromium firefox"
#                          browsers of the "e2e" section (default both); the
#                          continuous integration runs only Chromium on push.
#   MP_TEST_GROUP=2        run only this group of the "unit" and the "e2e"
#                          section (counted from 1): the groups in which the
#                          continuous integration runs them, one job each
#                          (PYTHON_GROUPS and BROWSER_GROUPS in
#                          tests/conftest.py). "proxy" and "docs" are not
#                          divided and refuse it.
#   MP_TEST_INSTALL_PYTHON=3.12
#                          Python version of the virtual environment of the
#                          "install" section; uv installs it if it is missing.
#   MP_TEST_INSTALL_PACKAGES=suite
#                          what the "install" section installs: suite (the
#                          package manypens with everything), core+draw,
#                          core+projects, or core (the platform alone).
#   MP_TEST_ZSH=required   fail instead of skipping the tests that run the
#                          commands of the documentation in zsh when zsh is
#                          missing; the continuous integration sets it in the
#                          jobs that run them with zsh (on Linux, after it
#                          installs zsh; macOS has it). Without it they are
#                          skipped when zsh is missing.
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/dev-env.sh
source scripts/areas.sh

ALL_SECTIONS=(lint unit web e2e proxy install licenses docs clean)
SECTIONS=()
PYTEST_ARGS=()
while [ $# -gt 0 ]; do
    case "$1" in
        --)
            shift
            PYTEST_ARGS=("$@")
            break
            ;;
        lint | unit | web | e2e | proxy | install | licenses | docs | clean) SECTIONS+=("$1") ;;
        *)
            echo "test.sh: unknown section: $1 (sections: ${ALL_SECTIONS[*]})" >&2
            exit 2
            ;;
    esac
    shift
done
[ ${#SECTIONS[@]} -gt 0 ] || SECTIONS=("${ALL_SECTIONS[@]}")

WORKERS="${MP_TEST_WORKERS:-4}"
read -r -a BROWSERS <<< "${MP_TEST_BROWSERS:-chromium firefox}"
BROWSER_ARGS=()
for browser in "${BROWSERS[@]}"; do
    case "$browser" in
        chromium | firefox) BROWSER_ARGS+=(--browser "$browser") ;;
        *)
            echo "test.sh: MP_TEST_BROWSERS: unknown browser: $browser (chromium, firefox)" >&2
            exit 2
            ;;
    esac
done
if [ ${#BROWSER_ARGS[@]} -eq 0 ]; then
    echo "test.sh: MP_TEST_BROWSERS names no browser" >&2
    exit 2
fi

selected() {
    local section
    for section in "${SECTIONS[@]}"; do
        if [ "$section" = "$1" ]; then return 0; fi
    done
    return 1
}

# A group of "proxy" or "docs" would leave out tests of the section without anyone asking for it.
if [ -n "${MP_TEST_GROUP:-}" ] && { selected proxy || selected docs; }; then
    echo "test.sh: MP_TEST_GROUP divides only the sections unit and e2e; run proxy and docs without it" >&2
    exit 2
fi

# Time per step, so the log shows where the time goes.
START_ALL=$SECONDS
START_STEP=$SECONDS
STEP=""
step() {
    if [ -n "$STEP" ]; then echo "   ($STEP: $((SECONDS - START_STEP)) s)"; fi
    STEP="$1"
    START_STEP=$SECONDS
    if [ -n "$STEP" ]; then printf '\n==> %s\n' "$STEP"; fi
}

run() {
    printf -- '-- %s\n' "$*"
    "$@"
}

# Run the tests matching a marker expression: everything except "serial" in
# parallel, then "serial" one by one; with one worker everything in one run.
# The serial part also runs when the parallel part has failures, so the log
# shows every failure; the first failing exit code is returned.
#
# pytest exits with 5 when it collects nothing. That is acceptable for one of
# the two parts (passed-on arguments may select only time-critical tests) but
# not for both: otherwise a mistake in a marker or a selection would end in
# "All checks passed" without a single test.
run_pytest() {
    local marker="$1"
    shift
    if [ "$WORKERS" -le 1 ]; then
        uv run --no-sync pytest -q -m "$marker" "$@"
        return
    fi
    local rc=0 rc_serial=0
    uv run --no-sync pytest -q -n "$WORKERS" -m "($marker) and not serial" "$@" || rc=$?
    echo "-- time-critical tests one by one (serial)"
    uv run --no-sync pytest -q -m "($marker) and serial" "$@" || rc_serial=$?
    if [ "$rc" -eq 5 ] && [ "$rc_serial" -eq 5 ]; then
        echo "No tests collected ($marker)." >&2
        return 5
    fi
    if [ "$rc" -eq 5 ]; then rc=0; fi
    if [ "$rc_serial" -eq 5 ]; then rc_serial=0; fi
    if [ "$rc" -ne 0 ]; then return "$rc"; fi
    return "$rc_serial"
}

# Each section runs on its own, in a subshell that stops at its first failing command. A failing
# section does not stop the run: the sections after it run as well, and the end of the log names
# every section that failed. `section_ran` is called right after the subshell, with its exit code.
FAILED=()
section_ran() {
    local rc=$?
    set -e
    if [ "$rc" -ne 0 ]; then
        echo "test.sh: the section $1 failed (exit code $rc)" >&2
        FAILED+=("$1")
    fi
}

# Whether the Playwright browsers of the locked Playwright version are installed; a missing browser fails the section
# with the command that installs it, instead of a failure in every single test.
check_browsers() {
    run uv run --no-sync python scripts/check_browsers.py "$@"
}

STARTED_ENVIRONMENT=0
ENVIRONMENT_FAILED=0
stop_environment() {
    if [ "$STARTED_ENVIRONMENT" -eq 1 ] && [ "${MP_TEST_KEEP_RUNNING:-0}" != "1" ]; then
        scripts/dev.sh stop >/dev/null || true
    fi
}
trap stop_environment EXIT

# The sections "unit", "e2e", and "proxy" cannot run without the development environment.
needs_environment() {
    if [ "$ENVIRONMENT_FAILED" -ne 0 ]; then
        echo "test.sh: the development environment did not start (see above)" >&2
        exit 1
    fi
}

step "Dependencies"
# The PostgreSQL driver is an extra of the package; development and tests need it. Nothing runs without it.
run uv sync --locked --extra postgres || {
    echo "test.sh: the dependencies could not be installed, no section ran" >&2
    exit 1
}

# nginx for the section proxy, looked for before anything starts: without it the section fails at once.
NGINX_MISSING=""
if selected proxy; then
    if [ -n "${MP_NGINX_IMAGE:-}" ]; then
        command -v docker >/dev/null 2>&1 || NGINX_MISSING="MP_NGINX_IMAGE is set, but docker is not installed"
    elif [ -n "${MP_NGINX_BIN:-}" ]; then
        [ -x "$MP_NGINX_BIN" ] || NGINX_MISSING="MP_NGINX_BIN ($MP_NGINX_BIN) is not an executable file"
    elif ! command -v nginx >/dev/null 2>&1 && [ ! -x /usr/sbin/nginx ] && [ ! -x /usr/local/sbin/nginx ]; then
        NGINX_MISSING="the section proxy needs nginx: install it (for example apt-get install nginx), set"
        NGINX_MISSING="$NGINX_MISSING MP_NGINX_BIN to its path, or set MP_NGINX_IMAGE to a Docker image of nginx"
    fi
fi

if selected lint; then
    step "Lint"
    set +e
    (
        set -e
        run uv run --no-sync ruff check .
        run uv run --no-sync ruff format --check .
        run uv run --no-sync ruff check --extend-select S --ignore "$SOURCE_LINT_IGNORES" \
            --line-length "$SOURCE_LINE_LENGTH" "${SOURCE_LINT_PATHS[@]}"
        run uv run --no-sync ruff check "${STRICT_SRC_PATHS[@]}"
        run uv run --no-sync ruff format --check "${STRICT_SRC_PATHS[@]}"
        run uv run --no-sync ruff check --extend-select S "${SECURITY_LINT_PATHS[@]}"
        run uv run --no-sync ruff check --extend-select S --ignore "$SECURITY_TEST_IGNORES" \
            "${SECURITY_LINT_TEST_PATHS[@]}"
        run uv run --no-sync ruff check --config ruff-baseline.toml "${BASELINE_LINT_PATHS[@]}"
        run uv run --no-sync ruff format --check --config ruff-baseline.toml "${BASELINE_FORMAT_PATHS[@]}"
        run uv run --no-sync mypy
    )
    section_ran lint
fi

if selected unit || selected e2e || { selected proxy && [ -z "$NGINX_MISSING" ]; }; then
    step "Development environment"
    case "$(scripts/dev.sh status)" in
        *"application: stopped"*) STARTED_ENVIRONMENT=1 ;;
    esac
    # Always restart, so the tests never run against an outdated application.
    scripts/dev.sh start || ENVIRONMENT_FAILED=$?
fi

if selected unit; then
    step "Python tests"
    set +e
    (
        set -e
        needs_environment
        # -rfEsp: the log names every test with its result.
        run_pytest "not e2e and not proxy" -rfEsp ${PYTEST_ARGS[@]+"${PYTEST_ARGS[@]}"}
    )
    section_ran unit
fi

if selected web; then
    step "Browser unit tests, type check, build"
    set +e
    (
        set -e
        cd web
        if [ ! -d node_modules ]; then npm ci --no-audit --no-fund >/dev/null; fi
        npm test --silent -- --reporter=verbose
        npm run typecheck --silent
        # The production build, into a directory of its own: packages/*/src/manypens hold the test build of
        # scripts/dev.sh, which the browser tests need (tests/unit/test_package.py checks the bundles of both builds).
        out="$(mktemp -d)"
        npm run build --silent -- --outDir "$out" >/dev/null || { rm -rf "$out"; exit 1; }
        rm -rf "$out"
    )
    section_ran web
fi

if selected e2e; then
    step "Browser tests (${BROWSERS[*]})"
    set +e
    (
        set -e
        needs_environment
        check_browsers "${BROWSERS[@]}"
        run_pytest "e2e" -rfEsp "${BROWSER_ARGS[@]}" ${PYTEST_ARGS[@]+"${PYTEST_ARGS[@]}"}
    )
    section_ran e2e
fi

if selected proxy; then
    step "Browser tests through nginx (chromium)"
    set +e
    (
        set -e
        # A missing nginx fails the section instead of skipping its tests.
        if [ -n "$NGINX_MISSING" ]; then
            echo "test.sh: $NGINX_MISSING" >&2
            exit 1
        fi
        needs_environment
        check_browsers chromium
        # One process: the tests share one instance behind nginx and are time-critical (serial) anyway.
        run uv run --no-sync pytest -q -m proxy -rfEsp --browser chromium ${PYTEST_ARGS[@]+"${PYTEST_ARGS[@]}"}
    )
    section_ran proxy
fi

if selected install; then
    step "Installation test (${MP_TEST_INSTALL_PACKAGES:-suite}, Python ${MP_TEST_INSTALL_PYTHON:-3.12})"
    set +e
    (
        set -e
        check_browsers chromium
        run uv run --no-sync python scripts/install_test.py --python "${MP_TEST_INSTALL_PYTHON:-3.12}" \
            --packages "${MP_TEST_INSTALL_PACKAGES:-suite}"
    )
    section_ran install
fi

if selected licenses; then
    step "Licenses"
    set +e
    (
        set -e
        if [ ! -d web/node_modules ]; then (cd web && npm ci --no-audit --no-fund >/dev/null); fi
        run uv run --no-sync python scripts/check_licenses.py
    )
    section_ran licenses
fi

if selected docs; then
    step "Documentation"
    set +e
    (
        set -e
        run uv run --no-sync python scripts/check_docs.py
        # One process: these tests only read files. The section "unit" runs them as well.
        run uv run --no-sync pytest -q -m docs -rfEsp -p no:cacheprovider ${PYTEST_ARGS[@]+"${PYTEST_ARGS[@]}"}
    )
    section_ran docs
fi

if selected clean; then
    step "Repository hygiene"
    set +e
    (
        set -e
        # No paths: the whole repository, new files included.
        run uv run --no-sync python scripts/check_clean.py
        run uv run --no-sync python scripts/check_clean.py --git-log
    )
    section_ran clean
fi

step ""
# The Python of the development environment, which ran the tests: the continuous integration uses 3.12.
PYTHON_VERSION="$(uv run --no-sync python -c 'import platform; print(platform.python_version())')" ||
    PYTHON_VERSION="unknown"
SUMMARY="sections: ${SECTIONS[*]}, database: $MP_TEST_DATABASE, browsers: ${BROWSERS[*]}, python: $PYTHON_VERSION"
SUMMARY="$SUMMARY, ${MP_TEST_GROUP:+group: $MP_TEST_GROUP, }total: $((SECONDS - START_ALL)) s, workers: $WORKERS"
if [ ${#FAILED[@]} -gt 0 ]; then
    echo "FAILED sections: ${FAILED[*]} ($SUMMARY)" >&2
    exit 1
fi
echo "All checks passed. ($SUMMARY)"
