"""The people present on a board get different colors as long as the palette lasts.

A color derived only from a checksum of the identifier (10 colors) would let two people share one. The server
therefore assigns colors per board: the usual color of the person if it is free, otherwise the next free one. The
color stays as long as the person is on the board (several windows: the same color).
"""

import json

from manypens.core import presence


def awareness(cid: int, clock: int, state) -> bytes:
    return presence.encode([(cid, clock, json.dumps(state))])


def colors(board: presence.Board) -> dict[str, str]:
    out = {}
    for entry in board.p.entries.values():
        if entry.state != "null":
            user = json.loads(entry.state)["user"]
            out.setdefault(user["id"], user["color"])
            assert out[user["id"]] == user["color"], "one person, two colors"
    return out


def same_hash_ids(n: int) -> list[str]:
    """n identifiers whose checksum maps to the same color (the case in which two people would collide)."""
    target, found, i = presence.color_for("p0"), [], 0
    while len(found) < n:
        if presence.color_for(f"p{i}") == target:
            found.append(f"p{i}")
        i += 1
    return found


def join(board, cid, ident, owner=None):
    owner = owner or object()
    who = presence.Identity(ident, ident.upper())
    assert board.receive(owner, who, awareness(cid, 1, {"pointer": None}))
    return owner


def test_people_whose_checksums_collide_get_different_colors():
    board = presence.Board()
    a, b = same_hash_ids(2)
    join(board, 1, a)
    join(board, 2, b)
    got = colors(board)
    assert got[a] == presence.color_for(a), "whoever comes first keeps the usual color"
    assert got[a] != got[b]


def test_all_present_people_differ_while_the_palette_lasts():
    board = presence.Board()
    ids = same_hash_ids(len(presence.COLORS))
    for cid, ident in enumerate(ids, start=1):
        join(board, cid, ident)
    assert len(set(colors(board).values())) == len(presence.COLORS)
    # the eleventh person gets a color that is already taken (the palette is exhausted), but a valid one
    join(board, 99, "eleven")
    assert colors(board)["eleven"] in presence.COLORS


def test_several_windows_of_one_person_share_one_color():
    board = presence.Board()
    a, b = same_hash_ids(2)
    join(board, 1, a)
    join(board, 2, b)
    join(board, 3, a)  # second window of a
    assert colors(board)[a] == presence.color_for(a)


def test_color_is_freed_when_a_person_leaves():
    board = presence.Board()
    a, b, c = same_hash_ids(3)
    owner_a = join(board, 1, a)
    join(board, 2, b)
    assert board.drop(owner_a)
    board.take_dirty()
    join(board, 3, c)
    assert colors(board)[c] == presence.color_for(c), "the freed color goes to the next person"


def test_agent_gets_a_free_color_too():
    board = presence.Board()
    a, agent = same_hash_ids(2)
    join(board, 1, a)
    board.put_agent(presence.agent_client_id("k"), presence.Identity(agent, "Agent", agent=True), None, object())
    got = colors(board)
    assert got[a] != got[agent]
    assert board.remove_agent(presence.agent_client_id("k"))
    board.take_dirty()
    assert agent not in board.colors, "the color of the agent that left is free again"
