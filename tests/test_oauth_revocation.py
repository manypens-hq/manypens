"""How OAuth connections end (manypens.core.oauth, manypens.core.apikeys): the person who connected
one disconnects it, the owners of its workspace see it among the keys and revoke it, and the
platform revokes it when its account can no longer stand behind it. Every revocation is in the
action log with its reason; the tokens of the connection stop working at once."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from oauth_site import Site, open_site
from sqlalchemy import select

from manypens.core import passwords
from manypens.core.models import Account, AgentAction, ApiKey


@pytest.fixture
def site(clean_db: str) -> Iterator[Site]:
    with open_site(clean_db) as site:
        yield site


def revocations(site: Site) -> list[tuple[str | None, str, str | None, str | None]]:
    """(name of the key, actor, reason, account) of each revocation in the action log, oldest
    first."""
    with site.db() as db:
        rows = db.scalars(
            select(AgentAction).where(AgentAction.action == "key_revoked").order_by(AgentAction.id)
        ).all()
        return [(a.key_name, a.actor_kind, a.message, a.account_name) for a in rows]


def works(site: Site, token: str) -> bool:
    return site.mcp(token).status_code == 200


def make_owner(site: Site, person: str) -> None:
    anna = site.browsers["Anna"]
    r = anna.patch(
        f"/api/workspaces/{site.team}/members/{site.accounts[person]}",
        json={"role": "owner"},
        headers=site.csrf(anna),
    )
    assert r.status_code == 200, r.text


def new_key(site: Site, person: str, name: str = "Script") -> dict[str, Any]:
    browser = site.browsers[person]
    r = browser.post(
        f"/api/workspaces/{site.team}/keys",
        json={"name": name, "role": "editor", "expiresInDays": 30},
        headers=site.csrf(browser),
    )
    assert r.status_code in (200, 201), r.text
    key: dict[str, Any] = r.json()
    return key


# --- The connections of the signed-in account -----------------------------------------------------


def test_a_person_lists_their_own_active_connections(site: Site) -> None:
    site.connect(site.register(client_name="Notes app"), person="Ben", role="viewer")
    used = site.connect(site.register(client_name="Writer"), person="Ben")
    site.connect(site.register(client_name="Annas app"), person="Anna")
    assert works(site, used["access_token"])
    r = site.browsers["Ben"].get("/api/oauth/connections")
    assert r.status_code == 200
    rows = r.json()["connections"]
    assert [c["client"] for c in rows] == ["Writer", "Notes app"]
    writer = rows[0]
    assert writer["redirectHost"] == "client.example.test"
    assert writer["workspace"] == {"id": site.team, "name": "Team"}
    assert writer["role"] == "editor"
    assert writer["status"] == "active"
    assert writer["lastUsedAt"] is not None
    assert rows[1]["lastUsedAt"] is None
    assert {"connectedAt", "expiresAt", "id"} <= set(writer)
    assert site.anonymous().get("/api/oauth/connections").status_code == 401


def test_a_person_disconnects_their_own_connection_and_nobody_elses(site: Site) -> None:
    tokens = site.connect(person="Ben")
    key = site.connection()
    anna, ben = site.browsers["Anna"], site.browsers["Ben"]
    # Another person, even an owner of the workspace, does not find it on this route
    r = anna.delete(f"/api/oauth/connections/{key.id}", headers=site.csrf(anna))
    assert r.status_code == 404
    # Nor an access key
    access_key = new_key(site, "Anna")
    r = anna.delete(f"/api/oauth/connections/{access_key['id']}", headers=site.csrf(anna))
    assert r.status_code == 404
    assert works(site, access_key["key"])
    # Without the CSRF token nothing happens
    assert ben.delete(f"/api/oauth/connections/{key.id}").status_code == 403
    assert works(site, tokens["access_token"])
    r = ben.delete(f"/api/oauth/connections/{key.id}", headers=site.csrf(ben))
    assert r.status_code == 200
    assert r.json()["status"] == "revoked"
    assert not works(site, tokens["access_token"])
    assert ben.get("/api/oauth/connections").json()["connections"] == []
    assert revocations(site) == [("Test client", "account", "by_hand", "Ben")]
    # Again: no second entry
    assert ben.delete(f"/api/oauth/connections/{key.id}", headers=site.csrf(ben)).status_code == 200
    assert len(revocations(site)) == 1


# --- The connections among the keys of a workspace ------------------------------------------------


def test_owners_see_connections_among_the_keys_and_revoke_them(site: Site) -> None:
    tokens = site.connect(site.register(client_name="Notes app"), person="Ben")
    access_key = new_key(site, "Anna")
    anna = site.browsers["Anna"]
    r = anna.get(f"/api/workspaces/{site.team}/keys")
    assert r.status_code == 200
    keys = {k["name"]: k for k in r.json()["keys"]}
    connection = keys["Notes app"]
    assert connection["kind"] == "oauth"
    assert connection["client"] == "Notes app"
    assert connection["redirectHost"] == "client.example.test"
    assert connection["prefix"] == "oauth"
    assert connection["createdBy"] == "Ben"
    assert connection["role"] == "editor"
    assert keys["Script"]["kind"] == "key"
    assert "client" not in keys["Script"]
    assert access_key["id"] == keys["Script"]["id"]
    # Only owners list keys
    ben = site.browsers["Ben"]
    assert ben.get(f"/api/workspaces/{site.team}/keys").status_code == 403
    r = anna.delete(f"/api/workspaces/{site.team}/keys/{connection['id']}", headers=site.csrf(anna))
    assert r.status_code == 200, r.text
    assert not works(site, tokens["access_token"])
    assert works(site, access_key["key"])
    assert revocations(site) == [("Notes app", "account", "by_hand", "Anna")]


def test_connections_are_not_counted_as_keys(site: Site) -> None:
    site.connect(person="Anna")
    anna = site.browsers["Anna"]
    workspace = anna.get(f"/api/workspaces/{site.team}").json()
    (me,) = [m for m in workspace["members"] if m["name"] == "Anna"]
    assert me["activeKeys"] == 0
    new_key(site, "Anna")
    workspace = anna.get(f"/api/workspaces/{site.team}").json()
    (me,) = [m for m in workspace["members"] if m["name"] == "Anna"]
    assert me["activeKeys"] == 1


# --- Revoked by the platform ----------------------------------------------------------------------


def test_a_lowered_role_revokes_the_connections_above_it(site: Site) -> None:
    anna = site.browsers["Anna"]
    member = f"/api/workspaces/{site.team}/members/{site.accounts['Ben']}"
    make_owner(site, "Ben")
    key = new_key(site, "Ben")
    editor = site.connect(site.register(client_name="Writer"), person="Ben", role="editor")
    viewer = site.connect(site.register(client_name="Reader"), person="Ben", role="viewer")
    # Owner to editor: the access key goes (only owners have keys), both connections stay
    r = anna.patch(member, json={"role": "editor"}, headers=site.csrf(anna))
    assert r.status_code == 200
    assert not works(site, key["key"])
    assert works(site, editor["access_token"])
    assert works(site, viewer["access_token"])
    # Editor to viewer: the editor connection goes, the viewer connection stays
    r = anna.patch(member, json={"role": "viewer"}, headers=site.csrf(anna))
    assert r.status_code == 200
    assert not works(site, editor["access_token"])
    assert works(site, viewer["access_token"])
    assert revocations(site) == [
        ("Script", "system", "owner_role_removed", None),
        ("Writer", "system", "role_lowered", None),
    ]
    # A higher role again revives nothing
    r = anna.patch(member, json={"role": "editor"}, headers=site.csrf(anna))
    assert r.status_code == 200
    assert not works(site, editor["access_token"])


def test_a_raised_role_revokes_nothing(site: Site) -> None:
    anna = site.browsers["Anna"]
    tokens = site.connect(person="Carla", role="viewer")
    member = f"/api/workspaces/{site.team}/members/{site.accounts['Carla']}"
    for role in ("editor", "owner"):
        r = anna.patch(member, json={"role": role}, headers=site.csrf(anna))
        assert r.status_code == 200
    assert works(site, tokens["access_token"])
    assert revocations(site) == []


def test_removal_from_the_workspace_revokes_the_connections_there(site: Site) -> None:
    anna = site.browsers["Anna"]
    tokens = site.connect(person="Ben")
    r = anna.delete(
        f"/api/workspaces/{site.team}/members/{site.accounts['Ben']}", headers=site.csrf(anna)
    )
    assert r.status_code == 200
    assert not works(site, tokens["access_token"])
    assert revocations(site) == [("Test client", "system", "removed_from_workspace", None)]


def test_disabling_the_account_revokes_its_connections_for_good(site: Site) -> None:
    ada = site.browsers["Ada"]
    tokens = site.connect(person="Ben")
    account = f"/api/admin/accounts/{site.accounts['Ben']}"
    r = ada.patch(account, json={"disabled": True}, headers=site.csrf(ada))
    assert r.status_code == 200
    assert r.json()["revokedKeys"] == 1
    assert not works(site, tokens["access_token"])
    r = ada.patch(account, json={"disabled": False}, headers=site.csrf(ada))
    assert r.status_code == 200
    assert not works(site, tokens["access_token"])
    assert site.refresh(tokens["client"], tokens["refresh_token"]).status_code == 400
    assert revocations(site) == [("Test client", "system", "account_disabled", "Ben")]


def reset_password(site: Site, token: str) -> dict[str, Any]:
    browser = site.anonymous("198.51.100.77")
    csrf = browser.get("/api/session").json()["csrfToken"]
    r = browser.post(
        "/api/auth/password-reset",
        json={"token": token, "password": "another-long-password"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r.status_code == 200, r.text
    answer: dict[str, Any] = r.json()
    return answer


@pytest.mark.parametrize("how", ["mail", "administrator"])
def test_a_password_reset_revokes_the_connections_and_keeps_the_keys(site: Site, how: str) -> None:
    key = new_key(site, "Anna")
    tokens = site.connect(person="Anna")
    other = site.connect(person="Ben")
    if how == "administrator":
        ada = site.browsers["Ada"]
        r = ada.post(
            f"/api/admin/accounts/{site.accounts['Anna']}/reset-link", headers=site.csrf(ada)
        )
        assert r.status_code == 200, r.text
        token = r.json()["link"].split("#token=", 1)[1]
    else:
        # The token of the mail a reset request sends
        with site.db() as db:
            account = db.get(Account, site.accounts["Anna"])
            assert account is not None
            token = passwords.new_reset(db, account)
            db.commit()
    answer = reset_password(site, token)
    assert answer["accessKeysRemainValid"] is True
    assert not works(site, tokens["access_token"])
    assert site.refresh(tokens["client"], tokens["refresh_token"]).status_code == 400
    assert works(site, key["key"])
    assert works(site, other["access_token"])
    assert revocations(site) == [("Test client", "system", "password_reset", "Anna")]


def test_a_reset_without_keys_says_so_even_with_connections(site: Site) -> None:
    site.connect(person="Ben")
    with site.db() as db:
        account = db.get(Account, site.accounts["Ben"])
        assert account is not None
        token = passwords.new_reset(db, account)
        db.commit()
    assert reset_password(site, token)["accessKeysRemainValid"] is False
    with site.db() as db:
        rows = db.scalars(select(ApiKey).where(ApiKey.revoked_at.is_(None))).all()
    assert rows == []
