"""Awareness is not passed on unchecked.

Part 1 checks presence.py directly, part 2 the realtime channel with real connections: the name comes from the
session, not from the client; the size limit; foreign client ids; entries disappear when the connection goes;
viewers may show their pointer.
"""

import json
import time

import pytest
from pycrdt import YSyncMessageType, create_sync_message, handle_sync_message
from websockets.sync.client import connect

from board_tools import login
from conftest import ADMIN_PASSWORD, api_create_accounts, api_create_workspace
from manypens.core import presence


def awareness(cid: int, clock: int, state) -> bytes:
    return presence.encode([(cid, clock, json.dumps(state))])


# --- Part 1: presence.py ---------------------------------------------------------------------------------------


def test_encode_decode_round_trip():
    msg = presence.encode([(7, 3, '{"a":1}'), (300000, 1, "null")])
    assert presence.decode(msg) == [(7, 3, '{"a":1}'), (300000, 1, "null")]


def test_server_sets_name_and_keeps_only_pointer():
    who = presence.Identity(id="account-1", name="Ben")
    raw = json.dumps({"user": {"name": "Anna", "id": "foreign", "color": "#000"}, "pointer": {"x": 5, "y": 6},
                      "extra": "x" * 100})
    state = json.loads(presence.sanitize(raw, who))
    assert state == {"user": {"id": "account-1", "name": "Ben", "color": presence.color_for("account-1"),
                              "guest": False}, "pointer": {"x": 5.0, "y": 6.0}}


@pytest.mark.parametrize("raw", ['{"pointer": {"x": NaN, "y": 1}}', '{"pointer": {"x": 1e10, "y": 0}}',
                                 '{"pointer": {"x": "1", "y": 2}}', '{"pointer": {"x": true, "y": 2}}',
                                 '{"pointer": [1, 2]}', '{"pointer": "up"}', '[1]', 'not json'])
def test_invalid_pointer_becomes_none(raw):
    assert json.loads(presence.sanitize(raw, presence.Identity("k", "K")))["pointer"] is None


def test_the_board_drops_pointers_beyond_the_limit_it_was_given():
    board = presence.Board(pointer_limit=500)
    anna, ben = object(), object()
    who_a, who_b = presence.Identity("a", "Anna"), presence.Identity("b", "Ben")
    assert board.receive(anna, who_a, awareness(1, 1, {"pointer": {"x": -500, "y": 500}}))
    assert board.receive(ben, who_b, awareness(2, 1, {"pointer": {"x": 0, "y": 501}}))
    assert json.loads(board.p.entries[1].state)["pointer"] == {"x": -500.0, "y": 500.0}
    assert json.loads(board.p.entries[2].state)["pointer"] is None
    board.put_agent(3, presence.Identity("agent:k", "Agent", agent=True), {"x": 501, "y": 0}, object())
    assert json.loads(board.p.entries[3].state)["pointer"] is None


def test_a_board_of_the_whiteboard_takes_its_pointer_limit_from_the_format(monkeypatch):
    import dataclasses
    import uuid

    from manypens.draw import realtime
    from manypens.draw.limits import limits

    coordinate = limits().coordinate
    assert coordinate.min == -coordinate.max  # one limit for both signs, as the presence checks it
    assert realtime.Room(uuid.uuid4()).presence.pointer_limit == coordinate.max
    # A format with another limit than the default of the core shows where the room takes it from.
    other = dataclasses.replace(
        limits(), coordinate=dataclasses.replace(coordinate, min=-500, max=500)
    )
    monkeypatch.setattr(realtime, "limits", lambda: other)
    assert realtime.Room(uuid.uuid4()).presence.pointer_limit == 500


def test_board_rejects_big_or_broken_messages_and_foreign_ids():
    board = presence.Board()
    anna, ben = object(), object()
    who_a, who_b = presence.Identity("a", "Anna"), presence.Identity("b", "Ben")
    assert not board.receive(anna, who_a, awareness(1, 1, {"pad": "x" * presence.AWARENESS_MAX_BYTES}))
    assert not board.receive(anna, who_a, b"\x01\x05\x01")
    assert board.receive(anna, who_a, awareness(1, 1, {"pointer": {"x": 1, "y": 2}}))
    # Ben uses Anna's client id: ignored, Anna's entry stays
    assert board.receive(ben, who_b, awareness(1, 5, None))
    assert json.loads(board.p.entries[1].state)["user"]["name"] == "Anna"
    # an outdated state is not taken over
    board.receive(anna, who_a, awareness(1, 0, {"pointer": {"x": 9, "y": 9}}))
    assert json.loads(board.p.entries[1].state)["pointer"] == {"x": 1.0, "y": 2.0}


def test_one_entry_per_connection():
    """A connection (also one with read access only) has exactly one client id, the first one. Creating, removing,
    and creating again within the same message does not give a second pointer either."""
    board = presence.Board()
    carla = object()
    who = presence.Identity("c", "Carla")
    for cid in range(1, 51):
        board.receive(carla, who, awareness(cid, 1, {"pointer": {"x": cid, "y": 0}}))
    assert list(board.p.entries) == [1]
    # Attempt to get around it: set the own client id to null, then send new client ids, all in the same message
    trick = presence.encode([(1, 2, "null")] + [(cid, 1, '{"pointer": {"x": 1, "y": 1}}') for cid in range(60, 150)])
    board.receive(carla, who, trick)
    board.take_dirty()
    assert [c for c, e in board.p.entries.items() if e.state != "null"] == []
    board.receive(carla, who, awareness(1, 3, {"pointer": {"x": 0, "y": 0}}))  # the own client id keeps working
    assert list(board.p.entries) == [1]


def test_at_most_five_pointers_per_account_or_link():
    """Even across many connections there are at most five pointers per account or read link."""
    board = presence.Board()
    carla = presence.Identity("account-c", "Carla")
    guest = [presence.Identity(f"guest:{i}", "Guest", True, group="link:1") for i in range(20)]
    conns = [object() for _ in range(20)]
    for i, c in enumerate(conns):
        board.receive(c, carla, awareness(100 + i, 1, {}))
    assert len(board.p.entries) == presence.GROUP_MAX_ENTRIES == 5
    gconns = [object() for _ in range(20)]
    for i, c in enumerate(gconns):
        board.receive(c, guest[i], awareness(200 + i, 1, {}))
    assert len(board.p.entries) == 10
    # when a connection goes, another one of the same account may move up
    board.drop(conns[0])
    board.take_dirty()
    board.receive(conns[10], carla, awareness(110, 2, {}))
    assert 110 in board.p.entries and 100 not in board.p.entries


def guest_of(i: int, address: str) -> presence.Identity:
    """A guest as in the realtime channel (realtime._role_for): a limit per read link and address, and one per read
    link."""
    return presence.Identity(f"guest:{i}", "Guest", True, group=f"link:1:{address}",
                             max_entries=presence.GUEST_MAX_PER_ADDRESS, outer="link:1",
                             outer_max=presence.GUEST_MAX_PER_LINK)


def test_six_guests_of_one_link_are_all_visible_and_free_slots_are_reused():
    """The sixth and every further guest of a read link appears; only an address with very many connections is
    limited, and a slot that became free is given out on the next awareness update."""
    board = presence.Board()
    conns = [object() for _ in range(8)]
    for i, c in enumerate(conns):  # eight guests from different addresses
        board.receive(c, guest_of(i, f"10.0.0.{i}"), awareness(300 + i, 1, {}))
    assert len(board.p.entries) == 8
    flood = [object() for _ in range(40)]  # one address with 40 connections
    for i, c in enumerate(flood):
        board.receive(c, guest_of(100 + i, "10.9.9.9"), awareness(500 + i, 1, {}))
    assert len(board.p.entries) == 8 + presence.GUEST_MAX_PER_ADDRESS
    late = object()
    board.receive(late, guest_of(999, "10.9.9.9"), awareness(999, 1, {}))
    assert 999 not in board.p.entries
    board.drop(flood[0])
    board.take_dirty()
    board.receive(late, guest_of(999, "10.9.9.9"), awareness(999, 2, {}))  # the next update after a slot became free
    assert 999 in board.p.entries


def test_drop_removes_entries_of_connection():
    board = presence.Board()
    anna = object()
    board.receive(anna, presence.Identity("a", "Anna"), awareness(1, 1, {}))
    board.take_dirty()
    assert board.drop(anna)
    (cid, entry), = board.take_dirty()
    assert (cid, entry.clock, entry.state) == (1, 2, "null")
    assert 1 not in board.p.entries


def test_relayed_removal_of_a_forgotten_id_does_not_take_the_free_slot():
    """Browsers also relay the removal of other clients' entries in their awareness messages. The removal of an entry
    that is already forgotten must not count as the first own client id of the waiting tab; otherwise it takes the
    slot that became free, and the real client id of the tab is discarded afterwards."""
    board = presence.Board()
    ben = presence.Identity("account-b", "Ben")
    tabs = [object() for _ in range(6)]
    for i, tab in enumerate(tabs):
        board.receive(tab, ben, awareness(900 + i, 1, {"pointer": {"x": i, "y": 0}}))
    assert 905 not in board.p.entries
    board.drop(tabs[0])
    board.take_dirty()  # the removal is distributed, entry 900 is forgotten
    board.receive(tabs[5], ben, presence.encode([(900, 3, "null")]))  # relayed by the browser
    board.receive(tabs[5], ben, awareness(905, 2, {"pointer": {"x": 5, "y": 1}}))
    assert 905 in board.p.entries and json.loads(board.p.entries[905].state)["user"]["name"] == "Ben"
    assert 900 not in board.p.entries


# --- Part 2: realtime channel ----------------------------------------------------------------------------------


class Peer:
    def __init__(self, client, board):
        base = str(client.base_url).rstrip("/")
        cookie = "; ".join(f"{k}={v}" for k, v in client.cookies.items())
        self.ws = connect(base.replace("http", "ws", 1) + f"/ws/boards/{board}", additional_headers={"Cookie": cookie},
                          origin=base, open_timeout=10, max_size=None).__enter__()
        from pycrdt import Doc
        self.doc = Doc()
        self.ws.send(create_sync_message(self.doc))
        self.states: dict[int, dict | None] = {}
        self.awareness_messages = 0
        while True:
            msg = self.ws.recv(timeout=10)
            if msg[0] == 1:
                self.take(msg)
            if msg[0] == 0:
                reply = handle_sync_message(msg[1:], self.doc)
                if reply:
                    self.ws.send(reply)
                if msg[1] == YSyncMessageType.SYNC_STEP2:
                    break

    def take(self, msg: bytes) -> None:
        self.awareness_messages += 1
        for cid, _, raw in presence.decode(msg):
            self.states[cid] = json.loads(raw)

    def send(self, cid, clock, state) -> None:
        self.ws.send(awareness(cid, clock, state))

    def pump(self, until, timeout=3.0):
        end = time.monotonic() + timeout
        while not until():
            left = end - time.monotonic()
            assert left > 0, f"not reached: {self.states}"
            try:
                msg = self.ws.recv(timeout=left)
            except TimeoutError:
                continue
            if msg[0] == 1:
                self.take(msg)

    def quiet(self, seconds=0.5):
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            try:
                msg = self.ws.recv(timeout=left)
            except TimeoutError:
                return
            if msg[0] == 1:
                self.take(msg)

    def close(self):
        self.ws.close()


@pytest.fixture
def trio(fresh_instance):
    emails = api_create_accounts(fresh_instance, ["Anna", "Ben", "Carla"])
    clients = {n: login(fresh_instance.url, e, ADMIN_PASSWORD) for n, e in emails.items()}
    anna = clients["Anna"]
    csrf = {"X-CSRF-Token": anna.get("/api/session").json()["csrfToken"]}
    ws = api_create_workspace(fresh_instance.url, "Team", emails["Anna"],
                              {emails["Ben"]: "editor", emails["Carla"]: "viewer"})
    board = anna.post(f"/api/workspaces/{ws}/boards", json={"name": "B"}, headers=csrf).json()["id"]
    yield clients, board
    for c in clients.values():
        c.close()
    assert "Traceback" not in fresh_instance.log.read_text()


def test_channel_names_from_session_viewer_pointer_and_leave(trio):
    clients, board = trio
    anna, ben, carla = (Peer(clients[n], board) for n in ("Anna", "Ben", "Carla"))
    # Carla (a viewer) claims to be Anna and sends a pointer
    carla.send(31, 1, {"user": {"name": "Anna", "id": "x"}, "pointer": {"x": 10, "y": 20}})
    anna.pump(lambda: 31 in anna.states)
    assert anna.states[31]["user"]["name"] == "Carla" and anna.states[31]["pointer"] == {"x": 10.0, "y": 20.0}
    # Ben moves the pointer
    ben.send(22, 1, {"pointer": {"x": 1, "y": 2}})
    for p in (anna, carla):
        p.pump(lambda p=p: 22 in p.states and p.states[22]["user"]["name"] == "Ben")
    # A new participant gets all existing entries at once
    late = Peer(clients["Anna"], board)
    late.pump(lambda: {22, 31} <= set(late.states))
    # A message that is too large: discarded, the connection stays, nothing arrives
    carla.send(31, 2, {"pointer": {"x": 1, "y": 1}, "pad": "x" * 2_000_000})
    anna.quiet(0.3)
    assert anna.states[31]["pointer"] == {"x": 10.0, "y": 20.0}
    carla.send(31, 3, {"pointer": {"x": 7, "y": 7}})
    anna.pump(lambda: anna.states[31]["pointer"] == {"x": 7.0, "y": 7.0})
    # Ben tries to remove Carla's entry: ignored
    ben.send(31, 99, None)
    anna.quiet(0.3)
    assert anna.states[31] is not None
    # Ben leaves: his entry disappears for everyone
    ben.close()
    for p in (anna, carla, late):
        p.pump(lambda p=p: p.states.get(22, 0) is None)
    for p in (anna, carla, late):
        p.close()


def test_server_bundles_pointer_updates(trio):
    """At most 20 distributions per second, even if a client sends much more often."""
    clients, board = trio
    anna, ben = Peer(clients["Anna"], board), Peer(clients["Ben"], board)
    start = time.monotonic()
    for i in range(200):
        ben.send(5, i + 1, {"pointer": {"x": i, "y": 0}})
        time.sleep(0.005)
    anna.pump(lambda: anna.states.get(5, {}).get("pointer", {}).get("x") == 199.0)
    elapsed = time.monotonic() - start
    assert anna.awareness_messages <= 20 * elapsed + 2, (anna.awareness_messages, elapsed)
    anna.close()
    ben.close()


def test_abort_during_pointer_flush_is_a_normal_end(trio, fresh_instance):
    """If a client aborts while the server sends it bundled pointers, the connection ends without a traceback in the
    log (WebSocketDisconnected is a normal end, not an invalid message)."""
    import socket
    clients, board = trio
    for _ in range(5):
        sender = Peer(clients["Anna"], board)
        dying = [Peer(clients["Ben"], board) for _ in range(3)]
        for i in range(30):
            sender.send(77, i + 1, {"pointer": {"x": i, "y": i}})
            if i == 10:
                for d in dying:
                    d.send(90 + dying.index(d), 1, {"pointer": {"x": 1, "y": 1}})
                    d.ws.socket.shutdown(socket.SHUT_RDWR)
                    d.ws.socket.close()
            time.sleep(0.01)
        time.sleep(0.3)
        sender.close()
    time.sleep(0.5)
    log = fresh_instance.log.read_text()
    assert "Traceback" not in log and "invalid message" not in log


def test_text_frame_closes_without_traceback(trio, fresh_instance):
    """A text frame (the protocol knows only binary frames) closes the connection with 4400, without a traceback in
    the log."""
    from websockets.exceptions import ConnectionClosed
    clients, board = trio
    peer = Peer(clients["Anna"], board)
    peer.ws.send("hello")
    with pytest.raises(ConnectionClosed) as closed:
        while True:
            peer.ws.recv(timeout=5)
    assert closed.value.rcvd.code == 4400
    time.sleep(0.3)
    assert "Traceback" not in fresh_instance.log.read_text()


def test_viewer_cannot_flood_pointers(trio):
    clients, board = trio
    anna, carla = Peer(clients["Anna"], board), Peer(clients["Carla"], board)
    for cid in range(100, 300):
        carla.send(cid, 1, {"pointer": {"x": cid, "y": 0}})
    anna.pump(lambda: 100 in anna.states)
    anna.quiet(0.5)
    assert set(anna.states) == {100}
    anna.close()
    carla.close()


def test_many_connections_of_one_viewer_give_five_pointers(trio):
    clients, board = trio
    anna = Peer(clients["Anna"], board)
    carlas = [Peer(clients["Carla"], board) for _ in range(12)]
    for i, c in enumerate(carlas):
        c.send(500 + i, 1, {"pointer": {"x": i, "y": 0}})
    anna.pump(lambda: len(anna.states) >= 5)
    anna.quiet(0.5)
    assert len(anna.states) == 5
    for c in [anna, *carlas]:
        c.close()


def test_eight_guests_of_one_read_link_are_all_listed(trio, fresh_instance):
    """Over the real channel: eight guests of the same read link (locally all from 127.0.0.1) all appear for Anna."""
    from conftest import api_client

    clients, board = trio
    anna = clients["Anna"]
    token = anna.post(f"/api/boards/{board}/read-links",
                      headers={"X-CSRF-Token": anna.get("/api/session").json()["csrfToken"]}).json()["token"]
    viewer = Peer(anna, board)
    guests = []
    for i in range(8):
        g = api_client(fresh_instance.url)
        g.post("/api/read-links/open", json={"token": token}).raise_for_status()
        peer = Peer(g, board)
        peer.send(7000 + i, 1, {"pointer": {"x": i * 10, "y": 5}})
        guests.append((g, peer))
    viewer.pump(lambda: sum(1 for cid in range(7000, 7008) if (viewer.states.get(cid) or {}).get("user")) == 8,
                timeout=5)
    assert all(viewer.states[7000 + i]["user"]["guest"] for i in range(8))
    for g, peer in guests:
        peer.close()
        g.close()
    viewer.close()


def test_waiting_tab_moves_up_when_a_slot_frees(trio):
    """Ben opens the board in six connections; the sixth is over the limit and stays invisible. When Ben closes the
    first one, the sixth appears for Anna with its next message."""
    clients, board = trio
    anna = Peer(clients["Anna"], board)
    tabs = [Peer(clients["Ben"], board) for _ in range(6)]
    for i, tab in enumerate(tabs):
        tab.send(700 + i, 1, {"pointer": {"x": i, "y": 0}})
    anna.pump(lambda: len([c for c in anna.states if 700 <= c < 710 and anna.states[c]]) == 5)
    anna.quiet(0.3)
    assert 705 not in anna.states
    tabs[0].close()
    anna.pump(lambda: anna.states.get(700, 0) is None)
    tabs[5].send(705, 2, {"pointer": {"x": 5, "y": 1}})  # the next message (a mouse movement or a renewal)
    anna.pump(lambda: bool(anna.states.get(705)))
    assert anna.states[705]["user"]["name"] == "Ben"
    for p in (anna, *tabs[1:]):
        p.close()


def test_lonely_client_gets_a_heartbeat_on_its_awareness(trio):
    """A client that is alone on the board and renews its awareness like the browser (every 15 s) gets an empty
    awareness message within HEARTBEAT_S, so that y-websocket does not reconnect after 30 s without a message. Without
    it nothing would arrive after the first sync."""
    from manypens.draw import realtime

    clients, board = trio
    anna = Peer(clients["Anna"], board)
    anna.quiet(0.5)  # the sync and the pointers on joining
    got = []
    end = time.monotonic() + realtime.HEARTBEAT_S + 6
    while time.monotonic() < end and realtime.HEARTBEAT not in got:
        anna.send(41, len(got) + 1, {"pointer": {"x": 1, "y": 1}})  # like the renewal in the browser
        try:
            got.append(anna.ws.recv(timeout=2))
        except TimeoutError:
            got.append(b"")
    assert realtime.HEARTBEAT in got
    anna.close()


def test_silent_client_gets_heartbeats_on_the_clock_of_the_server(trio):
    """A client that sends nothing after joining (a hidden tab whose timers the browser throttles to once a minute)
    still gets the heartbeat every HEARTBEAT_S, well within the 30 s after which y-websocket reconnects."""
    from manypens.draw import realtime

    clients, board = trio
    anna = Peer(clients["Anna"], board)
    joined = time.monotonic()
    beats = []
    end = joined + 3 * realtime.HEARTBEAT_S + 5
    while len(beats) < 3 and (left := end - time.monotonic()) > 0:
        try:
            msg = anna.ws.recv(timeout=left)
        except TimeoutError:
            break
        if msg == realtime.HEARTBEAT:
            beats.append(time.monotonic())
    assert len(beats) == 3, f"{len(beats)} heartbeats in {time.monotonic() - joined:.1f} s without sending anything"
    times = [joined, *beats]
    gaps = [times[i + 1] - times[i] for i in range(len(beats))]
    assert all(gap <= realtime.HEARTBEAT_S + 2 for gap in gaps), gaps
    assert realtime.HEARTBEAT_S + 2 < 30
    anna.close()
