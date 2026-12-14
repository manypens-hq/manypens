"""The checks on the realtime channel take the same time per entry however many there are.

- Presence: a new entry of a board is counted against the limits of its account or read link, and
  gets a color, without going through all the entries of the board; 20,000 guests of one read link
  are taken in well within the time. A connection that leaves has its entry found without going
  through the entries of the board either.
- Updates: an entry with several values must have all but its last one deleted; the beginnings of
  the deleted ranges are put in order once per update, not once per entry.

Time limits: in SERIAL_MODULES of tests/conftest.py.
"""

import collections
import json
import random
import time

import pytest
from yenc import Builder

from manypens.core import presence
from manypens.draw import yupdate

MANY = 20_000
# More guests than entries elsewhere: a count that is linear in only one place (the choice of a
# color) still takes several times LIMIT_S
GUESTS = 40_000
LIMIT_S = 2.0
ELEMENT = "6f1c2a3e-1111-4222-8333-944455566677"


def guest(i: int, address: str, link: str = "link:1", per_link: int = GUESTS) -> presence.Identity:
    """A guest as the realtime channel makes one: limits per read link and address, and per link."""
    return presence.Identity(
        f"guest:{i}",
        "Guest",
        True,
        group=f"{link}:{address}",
        max_entries=presence.GUEST_MAX_PER_ADDRESS,
        outer=link,
        outer_max=per_link,
    )


def pointer(cid: int, clock: int = 1) -> bytes:
    return presence.encode([(cid, clock, json.dumps({"pointer": {"x": 1, "y": 2}}))])


def test_many_guests_of_one_read_link_are_taken_in_within_the_time():
    board = presence.Board()
    connections = [object() for _ in range(GUESTS)]
    began = time.perf_counter()
    for i, connection in enumerate(connections):
        assert board.receive(connection, guest(i, f"10.{i // 250}.{i % 250}.1"), pointer(i + 1))
    took = time.perf_counter() - began
    assert len(board.p.entries) == GUESTS
    assert took < LIMIT_S, took
    # The limits still hold: one more guest of the full link gets no entry
    assert board.receive(object(), guest(GUESTS, "10.250.99.1"), pointer(GUESTS + 1))
    assert GUESTS + 1 not in board.p.entries


def test_many_guests_who_leave_one_by_one_are_removed_within_the_time():
    board = presence.Board()
    connections = [object() for _ in range(GUESTS)]
    for i, connection in enumerate(connections):
        board.receive(connection, guest(i, f"10.{i // 250}.{i % 250}.1"), pointer(i + 1))
    board.take_dirty()
    began = time.perf_counter()
    for connection in connections:
        assert board.drop(connection)
    took = time.perf_counter() - began
    assert took < LIMIT_S, took
    assert all(e.state == "null" for e in board.p.entries.values())
    assert len(board.take_dirty()) == GUESTS
    assert not board.p.entries
    assert not board.group_counts
    assert not board.outer_counts
    assert not board.color_counts


def removed_by_a_full_search(board: presence.Board, owner) -> set[int]:
    """The entries a removal of `owner` has to mark: every one it owns that is not removed yet."""
    return {cid for cid, e in board.p.entries.items() if e.owner is owner and e.state != "null"}


def test_a_connection_that_leaves_removes_exactly_its_own_entries():
    """Connections send pointers under their own and under foreign client IDs, remove their entry,
    and agents take over client IDs; when a connection leaves, exactly the entries a search through
    all entries finds are marked as removed, and the answer says whether there were any."""
    rng = random.Random(11)
    board = presence.Board()
    connections: list[tuple[object, presence.Identity]] = []
    for step in range(4000):
        action = rng.random()
        if action < 0.35 or not connections:
            n = rng.randrange(30)
            who = presence.Identity(f"account-{n}", f"Person {n}")
            connection = object()
            connections.append((connection, who))
            board.receive(connection, who, pointer(1 + rng.randrange(40), clock=step))
        elif action < 0.6:
            connection, who = rng.choice(connections)
            cid = 1 + rng.randrange(40)
            state = "null" if rng.random() < 0.2 else json.dumps({"pointer": {"x": 1, "y": 1}})
            board.receive(connection, who, presence.encode([(cid, step, state)]))
        elif action < 0.7:
            cid = 1 + rng.randrange(40)
            board.put_agent(cid, presence.Identity(f"key-{cid}", "Agent"), None, object())
        else:
            connection, _ = connections.pop(rng.randrange(len(connections)))
            expected = removed_by_a_full_search(board, connection)
            before = {cid: e.clock for cid, e in board.p.entries.items()}
            assert board.drop(connection) == bool(expected)
            for cid, e in board.p.entries.items():
                if cid in expected:
                    assert e.state == "null"
                    assert e.clock == before[cid] + 1
                else:
                    assert e.owner is not connection or e.state == "null"
            assert not removed_by_a_full_search(board, connection)
        if rng.random() < 0.3:
            board.take_dirty()


def recount(board: presence.Board) -> tuple[dict, dict, dict, dict]:
    """The counts as they follow from the maps of the board."""
    return (
        dict(collections.Counter(board.groups.values())),
        dict(collections.Counter(board.outers.values())),
        dict(collections.Counter(board.people.values())),
        dict(collections.Counter(board.colors.values())),
    )


def test_the_counts_follow_every_entry_that_comes_and_goes():
    """Guests, members, and agents come, move, and leave in random order; the counts always match
    the entries, a color is free once its person has no entry left, and nothing is left over."""
    rng = random.Random(7)
    board = presence.Board()
    connections: dict[int, tuple[object, presence.Identity]] = {}
    agents: set[int] = set()
    for step in range(3000):
        action = rng.random()
        if action < 0.45 or not connections:
            n = rng.randrange(60)
            if n < 40:
                who = guest(n, f"10.0.0.{n % 7}", link=f"link:{n % 3}", per_link=8)
            else:
                who = presence.Identity(f"account-{n % 9}", f"Person {n % 9}")
            connection = object()
            connections[step] = (connection, who)
            board.receive(connection, who, pointer(10_000 + step))
        elif action < 0.65:
            key = rng.choice(list(connections))
            connection, who = connections[key]
            board.receive(connection, who, pointer(10_000 + key, clock=step))
        elif action < 0.75:
            cid = 1 + rng.randrange(5)
            board.put_agent(
                cid, presence.Identity(f"key-{cid}", "Agent"), {"x": 1, "y": 1}, object()
            )
            agents.add(cid)
        elif action < 0.8 and agents:
            board.remove_agent(agents.pop())
        else:
            connection, _ = connections.pop(rng.choice(list(connections)))
            board.drop(connection)
        if rng.random() < 0.3:
            board.take_dirty()
        groups, outers, people, colors = recount(board)
        assert dict(board.group_counts) == groups
        assert dict(board.outer_counts) == outers
        assert dict(board.person_counts) == people
        assert dict(board.color_counts) == colors
    for connection, _ in connections.values():
        board.drop(connection)
    for cid in agents:
        board.remove_agent(cid)
    board.take_dirty()
    for left in (
        board.group_counts,
        board.outer_counts,
        board.person_counts,
        board.color_counts,
        board.colors,
    ):
        assert not left


def several_values(count: int, kept: int | None = None) -> bytes:
    """One field of an element overwritten `count` times in one update, each time with two values of
    which the first is deleted (as the editor sends overwritten values with an undo history); every
    entry has a deleted range of its own. The entry `kept` keeps its first value."""
    b = Builder(7)
    element = b.map_type("elements", ELEMENT)
    deletes = []
    for i in range(count):
        start = b.clock
        if i == 0:
            b.values(element, "x", [1, 2])
        else:
            b.values(None, None, [1, 2], origin=(7, start - 1))
        if i != kept:
            deletes.append((7, start, 1))
    return b.update(deletes)


def test_an_update_with_many_entries_of_several_values_is_checked_within_the_time():
    update = several_values(MANY)
    began = time.perf_counter()
    parsed = yupdate.parse(update)
    took = time.perf_counter() - began
    assert len(parsed.deletes) == MANY
    assert took < LIMIT_S / 2, took


def test_an_entry_whose_hidden_value_is_not_deleted_is_still_refused():
    yupdate.parse(several_values(50))
    for kept in (0, 25, 49):
        with pytest.raises(yupdate.Invalid, match="several values"):
            yupdate.parse(several_values(50, kept))
