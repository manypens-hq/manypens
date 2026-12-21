"""A board never has two rooms, even when a read without a connection (MCP, export) and a join overlap; compaction
therefore never deletes the updates of another room (no data loss).
"""

import asyncio
import gc
import types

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


class FakeWS:
    def __init__(self):
        self.state = types.SimpleNamespace(can_edit=True)
        self.got: list[bytes] = []

    async def send_bytes(self, data: bytes) -> None:
        self.got.append(data)

    async def close(self, code=None) -> None:
        pass


def element_update(x: float) -> bytes:
    doc = Doc()
    agent_edits.create(doc, [{"type": "rectangle", "x": x, "y": 0, "width": 10, "height": 10}], set())
    return doc.get_update()


@pytest.fixture
def board():
    url = create_database()
    engine = make_engine(url)
    maker = sessionmaker(engine)
    with maker() as db, db.begin():
        ws = Workspace(name="w")
        db.add(ws)
        db.flush()
        b = Board(workspace_id=ws.id, name="b")
        db.add(b)
        db.flush()
        board_id = b.id
    yield maker, board_id
    engine.dispose()
    drop_database(url)


def stored_xs(maker, board_id) -> list[float]:
    doc = Doc()
    with maker() as db:
        for row in db.scalars(select(BoardUpdate.data).where(BoardUpdate.board_id == board_id)
                              .order_by(BoardUpdate.id)):
            doc.apply_update(row)
    return sorted(e["x"] for e in raw_elements(doc).values())


def test_join_during_server_read_uses_the_registered_room(board):
    maker, board_id = board

    async def scenario():
        hub = realtime.Hub(maker)
        a, c = FakeWS(), FakeWS()
        reading = asyncio.create_task(hub.read(board_id, lambda doc: None))
        await asyncio.sleep(0)  # read has created the room and taken the lock
        joining = asyncio.create_task(hub.join(board_id, a))
        await reading
        room_a = await joining
        room_c = await hub.join(board_id, c)
        assert room_a is room_c and hub.rooms.get(board_id) is room_a
        assert await hub.apply(room_a, a, element_update(0))
        assert c.got, "C gets the update from A"
        await hub.apply(room_c, c, element_update(100))
        await hub.compact(room_c)
        await hub.apply(room_a, a, element_update(200))
        await hub.leave(room_a, a)
        await hub.leave(room_c, c)

    asyncio.run(scenario())
    assert stored_xs(maker, board_id) == [0, 100, 200]


def test_two_overlapping_server_reads_and_a_change_share_one_room(board):
    maker, board_id = board

    async def scenario():
        hub = realtime.Hub(maker)
        ws = FakeWS()
        tasks = [asyncio.create_task(hub.read(board_id, lambda doc: None)) for _ in range(3)]
        await asyncio.sleep(0)
        joining = asyncio.create_task(hub.join(board_id, ws))
        changing = asyncio.create_task(hub.change(board_id, lambda doc: agent_edits.create(
            doc, [{"type": "rectangle", "x": 50, "y": 0, "width": 10, "height": 10}], set())))
        await asyncio.gather(*tasks, changing)
        room = await joining
        assert hub.rooms.get(board_id) is room
        assert ws.got, "the connected person sees the change made by the server"
        await hub.leave(room, ws)

    asyncio.run(scenario())
    assert stored_xs(maker, board_id) == [50]


def test_update_that_waited_while_its_sender_left_goes_into_the_current_room(board):
    """An update waits for the lock of its room; meanwhile the same client leaves (aborted connection: the shielded
    update keeps running, the handler calls leave), the room is removed, and a new one is loaded for the board. The
    update must no longer be written into the old room, otherwise compacting the new room deletes it from the
    database. This test runs the sequence in a fixed order."""
    maker, board_id = board

    async def scenario():
        hub = realtime.Hub(maker)
        a, b = FakeWS(), FakeWS()
        old = await hub.join(board_id, a)
        await hub.apply(old, a, element_update(1))
        await hub.leave(old, a)  # the room is removed
        new = await hub.join(board_id, b)  # a new room, loaded from the database
        assert new is not old
        assert await hub.apply(old, a, element_update(2))  # the waiting update from a, with the old room
        await hub.change(board_id, lambda doc: agent_edits.create(
            doc, [{"type": "ellipse", "x": 3, "y": 0, "width": 5, "height": 5}], set()))
        await hub.compact(new)
        assert sorted(e["x"] for e in raw_elements(new.doc).values()) == [1, 2, 3]
        assert b.got, "b gets the update from a"
        await hub.leave(new, b)

    asyncio.run(scenario())
    assert stored_xs(maker, board_id) == [1, 2, 3]


def _element(x: float) -> tuple[str, bytes]:
    doc = Doc()
    eid = agent_edits.create(doc, [{"type": "rectangle", "x": x, "y": 0, "width": 10, "height": 10}], set()).ids[0]
    return eid, doc.get_update()


def _stored_ids(maker, board_id) -> set[str]:
    doc = Doc()
    with maker() as db:
        for row in db.scalars(select(BoardUpdate.data).where(BoardUpdate.board_id == board_id)
                              .order_by(BoardUpdate.id)):
            doc.apply_update(row)
    return set(raw_elements(doc))


def test_cancelled_load_does_not_overwrite_a_room_loaded_later(board):
    """If hub.read is cancelled while loading, the loading thread keeps running. It must not overwrite the room that
    was loaded again and changed in the meantime with the old state."""
    import time

    maker, board_id = board

    class SlowFirstFetch(realtime.Hub):
        slow = True

        def _fetch(self, bid):
            fetched = super()._fetch(bid)
            if self.slow:
                self.slow = False
                time.sleep(0.3)  # a large board: loading takes time
            return fetched

    created: set[str] = set()

    async def scenario():
        hub = SlowFirstFetch(maker)
        reading = asyncio.create_task(hub.read(board_id, raw_elements))
        await asyncio.sleep(0.05)
        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reading
        a = FakeWS()
        room = await hub.join(board_id, a)
        for x in (1, 2, 3):
            eid, upd = _element(x)
            assert await hub.apply(room, a, upd)
            created.add(eid)
            await asyncio.sleep(0.2)  # the old loading thread finishes during this time
        in_room = created <= set(raw_elements(room.doc))
        await hub.leave(room, a)
        return in_room

    assert asyncio.run(scenario())
    assert created <= _stored_ids(maker, board_id)


def test_update_waiting_while_its_account_is_locked_is_not_stored(board):
    """An update that is already waiting for the lock when its account is locked is not stored anymore (as with a
    change of role)."""
    import time
    import uuid as _uuid

    maker, board_id = board
    account = _uuid.uuid4()

    async def scenario():
        hub = realtime.Hub(maker)
        a = FakeWS()
        a.state.account_id = account
        room = await hub.join(board_id, a)
        importing = asyncio.create_task(hub.change(board_id, lambda doc: time.sleep(0.3)))  # holds the lock
        await asyncio.sleep(0.05)
        eid, upd = _element(5)
        applying = asyncio.create_task(hub.apply(room, a, upd))
        await asyncio.sleep(0.01)
        await hub.disconnect_account(account)
        await importing
        return eid, await applying

    eid, applied = asyncio.run(scenario())
    assert not applied and eid not in _stored_ids(maker, board_id)


def test_failed_compaction_after_a_change_keeps_the_result(board, monkeypatch):
    """If compaction fails after a change has been stored, the change still reports success; the updates are kept."""
    maker, board_id = board

    def broken(self, room, state, upto):
        raise RuntimeError("database gone")

    monkeypatch.setattr(realtime.Hub, "_compact", broken)

    async def scenario():
        hub = realtime.Hub(maker)
        for x in (1, 2):
            res = await hub.change(board_id, lambda doc, x=x: agent_edits.create(
                doc, [{"type": "ellipse", "x": x, "y": 0, "width": 5, "height": 5}], set()))
            assert res.ids
        return hub

    hub = asyncio.run(scenario())
    assert not hub.rooms
    assert stored_xs(maker, board_id) == [1, 2]


def test_revoked_key_does_not_reappear_from_a_call_still_running(board):
    """After the key is revoked, a call that was still running does not enter the agent as a participant again."""
    maker, board_id = board

    async def scenario():
        hub = realtime.Hub(maker)
        hub.agent_active(board_id, "k1", "Build agent", {"x": 1, "y": 1})
        hub.agent_gone("k1")
        hub.agent_active(board_id, "k1", "Build agent", {"x": 2, "y": 2})  # the end of the running call
        hub.agent_active(board_id, "k2", "Other", None)
        return {k for agents in hub.agents.values() for k in agents}

    assert asyncio.run(scenario()) == {"k2"}


def test_an_error_of_unbroken_work_whose_caller_is_gone_is_retrieved():
    """Work that runs to its end although its caller was cancelled (a large change of a request the server cancelled
    when it stopped) and that ends with an error: nobody awaits it any more, and the event loop must not report its
    error as never retrieved."""

    async def main() -> list[dict]:
        reported: list[dict] = []
        asyncio.get_running_loop().set_exception_handler(lambda _loop, context: reported.append(context))
        go = asyncio.Event()

        async def work():
            await go.wait()
            raise RuntimeError("given up")

        caller = asyncio.ensure_future(realtime._unbroken(work()))
        await asyncio.sleep(0)
        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller
        go.set()
        while realtime._running:
            await asyncio.sleep(0)
        del caller
        gc.collect()
        return reported

    reported = asyncio.run(main())
    assert not [c for c in reported if "never retrieved" in c.get("message", "")], reported
