"""Read links over HTTP and the realtime channel.

Owners create read links and revoke them; editors, viewers, and strangers do not. A guest opens the link without an
account and reads the realtime channel live, the images, and the export; an update sent through the link is
discarded. Revoking cuts an open connection at once; a second link stays valid. The token is stored only as a hash.
"""

import json
import time
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text
from test_realtime_clients import Client, rect, uid
from websockets.exceptions import ConnectionClosed

from board_tools import login, read_elements, write_elements
from conftest import ADMIN_PASSWORD, api_client, api_create_accounts, api_create_workspace
from manypens.core.db import make_engine

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = json.loads((ROOT / "schema" / "examples" / "example-board.json").read_text(encoding="utf-8"))


def csrf(c: httpx.Client) -> dict:
    return {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}


@pytest.fixture
def team(fresh_instance):
    emails = api_create_accounts(fresh_instance, ["Anna", "Ben", "Carla", "Dora"])
    users = {n: login(fresh_instance.url, e, ADMIN_PASSWORD) for n, e in emails.items()}
    anna = users["Anna"]
    ws = api_create_workspace(fresh_instance.url, "Team", emails["Anna"],
                              {emails["Ben"]: "editor", emails["Carla"]: "viewer"})
    board = anna.post(f"/api/workspaces/{ws}/boards", json={"name": "Sketch"}, headers=csrf(anna)).json()["id"]
    other = anna.post(f"/api/workspaces/{ws}/boards", json={"name": "Other"}, headers=csrf(anna)).json()["id"]
    write_elements(anna, board, EXAMPLE["elements"], EXAMPLE["images"])
    yield fresh_instance, users, board, other
    for c in users.values():
        c.close()


def guest(instance, token: str) -> tuple[httpx.Client, dict]:
    g = api_client(instance.url)
    r = g.post("/api/read-links/open", json={"token": token})
    return g, r


def test_only_owners_manage_read_links(team):
    instance, users, board, _ = team
    anna = users["Anna"]
    r = anna.post(f"/api/boards/{board}/read-links", headers=csrf(anna))
    assert r.status_code == 201
    link = r.json()
    assert len(link["token"]) >= 40 and link["prefix"] == link["token"][:6]
    listed = anna.get(f"/api/boards/{board}/read-links").json()["links"]
    assert [x["id"] for x in listed] == [link["id"]] and "token" not in listed[0]
    for name, code in (("Ben", 403), ("Carla", 403), ("Dora", 404)):
        u = users[name]
        assert u.post(f"/api/boards/{board}/read-links", headers=csrf(u)).status_code == code, name
        assert u.get(f"/api/boards/{board}/read-links").status_code == code, name
        assert u.delete(f"/api/boards/{board}/read-links/{link['id']}", headers=csrf(u)).status_code == code, name
    anon = api_client(instance.url)
    assert anon.post(f"/api/boards/{board}/read-links", headers=csrf(anon)).status_code == 401
    anon.close()
    assert [x["id"] for x in anna.get(f"/api/boards/{board}/read-links").json()["links"]] == [link["id"]]
    # the database holds only the hash
    engine = make_engine(instance.database_url)
    with engine.connect() as conn:
        dump = json.dumps([list(map(str, row)) for row in conn.execute(text("SELECT * FROM draw_read_links"))])
    engine.dispose()
    assert link["token"] not in dump


def test_guest_reads_live_images_export_but_cannot_change(team):
    instance, users, board, other = team
    anna = users["Anna"]
    token = anna.post(f"/api/boards/{board}/read-links", headers=csrf(anna)).json()["token"]
    g, r = guest(instance, token)
    # in addition the guest id of the browser for the presence display, nothing else
    assert r.status_code == 200 and r.json() == {"boardId": board, "name": "Sketch", "guestId": r.json()["guestId"]}
    assert r.json()["guestId"].startswith("guest:")
    assert g.get("/api/session").json()["account"] is None  # no account, no session
    # Reading live over the realtime channel
    reader = Client(g, board)
    reader.connect()
    assert len(reader.elements()) == len(EXAMPLE["elements"])
    writer = Client(anna, board)
    writer.connect()
    writer.change(lambda els: els.__setitem__(uid("live"), rect(uid("live"))))
    reader.pump(lambda: uid("live") in reader.elements().keys())
    # Images and export
    image_id = next(e["imageId"] for e in read_elements(anna, board).values() if e["type"] == "image")
    assert g.get(f"/api/boards/{board}/images/{image_id}").status_code == 200
    export = g.get(f"/api/boards/{board}/export")
    assert export.status_code == 200 and len(export.json()["elements"]) == len(EXAMPLE["elements"]) + 1
    # not for another board and not for changing over HTTP
    assert g.get(f"/api/boards/{other}/export").status_code == 401
    assert g.get(f"/api/boards/{board}").status_code == 401
    assert g.patch(f"/api/boards/{board}", json={"name": "x"}, headers=csrf(g)).status_code == 401
    # An update through the link: discarded, the connection is closed, nothing is stored, Anna sees nothing
    before = read_elements(anna, board)
    reader.change(lambda els: els.__setitem__(uid("guest"), rect(uid("guest"))))
    with pytest.raises(ConnectionClosed) as closed:
        while True:
            reader.ws.recv(timeout=5)
    assert closed.value.rcvd.code == 4403
    time.sleep(0.3)
    assert uid("guest") not in writer.elements().keys()
    assert read_elements(anna, board) == before
    # Changing an existing element likewise
    reader2 = Client(g, board)
    reader2.connect()
    reader2.change(lambda els: els[uid("live")].__setitem__("x", 999.0))
    with pytest.raises(ConnectionClosed):
        while True:
            reader2.ws.recv(timeout=5)
    assert read_elements(anna, board)[uid("live")]["x"] == 0.0
    # Deleting through the link likewise (so that creating, changing, and deleting are all covered)
    reader3 = Client(g, board)
    reader3.connect()
    reader3.change(lambda els: els.__delitem__(uid("live")))
    with pytest.raises(ConnectionClosed) as closed3:
        while True:
            reader3.ws.recv(timeout=5)
    assert closed3.value.rcvd.code == 4403
    time.sleep(0.3)
    assert uid("live") in writer.elements().keys() and uid("live") in read_elements(anna, board)
    writer.close()
    g.close()


def test_revoke_cuts_open_connection_and_link_second_link_stays(team):
    instance, users, board, _ = team
    anna = users["Anna"]
    first = anna.post(f"/api/boards/{board}/read-links", headers=csrf(anna)).json()
    second = anna.post(f"/api/boards/{board}/read-links", headers=csrf(anna)).json()
    g1, _ = guest(instance, first["token"])
    g2, _ = guest(instance, second["token"])
    c1, c2 = Client(g1, board), Client(g2, board)
    c1.connect()
    c2.connect()
    start = time.monotonic()
    assert anna.delete(f"/api/boards/{board}/read-links/{first['id']}", headers=csrf(anna)).status_code == 200
    with pytest.raises(ConnectionClosed) as closed:
        while True:
            c1.ws.recv(timeout=5)
    assert closed.value.rcvd.code == 4410 and time.monotonic() - start < 2
    # Opening again and a new connection with the old cookie: refused
    assert guest(instance, first["token"])[1].status_code == 404
    assert guest(instance, first["token"])[1].json()["detail"]["code"] == "link_invalid"
    # refused after the handshake, with a close code, so that the view of the guest learns it
    with pytest.raises(ConnectionClosed) as again:
        Client(g1, board).connect()
    assert again.value.rcvd.code == 4403
    assert g1.get(f"/api/boards/{board}/export").status_code == 401
    # The second link stays valid, its connection is alive
    writer = Client(anna, board)
    writer.connect()
    writer.change(lambda els: els.__setitem__(uid("after"), rect(uid("after"))))
    c2.pump(lambda: uid("after") in c2.elements().keys())
    assert guest(instance, second["token"])[1].status_code == 200
    assert [x["id"] for x in anna.get(f"/api/boards/{board}/read-links").json()["links"]] == [second["id"]]
    # Revoking twice: 404
    assert anna.delete(f"/api/boards/{board}/read-links/{first['id']}", headers=csrf(anna)).status_code == 404
    for c in (c2, writer):
        c.close()


def test_unknown_or_foreign_token(team):
    instance, users, board, other = team
    anna = users["Anna"]
    token = anna.post(f"/api/boards/{board}/read-links", headers=csrf(anna)).json()["token"]
    for bad in ("", "x", token[:-1] + ("A" if token[-1] != "A" else "B"), "y" * 500):
        assert guest(instance, bad)[1].status_code in (404, 422), bad
    # The cookie of one board is not valid for another
    g, _ = guest(instance, token)
    with pytest.raises(ConnectionClosed) as closed:
        Client(g, other).connect()
    assert closed.value.rcvd.code == 4403
    g.close()


def test_board_deleted_link_invalid(team):
    instance, users, board, other = team
    anna = users["Anna"]
    token = anna.post(f"/api/boards/{other}/read-links", headers=csrf(anna)).json()["token"]
    assert anna.delete(f"/api/boards/{other}", headers=csrf(anna)).status_code == 200
    assert guest(instance, token)[1].status_code == 404



def test_guest_id_is_per_browser_and_not_the_cookie(team):
    """The same guest id in all tabs of one browser, a different one in another browser; the id does not reveal
    the cookie."""
    instance, users, board, _ = team
    anna = users["Anna"]
    token = anna.post(f"/api/boards/{board}/read-links", headers=csrf(anna)).json()["token"]
    g1, r1 = guest(instance, token)
    again = g1.post("/api/read-links/open", json={"token": token})
    g2, r2 = guest(instance, token)
    first = r1.json()["guestId"]
    assert first.startswith("guest:") and again.json()["guestId"] == first
    assert r2.json()["guestId"] != first
    cookie = g1.cookies.get("mp_guest")
    assert cookie and cookie not in first
    g1.close()
    g2.close()
