"""Endurance test for the realtime channel: opening, closing, changing over the channel, changing and reading without
a connection (import, MCP), reading for a PNG, and compacting run randomly mixed and at the same time. At the end no
element is missing, and there was only one document per board at any time.

Part 1 runs in-process against the hub (many overlaps in a short time, fixed random sequences). Part 2 runs against
a real instance: browser clients over the realtime channel and an agent over MCP at once.
"""

import asyncio
import random
import threading
import time
import types
import uuid

import pytest
from pycrdt import Doc
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from conftest import create_database, drop_database
from manypens.core.db import make_engine
from manypens.core.models import Workspace
from manypens.draw import agent_edits, realtime
from manypens.draw.boardio import raw_elements
from manypens.draw.models import Board, BoardUpdate

BOARDS = 3


class FakeWS:
    def __init__(self):
        self.state = types.SimpleNamespace(can_edit=True)

    async def send_bytes(self, data: bytes) -> None:
        await asyncio.sleep(0)  # sending yields to the event loop like a real WebSocket

    async def close(self, code=None) -> None:
        pass


def new_element(x: float) -> tuple[str, bytes]:
    """An update that creates a rectangle, as a client sends it (an independent document)."""
    doc = Doc()
    eid = agent_edits.create(doc, [{"type": "rectangle", "x": x, "y": 0, "width": 10, "height": 10}], set()).ids[0]
    return eid, doc.get_update()


def stored_ids(maker, board_id) -> set[str]:
    doc = Doc()
    with maker() as db:
        for row in db.scalars(select(BoardUpdate.data).where(BoardUpdate.board_id == board_id)
                              .order_by(BoardUpdate.id)):
            doc.apply_update(row)
    return set(raw_elements(doc))


@pytest.fixture
def boards():
    url = create_database()
    engine = make_engine(url)
    maker = sessionmaker(engine)
    ids = []
    with maker() as db, db.begin():
        ws = Workspace(name="w")
        db.add(ws)
        db.flush()
        for i in range(BOARDS):
            b = Board(workspace_id=ws.id, name=f"b{i}")
            db.add(b)
            db.flush()
            ids.append(b.id)
    yield maker, ids
    engine.dispose()
    drop_database(url)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_mixed_concurrent_operations_lose_nothing(boards, seed, monkeypatch):
    maker, board_ids = boards
    monkeypatch.setattr(realtime, "COMPACT_AFTER_IDLE_S", 0.005)  # delayed compaction in the middle of the action
    rnd = random.Random(seed)
    created: dict[uuid.UUID, set[str]] = {b: set() for b in board_ids}
    violations: list[str] = []

    async def scenario():
        hub = realtime.Hub(maker)
        connected: dict[FakeWS, tuple[uuid.UUID, realtime.Room]] = {}

        def check_single_room():
            for _ws, (bid, room) in connected.items():
                if hub.rooms.get(bid) is not room:
                    violations.append(f"connection in a room that is not registered (board {bid})")

        async def worker(n: int):
            for _ in range(60):
                bid = rnd.choice(board_ids)
                op = rnd.choice(["open", "open", "close", "client_edit", "server_edit", "read", "png", "compact"])
                if op == "open":
                    ws = FakeWS()
                    room = await hub.join(bid, ws)
                    connected[ws] = (bid, room)
                elif op == "close":
                    mine = [w for w, (b, _) in connected.items() if b == bid]
                    if mine:
                        ws = rnd.choice(mine)
                        _, room = connected.pop(ws)
                        await hub.leave(room, ws)
                elif op == "client_edit":
                    mine = [w for w, (b, _) in connected.items() if b == bid]
                    if mine:
                        ws = rnd.choice(mine)
                        eid, update = new_element(rnd.uniform(0, 1000))
                        if await hub.apply(connected[ws][1], ws, update):
                            created[bid].add(eid)
                elif op == "server_edit":  # import, MCP draw_create_elements
                    res = await hub.change(bid, lambda doc: agent_edits.create(
                        doc, [{"type": "ellipse", "x": rnd.uniform(0, 1000), "y": 5, "width": 8, "height": 8}],
                        set()))
                    created[bid].update(res.ids)
                elif op == "read":  # export, MCP draw_read_board
                    await hub.read(bid, raw_elements)
                elif op == "png":  # MCP draw_render_png: read the raw data, compute outside
                    raw = await hub.read(bid, raw_elements)
                    await asyncio.sleep(rnd.uniform(0, 0.003))
                    assert isinstance(raw, dict)
                else:
                    room = hub.rooms.get(bid)
                    if room is not None:
                        await hub.compact(room)
                check_single_room()
                await asyncio.sleep(rnd.uniform(0, 0.002))

        await asyncio.gather(*(worker(i) for i in range(8)))
        for ws, (_bid, room) in list(connected.items()):
            await hub.leave(room, ws)
        await asyncio.sleep(0.05)  # pending delayed compactions
        assert not hub.rooms, "all rooms are removed after everyone has left"

    asyncio.run(scenario())
    assert not violations, violations[:5]
    for bid in board_ids:
        missing = created[bid] - stored_ids(maker, bid)
        assert not missing, f"board {bid}: {len(missing)} of {len(created[bid])} elements are missing"
        assert created[bid], "the test has created something on every board"


def test_browsers_and_agent_at_once_lose_nothing(fresh_instance):
    """Part 2, real instance: three people open and close a board again and again and draw, an agent creates elements
    over MCP, reads the board, and renders PNGs, and the board is exported at the same time. At the end two freshly
    connected clients see the same state, and every created element is there."""
    from pycrdt import create_update_message
    from test_realtime_clients import Client

    from board_tools import login
    from conftest import ADMIN_PASSWORD, api_create_accounts, api_create_workspace
    from mcp_client import Agent

    emails = api_create_accounts(fresh_instance, ["Anna", "Ben", "Carla"])
    users = {n: login(fresh_instance.url, e, ADMIN_PASSWORD) for n, e in emails.items()}
    anna = users["Anna"]
    csrf = {"X-CSRF-Token": anna.get("/api/session").json()["csrfToken"]}
    ws_id = api_create_workspace(fresh_instance.url, "Endurance", emails["Anna"],
                                 {emails[name]: "editor" for name in ("Ben", "Carla")})
    board = anna.post(f"/api/workspaces/{ws_id}/boards", json={"name": "Endurance"}, headers=csrf).json()["id"]
    key = anna.post(f"/api/workspaces/{ws_id}/keys", json={"name": "Agent", "role": "editor", "expiresInDays": 1},
                    headers=csrf).json()["key"]
    agent = Agent(fresh_instance.url, key)
    created: set[str] = set()
    lock = threading.Lock()
    errors: list[str] = []
    deadline = time.monotonic() + 25

    def person(user, seed):
        rnd = random.Random(seed)
        while time.monotonic() < deadline:
            client = Client(user, board)
            try:
                client.connect()
                for _ in range(rnd.randint(1, 4)):
                    eid, update = new_element(rnd.uniform(0, 2000))
                    before = client.doc.get_state()
                    client.doc.apply_update(update)
                    client.ws.send(create_update_message(client.doc.get_update(before)))
                    with lock:
                        created.add(eid)
                    time.sleep(rnd.uniform(0, 0.2))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"Client: {exc!r}")
            finally:
                client.close()
            time.sleep(rnd.uniform(0, 0.3))

    def bot(seed):
        rnd = random.Random(seed)
        while time.monotonic() < deadline:
            op = rnd.choice(["create", "create", "read", "png", "export"])
            try:
                if op == "create":
                    res = agent.call("draw_create_elements", {"board_id": board, "elements": [
                        {"type": "diamond", "x": rnd.uniform(0, 2000), "y": 300, "width": 40, "height": 30}]})
                    if not res.is_error:
                        with lock:
                            created.update(res.structured_content["ids"])
                elif op == "read":
                    agent.call("draw_read_board", {"board_id": board})
                elif op == "png":
                    agent.call("draw_render_png", {"board_id": board, "scale": 0.2})
                else:
                    users["Ben"].get(f"/api/boards/{board}/export")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"Agent {op}: {exc!r}")
            time.sleep(rnd.uniform(0, 0.15))

    threads = [threading.Thread(target=person, args=(users[n], i)) for i, n in enumerate(("Anna", "Ben", "Carla"))]
    threads += [threading.Thread(target=bot, args=(10 + i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors[:5]
    time.sleep(1)  # compaction after everyone has left
    a, b = Client(anna, board), Client(users["Ben"], board)
    a.connect()
    b.connect()
    try:
        seen_a, seen_b = set(raw_elements(a.doc)), set(raw_elements(b.doc))
    finally:
        a.close()
        b.close()
    assert seen_a == seen_b, "two clients see the same state (one document per board)"
    missing = created - seen_a
    assert not missing, f"{len(missing)} of {len(created)} elements are missing"
    assert len(created) > 30, f"the test has created enough ({len(created)})"
