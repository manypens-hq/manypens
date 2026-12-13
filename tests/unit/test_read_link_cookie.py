"""The cookie of read links: one cookie per browser, holding the links it opened last (readlinks.COOKIE_LINKS, one
per board), however many links a guest opens. The links that dropped out lose access; those kept stay readable.

The application runs in the test process (TestClient)."""

import uuid

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from test_forwarded_headers import cookie_value, make_app, owner_with_board, read_link, set_cookies  # noqa: F401

from manypens.draw import readlinks


def csrf(client: TestClient) -> dict:
    return {"X-CSRF-Token": client.get("/api/session").json()["csrfToken"]}


def new_board(anna: TestClient, workspace: str, name: str) -> str:
    return anna.post(
        f"/api/workspaces/{workspace}/boards", json={"name": name}, headers=csrf(anna)
    ).json()["id"]


def open_link(guest: TestClient, token: str):
    r = guest.post("/api/read-links/open", json={"token": token}, headers=csrf(guest))
    assert r.status_code == 200, r.text
    return r


def readable(guest: TestClient, board: str) -> bool:
    status = guest.get(f"/api/boards/{board}/export").status_code
    assert status in (200, 401), status
    return status == 200


@pytest.fixture
def owner(make_app):  # noqa: F811
    app = make_app()
    anna, board = owner_with_board(app)
    workspace = anna.get(f"/api/boards/{board}").json()["workspaceId"]
    yield app, anna, workspace
    anna.__exit__(None, None, None)


def test_many_opened_links_share_one_small_cookie(owner):
    app, anna, workspace = owner
    count = readlinks.COOKIE_LINKS + 10
    boards = [new_board(anna, workspace, f"Board {n}") for n in range(count)]
    tokens = [read_link(anna, board)["token"] for board in boards]
    with TestClient(app) as guest:
        for token in tokens:
            cookies = set_cookies(open_link(guest, token))
            assert [n for n in cookies if n.startswith("mp_read")] == ["mp_read"], cookies
        names = [c.name for c in guest.cookies.jar if c.name.startswith("mp_read")]
        assert names == ["mp_read"]
        value = guest.cookies["mp_read"]
        assert value.split(".") == tokens[::-1][: readlinks.COOKIE_LINKS]
        assert len(value) < 1024
        # The links opened last are readable, those opened before them no longer
        assert [readable(guest, board) for board in boards] == [False] * 10 + [
            True
        ] * readlinks.COOKIE_LINKS


def test_one_token_per_board_and_opening_again_moves_it_to_the_front(owner):
    app, anna, workspace = owner
    first, second = new_board(anna, workspace, "First"), new_board(anna, workspace, "Second")
    a, b = read_link(anna, first)["token"], read_link(anna, second)["token"]
    other_of_first = read_link(anna, first)["token"]
    with TestClient(app) as guest:
        open_link(guest, a)
        open_link(guest, b)
        open_link(guest, a)
        assert guest.cookies["mp_read"].split(".") == [a, b]
        open_link(guest, other_of_first)  # another link of the same board replaces the first one
        assert guest.cookies["mp_read"].split(".") == [other_of_first, b]
        assert readable(guest, first) and readable(guest, second)


def test_revoked_links_are_dropped_from_the_cookie(owner):
    app, anna, workspace = owner
    first, second = new_board(anna, workspace, "First"), new_board(anna, workspace, "Second")
    revoked, kept = read_link(anna, first), read_link(anna, second)["token"]
    with TestClient(app) as guest:
        open_link(guest, revoked["token"])
        assert (
            anna.delete(
                f"/api/boards/{first}/read-links/{revoked['id']}", headers=csrf(anna)
            ).status_code
            == 200
        )
        assert not readable(guest, first)
        open_link(guest, kept)
        assert guest.cookies["mp_read"].split(".") == [kept]


def test_the_cookie_per_board_of_earlier_versions_still_counts_and_is_replaced(owner):
    """A view opened before the update keeps its access; the next link opened moves the token into the one cookie
    and deletes the cookie per board."""
    app, anna, workspace = owner
    first, second = new_board(anna, workspace, "First"), new_board(anna, workspace, "Second")
    a, b = read_link(anna, first)["token"], read_link(anna, second)["token"]
    former = readlinks.former_cookie_name(False, uuid.UUID(first))
    with TestClient(app) as guest:
        guest.cookies.set(former, a)
        assert readable(guest, first) and not readable(guest, second)
        cookies = set_cookies(open_link(guest, b))
        assert cookie_value(cookies[former]) in ("", '""') and "Max-Age=0" in cookies[former], (
            cookies
        )
        assert cookie_value(cookies["mp_read"]).split(".") == [b, a]
        guest.cookies.delete(former)
        assert readable(guest, first) and readable(guest, second)


def test_values_that_are_no_tokens_are_ignored(owner):
    app, anna, workspace = owner
    board = new_board(anna, workspace, "First")
    token = read_link(anna, board)["token"]
    with TestClient(app) as guest:
        guest.cookies.set("mp_read", ".".join(["x" * 300, "", "not a token", token]))
        assert readable(guest, board)
        assert cookie_value(set_cookies(open_link(guest, token))["mp_read"]) == token


def channel(guest: TestClient, board: str) -> str:
    """How the realtime channel of a board answers: "open", "closed" (after the handshake, with 4403) or
    "refused" (the handshake itself)."""
    headers = {"origin": "http://testserver"}
    try:
        conn = guest.websocket_connect(f"/ws/boards/{board}", headers=headers).__enter__()
    except WebSocketDisconnect as exc:
        assert exc.code == 4403
        return "refused"
    try:
        conn.receive_bytes()
        return "open"
    except WebSocketDisconnect as exc:
        assert exc.code == 4403
        return "closed"
    finally:
        conn.__exit__(None, None, None)


def test_a_guest_whose_cookie_lost_the_link_learns_it_from_a_close_code(owner):
    """A refused handshake looks to a browser like a lost connection: a guest with read links in its cookie gets
    the refusal as a close code, so that its view can open its link again."""
    app, anna, workspace = owner
    first, second = new_board(anna, workspace, "First"), new_board(anna, workspace, "Second")
    a = read_link(anna, first)["token"]
    with TestClient(app) as guest:
        open_link(guest, a)
        assert channel(guest, first) == "open"
        assert channel(guest, second) == "closed"
        guest.cookies.clear()
        guest.cookies.set(readlinks.former_cookie_name(False, uuid.uuid4()), a)
        assert channel(guest, first) == "closed"
        guest.cookies.clear()
        assert channel(guest, first) == "refused"  # without read links: as for anyone
