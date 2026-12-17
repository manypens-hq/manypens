"""Keys of an account are revoked when the account is disabled, removed from the workspace, or no longer an owner
there. The member list and the account list state the number of affected keys beforehand, and every automatic
revocation is recorded in the action log."""

import threading
import time
import uuid

from sqlalchemy import update
from test_workspaces import add, app, team  # noqa: F401  (fixtures)

from manypens.core.models import Account
from manypens.draw import realtime


def new_key(user, ws: str, name: str) -> dict:
    r = user.post(f"/api/workspaces/{ws}/keys", {"name": name, "role": "editor", "expiresInDays": 30})
    assert r.status_code == 201, r.text
    return r.json()


def key_status(owner, ws: str, key_id: str) -> str:
    return next(k["status"] for k in owner.get(f"/api/workspaces/{ws}/keys").json()["keys"] if k["id"] == key_id)


def revocations(owner, ws: str) -> list[dict]:
    return [a for a in owner.get(f"/api/workspaces/{ws}/agent-log").json()["actions"] if a["result"] == "revoked"]


def member(owner, ws: str, name: str) -> dict:
    return next(m for m in owner.get(f"/api/workspaces/{ws}").json()["members"] if m["name"] == name)


def promote_ben(anna, ws: str) -> None:
    ben_id = member(anna, ws, "Ben")["accountId"]
    assert anna.patch(f"/api/workspaces/{ws}/members/{ben_id}", {"role": "owner"}).status_code == 200


def test_demoting_an_owner_revokes_his_keys_in_that_workspace(team, monkeypatch):  # noqa: F811
    ws, anna, ben, carla, dora = team
    gone: list[str] = []
    monkeypatch.setattr(realtime.Hub, "agent_gone", lambda self, key_id, agent_id=None: gone.append(key_id))
    promote_ben(anna, ws)
    key = new_key(ben, ws, "Ben's agent")
    assert member(anna, ws, "Ben")["activeKeys"] == 1  # the interface asks for confirmation with this number
    ben_id = member(anna, ws, "Ben")["accountId"]
    assert anna.patch(f"/api/workspaces/{ws}/members/{ben_id}", {"role": "editor"}).status_code == 200
    assert key_status(anna, ws, key["id"]) == "revoked"
    assert member(anna, ws, "Ben")["activeKeys"] == 0
    logged = revocations(anna, ws)
    assert [(a["keyName"], a["action"], a["message"], a["accountName"]) for a in logged] == [
        ("Ben's agent", "key_revoked", "owner_role_removed", None)
    ]
    assert gone == [key["id"]]


def test_removing_a_member_revokes_only_his_keys(team):  # noqa: F811
    ws, anna, ben, carla, dora = team
    promote_ben(anna, ws)
    bens = new_key(ben, ws, "Ben's agent")
    annas = new_key(anna, ws, "Anna's agent")
    ben_id = member(anna, ws, "Ben")["accountId"]
    assert anna.delete(f"/api/workspaces/{ws}/members/{ben_id}").status_code == 200
    assert key_status(anna, ws, bens["id"]) == "revoked"
    assert key_status(anna, ws, annas["id"]) == "active"
    assert [(a["action"], a["message"], a["accountName"]) for a in revocations(anna, ws)] == [
        ("key_revoked", "removed_from_workspace", None)
    ]


def test_changing_roles_without_keys_logs_nothing(team):  # noqa: F811
    ws, anna, ben, carla, dora = team
    carla_id = member(anna, ws, "Carla")["accountId"]
    assert anna.patch(f"/api/workspaces/{ws}/members/{carla_id}", {"role": "editor"}).status_code == 200
    assert anna.delete(f"/api/workspaces/{ws}/members/{carla_id}").status_code == 200
    assert revocations(anna, ws) == []


def test_disabling_an_account_revokes_its_keys_in_every_workspace(team, app):  # noqa: F811
    ws, anna, ben, carla, dora = team
    ws2 = anna.post("/api/workspaces", {"name": "Team B"}).json()["id"]
    k1, k2 = new_key(anna, ws, "Agent A"), new_key(anna, ws2, "Agent B")
    with app.state.sessionmaker() as db, db.begin():  # Dora becomes an admin
        db.execute(update(Account).where(Account.email == "dora@example.test").values(is_admin=True))
    accounts = {a["email"]: a for a in dora.get("/api/admin/accounts").json()["accounts"]}
    assert accounts["anna@example.test"]["activeKeys"] == 2
    anna_id = uuid.UUID(accounts["anna@example.test"]["id"])
    r = dora.patch(f"/api/admin/accounts/{anna_id}", {"disabled": True})
    assert r.status_code == 200 and r.json()["revokedKeys"] == 2 and r.json()["activeKeys"] == 0
    # Anna is disabled; Ben (an editor) sees no keys, so the status comes straight from the database
    from manypens.core.models import AgentAction, ApiKey

    with app.state.sessionmaker() as db:
        keys = {str(k.id): k for k in db.query(ApiKey).all()}
        assert keys[k1["id"]].revoked_at is not None and keys[k2["id"]].revoked_at is not None
        logged = db.query(AgentAction).filter(AgentAction.result == "revoked").all()
        assert sorted(a.key_name for a in logged) == ["Agent A", "Agent B"]
        assert all((a.action, a.message, a.account_name) == ("key_revoked", "account_disabled", "Anna") for a in logged)


def test_log_names_the_disabled_account_next_to_the_reason_code(team, app):  # noqa: F811
    """The action log reports a code as the reason and the name of the disabled account in a field of its own."""
    ws, anna, ben, carla, dora = team
    promote_ben(anna, ws)
    new_key(ben, ws, "Ben's agent")
    with app.state.sessionmaker() as db, db.begin():  # Dora becomes an admin
        db.execute(update(Account).where(Account.email == "dora@example.test").values(is_admin=True))
    accounts = {a["email"]: a for a in dora.get("/api/admin/accounts").json()["accounts"]}
    r = dora.patch(f"/api/admin/accounts/{accounts['ben@example.test']['id']}", {"disabled": True})
    assert r.status_code == 200 and r.json()["revokedKeys"] == 1
    assert [(a["keyName"], a["action"], a["message"], a["accountName"]) for a in revocations(anna, ws)] == [
        ("Ben's agent", "key_revoked", "account_disabled", "Ben")
    ]


def test_only_the_revocation_of_a_disabled_account_carries_an_account_name(team, app):  # noqa: F811
    """Entries of tool calls keep their message unchanged, even if it looks like a reason code with a name, and
    carry no account name."""
    from manypens.core.models import AgentAction

    ws, anna, ben, carla, dora = team
    with app.state.sessionmaker() as db, db.begin():
        for message in ("account_disabled:Anna", "account_disabled", None):
            db.add(AgentAction(workspace_id=uuid.UUID(ws), actor_kind="key", key_id=None, key_name="Agent",
                               key_prefix="mp_x", tool="draw", action="draw_create_elements", item_ids=[],
                               result="error", message=message))
    logged = anna.get(f"/api/workspaces/{ws}/agent-log").json()["actions"]
    assert sorted(((a["message"] or ""), a["accountName"]) for a in logged) == [
        ("", None), ("account_disabled", None), ("account_disabled:Anna", None)
    ]


def test_key_created_while_being_demoted_does_not_survive(team, app, monkeypatch):  # noqa: F811
    """If Ben is demoted exactly between the first role check and the creation of a key, the creation fails; no
    valid key of a non-owner remains."""
    from sqlalchemy import select

    from manypens.core import apikeys
    from manypens.core.models import ApiKey, Membership

    ws, anna, ben, carla, dora = team
    promote_ben(anna, ws)
    ben_id = uuid.UUID(member(anna, ws, "Ben")["accountId"])
    original = apikeys._owner

    def owner_then_demoted(db, me, workspace_id):
        original(db, me, workspace_id)
        with app.state.sessionmaker() as other, other.begin():  # concurrent request: Anna demotes Ben
            m = other.get(Membership, (workspace_id, ben_id), with_for_update=True)
            apikeys.revoke_keys_of(other, ben_id, workspace_id, apikeys.REASON_OWNER_ROLE_REMOVED)
            m.role = "editor"

    monkeypatch.setattr(apikeys, "_owner", owner_then_demoted)
    r = ben.post(f"/api/workspaces/{ws}/keys", {"name": "Leftover key", "role": "editor", "expiresInDays": 30})
    assert r.status_code == 403, r.text
    with app.state.sessionmaker() as db:
        active = db.scalars(select(ApiKey).where(ApiKey.created_by == ben_id, ApiKey.revoked_at.is_(None))).all()
    assert active == []


def _create_key_slowly(ben, ws: str, monkeypatch) -> tuple[threading.Thread, list]:
    """Ben creates a key; between the locked check of his role and the commit the creation takes 0.3 s. Returns the
    running thread, once the check is done, and the list that receives the response."""
    from manypens.core import apikeys

    checked = threading.Event()
    original = apikeys.new_key

    def slow_key() -> str:
        checked.set()
        time.sleep(0.3)
        return original()

    monkeypatch.setattr(apikeys, "new_key", slow_key)
    result: list = []
    thread = threading.Thread(target=lambda: result.append(
        ben.post(f"/api/workspaces/{ws}/keys", {"name": "Racing key", "role": "editor", "expiresInDays": 30})))
    thread.start()
    assert checked.wait(timeout=30), "the key creation did not reach the check"
    return thread, result


def _active_keys_of(app, account: uuid.UUID) -> list:  # noqa: F811
    from sqlalchemy import select

    from manypens.core.models import ApiKey

    with app.state.sessionmaker() as db:
        return db.scalars(select(ApiKey).where(ApiKey.created_by == account, ApiKey.revoked_at.is_(None))).all()


def test_demoting_an_owner_while_he_creates_a_key_revokes_it(team, app, monkeypatch):  # noqa: F811
    """The creation of a key and the demotion of its owner at the same time: the demotion waits for the lock the
    creation holds and then revokes the new key. No valid key of a non-owner remains."""
    ws, anna, ben, carla, dora = team
    promote_ben(anna, ws)
    ben_id = uuid.UUID(member(anna, ws, "Ben")["accountId"])
    thread, result = _create_key_slowly(ben, ws, monkeypatch)
    try:
        r = anna.patch(f"/api/workspaces/{ws}/members/{ben_id}", {"role": "editor"})
    finally:
        thread.join()
    assert r.status_code == 200, r.text
    assert result[0].status_code == 201, result[0].text  # created first, revoked right after
    assert _active_keys_of(app, ben_id) == []


def test_disabling_an_account_while_it_creates_a_key_revokes_it(team, app, monkeypatch):  # noqa: F811
    """The same for disabling the account in the admin area."""
    ws, anna, ben, carla, dora = team
    promote_ben(anna, ws)
    with app.state.sessionmaker() as db, db.begin():
        db.execute(update(Account).where(Account.name == "Anna").values(is_admin=True))
    ben_id = uuid.UUID(member(anna, ws, "Ben")["accountId"])
    thread, result = _create_key_slowly(ben, ws, monkeypatch)
    try:
        r = anna.patch(f"/api/admin/accounts/{ben_id}", {"disabled": True})
    finally:
        thread.join()
    assert r.status_code == 200, r.text
    assert result[0].status_code == 201, result[0].text  # created first, revoked right after
    assert _active_keys_of(app, ben_id) == []


def test_a_revocation_of_the_platform_names_the_system_as_actor_and_the_key_it_is_about(team):  # noqa: F811
    """The platform revokes the key, not the key itself: the entry has the actor kind system without an ID, the tool
    core, and the revoked key in keyId."""
    ws, anna, ben, carla, dora = team
    promote_ben(anna, ws)
    key = new_key(ben, ws, "Ben's agent")
    ben_id = member(anna, ws, "Ben")["accountId"]
    assert anna.patch(f"/api/workspaces/{ws}/members/{ben_id}", {"role": "editor"}).status_code == 200
    (entry,) = revocations(anna, ws)
    assert (entry["actorKind"], entry["actorId"], entry["tool"], entry["action"], entry["keyId"]) == (
        "system", None, "core", "key_revoked", key["id"])
    assert (entry["targetId"], entry["targetName"], entry["itemIds"]) == (None, None, [])


def test_a_revocation_by_hand_names_the_owner_as_actor_and_the_key_it_is_about(team, app):  # noqa: F811
    """An owner revokes a key by hand: the entry has the actor kind account with the ID of the owner and her name at
    that time, the tool core, the code key_revoked with the reason by_hand, and the revoked key in keyId. Revoking
    the key again records nothing more."""
    ws, anna, ben, carla, dora = team
    key = new_key(anna, ws, "Research agent")
    other = new_key(anna, ws, "Other agent")
    anna_id = anna.get("/api/session").json()["account"]["id"]
    assert anna.delete(f"/api/workspaces/{ws}/keys/{key['id']}").status_code == 200
    (entry,) = revocations(anna, ws)
    assert (entry["actorKind"], entry["actorId"], entry["accountName"], entry["tool"], entry["action"],
            entry["result"], entry["message"]) == (
        "account", anna_id, "Anna", "core", "key_revoked", "revoked", "by_hand")
    assert (entry["keyId"], entry["keyName"], entry["keyPrefix"]) == (key["id"], "Research agent", key["prefix"])
    assert (entry["targetId"], entry["targetName"], entry["itemIds"]) == (None, None, [])
    assert anna.delete(f"/api/workspaces/{ws}/keys/{key['id']}").status_code == 200  # already revoked
    assert len(revocations(anna, ws)) == 1
    assert key_status(anna, ws, other["id"]) == "active"
    # The name at that time: a later name of the account does not change the entry
    with app.state.sessionmaker() as db, db.begin():
        db.execute(update(Account).where(Account.email == "anna@example.test").values(name="Anna Example"))
    assert revocations(anna, ws)[0]["accountName"] == "Anna"


def test_concurrent_revocations_of_one_key_are_recorded_once(team, app, monkeypatch):  # noqa: F811
    """Two owners revoke the same key at the same moment: one entry. The second request reads the key only after
    the first has committed (the key is locked while it is revoked)."""
    from manypens.core import apikeys

    ws, anna, ben, carla, dora = team
    promote_ben(anna, ws)
    key = new_key(anna, ws, "Research agent")
    arrived = threading.Event()
    go_on = threading.Event()
    original = apikeys.utcnow

    calls = []

    def held_now():
        calls.append(1)
        if len(calls) == 1:  # the first revocation, between its check and its commit
            arrived.set()
            go_on.wait(5)
        return original()

    monkeypatch.setattr(apikeys, "utcnow", held_now)
    results: list = []

    def first():
        results.append(anna.delete(f"/api/workspaces/{ws}/keys/{key['id']}").status_code)

    t = threading.Thread(target=first)
    t.start()
    assert arrived.wait(5)  # the first revocation holds the key between its check and its commit
    second = threading.Thread(target=lambda: results.append(
        ben.delete(f"/api/workspaces/{ws}/keys/{key['id']}").status_code))
    second.start()
    time.sleep(0.5)  # the second one waits for the lock meanwhile
    go_on.set()
    t.join(10)
    second.join(10)
    assert results == [200, 200]
    assert [(a["actorKind"], a["accountName"]) for a in revocations(anna, ws)] in (
        [("account", "Anna")], [("account", "Ben")])


def test_the_codes_of_the_revocations_are_described_at_the_action_log():
    """Every reason code a revocation writes into `message` is described in the docstring of AgentAction, next to the
    code of the action itself, so that whoever reads the model learns what the column can hold."""
    from manypens.core import apikeys
    from manypens.core.models import AgentAction

    codes = [v for k, v in vars(apikeys).items() if k.startswith("REASON_")] + [apikeys.REVOCATION]
    assert len(codes) >= 5
    doc = " ".join(AgentAction.__doc__.split())
    assert [c for c in codes if f"`{c}`" not in doc] == []
