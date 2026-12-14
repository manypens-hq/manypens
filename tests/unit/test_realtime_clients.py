"""The server's own sync handler against a real server process: two concurrent clients with different accounts, and
a hard disconnect with changes made while disconnected.

The clients speak the Yjs protocol like the browser (y-websocket): steps 1 and 2 when connecting, single updates
afterwards. Each test checks that both sides and the stored state (a third client after reconnecting) have the same
content.
"""

import socket
import time
import uuid

import httpx
import pytest
from pycrdt import Doc, Map, YSyncMessageType, create_sync_message, create_update_message, handle_sync_message
from websockets.sync.client import ClientConnection, connect

from board_tools import login, read_elements
from conftest import ADMIN_PASSWORD, api_create_accounts, api_create_workspace


class Client:
    """A participant with its own Yjs document that sends updates and applies the updates it receives."""

    def __init__(self, http: httpx.Client, board_id: str):
        self.http = http
        self.board_id = board_id
        self.doc = Doc()
        self.ws: ClientConnection | None = None

    def connect(self) -> None:
        base = str(self.http.base_url).rstrip("/")
        cookie = "; ".join(f"{k}={v}" for k, v in self.http.cookies.items())
        self.ws = connect(base.replace("http", "ws", 1) + f"/ws/boards/{self.board_id}",
                          additional_headers={"Cookie": cookie}, origin=base, open_timeout=10).__enter__()
        # Like y-websocket: send the own step 1 at once and answer the server's step 1 until step 2 has arrived
        self.ws.send(create_sync_message(self.doc))
        got_step2 = False
        while not got_step2:
            msg = self.ws.recv(timeout=10)
            if msg[0] != 0:
                continue
            reply = handle_sync_message(msg[1:], self.doc)
            if reply:
                self.ws.send(reply)
            got_step2 = msg[1] == YSyncMessageType.SYNC_STEP2
        # The whole board may be followed by updates made since it was built; they arrive before the
        # answer to a second request, so that the client starts from the current board (on a board of
        # several thousand elements that answer waits for the limit of answers per connection)
        self.ws.send(create_sync_message(self.doc))
        while True:
            msg = self.ws.recv(timeout=10)
            if msg[0] != 0:
                continue
            handle_sync_message(msg[1:], self.doc)
            if msg[1] == YSyncMessageType.SYNC_STEP2:
                break

    def elements(self) -> Map:
        if "elements" not in self.doc.keys():
            self.doc["elements"] = Map()
        return self.doc.get("elements", type=Map)

    def change(self, fn) -> None:
        """Change locally; if the client is connected, the update goes to the server at once."""
        elements = self.elements()
        before = self.doc.get_state()
        with self.doc.transaction():
            fn(elements)
        if self.ws is not None:
            self.ws.send(create_update_message(self.doc.get_update(before)))

    def pump(self, until, timeout: float = 5.0) -> None:
        """Apply received messages until until() holds."""
        end = time.monotonic() + timeout
        while not until():
            left = end - time.monotonic()
            assert left > 0, "state not reached"
            try:
                msg = self.ws.recv(timeout=left)
            except TimeoutError:
                continue
            if msg[0] == 0:
                handle_sync_message(msg[1:], self.doc)

    def abort(self) -> None:
        """Hard abort: close the TCP connection without a WebSocket close (as when the network drops or the laptop
        lid is shut)."""
        sock = self.ws.socket
        sock.shutdown(socket.SHUT_RDWR)
        sock.close()
        self.ws = None

    def close(self) -> None:
        if self.ws is not None:
            self.ws.close()
            self.ws = None

    def state(self) -> dict:
        return self.elements().to_py()


def uid(name: str) -> str:
    """Element ids are UUIDs (schema); this gives the tests readable names."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"manypens-test/{name}"))


BY_ANNA, BY_BEN, OFFLINE, MEANWHILE, FIRST = (uid(n) for n in ("by-anna", "by-ben", "offline",
                                                               "meanwhile", "first"))


def rect(eid: str, **fields) -> Map:
    """A rectangle as the editor stores it (the server checks every update against the schema)."""
    return Map({"id": eid, "type": "rectangle", "x": 0.0, "y": 0.0, "width": 100.0, "height": 60.0, "angle": 0.0,
                "z": 1.0, "seed": 7.0, "groupIds": [],
                "style": Map({"strokeColor": "#1e1e1e", "fill": {"color": None, "pattern": "hachure"},
                              "strokeWidth": 2.0, "strokeStyle": "solid", "opacity": 1.0}), **fields})


@pytest.fixture
def two(fresh_instance):
    emails = api_create_accounts(fresh_instance, ["Anna", "Ben"])
    anna = login(fresh_instance.url, emails["Anna"], ADMIN_PASSWORD)
    ben = login(fresh_instance.url, emails["Ben"], ADMIN_PASSWORD)
    csrf = {"X-CSRF-Token": anna.get("/api/session").json()["csrfToken"]}
    ws = api_create_workspace(fresh_instance.url, "Team", emails["Anna"], {emails["Ben"]: "editor"})
    board = anna.post(f"/api/workspaces/{ws}/boards", json={"name": "Shared"}, headers=csrf).json()["id"]
    a, b = Client(anna, board), Client(ben, board)
    yield a, b, anna, board
    for c in (a, b):
        c.close()
    anna.close()
    ben.close()
    # The server handles aborts without an exception in the log
    assert "Traceback" not in fresh_instance.log.read_text()


def test_two_concurrent_clients_converge(two):
    a, b, anna, board = two
    a.connect()
    b.connect()
    # Both create one element each at the same time, without knowing the other's change beforehand
    a.change(lambda els: els.__setitem__(BY_ANNA, rect(BY_ANNA, x=10.0)))
    b.change(lambda els: els.__setitem__(BY_BEN, rect(BY_BEN, x=300.0)))
    a.pump(lambda: BY_BEN in a.elements().keys())
    b.pump(lambda: BY_ANNA in b.elements().keys())
    # Different properties of the same element at the same time: no change is lost
    a.change(lambda els: els[BY_ANNA].__setitem__("x", 55.0))
    b.change(lambda els: els[BY_ANNA]["style"].__setitem__("strokeColor", "#e03131"))
    a.pump(lambda: a.state()[BY_ANNA]["style"]["strokeColor"] == "#e03131")
    b.pump(lambda: b.state()[BY_ANNA]["x"] == 55.0)
    # Many quick updates from both sides in rapid succession
    for i in range(40):
        a.change(lambda els, i=i: els[BY_ANNA].__setitem__("y", float(i)))
        b.change(lambda els, i=i: els[BY_BEN].__setitem__("y", float(i)))
    a.pump(lambda: a.state()[BY_BEN]["y"] == 39.0)
    b.pump(lambda: b.state()[BY_ANNA]["y"] == 39.0)
    assert a.state() == b.state()
    a.close()
    b.close()
    # The stored state (after compaction) for a third, newly connected client
    stored = read_elements(anna, board)
    assert stored == a.state()
    assert stored[BY_ANNA]["x"] == 55.0 and stored[BY_ANNA]["style"]["strokeColor"] == "#e03131"


def test_hard_disconnect_offline_changes_and_resync(two):
    a, b, anna, board = two
    a.connect()
    b.connect()
    a.change(lambda els: els.__setitem__(FIRST, rect(FIRST)))
    b.pump(lambda: FIRST in b.elements().keys())

    # Anna loses the connection without a close and keeps working
    a.abort()
    a.change(lambda els: els.__setitem__(OFFLINE, rect(OFFLINE, x=500.0)))
    a.change(lambda els: els[FIRST].__setitem__("width", 222.0))
    # Ben works in the meantime; the server keeps distributing and does not hang on the dead client
    b.change(lambda els: els.__setitem__(MEANWHILE, rect(MEANWHILE, x=900.0)))
    b.change(lambda els: els[FIRST].__setitem__("height", 99.0))
    time.sleep(0.3)
    assert read_elements(anna, board).keys() == {FIRST, MEANWHILE}

    # Reconnecting: state vectors are exchanged, missing updates go in both directions
    a.connect()
    assert set(a.elements().keys()) == {FIRST, OFFLINE, MEANWHILE}
    b.pump(lambda: OFFLINE in b.elements().keys() and b.state()[FIRST]["width"] == 222.0)
    assert a.state() == b.state()
    assert a.state()[FIRST]["width"] == 222.0 and a.state()[FIRST]["height"] == 99.0

    # The merged state is stored, also after everyone has left
    a.close()
    b.close()
    assert read_elements(anna, board) == a.state()


def test_abort_of_last_client_keeps_stored_state(two):
    """If the only participant aborts hard, the server cleans up the room; nothing is lost."""
    a, _, anna, board = two
    a.connect()
    for i in range(5):
        a.change(lambda els, i=i: els.__setitem__(uid(f"e{i}"), rect(uid(f"e{i}"), x=float(i * 120))))
    # Round trip: the server has processed all updates before the connection aborts
    a.ws.send(create_sync_message(a.doc))
    a.pump(lambda: True)
    time.sleep(0.2)
    a.abort()
    time.sleep(0.5)
    assert set(read_elements(anna, board)) == {uid(f"e{i}") for i in range(5)}
    # A new connection after the abort works
    a2 = Client(anna, board)
    a2.connect()
    assert set(a2.elements().keys()) == {uid(f"e{i}") for i in range(5)}
    a2.close()


def test_fifty_concurrent_changes_each(two):
    """Two clients with 50 concurrent changes each. Both write without receiving the other's changes (different
    elements, and different properties of the same element); afterwards both of them and the stored state have
    everything."""
    a, b, anna, board = two
    a.connect()
    b.connect()
    shared = uid("shared")
    a.change(lambda els: els.__setitem__(shared, rect(shared)))
    b.pump(lambda: shared in b.elements().keys())
    for i in range(50):
        if i % 2:
            a.change(lambda els, i=i: els.__setitem__(uid(f"a{i}"), rect(uid(f"a{i}"), x=float(i * 10))))
            b.change(lambda els, i=i: els.__setitem__(uid(f"b{i}"), rect(uid(f"b{i}"), y=float(i * 10))))
        else:
            a.change(lambda els, i=i: els[shared].__setitem__("x", float(i)))
            b.change(lambda els, i=i: els[shared]["style"].__setitem__("opacity", 0.5 + i / 100))
    expected = {shared} | {uid(f"{p}{i}") for p in "ab" for i in range(1, 50, 2)}
    a.pump(lambda: set(a.elements().keys()) == expected and a.state()[shared]["style"]["opacity"] == 0.98)
    b.pump(lambda: set(b.elements().keys()) == expected and b.state()[shared]["x"] == 48.0)
    assert a.state() == b.state()
    a.close()
    b.close()
    assert read_elements(anna, board) == a.state()
