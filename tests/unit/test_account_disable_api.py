"""A disabled account cannot sign in; its session is refused on the next request and its open boards are
disconnected at once. Enabling it again allows signing in again; nobody disables their own account."""

import pytest
from test_realtime_clients import Client
from websockets.exceptions import ConnectionClosed

from board_tools import login
from conftest import ADMIN_PASSWORD, api_client, api_create_accounts, api_create_workspace


@pytest.fixture
def team(fresh_instance):
    emails = api_create_accounts(fresh_instance, ["Anna", "Ben"])
    anna = login(fresh_instance.url, emails["Anna"], ADMIN_PASSWORD)
    csrf = {"X-CSRF-Token": anna.get("/api/session").json()["csrfToken"]}
    ws = api_create_workspace(fresh_instance.url, "Team A", emails["Anna"], {emails["Ben"]: "editor"})
    board = anna.post(f"/api/workspaces/{ws}/boards", json={"name": "Sketch"}, headers=csrf).json()["id"]
    admin = api_client(fresh_instance.url)
    admin.post("/api/auth/login", json={"email": "admin@example.test", "password": ADMIN_PASSWORD}).raise_for_status()
    accounts = {a["email"]: a["id"] for a in admin.get("/api/admin/accounts").json()["accounts"]}
    yield fresh_instance, emails, board, admin, accounts
    anna.close()
    admin.close()


def test_disabled_account_loses_session_channel_and_login_until_enabled(team):
    instance, emails, board, admin, accounts = team
    ben = login(instance.url, emails["Ben"], ADMIN_PASSWORD)
    client = Client(ben, board)
    client.connect()
    assert ben.get(f"/api/boards/{board}").status_code == 200

    r = admin.patch(f"/api/admin/accounts/{accounts[emails['Ben']]}", json={"disabled": True})
    assert r.status_code == 200 and r.json()["disabled"] is True

    # open board: disconnected at once with 4401
    with pytest.raises(ConnectionClosed) as closed:
        while True:
            client.ws.recv(timeout=5)
    assert closed.value.rcvd.code == 4401
    # next request with the old session: refused
    assert ben.get(f"/api/boards/{board}").status_code == 401
    assert ben.get("/api/session").json()["account"] is None
    # reconnecting with the old session: refused
    with pytest.raises(Exception):  # noqa: B017
        Client(ben, board).connect()
    # signing in with the correct password: refused like a wrong password, without telling that the account is
    # disabled (test_disabled_account_login)
    fresh = api_client(instance.url)
    r = fresh.post("/api/auth/login", json={"email": emails["Ben"], "password": ADMIN_PASSWORD})
    assert r.status_code == 401 and r.json()["detail"]["code"] == "invalid_credentials"
    accounts_now = {a["email"]: a for a in admin.get("/api/admin/accounts").json()["accounts"]}
    assert accounts_now[emails["Ben"]]["disabled"] is True

    r = admin.patch(f"/api/admin/accounts/{accounts[emails['Ben']]}", json={"disabled": False})
    assert r.status_code == 200 and r.json()["disabled"] is False
    r = fresh.post("/api/auth/login", json={"email": emails["Ben"], "password": ADMIN_PASSWORD})
    assert r.status_code == 200
    again = Client(fresh, board)
    again.connect()  # after enabling the realtime channel works again as well
    again.ws.close()
    fresh.close()
    ben.close()


def test_admin_cannot_disable_self_and_others_cannot_disable_at_all(team):
    instance, emails, board, admin, accounts = team
    r = admin.patch(f"/api/admin/accounts/{accounts['admin@example.test']}", json={"disabled": True})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "cannot_disable_self"
    assert admin.get("/api/admin/status").status_code == 200
    anna = login(instance.url, emails["Anna"], ADMIN_PASSWORD)
    csrf = {"X-CSRF-Token": anna.get("/api/session").json()["csrfToken"]}
    assert anna.patch(f"/api/admin/accounts/{accounts[emails['Ben']]}", json={"disabled": True},
                      headers=csrf).status_code == 403
    assert admin.patch("/api/admin/accounts/00000000-0000-0000-0000-000000000000",
                       json={"disabled": True}).status_code == 404
    without_csrf = login(instance.url, "admin@example.test", ADMIN_PASSWORD)
    assert without_csrf.patch(f"/api/admin/accounts/{accounts[emails['Ben']]}",
                              json={"disabled": True}).status_code == 403
    anna.close()
    without_csrf.close()
