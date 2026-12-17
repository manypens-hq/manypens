#!/usr/bin/env bash
# Development environment: the database, a test mailbox, and the application.
#
#   scripts/dev.sh [start]   start the services, build the web interface (test build),
#                            migrate the database, (re)start the application,
#                            and run a smoke test; exit code 0 means ready
#   scripts/dev.sh stop      stop the application and the services started here
#   scripts/dev.sh status    show what is running
#
# The database is PostgreSQL or, with MP_TEST_DATABASE=sqlite, a file in the
# data directory .dev/data/ that needs no server (scripts/dev-env.sh). The
# application runs as `manypens serve`. PostgreSQL and the mailbox
# (Mailpit) are for development and tests only and listen on 127.0.0.1. A service that already answers on its port is used as it
# is and left running by "stop". Otherwise it is started with Docker if a
# daemon is reachable, or else from local binaries:
#
#   PostgreSQL  pg_ctl and initdb from PATH, pg_config, or a common
#               installation directory; set MP_DEV_PG_BIN to choose one. The
#               cluster lives in .dev/pg. PostgreSQL refuses to run as root,
#               so root runs it as the user in MP_DEV_PG_OS_USER (default:
#               postgres).
#   Mailpit     the binary in MAILPIT_BIN or "mailpit" from PATH.
#
# Set MP_DEV_USE_DOCKER=0 to skip Docker, or =1 to require it.
# Ports and addresses: scripts/dev-env.sh.
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/dev-env.sh

DEV="$ROOT/.dev"
APP_PID="$DEV/app.pid"
APP_LOG="$DEV/app.log"
PG_DATA="${MP_DEV_PG_DATA:-$DEV/pg}"
PG_LOG="$DEV/pg.log"
PG_OS_USER="${MP_DEV_PG_OS_USER:-postgres}"
DB_MODE_FILE="$DEV/db.mode"
MAIL_MODE_FILE="$DEV/mailbox.mode"
MAIL_PID="$DEV/mailbox.pid"
MAIL_LOG="$DEV/mailbox.log"
DB_CONTAINER="manypens-dev-db"
DB_VOLUME="manypens-dev-db"
# The same images as the services of the continuous integration, pinned by their digests
# (.github/workflows/ci.yml; tests/test_ci_workflow.py checks that both agree).
DB_IMAGE="postgres:16-alpine@sha256:f2f98726820d0342055351c6e9d36e705f5bfffb3dd53ff556325114b08afb6d"
MAIL_CONTAINER="manypens-dev-mailbox"
MAIL_IMAGE="axllent/mailpit:v1.21@sha256:81370195cd4a0eab9604d17c2617a7525b0486f9365555253b6c5376c6350f1a"

die() {
    echo "dev.sh: $*" >&2
    exit 1
}

port_open() {
    (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null
}

wait_for_port() {
    local port="$1" name="$2"
    for _ in $(seq 1 120); do
        if port_open "$port"; then return 0; fi
        sleep 0.25
    done
    die "$name does not answer on 127.0.0.1:$port"
}

use_docker() {
    case "${MP_DEV_USE_DOCKER:-auto}" in
        0) return 1 ;;
        1) docker info >/dev/null 2>&1 || die "MP_DEV_USE_DOCKER=1, but no Docker daemon is reachable" ;;
        *) command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1 ;;
    esac
}

# Start a container, reusing one of the same name from an earlier run.
run_container() {
    local name="$1"
    shift
    if docker container inspect "$name" >/dev/null 2>&1; then
        docker start "$name" >/dev/null
    else
        docker run -d --name "$name" "$@" >/dev/null
    fi
}

# --- PostgreSQL ------------------------------------------------------------

pg_bin_dir() {
    local dir
    if [ -n "${MP_DEV_PG_BIN:-}" ]; then
        echo "$MP_DEV_PG_BIN"
        return 0
    fi
    if command -v pg_ctl >/dev/null 2>&1 && command -v initdb >/dev/null 2>&1; then
        dirname "$(command -v pg_ctl)"
        return 0
    fi
    if command -v pg_config >/dev/null 2>&1; then
        dir="$(pg_config --bindir)"
        if [ -x "$dir/pg_ctl" ] && [ -x "$dir/initdb" ]; then
            echo "$dir"
            return 0
        fi
    fi
    # Newest version first.
    for dir in $(ls -d /usr/lib/postgresql/*/bin /usr/pgsql-*/bin /opt/homebrew/opt/postgresql@*/bin \
        /usr/local/opt/postgresql@*/bin 2>/dev/null | sort -rV); do
        if [ -x "$dir/pg_ctl" ] && [ -x "$dir/initdb" ]; then
            echo "$dir"
            return 0
        fi
    done
    return 1
}

# Run a PostgreSQL server command; root hands it to an unprivileged user.
as_pg_user() {
    if [ "$(id -u)" -ne 0 ]; then
        "$@"
    elif command -v runuser >/dev/null 2>&1; then
        runuser -u "$PG_OS_USER" -- "$@"
    else
        su -s /bin/sh "$PG_OS_USER" -c "$(printf '%q ' "$@")"
    fi
}

start_local_postgres() {
    local bin pwfile locale
    bin="$(pg_bin_dir)" || die "PostgreSQL not found: start Docker, install PostgreSQL, or set MP_DEV_PG_BIN"
    if [ "$(id -u)" -eq 0 ]; then
        id "$PG_OS_USER" >/dev/null 2>&1 ||
            die "PostgreSQL does not run as root and the user '$PG_OS_USER' does not exist (MP_DEV_PG_OS_USER)"
        mkdir -p "$PG_DATA"
        chown "$PG_OS_USER" "$PG_DATA"
        touch "$PG_LOG"
        chown "$PG_OS_USER" "$PG_LOG"
        as_pg_user test -w "$PG_DATA" ||
            die "the user '$PG_OS_USER' cannot reach $PG_DATA; set MP_DEV_PG_DATA to a directory it can use"
    else
        mkdir -p "$PG_DATA"
    fi
    if [ ! -s "$PG_DATA/PG_VERSION" ]; then
        pwfile="$(mktemp)"
        printf '%s\n' "$MP_DEV_DB_PASSWORD" > "$pwfile"
        chmod 644 "$pwfile"
        # Byte order collation, like the container image used otherwise.
        locale="C"
        if locale -a 2>/dev/null | grep -qix 'C\.utf-\?8'; then locale="C.UTF-8"; fi
        as_pg_user "$bin/initdb" -D "$PG_DATA" -U "$MP_DEV_DB_USER" --pwfile="$pwfile" \
            --auth=scram-sha-256 --encoding=UTF8 --locale="$locale" >"$DEV/pg-init.log" 2>&1 || {
            rm -f "$pwfile"
            cat "$DEV/pg-init.log" >&2
            die "initdb failed"
        }
        rm -f "$pwfile"
    fi
    as_pg_user "$bin/pg_ctl" -D "$PG_DATA" -l "$PG_LOG" -w -t 60 \
        -o "-p $MP_DEV_DB_PORT -c listen_addresses=127.0.0.1 -c unix_socket_directories=''" \
        start >/dev/null || {
        tail -20 "$PG_LOG" >&2
        die "PostgreSQL did not start"
    }
}

sqlite_database() {
    [ "$MP_TEST_DATABASE" = "sqlite" ]
}

start_database() {
    if sqlite_database; then
        return 0 # the file is created by the migrations
    fi
    if port_open "$MP_DEV_DB_PORT"; then
        [ -f "$DB_MODE_FILE" ] || echo external > "$DB_MODE_FILE"
    elif use_docker; then
        run_container "$DB_CONTAINER" -p "127.0.0.1:$MP_DEV_DB_PORT:5432" \
            -e POSTGRES_USER="$MP_DEV_DB_USER" -e POSTGRES_PASSWORD="$MP_DEV_DB_PASSWORD" \
            -e POSTGRES_DB="$MP_DEV_DB_NAME" -v "$DB_VOLUME:/var/lib/postgresql/data" "$DB_IMAGE"
        echo docker > "$DB_MODE_FILE"
    else
        start_local_postgres
        echo local > "$DB_MODE_FILE"
    fi
    # Wait until the server accepts logins, then make sure the database exists.
    uv run --no-sync python - <<'PY' || die "the development database is not reachable (see $PG_LOG)"
import os
import sys
import time

import psycopg

args = {
    "host": "127.0.0.1",
    "port": os.environ["MP_DEV_DB_PORT"],
    "user": os.environ["MP_DEV_DB_USER"],
    "password": os.environ["MP_DEV_DB_PASSWORD"],
    "dbname": "postgres",
    "connect_timeout": 3,
}
name = os.environ["MP_DEV_DB_NAME"]
error: Exception | None = None
for _ in range(120):
    try:
        with psycopg.connect(**args, autocommit=True) as conn:
            found = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
            if found is None:
                conn.execute(f'CREATE DATABASE "{name}"')
        sys.exit(0)
    except psycopg.OperationalError as exc:
        error = exc
        time.sleep(0.5)
print(error, file=sys.stderr)
sys.exit(1)
PY
}

stop_database() {
    local bin mode
    mode="$(cat "$DB_MODE_FILE" 2>/dev/null || true)"
    case "$mode" in
        docker) docker stop "$DB_CONTAINER" >/dev/null 2>&1 || true ;;
        local)
            if bin="$(pg_bin_dir)" && [ -s "$PG_DATA/postmaster.pid" ]; then
                as_pg_user "$bin/pg_ctl" -D "$PG_DATA" -m fast -w stop >/dev/null || true
            fi
            ;;
    esac
    rm -f "$DB_MODE_FILE"
}

# --- Test mailbox ------------------------------------------------------------

start_mailbox() {
    local bin
    if port_open "$MP_DEV_MAILBOX_PORT"; then
        [ -f "$MAIL_MODE_FILE" ] || echo external > "$MAIL_MODE_FILE"
        return 0
    fi
    bin="${MAILPIT_BIN:-$(command -v mailpit || true)}"
    if [ -n "$bin" ]; then
        [ -x "$bin" ] || die "MAILPIT_BIN is not executable: $bin"
        # Without a limit: with the default of 500 messages, parallel test runs
        # can push a fresh message out before its test has read it.
        MP_MAX_MESSAGES=0 nohup "$bin" --smtp "127.0.0.1:$MP_DEV_SMTP_PORT" \
            --listen "127.0.0.1:$MP_DEV_MAILBOX_PORT" >"$MAIL_LOG" 2>&1 &
        echo $! > "$MAIL_PID"
        echo local > "$MAIL_MODE_FILE"
    elif use_docker; then
        run_container "$MAIL_CONTAINER" -p "127.0.0.1:$MP_DEV_SMTP_PORT:1025" \
            -p "127.0.0.1:$MP_DEV_MAILBOX_PORT:8025" -e MP_MAX_MESSAGES=0 "$MAIL_IMAGE"
        echo docker > "$MAIL_MODE_FILE"
    else
        die "Mailpit not found: install it, set MAILPIT_BIN, or start Docker"
    fi
    wait_for_port "$MP_DEV_MAILBOX_PORT" "the test mailbox"
    wait_for_port "$MP_DEV_SMTP_PORT" "the test mailbox (SMTP)"
}

stop_mailbox() {
    local mode pid
    mode="$(cat "$MAIL_MODE_FILE" 2>/dev/null || true)"
    case "$mode" in
        docker) docker stop "$MAIL_CONTAINER" >/dev/null 2>&1 || true ;;
        local)
            pid="$(cat "$MAIL_PID" 2>/dev/null || true)"
            if [ -n "$pid" ] && pid_runs "$pid" mailpit; then
                kill "$pid"
                wait_for_exit "$pid"
            fi
            ;;
    esac
    rm -f "$MAIL_MODE_FILE" "$MAIL_PID"
}

# --- Application ---------------------------------------------------------------

# True if the process exists and its command line contains the given text. A
# PID file can point at an unrelated process after a reboot.
pid_runs() {
    kill -0 "$1" 2>/dev/null && ps -o command= -p "$1" 2>/dev/null | grep -q -- "$2"
}

wait_for_exit() {
    for _ in $(seq 1 40); do
        kill -0 "$1" 2>/dev/null || return 0
        sleep 0.25
    done
    kill -9 "$1" 2>/dev/null || true
}

app_pid() {
    local pid
    pid="$(cat "$APP_PID" 2>/dev/null || true)"
    if [ -n "$pid" ] && pid_runs "$pid" "manypens serve"; then echo "$pid"; fi
}

stop_app() {
    local pid
    pid="$(app_pid)"
    if [ -n "$pid" ]; then
        kill "$pid"
        wait_for_exit "$pid"
    fi
    rm -f "$APP_PID"
}

start_app() {
    local python health
    stop_app
    if port_open "$MP_DEV_PORT"; then
        die "port $MP_DEV_PORT is in use by another process; stop it or set MP_DEV_PORT"
    fi
    # Append across restarts; move the log aside once it passes 50 MB.
    if [ -f "$APP_LOG" ] && [ "$(wc -c <"$APP_LOG")" -gt 52428800 ]; then mv "$APP_LOG" "$APP_LOG.1"; fi
    echo "==== start $(date '+%Y-%m-%dT%H:%M:%S%z'), port $MP_DEV_PORT" >>"$APP_LOG"
    python="$(uv run --no-sync python -c 'import sys; print(sys.executable)')"
    # The data directory, the database, and the secret come from scripts/dev-env.sh.
    nohup "$python" -m manypens serve --host 127.0.0.1 --port "$MP_DEV_PORT" >>"$APP_LOG" 2>&1 &
    echo $! > "$APP_PID"
    for _ in $(seq 1 120); do
        if curl -fsS -o /dev/null "$MP_BASE_URL/api/health" 2>/dev/null; then break; fi
        if [ -z "$(app_pid)" ]; then break; fi
        sleep 0.25
    done

    if [ -z "$(app_pid)" ]; then
        tail -20 "$APP_LOG" >&2
        die "the application did not start"
    fi
    health="$(curl -fsS "$MP_BASE_URL/api/health" || true)"
    if ! grep -q '"status":"ok"' <<<"$health"; then
        tail -20 "$APP_LOG" >&2
        die "smoke test failed: /api/health -> ${health:-no answer}"
    fi
    if ! curl -fsS "$MP_BASE_URL/" | grep -q "<title>ManyPens</title>"; then
        die "smoke test failed: the web interface is not served"
    fi
    if curl -fsS "$MP_BASE_URL/api/session" | grep -q '"setupRequired":true'; then
        echo "Setup is open: $MP_BASE_URL/setup  The setup key is in the application log: $APP_LOG"
    fi
}

# The test build of the web interface (npm run build:test): the interface with the interfaces on window that the
# browser tests and the load test use (web/draw/board/testHooks.ts). Each part goes into its package
# (packages/core/src/manypens/static, packages/draw/src/manypens/draw/static), where the application of the checkout
# finds it (web/scripts/build.mjs); a package never carries it (hatch_build.py builds the interface afresh, without
# them).
build_web() {
    (
        cd web
        if [ ! -d node_modules ] || [ package-lock.json -nt node_modules/.package-lock.json ]; then
            npm ci --no-audit --no-fund >/dev/null
        fi
        npm run build:test --silent >/dev/null
    )
}

require_tools() {
    local tool
    for tool in "$@"; do
        command -v "$tool" >/dev/null 2>&1 || die "missing tool: $tool"
    done
}

status() {
    local pid
    pid="$(app_pid)"
    if [ -n "$pid" ]; then
        echo "application: running (PID $pid, $MP_BASE_URL)"
    else
        echo "application: stopped"
    fi
    if sqlite_database; then
        echo "database:    SQLite ($MP_DATABASE_URL)"
    elif port_open "$MP_DEV_DB_PORT"; then
        echo "database:    answering on 127.0.0.1:$MP_DEV_DB_PORT ($(cat "$DB_MODE_FILE" 2>/dev/null || echo external))"
    else
        echo "database:    stopped"
    fi
    if port_open "$MP_DEV_MAILBOX_PORT"; then
        echo "mailbox:     answering on $MP_MAILPIT_URL ($(cat "$MAIL_MODE_FILE" 2>/dev/null || echo external))"
    else
        echo "mailbox:     stopped"
    fi
}

case "${1:-start}" in
    start)
        require_tools uv npm curl
        echo "== Dependencies"
        uv sync --locked --extra postgres  # the PostgreSQL driver is an extra of the package
        echo "== Database and test mailbox"
        start_database
        start_mailbox
        echo "== Web interface"
        build_web
        echo "== Migrations"
        uv run --no-sync python -m manypens migrate
        echo "== Application"
        start_app
        echo "Ready. Application: $MP_BASE_URL  Mailbox: $MP_MAILPIT_URL  Log: $APP_LOG  Stop: scripts/dev.sh stop"
        ;;
    stop)
        stop_app
        stop_mailbox
        stop_database
        echo "Stopped."
        ;;
    status)
        status
        ;;
    *)
        die "usage: scripts/dev.sh [start|stop|status]"
        ;;
esac
