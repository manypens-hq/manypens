"""A new password set through a reset link ends every session of the account, its open boards included: they are
closed like those of a disabled account (4401), whether the link came by mail or from an administrator (without a
mail server). The connections of other accounts stay open. A connection opened while a session ends (new password,
account disabled) does not survive either."""

import asyncio
import time
import types
import uuid

import anyio
import httpx
import pytest
from pycrdt import Doc, create_sync_message
from starlette.websockets import WebSocketDisconnect
from test_mail_console import csrf, instance
from test_realtime_clients import Client
from websockets.exceptions import ConnectionClosed

from board_tools import login
from conftest import (
    ADMIN_PASSWORD,
    api_client,
    api_create_workspace,
    invitation_token,
    unique_email,
    wait_for_mail_matching,
)
from manypens.core.permissions import Role
from manypens.draw import realtime

NEW_PASSWORD = "a-brand-new-password-123"


def create_account(admin, url: str, name: str) -> str:
    """Invites and registers an account through the invitation link of the answer (with and without mail)."""
    email = unique_email(name.lower())
    link = admin.post("/api/admin/invitations", json={"email": email}).json()["link"]
    guest = api_client(url)
    try:
        guest.post("/api/auth/register", json={"token": invitation_token(link), "name": name,
                                               "password": ADMIN_PASSWORD}).raise_for_status()
    finally:
        guest.close()
    return email


def still_open(client: Client) -> bool:
    try:
        client.ws.recv(timeout=1)
    except TimeoutError:
        return True
    except ConnectionClosed:
        return False
    return True  # a message arrived: still connected


@pytest.mark.parametrize("way", ["mail", "admin"])
def test_a_new_password_ends_every_session_and_open_board(request, way):
    instance = request.getfixturevalue("fresh_instance" if way == "mail" else "instance_without_mail")
    url = instance.url
    admin = api_client(url)
    admin.post("/api/setup", json={"setupKey": instance.setup_key, "email": "admin@example.test",
                                   "name": "Ada Admin", "password": ADMIN_PASSWORD}).raise_for_status()
    ben_email, anna_email = create_account(admin, url, "Ben"), create_account(admin, url, "Anna")
    ben, ben_phone = login(url, ben_email, ADMIN_PASSWORD), login(url, ben_email, ADMIN_PASSWORD)
    anna = login(url, anna_email, ADMIN_PASSWORD)
    csrf = {"X-CSRF-Token": ben.get("/api/session").json()["csrfToken"]}
    ws = api_create_workspace(url, "Team B", ben_email, {anna_email: "editor"})
    board = ben.post(f"/api/workspaces/{ws}/boards", json={"name": "Sketch"}, headers=csrf).json()["id"]
    bens_board, annas_board = Client(ben, board), Client(anna, board)
    bens_board.connect()
    annas_board.connect()

    if way == "mail":
        guest = api_client(url)
        guest.post("/api/auth/password-reset/request", json={"email": ben_email}).raise_for_status()
        guest.close()
        # The invitation mail went to the same address before; the reset mail is sent after the answer
        token = wait_for_mail_matching(ben_email, r"/reset#token=([\w-]+)").group(1)
    else:
        accounts = {a["email"]: a["id"] for a in admin.get("/api/admin/accounts").json()["accounts"]}
        link = admin.post(f"/api/admin/accounts/{accounts[ben_email]}/reset-link").json()["link"]
        token = link.rsplit("#token=", 1)[1]
    # The sessions stay until the link is used
    assert ben.get("/api/session").json()["account"]["email"] == ben_email
    assert still_open(bens_board)

    stranger = api_client(url)
    stranger.post("/api/auth/password-reset", json={"token": token, "password": NEW_PASSWORD}).raise_for_status()
    stranger.close()

    # Ben's open board is closed at once with 4401, both of his sessions are gone, reconnecting is refused
    with pytest.raises(ConnectionClosed) as closed:
        while True:
            bens_board.ws.recv(timeout=5)
    assert closed.value.rcvd.code == 4401
    for client in (ben, ben_phone):
        assert client.get("/api/session").json()["account"] is None
        assert client.get(f"/api/boards/{board}").status_code == 401
    with pytest.raises(Exception):  # noqa: B017
        Client(ben, board).connect()
    # Anna stays connected and signed in
    assert still_open(annas_board)
    assert anna.get("/api/session").json()["account"]["email"] == anna_email
    # Ben signs in with the new password and opens the board again (the account is not disabled)
    again = login(url, ben_email, NEW_PASSWORD)
    board_again = Client(again, board)
    board_again.connect()
    assert still_open(board_again)
    for client in (board_again, annas_board):
        client.ws.close()
    for client in (again, anna, ben, ben_phone, admin):
        client.close()
    assert "Traceback" not in instance.log.read_text()


# --- A session that ends while a connection is being opened ------------------------------------------------------


@pytest.fixture
def ben_and_board(clean_db):
    """An application without a mail server; Ben (signed in in `guest`) owns a board."""
    with instance(clean_db, mail=False) as (admin, guest, _):
        email = unique_email("ben")
        link = admin.post("/api/admin/invitations", json={"email": email}, headers=csrf(admin)).json()["link"]
        r = guest.post("/api/auth/register", json={"token": invitation_token(link), "name": "Ben",
                                                    "password": ADMIN_PASSWORD}, headers=csrf(guest))
        assert r.status_code == 200, r.text
        ws = guest.post("/api/workspaces", json={"name": "Team B"}, headers=csrf(guest)).json()["id"]
        board = guest.post(f"/api/workspaces/{ws}/boards", json={"name": "Sketch"}, headers=csrf(guest)).json()["id"]
        ben = {a["email"]: a["id"] for a in admin.get("/api/admin/accounts").json()["accounts"]}[email]
        yield admin, guest, ben, board


@pytest.mark.parametrize("way", ["new password", "disabled"])
def test_a_connection_opened_while_the_session_ends_is_closed(ben_and_board, monkeypatch, way):
    """The session of the connection is checked, then it ends (new password set, account disabled) before the
    connection has joined the room: closing the connections of the account does not reach it yet. It is closed with
    4401 right after joining, before it receives the board or can send a change. The end of the session is placed
    exactly into that gap (no timing)."""
    admin, guest, ben, board = ben_and_board
    app = guest.app
    if way == "new password":
        link = admin.post(f"/api/admin/accounts/{ben}/reset-link", headers=csrf(admin)).json()["link"]
        request = ("POST", "/api/auth/password-reset",
                   {"token": link.rsplit("#token=", 1)[1], "password": NEW_PASSWORD}, {})
    else:
        request = ("PATCH", f"/api/admin/accounts/{ben}", {"disabled": True}, dict(admin.cookies))

    async def end_session() -> None:
        method, path, body, cookies = request
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver",
                                     cookies=cookies) as client:
            token = (await client.get("/api/session")).json()["csrfToken"]
            r = await client.request(method, path, json=body, headers={"X-CSRF-Token": token})
            assert r.status_code == 200, r.text

    original = realtime._role_for
    ended: list[bool] = []

    def check_then_end(ws, board_id):
        role = original(ws, board_id)  # the session is still valid here
        assert role == Role.OWNER
        anyio.from_thread.run(end_session)  # in the event loop of the application, as a request would run
        ended.append(True)
        return role

    monkeypatch.setattr(realtime, "_role_for", check_then_end)
    with guest.websocket_connect(f"/ws/boards/{board}", headers={"origin": "http://testserver"}) as ws:
        ws.send_bytes(create_sync_message(Doc()))  # step 1 of the client: an open connection answers with step 2
        with pytest.raises(WebSocketDisconnect) as closed:
            message = ws.receive_bytes()
            pytest.fail(f"the connection is still open after its session ended (received {message[:2]!r})")
    assert ended == [True]
    assert closed.value.code == 4401
    assert guest.get("/api/session").json()["account"] is None
    assert not any(c for room in app.state.hub.rooms.values() for c in room.clients)


# --- Closing the connections of an account (Hub) -----------------------------------------------------------------


class RecordingWS:
    """A connection in a room; close() records the right to edit of every connection at that moment and then gives
    way to other tasks, as a real close does."""

    def __init__(self, account_id, everyone: list) -> None:
        self.state = types.SimpleNamespace(can_edit=True, account_id=account_id)
        self.everyone = everyone
        self.seen: list[list[bool]] = []
        self.code = None

    async def close(self, code=None) -> None:
        self.seen.append([c.state.can_edit for c in self.everyone])
        self.code = code
        await asyncio.sleep(0)


@pytest.mark.parametrize("method", ["end_sessions", "disconnect_account"])
def test_closing_the_connections_of_an_account_takes_the_right_to_edit_first(method):
    """Before the first close (the first await), no connection of the account may still edit: an update that is
    already waiting would be stored otherwise. Connections of other accounts keep it. The end is noted, so that a
    connection checked before it is closed after joining."""
    ben, anna = uuid.uuid4(), uuid.uuid4()

    async def scenario():
        hub = realtime.Hub(sessionmaker=None)
        everyone: list = []
        bens = [RecordingWS(ben, everyone) for _ in range(3)]
        annas = RecordingWS(anna, everyone)
        everyone.extend([*bens, annas])
        for i, client in enumerate(everyone):
            room = realtime.Room(uuid.uuid4())
            room.clients.add(client)
            hub.rooms[room.board_id] = room
            if i == 1:
                room.clients.add(bens[2])
        before = time.monotonic()
        closed = await getattr(hub, method)(ben)
        after = time.monotonic()
        return hub, bens, annas, closed, before, after

    hub, bens, annas, closed, before, after = asyncio.run(scenario())
    assert closed == 4  # bens[2] is in two rooms
    assert all(b.code == 4401 for b in bens) and annas.code is None
    seen = [record for b in bens for record in b.seen]
    assert len(seen) == 4 and all(record == [False, False, False, True] for record in seen), seen
    assert hub.session_ended_since(ben, before)
    assert not hub.session_ended_since(ben, after + 1)
    assert not hub.session_ended_since(anna, before)
