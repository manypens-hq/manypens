"""The pages of the whiteboard moved under its path (/draw); every former address of them leads
there with a permanent redirect, on the level of HTTP.

- Each former address of a page of the whiteboard (FORMER: a board, a workspace, a read link, with
  and without a trailing slash, with and without an id) answers 301 with the new address in
  `Location`, exactly: the path below the former one and the query as they were sent. The fragment
  of a read link (its token) never reaches the server; the browser keeps it across the redirect
  (tests/e2e/test_former_addresses_in_the_browser.py).
- The pages of the shell keep their addresses (no redirect), the pages of a workspace below /w among
  them; so do the API, the realtime channels, and the MCP server.
"""

from __future__ import annotations

import httpx
import pytest

from manypens.core.headers import CSP
from manypens.draw import pages

ID = "0b6c3f6e-8a51-4c1e-9d43-2f0f5f1e8a11"
# Every former address of a page of the whiteboard -> its new address (web/draw/App.tsx; before:
# resolveRoute in web/src/App.tsx). The start page "/" is not among them: it stays a page of the
# shell, which leads to the first tool (web/src/routes.test.ts and the test in the browser).
FORMER = [
    (f"/b/{ID}", f"/draw/b/{ID}"),  # a board
    (f"/w/{ID}", f"/draw/w/{ID}"),  # a workspace
    ("/r", "/draw/r"),  # a read link (/r#<token>)
    (f"/b/{ID}/", f"/draw/b/{ID}/"),
    (f"/w/{ID}/", f"/draw/w/{ID}/"),
    ("/r/", "/draw/r/"),
    ("/b", "/draw/b"),
    ("/w", "/draw/w"),
    ("/b/not-a-board", "/draw/b/not-a-board"),
    ("/w/a%20b/c", "/draw/w/a%20b/c"),
    # as sent: an encoded "?" stays part of the path, an encoded "/" stays one part
    ("/b/a%3Fb", "/draw/b/a%3Fb"),
    ("/w/a%2Fb", "/draw/w/a%2Fb"),
    ("/r/%23x", "/draw/r/%23x"),
]
QUERY = "view=1&name=a%2Fb&empty="
SHELL_PAGES = ["/", "/login", "/setup", "/register", "/forgot", "/reset", "/admin", "/settings"]
# The pages of a workspace in the shell (web/src/workspace.tsx), with and without a trailing slash
WORKSPACE_PAGES = [
    f"/w/{ID}/{page}{end}"
    for page in ("members", "keys", "log", f"members/{ID}")
    for end in ("", "/")
]


def test_the_table_covers_every_former_first_part():
    assert {former.split("/")[1] for former, _ in FORMER} == {p[1:] for p in pages.FORMER}


@pytest.mark.parametrize(("former", "new"), FORMER)
@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_a_former_address_leads_to_the_new_one_permanently(app_url, former, new, method):
    with httpx.Client(base_url=app_url, follow_redirects=False, timeout=10) as client:
        r = client.request(method, former)
        assert r.status_code == 301, (former, r.status_code, r.text[:200])
        assert r.headers["location"] == new
        r = client.request(method, f"{former}?{QUERY}")
        assert r.status_code == 301, former
        assert r.headers["location"] == f"{new}?{QUERY}"
        # The security headers apply to the redirect as well
        assert r.headers["content-security-policy"] == CSP
        assert r.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize(("former", "new"), FORMER[:3])
def test_the_new_address_is_a_page_of_the_web_client(app_url, former, new):
    r = httpx.get(f"{app_url}{former}?{QUERY}", follow_redirects=True, timeout=10)
    assert r.status_code == 200
    assert "<title>ManyPens</title>" in r.text
    assert [h.status_code for h in r.history] == [301]
    assert str(r.url) == f"{app_url}{new}?{QUERY}"


@pytest.mark.parametrize("path", SHELL_PAGES)
def test_the_pages_of_the_shell_keep_their_addresses(app_url, path):
    r = httpx.get(f"{app_url}{path}?x=1", follow_redirects=False, timeout=10)
    assert r.status_code == 200, (path, r.status_code)
    assert "<title>ManyPens</title>" in r.text


@pytest.mark.parametrize("path", WORKSPACE_PAGES)
@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_the_pages_of_a_workspace_are_pages_of_the_shell(app_url, method, path):
    r = httpx.request(method, f"{app_url}{path}?x=1", follow_redirects=False, timeout=10)
    assert r.status_code == 200, (path, r.status_code)
    assert "location" not in r.headers
    if method == "GET":
        assert "<title>ManyPens</title>" in r.text


@pytest.mark.parametrize(
    "path",
    [
        f"/w/{ID}/boards",
        f"/w/{ID}/members/x",
        "/w/not-a-uuid/members",
        f"/w/{ID.upper()}x/keys",
        f"/w/{ID}/keys/{ID}",
        f"/w/{ID}/members/{ID}/x",
    ],
)
def test_other_addresses_below_a_workspace_still_lead_to_the_whiteboard(app_url, path):
    r = httpx.get(f"{app_url}{path}", follow_redirects=False, timeout=10)
    assert r.status_code == 301, (path, r.status_code)
    assert r.headers["location"] == f"/draw{path}"


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("GET", f"/api/boards/{ID}", 401),
        ("GET", f"/api/workspaces/{ID}", 401),
        ("POST", "/api/read-links/open", 403),  # no CSRF token
        ("GET", "/api/b/x", 404),
        ("GET", "/api/health", 200),
        # without an upgrade to a WebSocket the realtime path answers 426, not with a page
        ("GET", f"/ws/boards/{ID}", 426),
        ("GET", "/mcp", 401),
        ("GET", "/bx", 200),  # a page of the web client, not a former address
        ("GET", f"/draw/b/{ID}", 200),
        ("GET", "/draw/r", 200),
    ],
)
def test_the_api_the_realtime_channels_and_mcp_keep_their_addresses(app_url, method, path, status):
    r = httpx.request(method, f"{app_url}{path}", follow_redirects=False, timeout=10)
    assert r.status_code == status, (method, path, r.status_code, r.text[:200])
    assert "location" not in r.headers
