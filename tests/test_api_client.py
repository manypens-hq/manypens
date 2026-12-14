"""The API client of the tests (conftest.api_client) sends the CSRF token with every changing
request, also after signing out: without a session the token is checked against the CSRF cookie,
which the client fetches together with the token."""

from conftest import ADMIN_PASSWORD, Instance, api_client

ADMIN = "admin@example.test"


def test_the_client_signs_in_and_changes_again_after_signing_out(
    instance_without_mail: Instance,
) -> None:
    client = api_client(instance_without_mail.url)
    try:
        setup = {
            "setupKey": instance_without_mail.setup_key,
            "email": ADMIN,
            "name": "Ada Admin",
            "password": ADMIN_PASSWORD,
        }
        assert client.post("/api/setup", json=setup).status_code == 200
        assert client.post("/api/auth/logout").status_code == 200
        r = client.post("/api/auth/login", json={"email": ADMIN, "password": ADMIN_PASSWORD})
        assert r.status_code == 200, r.text
        r = client.patch("/api/account", json={"language": "de"})
        assert r.status_code == 200, r.text
        assert r.json()["language"] == "de"
    finally:
        client.close()
