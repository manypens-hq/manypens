"""The realtime channel only accepts updates that are stored the way the editor stores them and that stay inside
the schema manypens-board/v1.

Every attack is sent by a foreign client over its own connection to a real server process. Expected for each attack:
close code 4422, nothing distributed to the second participant, nothing stored. Afterwards the room, the database
and a newly connected client agree, the second participant keeps working, and a valid element at the limits of the
format goes through.
"""

import sqlalchemy as sa
from pycrdt import Map, YSyncMessageType, create_sync_message, create_update_message

from board_tools import login, read_elements, write_elements
from channel_attacks import (
    FH,
    HIDDEN,
    LAB,
    OK,
    STYLE,
    TXT,
    as_map,
    attacks,
    attempt,
    channel,
    db_state,
    drain,
    el,
    new,
    tx,
)
from conftest import ADMIN_PASSWORD, api_create_accounts, api_create_workspace
from manypens.core.db import make_engine


def test_every_attack_is_refused_with_4422_not_distributed_and_not_stored(fresh_instance):
    instance = fresh_instance
    emails = api_create_accounts(instance, ["Anna", "Ben"])
    anna = login(instance.url, emails["Anna"], ADMIN_PASSWORD)
    csrf = {"X-CSRF-Token": anna.get("/api/session").json()["csrfToken"]}
    ws_id = api_create_workspace(instance.url, "Team A", emails["Anna"], {emails["Ben"]: "editor"})
    board_id = anna.post(f"/api/workspaces/{ws_id}/boards", json={"name": "Sketch"}, headers=csrf).json()["id"]
    write_elements(anna, board_id, [{**el(OK), "style": STYLE}, {**el(FH, "freehand"), "style": STYLE},
                                    {**el(TXT, "text"), "style": STYLE},
                                    {**el(LAB, label={"text": "a", "fontSize": 20}), "style": STYLE}])
    before, _ = db_state(instance.database_url)
    ben = login(instance.url, emails["Ben"], ADMIN_PASSWORD)

    failures = []
    with channel(ben, board_id) as (obs, odoc):  # the second participant stays in the room all the time
        drain(obs, 0.3)
        for name, make in attacks():
            code = attempt(anna, board_id, make)
            got = [m for m in drain(obs, 0.4) if m[0] == 0]  # sync messages to the participant
            stored, roots = db_state(instance.database_url)
            if code != 4422:
                failures.append(f"{name}: close code {code}")
            if got:
                failures.append(f"{name}: distributed to the second participant ({len(got)} messages)")
            if stored != before or roots != ["elements"]:
                failures.append(f"{name}: stored (roots {roots}, {len(stored)} elements)")
        assert not failures, "\n".join(failures)

        # Room (over a new connection) and database agree, hidden values are nowhere
        room = read_elements(anna, board_id)
        stored, _ = db_state(instance.database_url)
        assert room == stored == before
        eng = make_engine(instance.database_url)
        with eng.connect() as conn:
            blobs = b"".join(bytes(r[0]) for r in conn.execute(sa.text("select data from draw_board_updates")))
        eng.dispose()
        assert not any(h.encode() in blobs for h in HIDDEN), "hidden value in the database"

        # The second participant is untouched and keeps storing
        before_state = odoc.get_state()
        mine = new()
        with odoc.transaction():
            odoc.get("elements", type=Map)[mine] = as_map(el(mine, x=-1_000_000_000, y=1_000_000_000))
        obs.send(create_update_message(odoc.get_update(before_state)))
        obs.send(create_sync_message(odoc))
        while True:  # answer to sync step 1: connection open, update accepted
            msg = obs.recv(timeout=8)
            if msg[0] == 0 and msg[1] == YSyncMessageType.SYNC_STEP2:
                break

    # A valid element at the limits of the format is accepted and distributed to others
    edge = new()
    with channel(ben, board_id) as (watcher, _):
        drain(watcher, 0.2)
        code = attempt(anna, board_id, tx(lambda e, d: e.__setitem__(edge, as_map(el(
            edge, "text", x=1_000_000_000, y=-1_000_000_000, width=1_000_000_000, height=0, z=1e300,
            angle=6.283185307179586 - 1e-9, seed=2**31 - 1, groupIds=[new() for _ in range(32)],
            text="t" * 10_000, fontSize=200)))))
        assert code == "open"
        assert [m for m in drain(watcher, 0.5) if m[0] == 0], "valid element not distributed"
    final = read_elements(anna, board_id)
    stored, _ = db_state(instance.database_url)
    assert final == stored and mine in stored and edge in stored
    assert stored[edge]["x"] == 1_000_000_000 and len(stored[edge]["text"]) == 10_000
    assert anna.get(f"/api/boards/{board_id}/export").headers.get("X-Manypens-Skipped", "0") == "0"
    anna.close()
    ben.close()


def test_deleted_hidden_values_reach_neither_participants_nor_database(fresh_instance):
    """Updates with deleted hidden values are accepted like the updates of the editor, but only the checked
    difference of the shadow copy is stored and distributed; the deleted 2 MB arrive nowhere."""
    from channel_attacks import SECRET, cleaned, raw

    instance = fresh_instance
    emails = api_create_accounts(instance, ["Anna", "Ben"])
    anna = login(instance.url, emails["Anna"], ADMIN_PASSWORD)
    csrf = {"X-CSRF-Token": anna.get("/api/session").json()["csrfToken"]}
    ws_id = api_create_workspace(instance.url, "Team A", emails["Anna"], {emails["Ben"]: "editor"})
    board_id = anna.post(f"/api/workspaces/{ws_id}/boards", json={"name": "Sketch"}, headers=csrf).json()["id"]
    ben = login(instance.url, emails["Ben"], ADMIN_PASSWORD)
    probe = SECRET[:1000].encode()
    with channel(ben, board_id) as (obs, _):
        drain(obs, 0.3)
        for name, update in cleaned():
            assert attempt(anna, board_id, raw(update)) == "open", name
            got = b"".join(m for m in drain(obs, 0.5) if m[0] == 0)
            assert got, f"{name}: valid part not distributed"
            assert probe not in got and len(got) < 10_000, f"{name}: hidden value distributed ({len(got)} bytes)"
    eng = make_engine(instance.database_url)
    with eng.connect() as conn:
        blobs = b"".join(bytes(r[0]) for r in conn.execute(sa.text("select data from draw_board_updates")))
    eng.dispose()
    assert probe not in blobs, "hidden value in the database"
    stored, _ = db_state(instance.database_url)
    assert read_elements(anna, board_id) == stored
    assert sorted(e["seed"] for e in stored.values()) == [7, 7]  # two elements are visible with seed 7; one is deleted
    anna.close()
    ben.close()
