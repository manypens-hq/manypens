"""Access keys for MCP. Owners create them with a name, a role and an expiry and revoke them; the plaintext appears
exactly once; the database holds only the hash; editors, viewers and outsiders may do none of this."""

import hashlib
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import inspect, text

from board_tools import login
from conftest import ADMIN_PASSWORD, api_create_accounts, api_create_workspace
from manypens.core.db import make_engine


def csrf(c: httpx.Client) -> dict:
    return {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}


@pytest.fixture
def team(fresh_instance):
    emails = api_create_accounts(fresh_instance, ["Anna", "Ben", "Carla", "Dora"])
    users = {n: login(fresh_instance.url, e, ADMIN_PASSWORD) for n, e in emails.items()}
    ws = api_create_workspace(fresh_instance.url, "Team A", emails["Anna"],
                              {emails["Ben"]: "editor", emails["Carla"]: "viewer"})
    yield fresh_instance, users, ws
    for c in users.values():
        c.close()


def create(c: httpx.Client, ws: str, **body) -> httpx.Response:
    return c.post(f"/api/workspaces/{ws}/keys", json={"name": "Build agent", "role": "editor", "expiresInDays": 30,
                                                      **body}, headers=csrf(c))


def dump_database(url: str) -> bytes:
    """All rows of all tables as bytes (text and binary columns), to search for a plaintext."""
    engine = make_engine(url)
    out = []
    with engine.connect() as conn:
        tables = inspect(conn).get_table_names()
        for table in tables:
            for row in conn.execute(text(f'SELECT * FROM "{table}"')):
                for value in row:
                    out.append(value if isinstance(value, bytes | memoryview) else str(value).encode())
    engine.dispose()
    return b"\n".join(bytes(v) for v in out)


def test_owner_creates_key_shown_once_and_listed_without_plaintext(team):
    instance, users, ws = team
    anna = users["Anna"]
    r = create(anna, ws)
    assert r.status_code == 201, r.text
    key = r.json()
    token = key["key"]
    assert token.startswith("mp_") and len(token) >= 40
    assert key["name"] == "Build agent" and key["role"] == "editor" and key["status"] == "active"
    assert key["prefix"] == token[:9]
    expires = datetime.fromisoformat(key["expiresAt"])
    assert abs(expires - (datetime.now(UTC) + timedelta(days=30))) < timedelta(minutes=5)
    listed = anna.get(f"/api/workspaces/{ws}/keys").json()["keys"]
    assert [k["id"] for k in listed] == [key["id"]]
    assert {"name", "role", "expiresAt", "prefix", "status"} <= set(listed[0]) and "key" not in listed[0]
    assert token not in anna.get(f"/api/workspaces/{ws}/keys").text


def test_only_hash_in_database(team):
    instance, users, ws = team
    token = create(users["Anna"], ws).json()["key"]
    dump = dump_database(instance.database_url)
    assert token.encode() not in dump
    assert token[9:].encode() not in dump  # not without the prefix either
    assert hashlib.sha256(token.encode()).hexdigest().encode() in dump
    log = instance.log.read_bytes()
    assert token.encode() not in log


def test_revoke_sets_status(team):
    instance, users, ws = team
    anna = users["Anna"]
    key = create(anna, ws).json()
    r = anna.delete(f"/api/workspaces/{ws}/keys/{key['id']}", headers=csrf(anna))
    assert r.status_code == 200 and r.json()["status"] == "revoked"
    listed = anna.get(f"/api/workspaces/{ws}/keys").json()["keys"]
    assert listed[0]["status"] == "revoked" and listed[0]["revokedAt"]


@pytest.mark.parametrize("body, code", [({"name": " "}, "name_invalid"), ({"name": "x" * 101}, "name_invalid"),
                                        ({"role": "owner"}, "role_invalid"), ({"expiresInDays": 0}, "expiry_invalid"),
                                        ({"expiresInDays": 366}, "expiry_invalid")])
def test_invalid_input(team, body, code):
    instance, users, ws = team
    r = create(users["Anna"], ws, **body)
    assert r.status_code == 422 and r.json()["detail"]["code"] == code


@pytest.mark.parametrize("who, status", [("Ben", 403), ("Carla", 403), ("Dora", 404)])
def test_others_cannot_create_see_or_revoke(team, who, status):
    instance, users, ws = team
    key = create(users["Anna"], ws).json()
    user = users[who]
    assert create(user, ws).status_code == status
    assert user.get(f"/api/workspaces/{ws}/keys").status_code == status
    assert user.delete(f"/api/workspaces/{ws}/keys/{key['id']}", headers=csrf(user)).status_code == status
    listed = users["Anna"].get(f"/api/workspaces/{ws}/keys").json()["keys"]
    assert len(listed) == 1 and listed[0]["status"] == "active"
