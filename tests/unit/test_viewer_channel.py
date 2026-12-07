"""A viewer cannot change anything over the realtime channel.

A test client with Carla's session (a viewer) sends Yjs updates that create, change, or delete an element. Each one
is discarded: the connection is closed with 4403, nothing is stored, nothing reaches Anna. The read link case is in
test_read_links.py. If Carla's role changes during the session, the new role applies from then on.
"""

import time

import pytest
from test_realtime_clients import Client, rect, uid
from websockets.exceptions import ConnectionClosed

from board_tools import login, read_elements
from conftest import ADMIN_PASSWORD, api_create_accounts, api_create_workspace

EXISTING = uid("existing")


def csrf(c) -> dict:
    return {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}


@pytest.fixture
def team(fresh_instance):
    emails = api_create_accounts(fresh_instance, ["Anna", "Carla"])
    anna = login(fresh_instance.url, emails["Anna"], ADMIN_PASSWORD)
    carla = login(fresh_instance.url, emails["Carla"], ADMIN_PASSWORD)
    ws = api_create_workspace(fresh_instance.url, "Team", emails["Anna"], {emails["Carla"]: "viewer"})
    carla_id = next(m["accountId"] for m in anna.get(f"/api/workspaces/{ws}").json()["members"]
                    if m["email"] == emails["Carla"])
    board = anna.post(f"/api/workspaces/{ws}/boards", json={"name": "B"}, headers=csrf(anna)).json()["id"]
    writer = Client(anna, board)
    writer.connect()
    writer.change(lambda els: els.__setitem__(EXISTING, rect(EXISTING, x=10.0)))
    yield anna, carla, ws, carla_id, board, writer
    writer.close()
    anna.close()
    carla.close()


def closed_with(client: Client) -> int:
    with pytest.raises(ConnectionClosed) as closed:
        while True:
            client.ws.recv(timeout=5)
    client.ws = None
    return closed.value.rcvd.code


CHANGES = {
    "create": lambda els: els.__setitem__(uid("carla"), rect(uid("carla"))),
    "change": lambda els: els[EXISTING].__setitem__("x", 999.0),
    "change style": lambda els: els[EXISTING]["style"].__setitem__("strokeColor", "#e03131"),
    "delete": lambda els: els.__delitem__(EXISTING),
}


@pytest.mark.parametrize("change", list(CHANGES))
def test_viewer_update_is_dropped(team, change):
    anna, carla, ws, carla_id, board, writer = team
    before = read_elements(anna, board)
    c = Client(carla, board)
    c.connect()
    # Carla watches live
    writer.change(lambda els: els[EXISTING].__setitem__("y", 5.0))
    c.pump(lambda: c.state()[EXISTING]["y"] == 5.0)
    before = read_elements(anna, board)
    c.change(CHANGES[change])
    assert closed_with(c) == 4403
    time.sleep(0.3)
    assert writer.state() == before  # did not reach Anna
    assert read_elements(anna, board) == before  # not stored, also not after loading again


def test_role_change_applies_from_then_on(team):
    anna, carla, ws, carla_id, board, writer = team
    c = Client(carla, board)
    c.connect()
    # Viewer → editor: the connection ends with 4409, the new one may change things
    r = anna.patch(f"/api/workspaces/{ws}/members/{carla_id}", json={"role": "editor"}, headers=csrf(anna))
    assert r.status_code == 200
    assert closed_with(c) == 4409
    c = Client(carla, board)
    c.connect()
    c.change(lambda els: els.__setitem__(uid("as-editor"), rect(uid("as-editor"))))
    writer.pump(lambda: uid("as-editor") in writer.elements().keys())
    # Editor → viewer: an update sent right afterwards is not accepted
    anna.patch(f"/api/workspaces/{ws}/members/{carla_id}", json={"role": "viewer"},
               headers=csrf(anna)).raise_for_status()
    try:
        c.change(lambda els: els.__setitem__(uid("too-late"), rect(uid("too-late"))))
    except ConnectionClosed:
        pass
    if c.ws is not None:
        assert closed_with(c) in (4409, 4403)
    c = Client(carla, board)
    c.connect()
    c.change(lambda els: els.__setitem__(uid("viewer-again"), rect(uid("viewer-again"))))
    assert closed_with(c) == 4403
    stored = read_elements(anna, board)
    assert uid("as-editor") in stored
    assert uid("too-late") not in stored and uid("viewer-again") not in stored


def test_removed_member_is_disconnected(team):
    anna, carla, ws, carla_id, board, writer = team
    c = Client(carla, board)
    c.connect()
    assert anna.delete(f"/api/workspaces/{ws}/members/{carla_id}", headers=csrf(anna)).status_code == 200
    assert closed_with(c) == 4403
