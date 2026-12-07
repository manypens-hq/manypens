"""Control characters in the names and addresses of accounts and in the names of access keys.

A name or an email address is one line of text. With a control character (NUL, tab, line break,
DEL, a C1 control) it is refused with 422 and a code of its own, as the names of workspaces and
boards are: the name of the first account (setup), of a registered account and of an access key
with `name_control_characters`, an email address (setup, invitation, forgotten password, a new
member of a workspace) with `email_invalid`. On PostgreSQL a NUL was an internal error before
(500); nothing is stored. White space at the edges is still trimmed and letters beyond ASCII stay
as they are.

Signing in with such an address fails like signing in with an unknown address (401
invalid_credentials): no account has one, and the answer tells nothing new.
"""

from __future__ import annotations

import httpx
from conftest import ADMIN_PASSWORD, Instance, api_client

CONTROL = {
    "NUL": "\x00",
    "tab": "\t",
    "line break": "\n",
    "carriage return": "\r",
    "DEL": "\x7f",
    "C1 control": "\x85",
}
ADMIN = "admin@example.test"
LETTERS = "Zoë Łukasz 山田"  # beyond ASCII: allowed


def code(r: httpx.Response) -> tuple[int, str]:
    """The status and the code of an answer; the text of an answer without JSON (an internal
    error)."""
    try:
        return r.status_code, r.json()["detail"]["code"]
    except ValueError:
        return r.status_code, r.text[:100]


def test_the_setup_refuses_control_characters(fresh_instance: Instance) -> None:
    client = api_client(fresh_instance.url)
    try:
        setup = {"setupKey": fresh_instance.setup_key, "password": ADMIN_PASSWORD}
        for what, c in CONTROL.items():
            r = client.post("/api/setup", json={**setup, "email": ADMIN, "name": f"Ada{c}Admin"})
            assert code(r) == (422, "name_control_characters"), (what, r.text)
            r = client.post(
                "/api/setup", json={**setup, "email": f"ad{c}min@example.test", "name": "Ada"}
            )
            assert code(r) == (422, "email_invalid"), (what, r.text)
        assert client.get("/api/session").json()["setupRequired"] is True
        r = client.post("/api/setup", json={**setup, "email": ADMIN, "name": f" \t{LETTERS} \n"})
        assert r.status_code == 200, r.text
        assert r.json()["account"]["name"] == LETTERS
    finally:
        client.close()


def setup_admin(instance: Instance) -> httpx.Client:
    admin = api_client(instance.url)
    admin.post(
        "/api/setup",
        json={
            "setupKey": instance.setup_key,
            "email": ADMIN,
            "name": "Ada",
            "password": ADMIN_PASSWORD,
        },
    ).raise_for_status()
    return admin


def test_an_invitation_and_a_registration_refuse_control_characters(
    fresh_instance: Instance,
) -> None:
    admin = setup_admin(fresh_instance)
    guest = api_client(fresh_instance.url)
    try:
        for what, c in CONTROL.items():
            r = admin.post("/api/admin/invitations", json={"email": f"gr{c}ace@example.test"})
            assert code(r) == (422, "email_invalid"), (what, r.text)
        assert admin.get("/api/admin/invitations").json()["invitations"] == []

        r = admin.post("/api/admin/invitations", json={"email": "grace@example.test"})
        assert r.status_code == 201, r.text
        token = r.json()["link"].split("#token=")[1]
        for what, c in CONTROL.items():
            r = guest.post(
                "/api/auth/register",
                json={"token": token, "name": f"Grace{c}Hopper", "password": ADMIN_PASSWORD},
            )
            assert code(r) == (422, "name_control_characters"), (what, r.text)
        check = guest.post("/api/invitations/check", json={"token": token})
        assert check.json() == {"email": "grace@example.test"}, "the invitation is still valid"
        r = guest.post(
            "/api/auth/register",
            json={"token": token, "name": f"  {LETTERS}\t", "password": ADMIN_PASSWORD},
        )
        assert r.status_code == 200, r.text
        assert r.json()["account"]["name"] == LETTERS
    finally:
        guest.close()
        admin.close()


def test_a_key_name_with_a_control_character_is_refused(fresh_instance: Instance) -> None:
    admin = setup_admin(fresh_instance)
    try:
        ws = admin.post("/api/workspaces", json={"name": "Team"}).json()["id"]
        keys = f"/api/workspaces/{ws}/keys"
        for what, c in CONTROL.items():
            r = admin.post(
                keys, json={"name": f"Agent{c}One", "role": "editor", "expiresInDays": 1}
            )
            assert code(r) == (422, "name_control_characters"), (what, r.text)
        assert admin.get(keys).json()["keys"] == []
        r = admin.post(keys, json={"name": f" {LETTERS} ", "role": "editor", "expiresInDays": 1})
        assert r.status_code == 201, r.text
        assert [k["name"] for k in admin.get(keys).json()["keys"]] == [LETTERS]
    finally:
        admin.close()


def test_a_forgotten_password_refuses_an_address_with_a_control_character(
    fresh_instance: Instance,
) -> None:
    client = api_client(fresh_instance.url)
    try:
        for what, c in CONTROL.items():
            r = client.post(
                "/api/auth/password-reset/request", json={"email": f"ad{c}min@example.test"}
            )
            assert code(r) == (422, "email_invalid"), (what, r.text)
    finally:
        client.close()


def test_a_new_member_with_a_control_character_in_the_address_is_refused(
    fresh_instance: Instance,
) -> None:
    admin = setup_admin(fresh_instance)
    try:
        ws = admin.post("/api/workspaces", json={"name": "Team"}).json()["id"]
        members = f"/api/workspaces/{ws}/members"
        before = admin.get(f"/api/workspaces/{ws}").json()
        for what, c in CONTROL.items():
            r = admin.post(members, json={"email": f"gr{c}ace@example.test", "role": "editor"})
            assert code(r) == (422, "email_invalid"), (what, r.text)
        # an address without an account, as before
        r = admin.post(members, json={"email": "grace@example.test", "role": "editor"})
        assert code(r) == (404, "no_addable_account")
        assert admin.get(f"/api/workspaces/{ws}").json() == before
    finally:
        admin.close()


def test_signing_in_with_a_control_character_fails_like_an_unknown_address(
    fresh_instance: Instance,
) -> None:
    setup_admin(fresh_instance).close()
    client = api_client(fresh_instance.url)
    try:
        login = "/api/auth/login"
        unknown = client.post(login, json={"email": "nobody@example.test", "password": "x" * 12})
        assert code(unknown) == (401, "invalid_credentials")
        for what, c in CONTROL.items():
            r = client.post(
                login, json={"email": f"ad{c}min@example.test", "password": ADMIN_PASSWORD}
            )
            assert code(r) == code(unknown), (what, r.text)
        r = client.post(login, json={"email": ADMIN, "password": ADMIN_PASSWORD})
        assert r.status_code == 200, r.text
    finally:
        client.close()
