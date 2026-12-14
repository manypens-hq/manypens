"""Failed requests while a page loads: a message instead of an unhandled error.

When going from the start page into a board, Firefox now and then reported the page error "NetworkError when
attempting to fetch resource." (5 of 12 runs). Cause: the start page loaded the workspaces without error handling.
Leaving the page before the answer was there aborted the request; Firefox then still rejects it on the page being
left, and the error stayed unhandled (Chromium clears the page before that). The same gap made the page "load"
forever on a real network error. The same applied to loading the session and to the administration area.
"""

import errno
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from editor_helpers import create_board, eventually
from playwright.sync_api import Browser, expect

from conftest import ADMIN_PASSWORD, browser_login

pytestmark = pytest.mark.e2e


def watch(page) -> list[str]:
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(f"{page.url}: {e}"))
    return errors


def test_start_page_shows_an_error_when_the_workspaces_do_not_load(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = browser.new_context().new_page()
    errors = watch(page)
    browser_login(page, setup.url, setup.emails["Anna"])
    page.route("**/api/workspaces", lambda route: route.abort())
    page.goto(f"{setup.url}/")
    expect(page.get_by_role("alert")).to_have_text("Something went wrong. Please try again.")
    expect(page.get_by_test_id("workspace-list")).to_have_count(0)
    assert errors == []
    page.context.close()


def test_leaving_the_start_page_while_it_loads_is_not_a_page_error(browser: Browser, fresh_instance):
    """The request of the start page is still open, then the board is opened (Firefox aborts the request)."""
    setup = create_board(fresh_instance, ("Anna",))
    page = browser.new_context().new_page()
    errors = watch(page)
    browser_login(page, setup.url, setup.emails["Anna"])
    held = []
    page.route("**/api/workspaces", lambda route: held.append(route))  # never answered until the page is gone
    page.goto(f"{setup.url}/")
    eventually(lambda: held, bool, timeout=5.0, page=page)  # the route of the request runs a moment after it
    page.goto(f"{setup.url}/draw/b/{setup.board_id}")
    # An error of the start page that is left would come while it is left, before the board loads
    page.wait_for_selector("[data-testid=board-sync][data-synced=true]")
    assert errors == []
    page.context.close()


def test_app_shows_an_error_when_the_session_does_not_load(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = browser.new_context().new_page()
    errors = watch(page)
    page.route("**/api/session", lambda route: route.abort())
    page.goto(f"{setup.url}/")
    expect(page.get_by_role("alert")).to_contain_text("Something went wrong")
    assert errors == []
    page.context.close()


def test_admin_lists_show_an_error_when_they_do_not_load(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = browser.new_context().new_page()
    errors = watch(page)
    page.goto(f"{setup.url}/login")
    page.locator("#email").fill("admin@example.test")
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()
    page.get_by_test_id("admin-area").wait_for()
    for path in ("**/api/admin/accounts", "**/api/admin/workspaces", "**/api/admin/invitations"):
        page.route(path, lambda route: route.abort())
    page.reload()
    page.get_by_test_id("admin-area").wait_for()
    expect(page.get_by_role("alert")).to_have_count(3)
    assert errors == []
    page.context.close()


# A successful answer whose body does not arrive in full. The page used to take it for empty data and failed while
# rendering (blank page, page error). Firefox produced the case on its own: a request aborted by leaving the page
# after its headers had arrived failed while reading the body, still on the page being left.

CUT_OFF_JSON = '{"workspaces": ['


def cut_off(route) -> None:
    route.fulfill(status=200, content_type="application/json", body=CUT_OFF_JSON)


@contextmanager
def answer_without_end() -> Iterator[str]:
    """Address of a server that sends the headers and the first part of a JSON answer and then nothing more."""
    head = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 4096\r\n\r\n"
    connections: list[socket.socket] = []
    answering: list[threading.Thread] = []
    listener = socket.create_server(("127.0.0.1", 0))

    def answer(connection: socket.socket) -> None:
        try:
            if connection.recv(65536):
                connection.sendall(head + CUT_OFF_JSON.encode())
        except OSError:  # the browser dropped the connection
            pass

    def accept() -> None:
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:  # listener shut down: the test is over
                return
            # One thread per connection: a connection the browser opens ahead without sending anything must not
            # hold up the one that carries the request.
            connections.append(connection)
            answering.append(threading.Thread(target=answer, args=(connection,), daemon=True))
            answering[-1].start()

    accepting = threading.Thread(target=accept, daemon=True)
    accepting.start()
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        # shutdown() wakes the blocked accept() and recv(); on Linux, close() alone leaves the threads and the port
        # behind. macOS refuses shutdown() on a listening socket (ENOTCONN, "not connected"); there close() wakes the
        # blocked accept().
        try:
            listener.shutdown(socket.SHUT_RDWR)
        except OSError as exc:
            if exc.errno != errno.ENOTCONN:
                raise
        listener.close()
        accepting.join(timeout=5)
        for connection in connections:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:  # already closed by the browser
                pass
            connection.close()
        for thread in answering:
            thread.join(timeout=5)
        # A thread that is still there would keep its socket and answer in a later test.
        left = [thread for thread in (accepting, *answering) if thread.is_alive()]
        if left:
            raise AssertionError(f"{len(left)} thread(s) of the server without an end did not end")


def test_start_page_shows_an_error_when_the_answer_is_cut_off(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = browser.new_context().new_page()
    errors = watch(page)
    browser_login(page, setup.url, setup.emails["Anna"])
    page.route("**/api/workspaces", cut_off)
    page.goto(f"{setup.url}/")
    expect(page.get_by_role("alert")).to_be_visible()
    expect(page.get_by_role("heading", level=1)).to_be_visible()
    expect(page.get_by_test_id("create-workspace-open")).to_be_visible()
    expect(page.get_by_test_id("workspace-list")).to_have_count(0)
    assert errors == []
    page.context.close()


def test_admin_lists_show_an_error_when_their_answers_are_cut_off(browser: Browser, fresh_instance):
    setup = create_board(fresh_instance, ("Anna",))
    page = browser.new_context().new_page()
    errors = watch(page)
    page.goto(f"{setup.url}/login")
    page.locator("#email").fill("admin@example.test")
    page.locator("#password").fill(ADMIN_PASSWORD)
    page.locator("button[type=submit]").click()
    page.get_by_test_id("admin-area").wait_for()
    for path in ("**/api/admin/accounts", "**/api/admin/workspaces", "**/api/admin/invitations"):
        page.route(path, cut_off)
    page.goto(f"{setup.url}/admin")
    page.get_by_test_id("admin-area").wait_for()
    expect(page.get_by_role("alert")).to_have_count(3)
    expect(page.get_by_test_id("invite-open")).to_be_visible()
    assert errors == []
    page.context.close()


def test_leaving_the_start_page_while_the_answer_arrives_is_not_a_page_error(browser: Browser, fresh_instance):
    """The headers of the answer are there, the body is not: leaving the page aborts the request while it is read."""
    setup = create_board(fresh_instance, ("Anna",))
    page = browser.new_context().new_page()
    errors = watch(page)
    browser_login(page, setup.url, setup.emails["Anna"])
    with answer_without_end() as address:
        page.route("**/api/workspaces", lambda route: route.continue_(url=f"{address}/api/workspaces"))
        with page.expect_response("**/api/workspaces") as answer:
            page.goto(f"{setup.url}/")
        assert answer.value.status == 200
        page.goto(f"{setup.url}/draw/b/{setup.board_id}")
        # An error of the start page that is left would come while it is left, before the board loads
        page.wait_for_selector("[data-testid=board-sync][data-synced=true]")
    assert errors == []
    page.context.close()
