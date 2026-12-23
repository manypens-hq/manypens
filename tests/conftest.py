import contextlib
import gc
import os
import re
import secrets
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from leftovers import (
    DATABASE_FILES,
    database_file,
    database_files,
    database_name,
    drop_database_file,
    register_instance,
    remove_stale_databases,
    remove_stale_instances,
    unregister_instance,
)
from manypens.core import private
from manypens.core.db import make_engine

ROOT = Path(__file__).resolve().parents[1]
BASE_URL = os.environ.get("MP_TEST_BASE_URL", "http://127.0.0.1:8100")
# The database of the tests (MP_TEST_DATABASE, scripts/dev-env.sh): "postgresql" or "sqlite". PostgreSQL test
# databases live in the development PostgreSQL, SQLite test databases are files in .dev/test-databases/.
TEST_DATABASE = os.environ.get("MP_TEST_DATABASE", "postgresql")
_DEFAULT_DB_URL = {
    "postgresql": "postgresql+psycopg://manypens:manypens-dev@127.0.0.1:54329/manypens",
    "sqlite": f"sqlite:///{Path(os.environ.get('MP_DATA_DIR', ROOT / '.dev' / 'data')) / 'manypens.sqlite3'}",
}
if TEST_DATABASE not in _DEFAULT_DB_URL:
    raise pytest.UsageError(f"MP_TEST_DATABASE must be postgresql or sqlite, not {TEST_DATABASE!r}")
DEV_DB_URL = os.environ.get("MP_DATABASE_URL", _DEFAULT_DB_URL[TEST_DATABASE])
if make_url(DEV_DB_URL).get_backend_name() != TEST_DATABASE:
    raise pytest.UsageError(f"MP_DATABASE_URL is not a {TEST_DATABASE} database (MP_TEST_DATABASE={TEST_DATABASE})")
SQLITE = TEST_DATABASE == "sqlite"


@pytest.fixture(scope="session", autouse=True)
def watch_every_browser_context() -> Iterator[None]:
    """Every browser context of a test is watched for content security policy violations and for requests to
    other servers. The browser keeps its own locale (en-US) unless a test asks for another one (locale=...); the
    interface does not follow the language of the browser."""
    try:
        from playwright.sync_api import Browser
    except ImportError:  # unit tests without Playwright
        yield
        return
    original = Browser.new_context

    def new_context(self, *args, **kwargs):
        ctx = original(self, *args, **kwargs)
        ctx.on("page", watch_csp)
        return ctx

    Browser.new_context = new_context
    try:
        yield
    finally:
        Browser.new_context = original


@pytest.fixture(scope="session")
def base_url(pytestconfig: pytest.Config) -> str | None:
    """The base URL of the browser pages: --base-url or the ini value base_url, otherwise none (the tests open full
    URLs of their instance).

    It replaces the fixture of the same name that pytest-playwright registers when pytest-base-url is not installed:
    there it is a method of a plugin object, and pytest deprecates session fixtures defined as methods (removed in
    pytest 10). A fixture of a conftest takes precedence over that of a plugin. Once pytest-playwright defines it
    as a function, this one can go (tests/test_pytest_plugins.py shows the warning without it)."""
    return pytestconfig.getoption("--base-url", None) or pytestconfig.getini("base_url") or None


# The form history of Firefox (the suggestions of earlier entries below a form field) stays off in the test browser.
FIREFOX_TEST_PREFS = {"browser.formfill.enable": False}


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args: dict) -> dict:
    """Switches off the form history of Firefox in the test browser.

    Firefox keeps what was sent in a form field and suggests it in a popup of the browser below the next field of the
    same name: after the sign-in form the address appears under the email field of "Forgot your password?". That
    popup opens a moment after the field was filled. When the click on the submit button comes while it opens, the
    browser takes the mouse press to close its popup: the page receives the mouse release, but neither the press nor
    the click, and the form is not sent. The page has no part in it (the button neither moves nor is replaced, the
    focus stays in the field) and cannot see the popup, so a test cannot wait for it. Measured with the same steps
    (300 clicks each): 5 to 8 clicks lost with the form history on, none with it off, also with every other
    setting of saved logins left on. Only a click within milliseconds of filling the field is lost, while the popup
    opens; an open popup does not take a click, and a person is never that fast."""
    return {**browser_type_launch_args, "firefox_user_prefs": FIREFOX_TEST_PREFS}


# Content Security Policy violations in any browser test: Chromium and Firefox report them in the console; every
# test in which one occurs fails (unless the test expects it explicitly).
CSP_PATTERN = re.compile(r"Content.Security.Policy|violates the following", re.I)
csp_violations: list[str] = []


# Requests to other servers: every request of a browser test has to go to the instance (127.0.0.1, localhost);
# data:, blob: and about: are local.
foreign_requests: list[str] = []
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}


def _foreign(url: str) -> bool:
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    return parts.scheme in ("http", "https", "ws", "wss") and parts.hostname not in LOCAL_HOSTS


def watch_csp(page) -> None:
    page.on("console", lambda msg: csp_violations.append(f"{page.url}: {msg.text}")
            if CSP_PATTERN.search(msg.text) else None)
    page.on("request", lambda req: foreign_requests.append(req.url) if _foreign(req.url) else None)
    page.on("websocket", lambda ws: foreign_requests.append(ws.url) if _foreign(ws.url) else None)


@pytest.fixture(autouse=True)
def no_csp_violations(request) -> Iterator[None]:
    csp_violations.clear()
    foreign_requests.clear()
    yield
    if foreign_requests:
        found = sorted(set(foreign_requests))
        foreign_requests.clear()
        pytest.fail("Request to another server:\n" + "\n".join(found[:5]))
    if request.node.get_closest_marker("csp_violation_expected") is None and csp_violations:
        found = list(csp_violations)
        csp_violations.clear()
        pytest.fail("Content Security Policy violation:\n" + "\n".join(found[:5]))


@pytest.fixture(autouse=True)
def no_delayed_reset_work_left() -> Iterator[None]:
    """After each test, its delayed work of password reset requests (manypens.core.passwords._later, 1-5 s after
    the request) is discarded without being run, and work that already runs is waited for. Otherwise it would run
    during a later test of the same worker, which uses the same database, and replace a reset link of that test."""
    yield
    passwords = sys.modules.get("manypens.core.passwords")
    if passwords is None:  # not imported: no work can be pending
        return
    later = passwords._later
    with later.ready:
        later.due.clear()  # not due yet
        later.generation += 1  # due, but not taken by a worker yet: it does not start any more
        for _, number, _, _ in later.queue:
            later.busy.pop(number, None)
        later.queue.clear()
        later.ready.notify_all()
        ended = later.ready.wait_for(lambda: not later.busy and later.idle == later.workers, timeout=30)
    assert ended, "delayed reset work still runs 30 s after the test"


def open_database_connections() -> int:
    """The connections to PostgreSQL that this process holds open, after a garbage collection (which closes a
    connection that nothing refers to any more). A pool that is never disposed keeps its connections open."""
    psycopg = sys.modules.get("psycopg")
    if psycopg is None:  # not imported: no connection was made
        return 0
    gc.collect()
    # The type is checked with type(), not isinstance(): isinstance() asks a weak reference proxy for the class of
    # its object, which raises ReferenceError once that object is gone. Such proxies come up here when a thread of
    # a test still ends while the objects are walked (websockets keeps a weak proxy of each of its own connections
    # for its logger). A live proxy of a connection is not a connection of its own either and must not count twice.
    return sum(1 for o in gc.get_objects() if issubclass(type(o), psycopg.Connection) and not o.closed)


@pytest.fixture(scope="module", autouse=True)
def no_database_connections_left(request) -> Iterator[None]:
    """After each module, the connections to PostgreSQL it opened are closed again. Every test process (each worker
    of pytest-xdist) runs many modules one after the other; pools left open add up across them until PostgreSQL
    refuses further clients ("too many clients already"). An application of a test closes its pool when its
    lifespan ends (TestClient in a with block) or with app.state.engine.dispose()."""
    before = open_database_connections()
    yield
    left = open_database_connections() - before
    if left > 0:
        pytest.fail(f"{request.module.__name__} leaves {left} connection(s) to PostgreSQL open: close the pools "
                    "of its applications (TestClient in a with block, or app.state.engine.dispose())")


# Tests with time limits (response time, time windows, fairness, load): scripts/test.sh runs them in a separate run
# without parallel workers, so that no load from other tests distorts them. No test is dropped: test.sh runs
# "not serial" in parallel and "serial" one by one afterwards. New time-critical tests belong in this list.
SERIAL_MODULES = {
    # Python tests
    "test_load.py",               # median of the simulation < 2000 ms
    "test_mcp_jobs_queue.py",     # waiting time in the queue < 1.2 s
    "test_mcp_pool_start.py",     # the event loop stands still < 0.4 s while a pool starts (1 s late); refusals at once
    "test_mcp_tools.py",          # realtime channel pauses < 1 s during a PNG; waiting times < 5 s
    "test_presence_channel.py",   # at most 20 awareness messages per second
    "test_rate_limits.py",        # time windows of the rate limits; starts its own instances
    "test_read_links.py",         # a connection is cut off in < 2 s
    "test_read_link_options.py",  # a connection ends within seconds of the expiry of its link
    "test_realtime_clients.py",   # pump() waits at most 5 s, which parallel load can exceed
    "test_realtime_stress.py",    # endurance test of the realtime channel
    "test_editors_and_agent_at_once.py",  # two editors and an agent under load for 10 s, changes arrive in < 15 s
    "test_realtime_rooms.py",     # sequences in a fixed order that rely on waiting times (0.2 to 0.3 s)
    "test_mcp_field_run.py",      # two PNG jobs at the same time, queue
    "test_secrets_config.py",     # starts its own instances
    "test_optional_postgres_driver.py",  # starts its own instance and waits up to 15 s for it
    "test_package.py",            # builds the web interface and the packages, installs and starts a wheel
    "test_cli.py",                # starts `manypens serve` and waits up to 30 s for it
    "test_freehand_port.py",      # stroke with huge distances < 5 s
    "test_startup_time.py",       # an instance starts within 10 s (the 30 s in _start_app apply under load)
    "test_upload_followups.py",   # the application answers within 0.5 s during an upload
    "test_database_guarantees.py",  # writers and readers do not wait for a lock (< 2 s)
    "test_invitation_mail_order.py",  # a registration during the invitation mail (waits up to 2 s)
    "test_hash_outside_the_lock.py",  # a write answers < 0.3 s while passwords are hashed
    "test_database_pool.py",      # health and a read answer < 0.5 s while twenty writers wait for a lock
    "test_recheck_under_the_lock.py",  # holds a request until another one waited up to 2 s for the lock
    "test_reset_ends_sessions.py",  # open boards are closed in < 5 s; quiet connections for 1 s
    "test_event_loop_stays_free.py",  # answers < 0.5 s while another party holds the lock for 2.5 s
    "test_sync_requests.py",      # answers to requests for the state within 1.5 to 5 s
    "test_guest_sync_answers.py",  # answers of guests per address within 0.3 to 5 s
    "test_stop_during_long_work.py",  # starts `manypens serve`; a stop ends in < 9 s during an export
    "test_signin_per_address.py",  # times of answers; cost of an event < 1 ms
    "test_mcp_read_queue.py",     # read jobs of 0.3 to 0.6 s wait in turn; a refusal comes at once
    "test_serve_forwarded_headers.py",  # starts `manypens serve` twice and waits up to 30 s for it
    "test_second_tool.py",        # starts `manypens serve` with a second tool and waits up to 30 s for it
    "test_search_index.py",       # two changes of a board within 3 s make one event; runs `manypens search`
    "test_core_without_draw.py",  # builds and installs a wheel, starts `manypens serve`, waits up to 30 s
    "test_stand_in_providers.py",  # starts its own instance with the stand-in providers, waits up to 30 s
    "test_board_quota.py",        # a second creation waits for the lock (> 1.5 s held), twelve at once
    "test_mermaid_time.py",       # a Mermaid text that is hard to read is read in < 1 s
    "test_large_imports.py",      # answers < 5 s with the slot taken, body time limits of 1 and 3 s; realtime < 3 s
                                  # during an import and an export close to the element limit
    "test_mcp_robust.py",         # jobs stopped after 1.5 s, the next ones within a few seconds
    "test_valid_key_from_a_throttled_address.py",  # the window of the invalid-key limit (a clock of the test)
    "test_ended_data.py",         # the removal at the start and after 0.3 s, waits up to 10 s
    "test_forgot_password_timing.py",  # compares the times of requests (Mann-Whitney)
    "test_forgot_password_later.py",  # waits up to 30 s for the thread of the delayed reset work
    "test_board_previews.py",     # a preview stopped after 3 s; an agent's PNG < 20 s beside a preview
    "test_element_check.py",      # a freehand stroke of 20,000 points is stored in < 2 s
    "test_worker_processes_end.py",  # starts `manypens serve`, waits up to 30 s for it and 10 s for its workers to end
    "test_worker_shutdown.py",      # the end of the workers < 10 s
    # starts `manypens serve` (up to 30 s each); a stop ends < 6 s, or < 9 s with a request that never ends (also on
    # one CPU), and the cancelled request gets its answer 7 s after the signal
    "test_serve_shutdown.py",
    # starts `manypens serve` (up to 30 s); its stop with two mails that hang ends < 9 s
    "test_stop_with_a_silent_mail_server.py",
    # starts manypens serve (up to 30 s); its stop with a mail in a handshake or connect that hangs ends < 9 s
    "test_stop_with_a_mail_server_that_hangs.py",
    "test_reset_work_threads.py",  # waits up to 10 s for the threads of the reset work
    "test_mail_time_limit.py",    # a mail fails 2 s after it began, not before, and within 1.5 s after that
    "test_counting_in_constant_time.py",  # 40,000 presence entries < 2 s, an update with 20,000 entries < 1 s
    "test_event_delivery.py",     # a request with a slow receiver of events < 1 s, the end waits its time
    # starts manypens serve (up to 30 s); its stop with a mail whose lookup (DNS) hangs ends < 9 s; a stopped
    # lookup ends < 1 s
    "test_stop_with_a_name_server_that_hangs.py",
    # starts manypens serve (up to 30 s); its stop with a mail whose lookup of the own name hangs ends < 9 s
    "test_stop_while_the_own_name_is_looked_up.py",
    "test_moving_between_instances.py",  # starts `manypens serve` twice and waits up to 30 s for each
    "test_data_directory_access.py",  # starts `manypens serve` and waits up to 30 s for it
    "test_ws_fragments.py",  # starts `manypens serve` and waits up to 30 s for it
    # Browser tests
    "test_concurrent_editing.py",  # changes reach both sides in < 1 s
    "test_login_throttle.py",      # time window of 15 s (a shorter one failed under load)
    "test_mcp_live.py",            # pointer of the agent < 2 s
    "test_offline_resync.py",      # 60 s offline, then the same state
    "test_password_reset_flow.py",  # confirmation after the request < 15 s (failed with parallel workers in Firefox)
    "test_invitation_flow.py",     # sends a mail and waits for it, as above
    "test_presence.py",            # pointers disappear in < 5 s
    "test_read_link.py",           # revocation takes effect in < 2.5 s
    "test_cli_instance.py",        # starts `manypens serve` and waits up to 30 s for it
    "test_reverse_proxy.py",       # starts `manypens serve` and nginx; changes reach the other browser in < 5 s
    "test_tool_switcher.py",       # starts `manypens serve` with a second tool and waits up to 30 s for it
    "test_leaving_a_board.py",     # the others see a participant leave within 10 s
    "test_last_pointer_position.py",  # the last position of a pointer arrives < 0.5 s after the mouse stops
}


# Checks of the documentation: they read files of the repository (Markdown above all) and need neither the
# development environment nor a browser. `scripts/test.sh docs` runs exactly these (marker "docs"), and so does the
# workflow of the continuous integration for changes to Markdown files (.github/workflows/docs.yml); the section
# "unit" runs them as well. tests/test_ci_workflow.py relies on this list: a Markdown file that only these tests read
# starts the small workflow, not the large one.
DOCS_MODULES = {
    "test_check_docs.py",          # the link check itself, and the links of this repository
    "test_docs_match_code.py",     # settings, MCP tools, and the example of the board format
    "test_extending_docs.py",      # the events and names in the page on extensions
    "test_package_description.py",  # the description of the package
    "test_ci_workflow.py",         # which files start which workflow
    "test_contribution_policy.py",  # the interim wording on external contributions
    "test_install_instructions.py",  # pip install in a virtual environment only
    "test_docker_move_guide.py",   # the commands of the move to Docker, as its check runs them
    "test_upgrade_guide.py",       # the commands of the update from 0.3, as its check runs them
}


# Groups of the continuous integration: the Python tests and the browser tests are each split into groups of test
# modules, and every group runs as a job of its own (.github/workflows/ci.yml, matrix key "group"), so that no job
# takes more than a few minutes. MP_TEST_GROUP=k (counted from 1) runs only group k: the Python tests (everything
# without the markers "e2e" and "proxy", the section "unit" of scripts/test.sh) take their groups from
# PYTHON_GROUPS, the browser tests (marker "e2e", the section "e2e") from BROWSER_GROUPS. A module is named by its
# path relative to tests/; a module with browser tests and other tests is in both tables. The tests of the other
# groups are deselected, not skipped: they run in the other jobs. Without MP_TEST_GROUP nothing is divided. The
# tests through nginx (marker "proxy") are not divided either: they run in one job of their own, and a run with
# MP_TEST_GROUP refuses them.
#
# The groups are balanced by hand on measured times, so that the longest job stays short: the time of a module is
# the sum of the durations of its parallel tests divided by the two workers of the continuous integration, plus
# the sum of its serial tests (marker "serial"), both from `pytest --durations=0` of full runs on SQLite and on
# PostgreSQL (the slower of the two counts; for the browser tests, Chromium and Firefox together). The modules were
# placed from the longest to the shortest, each into the group that was the shortest so far; later balances move as
# few modules as they can, from the longest groups to the shortest, to keep the table stable. A new test module goes
# into the group that is the shortest now; a module that takes minutes calls for a new balance of the whole table,
# and so does a group that takes clearly longer than the others in the continuous integration.
#
# Nothing is lost without notice: tests/test_ci_workflow.py checks that every test module is in exactly one group
# of its table, and that the matrix of ci.yml has exactly these groups; a run with MP_TEST_GROUP stops with an error
# when it collects a test whose module is in no group of its table.
PYTHON_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({  # 1
        "test_api_client.py",
        "test_board_quota.py",
        "test_check_clean.py",
        "test_check_licenses.py",
        "test_check_package.py",
        "test_core_boundary.py",
        "test_package_dependencies.py",
        "test_ended_session.py",
        "test_events.py",
        "test_search_index.py",
        "test_workspace_rename.py",
        "test_agents.py",
        "test_install_instructions.py",
        "test_language_default.py",
        "test_lint_areas.py",
        "test_mail_tls.py",
        "test_mcp_lifespan.py",
        "test_database_encoding.py",
        "test_mcp_request_size.py",
        "test_migration_checks.py",
        "test_package_description.py",
        "test_presence_counts.py",
        "test_pytest_plugins.py",
        "test_python_versions.py",
        "test_test_script.py",
        "projects/test_migrations.py",
        "projects/test_agent_accesses.py",
        "projects/test_release_history.py",
        "projects/test_tool.py",
        "projects/test_work_items.py",
        "unit/test_mcp_tools.py",
        "unit/test_mcp_labels.py",
        "unit/test_board_tabs.py",
        "unit/test_password_reset.py",
        "unit/test_reset_ends_sessions.py",
        "unit/test_security_basics.py",
        "unit/test_viewer_channel.py",
    }),
    frozenset({  # 2
        "test_admin_log.py",
        "test_core_without_draw.py",
        "test_demo_workspace.py",
        "test_draw_mermaid.py",
        "test_end_on_shutdown.py",
        "test_extending_docs.py",
        "test_forgot_password_later.py",
        "test_forgot_password_timing.py",
        "test_hash_outside_the_lock.py",
        "test_head_requests.py",
        "test_list_queries.py",
        "test_mcp_local_addresses.py",
        "test_migrate_to.py",
        "test_member_lookup.py",
        "test_oauth_discovery.py",
        "test_open_connections_count.py",
        "test_rename_a_deleted_board.py",
        "test_stand_in_providers.py",
        "test_stop_while_the_own_name_is_looked_up.py",
        "test_stop_with_a_mail_server_that_hangs.py",
        "test_tool_registry.py",
        "projects/test_access_api.py",
        "projects/test_after_done.py",
        "projects/test_answers.py",
        "projects/test_messages.py",
        "unit/test_forwarded_headers.py",
        "unit/test_freehand_port.py",
        "unit/test_key_revocation.py",
        "unit/test_limits.py",
        "unit/test_mcp_descriptions.py",
        "unit/test_mermaid.py",
        "unit/test_mermaid_time.py",
        "unit/test_rough_port.py",
        "unit/test_startup_time.py",
        "unit/test_workspaces.py",
    }),
    frozenset({  # 3
        "test_arrow_labels.py",
        "unit/test_label_wrap.py",
        "test_server_png.py",
        "test_database_pool.py",
        "test_dev_env.py",
        "test_docker_move_guide.py",
        "test_docs_match_code.py",
        "test_upgrade_guide.py",
        "test_draw_mcp_boards.py",
        "test_end_after_a_broken_pool.py",
        "test_image_ids_in_paths.py",
        "test_image_revalidation.py",
        "test_mcp_boundary.py",
        "test_mcp_read_slots.py",
        "test_moving_between_instances.py",
        "test_oauth_registration.py",
        "test_package_workflows.py",
        "test_passwords_with_another_authentication.py",
        "test_public_interface.py",
        "test_release_notes.py",
        "test_check_upload.py",
        "test_second_tool.py",
        "test_session_accounts.py",
        "test_stop_of_a_pool.py",
        "test_stop_with_a_silent_mail_server.py",
        "test_tool_interfaces.py",
        "projects/test_links.py",
        "projects/test_open_questions.py",
        "projects/test_reports.py",
        "projects/test_status.py",
        "unit/test_admin_api.py",
        "unit/test_agent_edit_messages.py",
        "unit/test_api_key_revoke_presence.py",
        "unit/test_channel_attacks.py",
        "unit/test_channel_attacks_helper.py",
        "unit/test_element_check.py",
        "unit/test_invitations.py",
        "unit/test_mcp_access.py",
        "unit/test_mcp_field_run.py",
        "unit/test_presence_channel.py",
        "unit/test_read_link_cookie.py",
        "unit/test_read_link_options.py",
        "unit/test_read_links.py",
        "unit/test_secrets_config.py",
        "unit/test_serve_forwarded_headers.py",
    }),
    frozenset({  # 4
        "test_body_limit.py",
        "test_build_version.py",
        "test_check_docs.py",
        "test_control_characters_in_fields.py",
        "test_draw_mcp_board_links.py",
        "test_mail_time_limit.py",
        "test_mcp_pool_start.py",
        "test_migration_chains.py",
        "test_providers.py",
        "test_role_change_rights.py",
        "test_signin_per_address.py",
        "test_stop_with_a_name_server_that_hangs.py",
        "test_valid_key_from_a_throttled_address.py",
        "test_web_client_answers.py",
        "projects/test_mission_state.py",
        "projects/test_planning.py",
        "unit/test_api_keys.py",
        "unit/test_channel_checks.py",
        "unit/test_cli.py",
        "unit/test_config_order.py",
        "unit/test_event_loop_stays_free.py",
        "unit/test_health.py",
        "unit/test_mail_console.py",
        "unit/test_mcp_invalid_changes.py",
        "unit/test_mcp_jobs_queue.py",
        "unit/test_migrate.py",
        "unit/test_realtime_rooms.py",
        "unit/test_viewer_cannot_change.py",
        "unit/test_web_interface_files.py",
    }),
    frozenset({  # 5
        "test_agent_texts.py",
        "test_board_folders.py",
        "test_ci_workflow.py",
        "test_counting_in_constant_time.py",
        "test_disabled_account_login.py",
        "test_event_delivery.py",
        "test_forgot_password_limits.py",
        "test_guest_sync_answers.py",
        "test_mcp_robust.py",
        "test_names_stored_before.py",
        "test_oauth_authorize.py",
        "test_oauth_revocation.py",
        "test_oauth_storage.py",
        "test_oauth_tokens.py",
        "test_recheck_under_the_lock.py",
        "test_reset_work_threads.py",
        "test_sign_in_checks.py",
        "test_sync_requests.py",
        "test_tool_names.py",
        "test_web_boundary.py",
        "test_worker_shutdown.py",
        "test_ws_fragments.py",
        "projects/test_access.py",
        "projects/test_search.py",
        "projects/test_closing.py",
        "projects/test_earlier_installation.py",
        "projects/test_pickup.py",
        "unit/test_account_disable_api.py",
        "unit/test_database_guarantees.py",
        "unit/test_docs_example_board.py",
        "unit/test_mcp_read_links.py",
        "unit/test_package.py",
        "unit/test_suggestions.py",
        "unit/test_rate_limits.py",
        "unit/test_realtime_clients.py",
        "unit/test_upload_followups.py",
    }),
    frozenset({  # 6
        "test_arrows_follow_moved_shapes.py",
        "test_contribution_policy.py",
        "test_data_directory_access.py",
        "test_ended_data.py",
        "test_former_addresses.py",
        "test_import_recheck.py",
        "test_import_while_tabs_change.py",
        "test_install_test.py",
        "test_mcp_read_queue.py",
        "test_package_uploads.py",
        "test_prune_images.py",
        "test_serve_shutdown.py",
        "test_unused_images.py",
        "test_usable_cpus.py",
        "test_worker_processes_end.py",
        "projects/test_going_back.py",
        "projects/test_inbox.py",
        "projects/test_moving.py",
        "projects/test_start_prompt.py",
        "unit/test_account_language.py",
        "unit/test_app_log.py",
        "unit/test_board_content.py",
        "unit/test_board_import_export.py",
        "unit/test_board_format_v2.py",
        "unit/test_board_previews.py",
        "unit/test_editors_and_agent_at_once.py",
        "unit/test_invitation_mail_order.py",
        "unit/test_leftovers.py",
        "unit/test_load.py",
        "unit/test_mail_texts.py",
        "unit/test_mcp_jobs_orphans.py",
        "unit/test_optional_postgres_driver.py",
        "unit/test_presence_colors.py",
        "unit/test_realtime_stress.py",
        "unit/test_recent_ends.py",
        "unit/test_reset_keys_hint.py",
        "unit/test_schema.py",
        "unit/test_schema_v1.py",
        "unit/test_server_svg_safety.py",
        "unit/test_setup_and_auth.py",
    }),
    frozenset({  # 7: two long serial modules and a long module of Projects
        "test_large_imports.py",
        "test_stop_during_long_work.py",
        "projects/test_quiet_polling.py",
    }),
)

BROWSER_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({  # 1
        "e2e/test_account_disabled.py",
        "e2e/test_admin_area.py",
        "e2e/test_admin_log_page.py",
        "e2e/test_demo_entry.py",
        "e2e/test_arrow_binding.py",
        "e2e/test_board_folders_page.py",
        "e2e/test_board_grid.py",
        "e2e/test_board_limit.py",
        "e2e/test_cli_instance.py",
        "e2e/test_former_addresses_in_the_browser.py",
        "e2e/test_interface_fonts.py",
        "e2e/test_keyboard_only.py",
        "e2e/test_language.py",
        "e2e/test_leaving_a_board.py",
        "e2e/test_links_without_mail_server.py",
        "e2e/test_login_throttle.py",
        "e2e/test_mcp_board_link.py",
        "e2e/test_password_reset_flow.py",
        "e2e/test_provider_sign_in_page.py",
        "e2e/test_realtime_heartbeat.py",
        "e2e/test_reset_keys_hint_page.py",
        "e2e/test_shared_libraries.py",
        "e2e/test_shell_parts.py",
        "e2e/test_tool_interface_version.py",
        "e2e/test_undo_redo.py",
        "e2e/test_upload_checks.py",
        "e2e/test_viewer_live.py",
    }),
    frozenset({  # 2
        "e2e/test_api_keys_ui.py",
        "e2e/test_arrange.py",
        "e2e/test_arrow_label_background.py",
        "e2e/test_label_wrap_editor.py",
        "e2e/test_copy_paste.py",
        "e2e/test_dev_server.py",
        "e2e/test_failed_requests.py",
        "e2e/test_guest_presence.py",
        "e2e/test_images.py",
        "e2e/test_import_sanitizing.py",
        "e2e/test_invitation_flow.py",
        "e2e/test_last_pointer_position.py",
        "e2e/test_load_errors.py",
        "e2e/test_mcp_live.py",
        "e2e/test_policy_messages.py",
        "e2e/test_presence.py",
        "e2e/test_select.py",
        "e2e/test_sign_in_return.py",
        "e2e/test_smoke.py",
        "e2e/test_svg_export_safety.py",
        "e2e/test_tool_switcher.py",
        "e2e/test_upload_after_the_session_ended.py",
        "e2e/test_viewer_read_only.py",
        "test_core_without_draw.py",
    }),
    frozenset({  # 3
        "e2e/test_brand.py",
        "e2e/test_canvas_view.py",
        "e2e/test_channel_attacks_editor.py",
        "e2e/test_channel_rejected.py",
        "e2e/test_concurrent_editing.py",
        "e2e/test_csp.py",
        "e2e/test_draw_elements.py",
        "e2e/test_export_png_svg.py",
        "e2e/test_format_limits.py",
        "e2e/test_grid.py",
        "e2e/test_import_export.py",
        "e2e/test_tab_bar.py",
        "e2e/test_mcp_png.py",
        "e2e/test_participant_list.py",
        "e2e/test_read_link.py",
        "e2e/test_readme_image.py",
        "e2e/test_reference_image.py",
        "e2e/test_responsive.py",
        "e2e/test_select_transform.py",
        "e2e/test_setup.py",
        "e2e/test_shortcuts.py",
        "e2e/test_styles.py",
        "e2e/test_theme.py",
        "e2e/test_undo_multiuser.py",
        "e2e/test_workspace_flow.py",
        "test_large_imports.py",
    }),
    frozenset({  # 4: mostly the browser tests of Projects
        "e2e/test_agent_pages.py",
        "e2e/test_offline_resync.py",
        "projects/test_access_browser.py",
        "projects/test_answers_browser.py",
        "projects/test_choices_browser.py",
        "projects/test_done_button_browser.py",
        "projects/test_fonts_browser.py",
        "projects/test_history_browser.py",
        "projects/test_layout_browser.py",
        "projects/test_messages_browser.py",
        "projects/test_reach_browser.py",
        "projects/test_reports_browser.py",
        "projects/test_responsive_browser.py",
        "projects/test_thread_browser.py",
    }),
    frozenset({  # 5: mostly the browser tests of Projects
        "e2e/test_suggestion_mode.py",
        "e2e/test_return_after_the_session_ended.py",
        "e2e/test_touch_input.py",
        "projects/test_access_cards_browser.py",
        "projects/test_board_view_browser.py",
        "projects/test_browser.py",
        "projects/test_closing_browser.py",
        "projects/test_contrast_browser.py",
        "projects/test_moving_browser.py",
        "projects/test_pickup_browser.py",
        "projects/test_planning_browser.py",
        "projects/test_project_pages_browser.py",
        "projects/test_quiet_hours_browser.py",
        "projects/test_stale_browser.py",
    }),
    frozenset({  # 6
        "e2e/test_layout.py",
        "e2e/test_oauth_consent_page.py",
        "e2e/test_sidebar.py",
        "e2e/test_search_field.py",
        "projects/test_readme_image_browser.py",
    }),
)

TESTS = Path(__file__).resolve().parent


def group_of_module(module: str, browser: bool) -> int:
    """The group (counted from 1) of a test module, given by its path relative to tests/, in the table of the browser
    tests or of the Python tests. A module in no group stops the run: its tests would run in no job."""
    name = "BROWSER_GROUPS" if browser else "PYTHON_GROUPS"
    for number, group in enumerate(BROWSER_GROUPS if browser else PYTHON_GROUPS, start=1):
        if module in group:
            return number
    raise pytest.UsageError(f"MP_TEST_GROUP: the test module {module} is in no group of {name} in tests/conftest.py; "
                            "add it to the group that is the shortest now")


def chosen_group(value: str, browser: bool | None) -> int:
    """The number in MP_TEST_GROUP, checked against the table of the tests collected: the browser tests (True) or
    the Python tests (False). If nothing was collected (None), it only has to be a group of one of the tables."""
    number = int(value) if value.isascii() and value.isdecimal() else 0
    if browser is None:
        name, size = "Python tests or the browser tests", max(len(PYTHON_GROUPS), len(BROWSER_GROUPS))
    else:
        name, size = ("browser tests", len(BROWSER_GROUPS)) if browser else ("Python tests", len(PYTHON_GROUPS))
    if not 1 <= number <= size:
        raise pytest.UsageError(f"MP_TEST_GROUP={value!r} is no group of the {name}: they have the groups 1 to {size}")
    return number


def split_by_group(value: str, items: list) -> tuple[list, list]:
    """The tests of group MP_TEST_GROUP=value and the others. The tests must be either browser tests or Python tests:
    the number of a group means something only in one of the two tables."""
    if any(item.get_closest_marker("proxy") for item in items):
        raise pytest.UsageError("MP_TEST_GROUP: the tests through nginx (marker proxy) are not divided into groups; "
                                "select the Python tests (-m 'not e2e and not proxy') or the browser tests (-m e2e)")
    browser = {item.get_closest_marker("e2e") is not None for item in items}
    if len(browser) > 1:
        raise pytest.UsageError("MP_TEST_GROUP divides the Python tests and the browser tests one at a time; select "
                                "one of them (-m 'not e2e and not proxy', or -m e2e)")
    number = chosen_group(value, browser.pop() if browser else None)
    selected, others = [], []
    for item in items:
        try:
            module = item.path.relative_to(TESTS).as_posix()
        except ValueError:
            module = str(item.path)
        in_group = group_of_module(module, item.get_closest_marker("e2e") is not None) == number
        (selected if in_group else others).append(item)
    return selected, others


def select_group(config, items) -> None:
    """With MP_TEST_GROUP set: keeps the tests of that group and reports the others as deselected. Runs after the
    selection by marker (-m) and keyword (-k), so it sees only the tests of the run.

    A mistake (a number out of range, a module in no group, tests of both kinds) stops the run with a usage error.
    In a worker of pytest-xdist the usage error would end the worker without its message reaching the terminal, so
    there it is reported as a failed collection instead: the terminal shows the message, and the run stops before the
    first test, as with an error in a test module."""
    value = os.environ.get("MP_TEST_GROUP", "")
    if not value:
        return
    try:
        selected, others = split_by_group(value, items)
    except pytest.UsageError as error:
        if not os.environ.get("PYTEST_XDIST_WORKER"):
            raise
        config.hook.pytest_collectreport(report=pytest.CollectReport("MP_TEST_GROUP", "failed", str(error), []))
        selected, others = [], items
    if others:
        config.hook.pytest_deselected(items=others)
        items[:] = selected


def pytest_configure(config) -> None:
    config.addinivalue_line("markers", "docs: checks of the documentation, without the development environment")


def pytest_terminal_summary(terminalreporter) -> None:
    """Lines a test records with `record_property("timing", ...)` (how long the parts of a load test took), in a
    section "timings" at the end of the run, for passed and failed tests alike: the output of a passed test is not
    shown, and these numbers should be visible in every run. With pytest-xdist the properties come with the report of
    the worker."""
    lines = [f"{report.nodeid}: {value}"
             for reports in terminalreporter.stats.values() for report in reports
             if getattr(report, "when", None) == "call"
             for name, value in getattr(report, "user_properties", ()) if name == "timing"]
    if lines:
        terminalreporter.section("timings")
        for line in lines:
            terminalreporter.write_line(line)


@pytest.hookimpl(wrapper=True)
def pytest_collection_modifyitems(config, items) -> Iterator[None]:
    # Before the other implementations of the hook: the markers "serial" and "docs", so that the selection by marker
    # (-m) sees them. After them: the group of MP_TEST_GROUP, among the tests that the selection by marker kept.
    for item in items:
        if item.path.name in SERIAL_MODULES:
            item.add_marker(pytest.mark.serial)
        if item.path.name in DOCS_MODULES and item.path.parent.name == "tests":
            item.add_marker(pytest.mark.docs)
    yield
    select_group(config, items)
    # The synchronous API of Playwright keeps its event loop registered as the running loop of the main thread from
    # the first test that starts it (fixture "playwright", which every browser test uses) to the end of the session,
    # and asyncio.run() refuses to start under a running loop. The tests without Playwright therefore run first,
    # each kind in its order, so that a run with both kinds (several sections, or a module with both) works. A
    # module with both kinds is split by that, and its module fixtures are set up once for each part.
    items.sort(key=lambda item: "playwright" in getattr(item, "fixturenames", ()))


@contextlib.contextmanager
def no_garbage_collection() -> Iterator[None]:
    """No automatic garbage collection of the test process in this block. For tests that check the longest of
    several short times: after the many tests before it in one process, a full collection takes up to half a second,
    and in the middle of a request it would count as a pause of the application."""
    enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if enabled:
            gc.enable()


@pytest.fixture(scope="session")
def app_url() -> str:
    return BASE_URL


# Template for test databases: once per test process (with pytest-xdist once per worker) one database is migrated
# with `manypens migrate` (every chain of migrations); every further test database is created as a copy of it
# (PostgreSQL: CREATE DATABASE ... TEMPLATE, SQLite: a copy of the file with the backup API of SQLite). That saves one
# Python process and all migrations per database. The copy has the same content (schema, version tables, data from
# migrations); the migrations do not use ALTER DATABASE settings.
# MP_TEST_DB_TEMPLATE=0 switches back to one migration per database (for comparison and for debugging).
USE_DB_TEMPLATE = os.environ.get("MP_TEST_DB_TEMPLATE", "1") != "0"
_template_name: str | None = None


def _db_url(name: str) -> str:
    """URL of the test database with this name."""
    if SQLITE:
        return f"sqlite:///{database_file(name)}"
    return make_url(DEV_DB_URL).set(database=name).render_as_string(hide_password=False)


def _db_name(url: str) -> str:
    database = make_url(url).database or ""
    return Path(database).name.removesuffix(".sqlite3") if SQLITE else database


def _admin_execute(*statements: str) -> None:
    """Runs statements on the development PostgreSQL outside a transaction (CREATE/DROP DATABASE)."""
    admin = make_engine(DEV_DB_URL, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            for statement in statements:
                conn.execute(text(statement))
    finally:
        admin.dispose()


def _migrate(url: str) -> None:
    """Migrates the database with every chain of migrations (the platform and every tool), as `manypens migrate`."""
    subprocess.run([sys.executable, "-m", "manypens", "migrate"], cwd=ROOT, check=True, capture_output=True,
                   env={**os.environ, "MP_DATABASE_URL": url})


def new_database_file(name: str) -> None:
    """Creates the file of an SQLite test database as ManyPens creates a database file: for its owner only (and its
    directory, if it is new). SQLite itself would create it with the umask of the process, readable by everyone,
    and `manypens migrate` and `manypens serve` warn about such a file on their standard error."""
    private.make_dir(DATABASE_FILES)
    private.make_file(database_file(name))


def create_named_database(name: str) -> None:
    """Creates an empty database (no tables) with this name."""
    if SQLITE:
        new_database_file(name)
        conn = sqlite3.connect(database_file(name))
        try:
            conn.execute("PRAGMA user_version = 0")  # writes the file header, so that the file exists
            conn.commit()
        finally:
            conn.close()
    else:
        _admin_execute(f'CREATE DATABASE "{name}"')


def drop_named_database(name: str) -> None:
    """Removes the database with this name, if it exists."""
    if SQLITE:
        drop_database_file(name)
    else:
        _admin_execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def database_names() -> list[str]:
    """Names of all databases: in the development PostgreSQL, or of the SQLite test database files."""
    if SQLITE:
        return database_files()
    admin = make_engine(DEV_DB_URL, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            return list(conn.scalars(text("SELECT datname FROM pg_database")).all())
    finally:
        admin.dispose()


def _template() -> str:
    """Name of the migrated template of this test process; creates it on the first call."""
    global _template_name
    if _template_name is None:
        name = database_name("tmpl", secrets.token_hex(4))
        create_named_database(name)
        try:
            _migrate(_db_url(name))
            if not SQLITE:
                # No more connections to the template: otherwise CREATE DATABASE ... TEMPLATE fails ("being accessed")
                _admin_execute(f'ALTER DATABASE "{name}" WITH ALLOW_CONNECTIONS false')
        except BaseException:
            drop_named_database(name)
            raise
        _template_name = name
    return _template_name


def _copy_sqlite(source: str, target: str) -> None:
    """Copies an SQLite database file with the backup API (consistent, includes what is still in the WAL file)."""
    new_database_file(target)
    src = sqlite3.connect(database_file(source))
    dst = sqlite3.connect(database_file(target))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


@pytest.hookimpl(tryfirst=True)
def pytest_sessionstart(session) -> None:
    """At the start of a run (not in every pytest-xdist worker): removes what interrupted runs left behind, that is
    test databases and test instances whose test process no longer runs on this host (tests/leftovers.py)."""
    if os.environ.get("PYTEST_XDIST_WORKER"):
        return
    try:
        servers = remove_stale_instances()
        # SQLite files are removed in every run: they need no database server.
        dbs = remove_stale_databases(drop_database_file, database_files())
        if not SQLITE:
            names = [n for n in database_names() if n.startswith(("mp_test_", "mp_tmpl_"))]
            dbs += remove_stale_databases(drop_named_database, names)
    except Exception as exc:  # do not abort without a database (e.g. pure script tests); the tests show the error
        print(f"Leftovers of interrupted runs not checked: {exc}")
        return
    if servers or dbs:
        print(f"Leftovers of interrupted runs removed: {len(dbs)} test databases, {len(servers)} test instances")


@pytest.fixture(scope="session", autouse=True)
def _drop_db_template() -> Iterator[None]:
    """Removes the template at the end of the test process if one was created."""
    yield
    global _template_name
    if _template_name is not None:
        drop_named_database(_template_name)
        _template_name = None


def create_database() -> str:
    """Creates an empty, migrated test database (MP_TEST_DATABASE) and returns its URL."""
    name = database_name("test", secrets.token_hex(4))
    if USE_DB_TEMPLATE:
        template = _template()
        if SQLITE:
            _copy_sqlite(template, name)
        else:
            _admin_execute(f'CREATE DATABASE "{name}" TEMPLATE "{template}"')
        return _db_url(name)
    create_named_database(name)
    url = _db_url(name)
    _migrate(url)
    return url


def drop_database(url: str) -> None:
    drop_named_database(_db_name(url))


@pytest.fixture(scope="session")
def test_db_url() -> Iterator[str]:
    url = create_database()
    yield url
    drop_database(url)


@pytest.fixture
def clean_db(test_db_url: str) -> str:
    """Empties all tables of the test database before the test, except the version tables of the migrations (one per
    chain: alembic_version, <tool>_alembic_version). Like TRUNCATE on PostgreSQL, the counters of the keys that count
    up (sequences, sqlite_sequence) keep their values."""
    if SQLITE:
        conn = sqlite3.connect(database_file(_db_name(test_db_url)), timeout=30, isolation_level=None)
        try:
            conn.execute("PRAGMA foreign_keys = OFF")  # every table is emptied, the order does not matter
            tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' "
                                                 "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '%alembic_version'")]
            # A full-text table (FTS5, the search) and the tables it keeps for itself are emptied by the triggers of
            # the table whose content it indexes, not directly: that would break its format.
            virtual = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' "
                                                  "AND sql LIKE 'CREATE VIRTUAL TABLE%'")]
            tables = [t for t in tables if not any(t == v or t.startswith(f"{v}_") for v in virtual)]
            conn.execute("BEGIN IMMEDIATE")
            for table in tables:
                conn.execute(f'DELETE FROM "{table}"')
            conn.execute("COMMIT")
        finally:
            conn.close()
        return test_db_url
    engine = make_engine(test_db_url)
    with engine.begin() as conn:
        tables = conn.scalars(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
                                   "AND tablename NOT LIKE '%alembic_version'")).all()
        if tables:
            conn.execute(text("TRUNCATE " + ", ".join(f'"{t}"' for t in tables) + " CASCADE"))
    engine.dispose()
    return test_db_url


@dataclass
class Instance:
    url: str
    database_url: str
    setup_key: str | None
    log: Path


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start_app(db_url: str, log: Path, env: dict[str, str] | None = None) -> tuple[subprocess.Popen, str]:
    """Starts the application on a free port and waits until it answers; `env` holds further environment variables
    of the application (for example MP_SMTP_HOST="" for an instance without a mail server).

    With parallel test processes (pytest-xdist) another process can get the same port between _free_port() and the
    start. Then our uvicorn fails on the port, and the other instance answers /api/health. So the instance only
    counts as started when our process runs and uvicorn has bound the port according to its own log
    ("Uvicorn running on ..."); otherwise there is a new attempt with another port."""
    for _attempt in range(3):
        port = _free_port()
        url = f"http://127.0.0.1:{port}"
        app_env = {**os.environ, **(env or {}), "MP_DATABASE_URL": db_url, "MP_BASE_URL": url}
        with log.open("w") as out:
            # --no-proxy-headers as under `manypens serve`: only the application reads forwarding headers
            proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "manypens.main:app", "--host", "127.0.0.1",
                                     "--port", str(port), "--no-proxy-headers"], cwd=ROOT, env=app_env, stdout=out,
                                    stderr=subprocess.STDOUT)
        register_instance(proc.pid)
        deadline = time.monotonic() + 30  # under load (parallel workers) the start takes longer than 10 s
        while time.monotonic() < deadline and proc.poll() is None:
            if f"Uvicorn running on {url}" in log.read_text(errors="replace"):
                try:
                    if httpx.get(f"{url}/api/health", timeout=1).status_code == 200:
                        return proc, url
                except httpx.HTTPError:
                    pass
            time.sleep(0.1)
        if proc.poll() is None:  # runs but does not answer: carry on, the test shows the error
            return proc, url
        proc.wait()  # the port was taken: next attempt
        unregister_instance(proc.pid)
    raise RuntimeError(f"The application does not start, log:\n{log.read_text(errors='replace')[-2000:]}")


def _instance(tmp_path: Path, env: dict[str, str] | None = None) -> Iterator[Instance]:
    db_url = create_database()
    log = tmp_path / "app.log"
    proc = None
    try:
        proc, url = _start_app(db_url, log, env)
        match = re.search(r"Setup key[^:]*: (\S+)", log.read_text())
        yield Instance(url=url, database_url=db_url, setup_key=match.group(1) if match else None, log=log)
    finally:
        if proc is not None:
            proc.terminate()
            proc.wait(timeout=10)
            unregister_instance(proc.pid)
        drop_database(db_url)


@pytest.fixture
def fresh_instance(tmp_path: Path) -> Iterator[Instance]:
    """Freshly started instance: its own empty database, its own process, the setup key taken from the log. It sends
    mail to the test mailbox (MP_SMTP_* of scripts/dev-env.sh)."""
    yield from _instance(tmp_path)


@pytest.fixture
def instance_without_mail(tmp_path: Path) -> Iterator[Instance]:
    """Like fresh_instance, but without an SMTP server (empty MP_SMTP_HOST): no mail is sent, the links of
    invitations and password resets go to the log of the instance."""
    yield from _instance(tmp_path, {"MP_SMTP_HOST": ""})


# The command `manypens` of the package in this environment (console script next to the Python interpreter).
MANYPENS_COMMAND = Path(sys.executable).with_name("manypens")


def cli_environment(home: Path) -> dict:
    """Environment for the command `manypens`: without the MP_* settings of the development environment and with a
    home directory of its own, so that the default data directory is never the real one."""
    home.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("MP_") and k not in ("XDG_DATA_HOME", "LOCALAPPDATA")}
    return {**env, "HOME": str(home)}


def platform_data_dir(home: Path) -> Path:
    """The default data directory the application has to choose on this system for the home directory `home`, as
    the documentation of the installation names it. Written out here and not asked from the application: the tests
    that expect it check what the application chooses."""
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "manypens"
    return home / ".local" / "share" / "manypens"


def children_from_ps(pid: int) -> dict[int, str]:
    """The child processes of a process with their command lines, read with ps: the way of the tests on macOS, which
    has no /proc."""
    listing = subprocess.run(["ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True, check=True,
                             timeout=30).stdout
    found = {}
    for line in listing.splitlines():
        child, parent, *command = line.split(None, 2)
        if int(parent) == pid:
            found[int(child)] = command[0] if command else ""
    return found


def start_serve(args: list[str], env: dict, log: Path, port: int) -> tuple[subprocess.Popen, str]:
    """Starts `manypens serve ARGS` and waits until it answers on 127.0.0.1:port or has ended; stop it with
    stop_serve. ARGS have to make it listen on that port (--port, MP_PORT, or manypens.toml)."""
    url = f"http://127.0.0.1:{port}"
    with log.open("w") as out:
        proc = subprocess.Popen([str(MANYPENS_COMMAND), "serve", *args], cwd=log.parent, env=env, stdout=out,
                                stderr=subprocess.STDOUT)
    register_instance(proc.pid)
    deadline = time.monotonic() + 30  # like _start_app
    while time.monotonic() < deadline and proc.poll() is None:
        if "Uvicorn running on" in log.read_text(errors="replace"):
            try:
                if httpx.get(f"{url}/api/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
        time.sleep(0.1)
    return proc, url


def stop_serve(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        proc.wait(timeout=10)
    unregister_instance(proc.pid)


MAILPIT_URL = os.environ.get("MP_MAILPIT_URL", "http://127.0.0.1:8025")


def wait_for_mail(to: str, timeout: float = 30.0) -> str:
    """Waits for the newest mail to `to` in the test mailbox (Mailpit) and returns its text."""
    return wait_for_message(to, timeout)["Text"]


def wait_for_message(to: str, timeout: float = 30.0) -> dict:
    """Waits for the newest mail to `to` in the test mailbox (Mailpit) and returns it as Mailpit describes it
    (among others "Subject" and "Text").

    30 s, because sending takes longer under load (browser tests in two browsers in parallel). If Mailpit itself
    does not answer within 5 s (shared mailbox with many mails, full run under full load), the function asks again
    within the same deadline instead of failing the test."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            r = httpx.get(f"{MAILPIT_URL}/api/v1/search", params={"query": f'to:"{to}"', "limit": 1}, timeout=5)
            r.raise_for_status()
            messages = r.json()["messages"]
            if messages:
                return httpx.get(f"{MAILPIT_URL}/api/v1/message/{messages[0]['ID']}", timeout=5).json()
        except httpx.TimeoutException:
            pass
        time.sleep(0.2)
    raise AssertionError(f"no mail to {to} in the test mailbox")


def wait_for_mail_matching(to: str, pattern: str, timeout: float = 30.0) -> re.Match:
    """Waits until the newest mail to `to` in the test mailbox matches `pattern` and returns the match. For a mail
    that follows an earlier one to the same address (a reset mail after the invitation mail): until it has arrived,
    the newest mail is the earlier one."""
    deadline = time.monotonic() + timeout
    while True:
        text = wait_for_mail(to, max(deadline - time.monotonic(), 0.1))
        match = re.search(pattern, text)
        if match:
            return match
        if time.monotonic() >= deadline:
            raise AssertionError(f"no mail to {to} matching {pattern!r} in the test mailbox, newest:\n{text}")
        time.sleep(0.2)


def invitation_token(mail_text: str) -> str:
    match = re.search(r"/register#token=([A-Za-z0-9_-]+)", mail_text)
    assert match, mail_text
    return match.group(1)


def at_the_same_time(calls: list) -> list:
    """Run the calls (functions without arguments, such as requests of TestClients made before) in one thread each,
    released together through a barrier, so that they really run at the same time. Their results in the order of the
    calls; an exception in one of them is raised here, not lost with its thread.

    For requests of TestClients the clients are made before and not entered (no `with`): each request then runs on its
    own, and the lifespan of the application is the one already running. Entering them in the threads would start a
    lifespan of the same application per thread at the same time, which the server never does (it runs one) and which
    the startup of the application does not allow (manypens.core.mcp_server.running)."""
    barrier = threading.Barrier(len(calls))
    results: list = [None] * len(calls)
    errors: list[BaseException] = []

    def run(i: int) -> None:
        try:
            barrier.wait(timeout=60)
            results[i] = calls[i]()
        except BaseException as exc:  # noqa: BLE001  (raised below, in the thread of the test)
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(calls))]
    for th in threads:
        th.start()
    for th in threads:
        th.join(120)
    assert not [th for th in threads if th.is_alive()], "a call did not end within 120 s"
    if errors:
        raise errors[0]
    return results


def unique_email(name: str) -> str:
    """Unique address per test run, so that older mails in the test mailbox do not interfere."""
    return f"{name}+{secrets.token_hex(4)}@example.test"


ADMIN_PASSWORD = "a-really-long-password"

# The page "Forgot your password?" before and after sending, word for word: the same with and without a mail server,
# so that it does not tell whether one is configured.
FORGOT_INTRO = ("Enter the email address of your account. If this server has mail set up, you will receive a link to "
                "set a new password. Otherwise, ask your administrator for a reset link.")
FORGOT_SENT = ("If there is an account for this address and this server has mail set up, an email with a link is on "
               "its way. The link is valid for 1 hour and can be used once. Otherwise, ask your administrator for a "
               "reset link.")
# The page of an invalid, expired, or used reset link: likewise the same with and without a mail server.
RESET_INVALID = ("This link is invalid, has expired or has already been used. Request a new one, or ask your "
                 "administrator for a reset link.")


def browser_setup_admin(page, instance: "Instance", email: str = "admin@example.test") -> None:
    """Creates the admin account of a fresh instance in the browser; afterwards the page is signed in and shows the
    administration area."""
    page.goto(f"{instance.url}/setup")
    page.locator("#setupKey").fill(instance.setup_key)
    page.locator("#email").fill(email)
    page.locator("#name").fill("Ada Admin")
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()
    page.get_by_test_id("admin-area").wait_for()


def api_client(url: str) -> httpx.Client:
    """httpx client that sends the CSRF token of the session with every changing request."""
    client = httpx.Client(base_url=url, timeout=10)

    def add_csrf(request: httpx.Request) -> None:
        if request.method != "GET" and request.url.path != "/api/session":
            request.headers["X-CSRF-Token"] = client.get("/api/session").json()["csrfToken"]
            # The cookies of the request were taken when it was built. Without a session (after signing out) the
            # token is checked against the CSRF cookie, which the answer above has just set: take them again.
            request.headers.pop("Cookie", None)
            client.cookies.set_cookie_header(request)

    client.get("/api/session")  # sets the CSRF cookie before the first changing request is built
    client.event_hooks["request"] = [add_csrf]
    return client


def api_create_accounts(instance: "Instance", names: list[str], password: str = ADMIN_PASSWORD) -> dict[str, str]:
    """Sets up the instance (if still open) and creates one account per name through invitation and registration.
    Returns name -> email.

    The accounts get the default language of the application (English); api_set_language switches one."""
    emails = {}
    admin = api_client(instance.url)
    try:
        if admin.get("/api/session").json()["setupRequired"]:
            r = admin.post("/api/setup", json={"setupKey": instance.setup_key, "email": "admin@example.test",
                                               "name": "Ada Admin", "password": ADMIN_PASSWORD})
        else:
            r = admin.post("/api/auth/login", json={"email": "admin@example.test", "password": ADMIN_PASSWORD})
        r.raise_for_status()
        for name in names:
            email = unique_email(name.lower())
            admin.post("/api/admin/invitations", json={"email": email}).raise_for_status()
            token = invitation_token(wait_for_mail(email))
            guest = api_client(instance.url)
            try:
                guest.post("/api/auth/register", json={"token": token, "name": name, "password": password}
                           ).raise_for_status()
            finally:
                guest.close()
            emails[name] = email
    finally:
        admin.close()
    return emails


def api_create_workspace(url: str, name: str, owner: str, members: dict[str, str] | None = None) -> str:
    """Creates the workspace `name` with the account `owner` (email) as its owner and `members` (email -> role) in
    it, and returns its ID: the state after the owner has created the workspace and added the members.

    An owner may add only accounts that already share a workspace with them, an administrator any account
    (manypens.core.workspaces.addable_account). So the administrator of api_create_accounts creates the workspace,
    adds the owner and the members, and leaves it again."""
    admin = api_client(url)
    try:
        admin.post("/api/auth/login", json={"email": "admin@example.test", "password": ADMIN_PASSWORD}
                   ).raise_for_status()
        r = admin.post("/api/workspaces", json={"name": name})
        r.raise_for_status()
        ws = r.json()["id"]
        for email, role in {owner: "owner", **(members or {})}.items():
            admin.post(f"/api/workspaces/{ws}/members", json={"email": email, "role": role}).raise_for_status()
        me = admin.get("/api/session").json()["account"]["id"]
        admin.delete(f"/api/workspaces/{ws}/members/{me}").raise_for_status()
    finally:
        admin.close()
    return ws


def api_set_language(url: str, email: str, language: str, password: str = ADMIN_PASSWORD) -> None:
    """Sets the interface language of an account, as the account does itself in its settings. New accounts are
    English; a test that needs the interface or a mail in another language switches its account with this. A page
    that is already open shows the new language after it is loaded again."""
    client = api_client(url)
    try:
        client.post("/api/auth/login", json={"email": email, "password": password}).raise_for_status()
        r = client.patch("/api/account", json={"language": language})
        r.raise_for_status()
        assert r.json()["language"] == language, r.text
    finally:
        client.close()


def interface_texts(language: str) -> dict[str, str]:
    """The interface texts of a language from web/src/locales (the shell) and web/draw/locales (Draw) (key -> text).
    For tests that expect a text of a language other than English: they look it up here instead of repeating it."""
    source = "".join((ROOT / "web" / part / "locales" / f"{language}.ts").read_text(encoding="utf-8")
                     for part in ("src", "draw"))
    texts = dict(re.findall(r'"([\w.]+)":\s*"((?:[^"\\]|\\.)*)"', source))
    assert len(texts) > 300, f"too few interface texts found for {language}"
    return texts


def browser_login(page, url: str, email: str, password: str = ADMIN_PASSWORD) -> None:
    page.goto(f"{url}/login")
    page.locator("#email").fill(email)
    page.locator("#password").fill(password)
    page.locator("button[type=submit]").click()
    page.get_by_test_id("home").wait_for()
