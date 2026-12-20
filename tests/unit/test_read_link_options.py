"""Read links with an expiry time and with a password, and the setting of a workspace that lets agents manage them.

An expired link acts like a revoked one: opening it fails, its cookie no longer gives access, and a connection open
through it ends at the expiry with the close code of a revoked link. A link with a password opens only with it; a
wrong password gets the same answer as a link that does not exist, and attempts count like sign-ins. Links without
either stay valid as before. Only owners set the options and the setting of the workspace.
"""

import json
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import update
from test_realtime_clients import Client
from websockets.exceptions import ConnectionClosed

from board_tools import login, read_elements, write_elements
from conftest import ADMIN_PASSWORD, api_client, api_create_accounts, api_create_workspace
from manypens.core.db import make_engine
from manypens.draw.models import ReadLink

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = json.loads((ROOT / "schema" / "examples" / "example-board.json").read_text(encoding="utf-8"))
PASSWORD = "correct horse battery"


def csrf(c: httpx.Client) -> dict:
    return {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}


@pytest.fixture
def team(fresh_instance):
    emails = api_create_accounts(fresh_instance, ["Anna", "Ben", "Carla", "Dora"])
    users = {n: login(fresh_instance.url, e, ADMIN_PASSWORD) for n, e in emails.items()}
    anna = users["Anna"]
    ws = api_create_workspace(fresh_instance.url, "Team", emails["Anna"],
                              {emails["Ben"]: "editor", emails["Carla"]: "viewer"})
    board = anna.post(f"/api/workspaces/{ws}/boards", json={"name": "Sketch"}, headers=csrf(anna)).json()["id"]
    write_elements(anna, board, EXAMPLE["elements"], EXAMPLE["images"])
    yield fresh_instance, users, ws, board
    for c in users.values():
        c.close()


def create(c: httpx.Client, board: str, **options) -> httpx.Response:
    return c.post(f"/api/boards/{board}/read-links", json=options, headers=csrf(c))


def opened(instance, token: str, password: str | None = None) -> tuple[httpx.Client, httpx.Response]:
    g = api_client(instance.url)
    body = {"token": token} if password is None else {"token": token, "password": password}
    return g, g.post("/api/read-links/open", json=body)


def in_days(days: float) -> str:
    return (datetime.now(UTC) + timedelta(days=days)).isoformat()


def set_expiry(instance, link_id: str, when: datetime) -> None:
    engine = make_engine(instance.database_url)
    with engine.begin() as conn:  # typed columns: the same values on PostgreSQL and SQLite
        conn.execute(update(ReadLink).where(ReadLink.id == uuid.UUID(link_id)).values(expires_at=when))
    engine.dispose()


def test_links_without_options_stay_as_they_were(team):
    instance, users, _, board = team
    anna = users["Anna"]
    # no body at all, as clients before the options send it
    r = anna.post(f"/api/boards/{board}/read-links", headers=csrf(anna))
    assert r.status_code == 201
    link = r.json()
    assert link["expiresAt"] is None and link["password"] is False and link["overMcp"] is False
    g, r = opened(instance, link["token"])
    assert r.status_code == 200 and r.json()["boardId"] == board
    assert g.get(f"/api/boards/{board}/export").status_code == 200
    # a password sent along with a link that has none does not stop it
    assert opened(instance, link["token"], "anything at all")[1].status_code == 200
    g.close()


def test_options_are_checked_and_listed(team):
    instance, users, _, board = team
    anna = users["Anna"]
    for options, code in (({"expiresAt": in_days(-1)}, "expiry_invalid"),
                          ({"expiresAt": in_days(367)}, "expiry_invalid"),
                          ({"password": "short"}, "password_too_short"),
                          ({"password": "x" * 257}, "password_too_long")):
        r = create(anna, board, **options)
        assert r.status_code == 422 and r.json()["detail"]["code"] == code, options
    # a time without a time zone is refused by the schema
    assert create(anna, board, expiresAt="2030-01-01T00:00:00").status_code == 422
    r = create(anna, board, expiresAt=in_days(7), password=PASSWORD)
    assert r.status_code == 201
    link = r.json()
    assert link["password"] is True
    assert abs(datetime.fromisoformat(link["expiresAt"]) - (datetime.now(UTC) + timedelta(days=7))) < timedelta(
        minutes=1)
    listed = anna.get(f"/api/boards/{board}/read-links").json()["links"]
    assert listed == [{k: v for k, v in link.items() if k != "token"}]
    # The database holds neither the token nor the password, only their hashes
    engine = make_engine(instance.database_url)
    with engine.connect() as conn:
        row = conn.execute(ReadLink.__table__.select()).mappings().one()
    engine.dispose()
    assert PASSWORD not in json.dumps({k: str(v) for k, v in row.items()})
    assert row["password_hash"].startswith("$argon2id$")
    # Editors, viewers, and strangers set no options either
    for name, status in (("Ben", 403), ("Carla", 403), ("Dora", 404)):
        assert create(users[name], board, password=PASSWORD).status_code == status, name


def test_expired_link_acts_like_a_revoked_one(team):
    instance, users, _, board = team
    anna = users["Anna"]
    link = create(anna, board, expiresAt=in_days(1)).json()
    kept = create(anna, board).json()
    g, r = opened(instance, link["token"])
    assert r.status_code == 200
    # The link ends in two seconds: a connection opened before ends then, with the code of a revoked link
    set_expiry(instance, link["id"], datetime.now(UTC) + timedelta(seconds=2))
    c = Client(g, board)
    c.connect()
    start = time.monotonic()
    with pytest.raises(ConnectionClosed) as closed:
        while True:
            c.ws.recv(timeout=6)
    assert closed.value.rcvd.code == 4410
    assert 1 < time.monotonic() - start < 5
    # Afterwards: opening fails as for an unknown link, the cookie gives no access, and the list leaves it out
    r = opened(instance, link["token"])[1]
    assert r.status_code == 404 and r.json()["detail"]["code"] == "link_invalid"
    assert g.get(f"/api/boards/{board}/export").status_code == 401
    with pytest.raises(ConnectionClosed) as again:
        Client(g, board).connect()
    assert again.value.rcvd.code == 4403
    assert [x["id"] for x in anna.get(f"/api/boards/{board}/read-links").json()["links"]] == [kept["id"]]
    # Revoking an expired link: there is none to revoke
    assert anna.delete(f"/api/boards/{board}/read-links/{link['id']}", headers=csrf(anna)).status_code == 404
    g.close()


def test_password_is_asked_before_the_cookie(team):
    instance, users, _, board = team
    anna = users["Anna"]
    link = create(anna, board, password=PASSWORD).json()
    # Without the password: no cookie, no board
    g, r = opened(instance, link["token"])
    assert r.status_code == 401 and r.json()["detail"]["code"] == "password_required"
    assert "boardId" not in r.text and "Sketch" not in r.text
    assert g.get(f"/api/boards/{board}/export").status_code == 401
    # A wrong password and an unknown link get the same answer
    wrong = opened(instance, link["token"], "not the password")[1]
    unknown = opened(instance, "u" * 43, PASSWORD)[1]
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json() == {"detail": {"code": "link_or_password_invalid"}}
    # With the password: the board, live and exported
    g, r = opened(instance, link["token"], PASSWORD)
    assert r.status_code == 200 and r.json()["boardId"] == board
    assert g.get(f"/api/boards/{board}/export").status_code == 200
    c = Client(g, board)
    c.connect()
    c.close()
    # Revoking it ends it as any other link
    assert anna.delete(f"/api/boards/{board}/read-links/{link['id']}", headers=csrf(anna)).status_code == 200
    r = opened(instance, link["token"], PASSWORD)[1]
    assert r.status_code == 401 and r.json()["detail"]["code"] == "link_or_password_invalid"
    g.close()


def test_a_cookie_set_by_hand_does_not_skip_the_password(team):
    instance, users, _, board = team
    anna = users["Anna"]
    link = create(anna, board, password=PASSWORD).json()
    plain = create(anna, board).json()
    image_id = next(e["imageId"] for e in read_elements(anna, board).values() if e["type"] == "image")
    # The token alone, in the cookie of today or in the cookie per board of earlier versions, opens nothing
    for name, value in (("mp_read", link["token"]),
                        (f"mp_read_{uuid.UUID(board).hex}", link["token"]),
                        ("mp_read", f"{link['token']}~{'A' * 22}")):
        g = api_client(instance.url)
        g.cookies.set(name, value)
        assert g.get(f"/api/boards/{board}/export").status_code == 401, name
        assert g.get(f"/api/boards/{board}/images/{image_id}").status_code == 401, name
        with pytest.raises(ConnectionClosed) as refused:
            Client(g, board).connect()
        assert refused.value.rcvd.code == 4403, name
        g.close()
    # A link without a password still opens from its token in the cookie, as before
    g = api_client(instance.url)
    g.cookies.set("mp_read", plain["token"])
    assert g.get(f"/api/boards/{board}/export").status_code == 200
    g.close()
    # The cookie set on opening with the password holds a proof of it, and works
    g, r = opened(instance, link["token"], PASSWORD)
    assert r.status_code == 200
    entry = g.cookies.get("mp_read")
    assert entry.startswith(f"{link['token']}~") and PASSWORD not in entry
    assert g.get(f"/api/boards/{board}/images/{image_id}").status_code == 200
    # The proof belongs to its link: on the token of another link it opens nothing
    other = create(anna, board, password=PASSWORD).json()
    h = api_client(instance.url)
    h.cookies.set("mp_read", f"{other['token']}~{entry.split('~')[1]}")
    assert h.get(f"/api/boards/{board}/export").status_code == 401
    h.close()
    g.close()


def test_password_attempts_are_limited_like_sign_ins(team):
    instance, users, _, board = team
    anna = users["Anna"]
    link = create(anna, board, password=PASSWORD).json()
    other = create(anna, board, password=PASSWORD).json()
    limit = 10  # MP_LOGIN_MAX_FAILURES, the default
    for _ in range(limit):
        assert opened(instance, link["token"], "not the password")[1].status_code == 401
    # Above the limit even the right password is refused, until the window is over
    r = opened(instance, link["token"], PASSWORD)[1]
    assert r.status_code == 429 and r.json()["detail"]["code"] == "rate_limited"
    assert int(r.headers["Retry-After"]) > 0
    # An unknown link counts the same way: the answer does not tell it apart
    for _ in range(limit):
        assert opened(instance, "v" * 43, PASSWORD)[1].status_code == 401
    assert opened(instance, "v" * 43, PASSWORD)[1].status_code == 429
    # Another link from the same address is counted on its own
    assert opened(instance, other["token"], PASSWORD)[1].status_code == 200


def test_owners_set_whether_agents_manage_read_links(team):
    instance, users, ws, _ = team
    path = f"/api/workspaces/{ws}/read-link-settings"
    anna = users["Anna"]
    # off by default; every member reads it
    for name in ("Anna", "Ben", "Carla"):
        assert users[name].get(path).json() == {"agents": False}, name
    assert users["Dora"].get(path).status_code == 404
    for name, status in (("Ben", 403), ("Carla", 403), ("Dora", 404)):
        assert users[name].put(path, json={"agents": True}, headers=csrf(users[name])).status_code == status, name
    assert anna.put(path, json={"agents": True}, headers=csrf(anna)).json() == {"agents": True}
    assert users["Ben"].get(path).json() == {"agents": True}
    assert anna.put(path, json={"agents": False}, headers=csrf(anna)).json() == {"agents": False}
    assert anna.get(path).json() == {"agents": False}
    # without the CSRF token: refused
    assert anna.put(path, json={"agents": True}).status_code == 403
