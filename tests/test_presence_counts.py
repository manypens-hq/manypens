"""The limits of presence count each connection that holds an entry once, under its own account
or read link, also when a client ID that one connection removed is taken by a connection of
another account: the client ID is chosen by the browser, so anyone can send one that was used
before. Once every connection has left, nothing is counted any more."""

import collections
import json
import random

from manypens.core import presence


def state(x: int = 1) -> str:
    return json.dumps({"pointer": {"x": x, "y": 2}})


def send(board: presence.Board, connection, who: presence.Identity, cid: int, clock: int, raw: str):
    assert board.receive(connection, who, presence.encode([(cid, clock, raw)]))


def guest(n: int, link: str) -> presence.Identity:
    return presence.Identity(
        f"guest:{n}",
        "Guest",
        True,
        group=f"{link}:10.0.0.1",
        max_entries=presence.GUEST_MAX_PER_ADDRESS,
        outer=link,
        outer_max=presence.GUEST_MAX_PER_LINK,
    )


def test_a_client_id_taken_by_another_account_is_counted_for_that_account_only():
    board = presence.Board()
    alice, bob = presence.Identity("alice", "Alice"), presence.Identity("bob", "Bob")
    first, second = object(), object()
    send(board, first, alice, 7, 1, state())
    send(board, first, alice, 7, 2, "null")  # the first connection removes its own entry
    board.take_dirty()
    send(board, second, bob, 7, 3, state())  # and another account takes the same client ID
    assert board.p.entries[7].owner is second
    assert dict(board.group_counts) == {"alice": 1, "bob": 1}
    board.drop(first)
    assert dict(board.group_counts) == {"bob": 1}
    board.drop(second)
    board.take_dirty()
    assert not board.group_counts
    assert not board.p.entries


def test_the_limit_of_an_account_is_not_used_up_by_client_ids_taken_again():
    """Each round, a connection of the account removes its entry and one of another account takes
    the client ID; after all of them have left, the account still gets as many entries as before."""
    board = presence.Board()
    alice, mallory = presence.Identity("alice", "Alice"), presence.Identity("mallory", "Mallory")
    for round_ in range(presence.GROUP_MAX_ENTRIES):
        mine, theirs = object(), object()
        send(board, mine, alice, 100 + round_, 1, state())
        send(board, mine, alice, 100 + round_, 2, "null")
        board.take_dirty()
        send(board, theirs, mallory, 100 + round_, 3, state())
        board.drop(mine)
        board.drop(theirs)
        board.take_dirty()
    tabs = [object() for _ in range(presence.GROUP_MAX_ENTRIES)]
    for n, tab in enumerate(tabs):
        send(board, tab, alice, 200 + n, 1, state())
    assert sorted(board.p.entries) == [200 + n for n in range(presence.GROUP_MAX_ENTRIES)]


def test_a_client_id_of_a_guest_taken_by_a_guest_of_another_read_link():
    board = presence.Board()
    first, second = object(), object()
    send(board, first, guest(1, "link:a"), 9, 1, state())
    send(board, first, guest(1, "link:a"), 9, 2, "null")
    board.take_dirty()
    send(board, second, guest(2, "link:b"), 9, 3, state())
    assert dict(board.outer_counts) == {"link:a": 1, "link:b": 1}
    board.drop(first)
    board.drop(second)
    assert not board.outer_counts
    assert not board.group_counts


def test_the_counts_follow_the_connections_when_client_ids_are_shared():
    """Connections of several accounts and read links remove their entries, take client IDs of a
    small common pool, and leave in random order; the counts always equal those of the connections
    that hold an entry, and nothing is left over at the end."""
    rng = random.Random(23)
    board = presence.Board()
    live: list[tuple[object, presence.Identity]] = []
    for step in range(5000):
        action = rng.random()
        if action < 0.3 or not live:
            n = rng.randrange(40)
            who = guest(n, f"link:{n % 3}") if n < 15 else presence.Identity(f"a{n % 6}", "A")
            live.append((object(), who))
            connection = live[-1][0]
        else:
            connection, who = rng.choice(live)
        if action < 0.8:
            raw = "null" if rng.random() < 0.35 else state(step)
            send(board, connection, who, 1 + rng.randrange(6), step, raw)
        else:
            board.drop(connection)
            live = [(c, w) for c, w in live if c is not connection]
        if rng.random() < 0.4:
            board.take_dirty()
        holding = [(c, w) for c, w in live if id(c) in board.owned]
        assert dict(board.group_counts) == dict(
            collections.Counter(w.limit_key for _, w in holding)
        )
        assert dict(board.outer_counts) == dict(
            collections.Counter(w.outer for _, w in holding if w.outer)
        )
    for connection, _ in live:
        board.drop(connection)
    board.take_dirty()
    assert not board.group_counts
    assert not board.outer_counts
    assert not board.person_counts
    assert not board.colors
