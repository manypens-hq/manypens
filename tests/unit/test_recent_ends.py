"""What the realtime hubs remember about ended sessions, revoked access keys, and revoked read links
is forgotten after RecentEnds.KEPT_S: long enough for a connection or a call that was checked before
the end and acts only afterward, and the tables do not grow while the server runs."""

import asyncio
import uuid

from manypens.core import realtime as foundation
from manypens.core.realtime import RecentEnds
from manypens.draw import realtime

KEPT_S = RecentEnds.KEPT_S


class Clock:
    def __init__(self) -> None:
        self.now = 5000.0

    def __call__(self) -> float:
        return self.now


def with_clock(table: RecentEnds) -> Clock:
    clock = Clock()
    table.clock = clock
    return clock


def test_ended_sessions_count_until_their_time_and_are_forgotten_then():
    hub = foundation.Hub(None)
    clock = with_clock(hub.sessions_ended)
    checked_at = clock.now - 1  # a connection checked its session just before the end
    accounts = [uuid.uuid4() for _ in range(1000)]
    for account in accounts:
        assert asyncio.run(hub.end_sessions(account)) == 0
    assert all(hub.session_ended_since(a, checked_at) for a in accounts)
    assert not hub.session_ended_since(accounts[0], clock.now + 1)  # checked after the end
    clock.now += KEPT_S - 1
    assert hub.session_ended_since(accounts[-1], checked_at)
    clock.now += 1
    assert not hub.session_ended_since(accounts[0], checked_at)
    later = uuid.uuid4()
    asyncio.run(hub.end_sessions(later))
    assert len(hub.sessions_ended) == 1  # the others are gone from the table
    assert hub.session_ended_since(later, checked_at)


def test_revoked_keys_keep_their_agents_away_until_their_time_and_are_forgotten_then():
    async def scenario() -> None:
        hub = foundation.Hub(None)
        clock = with_clock(hub.revoked_keys)
        board = uuid.uuid4()
        keys = [str(uuid.uuid4()) for _ in range(1000)]
        for key in keys:
            hub.agent_gone(key)
        # A call that was still running when its key was revoked does not show its agent again
        hub.agent_active(board, keys[0], "Agent", None)
        assert board not in hub.agents
        clock.now += KEPT_S
        hub.agent_gone("another")
        assert len(hub.revoked_keys) == 1
        assert keys[0] not in hub.revoked_keys
        for agents in hub.agents.values():
            for agent in agents.values():
                if agent.timer:
                    agent.timer.cancel()

    asyncio.run(scenario())


def test_revoked_read_links_close_late_connections_until_their_time_and_are_forgotten_then():
    hub = realtime.Hub(None)
    clock = with_clock(hub.revoked_links)
    links = [uuid.uuid4() for _ in range(1000)]
    for link in links:
        assert asyncio.run(hub.disconnect_read_link(link)) == 0
    assert all(link in hub.revoked_links for link in links)
    clock.now += KEPT_S - 1
    assert links[-1] in hub.revoked_links
    clock.now += 1
    assert links[0] not in hub.revoked_links
    asyncio.run(hub.disconnect_read_link(uuid.uuid4()))
    assert len(hub.revoked_links) == 1


def test_an_item_that_ends_again_is_kept_from_its_last_end():
    table = RecentEnds()
    clock = with_clock(table)
    table.add("a")
    table.add("b")
    clock.now += KEPT_S / 2
    table.add("a")  # again: counted from now, and now after "b"
    clock.now += KEPT_S / 2
    table.add("c")
    assert "b" not in table
    assert "a" in table
    assert table.at("a") == clock.now - KEPT_S / 2
    assert list(table.ended) == ["a", "c"]
