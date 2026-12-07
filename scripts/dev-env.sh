# Environment for development and tests. Sourced by scripts/dev.sh and
# scripts/test.sh; every value can be overridden from the calling shell.
# Holds no real secrets: the local session secret is generated on first use
# and stored under .dev/, which is not tracked.
# The directory of the repository, from the path of this file. bash has the path in BASH_SOURCE; zsh,
# where a developer reads this file by hand ("source scripts/dev-env.sh"), has it in the prompt
# sequence %x, in a syntax that bash cannot read: hence the eval.
_self="${BASH_SOURCE[0]:-}"
if [ -z "$_self" ] && [ -n "${ZSH_VERSION:-}" ]; then
    eval '_self="${(%):-%x}"'
fi
ROOT="$(cd "$(dirname "$_self")/.." && pwd)"
unset _self
mkdir -p "$ROOT/.dev"
if [ ! -s "$ROOT/.dev/secret_key" ]; then
    python3 -c 'import secrets; print(secrets.token_urlsafe(48))' > "$ROOT/.dev/secret_key"
fi

# Data directory of the application in development: uploaded images and, on
# SQLite, the database.
export MP_DATA_DIR="${MP_DATA_DIR:-$ROOT/.dev/data}"

# Database of development and tests: MP_TEST_DATABASE=postgresql (default) or
# sqlite. PostgreSQL is local only, with fixed throwaway credentials; SQLite is
# a file in the data directory and needs no server. The tests create their own
# databases of the same kind (tests/conftest.py).
export MP_TEST_DATABASE="${MP_TEST_DATABASE:-postgresql}"
export MP_DEV_DB_PORT="${MP_DEV_DB_PORT:-54329}"
export MP_DEV_DB_USER="manypens"
export MP_DEV_DB_PASSWORD="manypens-dev"
export MP_DEV_DB_NAME="manypens"
case "$MP_TEST_DATABASE" in
    postgresql)
        _dev_db="postgresql+psycopg://$MP_DEV_DB_USER:$MP_DEV_DB_PASSWORD"
        _dev_db="$_dev_db@127.0.0.1:$MP_DEV_DB_PORT/$MP_DEV_DB_NAME"
        ;;
    sqlite) _dev_db="sqlite:///$MP_DATA_DIR/manypens.sqlite3" ;;
    *)
        echo "MP_TEST_DATABASE must be postgresql or sqlite, not '$MP_TEST_DATABASE'" >&2
        return 1
        ;;
esac
export MP_DATABASE_URL="${MP_DATABASE_URL:-$_dev_db}"
unset _dev_db

export MP_SECRET_KEY="${MP_SECRET_KEY:-$(cat "$ROOT/.dev/secret_key")}"
export MP_DEV_PORT="${MP_DEV_PORT:-8100}"
export MP_BASE_URL="${MP_BASE_URL:-http://127.0.0.1:$MP_DEV_PORT}"
export MP_TEST_BASE_URL="${MP_TEST_BASE_URL:-$MP_BASE_URL}"
# Sign-in attempts and reset requests per client address (30 a minute in production): the tests and the browser tests
# sign in from 127.0.0.1 far more often than that. Tests of that limit set their own values
# (tests/test_signin_per_address.py).
export MP_SIGNIN_IP_RATE_LIMIT="${MP_SIGNIN_IP_RATE_LIMIT:-1000000}"

# Test mailbox (Mailpit): SMTP on 1025, web interface and API on 8025.
export MP_DEV_SMTP_PORT="${MP_DEV_SMTP_PORT:-1025}"
export MP_DEV_MAILBOX_PORT="${MP_DEV_MAILBOX_PORT:-8025}"
# An empty MP_SMTP_HOST (set, but empty) runs without a mail server: links go to the log of the application.
export MP_SMTP_HOST="${MP_SMTP_HOST-127.0.0.1}"
export MP_SMTP_PORT="${MP_SMTP_PORT:-$MP_DEV_SMTP_PORT}"
export MP_SMTP_TLS="${MP_SMTP_TLS:-none}"
export MP_SMTP_FROM="${MP_SMTP_FROM:-manypens@manypens.test}"
export MP_MAILPIT_URL="${MP_MAILPIT_URL:-http://127.0.0.1:$MP_DEV_MAILBOX_PORT}"

# macOS only: Pillow measures the width of text with Raqm, and Raqm loads the system library FriBiDi when it is
# first used. Homebrew on Apple Silicon keeps its libraries where the dynamic loader does not search
# (/opt/homebrew/lib), so Pillow does not find FriBiDi and measures other widths than the tests expect. The library
# directory of Homebrew therefore goes on the fallback search path of the loader, behind a value that is already
# set. /usr/local/lib and /usr/lib follow it: the manual of the loader names them as its default for older programs
# (newer ones have none), and they stay at the end so that setting the variable takes nothing away from such
# programs. It has to happen here: macOS removes the DYLD_* variables from the environment of a script that starts
# through /usr/bin/env, as scripts/dev.sh and scripts/test.sh do, so a value from the calling shell does not reach
# them.
if [ "$(uname -s)" = "Darwin" ] && command -v brew >/dev/null 2>&1; then
    _brew_lib="$(brew --prefix 2>/dev/null || true)"
    _brew_lib="${_brew_lib:+$_brew_lib/lib}"
    if [ -n "$_brew_lib" ] && [ -e "$_brew_lib/libfribidi.dylib" ]; then
        case ":${DYLD_FALLBACK_LIBRARY_PATH:-}:" in
            *":$_brew_lib:"*) ;; # added before: this file was sourced a second time
            *)
                _dyld="${DYLD_FALLBACK_LIBRARY_PATH:+$DYLD_FALLBACK_LIBRARY_PATH:}"
                export DYLD_FALLBACK_LIBRARY_PATH="$_dyld$_brew_lib:/usr/local/lib:/usr/lib"
                unset _dyld
                ;;
        esac
    fi
    unset _brew_lib
fi
