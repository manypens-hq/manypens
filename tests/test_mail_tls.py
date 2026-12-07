"""Mail over TLS: STARTTLS (smtp_tls "starttls") and implicit TLS ("tls") reach a real TLS server.

The server of the tests (smtp_test_server) has a certificate for `localhost` from an authority of
the tests, which only the test trusts (SSL_CERT_FILE, read by ssl.create_default_context of the
product). The product checks the certificate and its name as with every other mail server: a name
that the certificate does not name, or an authority it does not trust, is a failed mail
(MailError; an invitation answers 502 mail_failed), never an error of the server (500). So is a
value that smtplib refuses with ValueError (a name of a host that is no valid IDNA).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from smtp_test_server import ANSWER, CertificateAuthority, MailServer
from sqlalchemy import func, select

from manypens.core import auth
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.mail import MailError, send_mail
from manypens.core.models import Invitation
from manypens.main import create_app

ADMIN = {"email": "admin@example.test", "name": "Ada", "password": "a-really-long-password"}
MODES = ["starttls", "tls"]


@pytest.fixture
def authority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CertificateAuthority:
    """The authority of the tests, trusted by this test only."""
    made = CertificateAuthority(tmp_path / "authority")
    monkeypatch.setenv("SSL_CERT_FILE", str(made.ca_file))
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    return made


@pytest.fixture
def servers(authority: CertificateAuthority) -> Iterator[dict[str, MailServer]]:
    """A server with STARTTLS and one with implicit TLS, both with the certificate for localhost."""
    made = {
        "starttls": MailServer([ANSWER], tls=authority.server_context()),
        "tls": MailServer([ANSWER], tls=authority.server_context(), implicit_tls=True),
    }
    try:
        yield made
    finally:
        for server in made.values():
            server.close()


def settings_for(
    server: MailServer, mode: str, host: str = "localhost", **more: object
) -> Settings:
    return Settings(
        secret_key="k" * 64,
        smtp_host=host,
        smtp_port=server.port,
        smtp_tls=mode,
        smtp_from="manypens@example.test",
        **more,
    )


@pytest.mark.parametrize("mode", MODES)
def test_a_mail_goes_out_over_tls(servers: dict[str, MailServer], mode: str) -> None:
    server = servers[mode]
    send_mail(settings_for(server, mode), "anna@example.test", "Hello", "Body of the mail")
    assert len(server.messages) == 1
    assert server.tls_mails == 1  # the mail itself went over TLS
    assert b"Body of the mail" in server.messages[0]


@pytest.mark.parametrize("mode", MODES)
def test_a_certificate_for_another_name_is_a_failed_mail(
    servers: dict[str, MailServer], mode: str
) -> None:
    """127.0.0.1 is the same server, but its certificate names localhost only."""
    server = servers[mode]
    with pytest.raises(MailError, match="SSLCertVerificationError"):
        send_mail(settings_for(server, mode, host="127.0.0.1"), "anna@example.test", "Hi", "Body")
    assert server.messages == []


@pytest.mark.parametrize("mode", MODES)
def test_a_certificate_of_an_authority_that_is_not_trusted_is_a_failed_mail(
    servers: dict[str, MailServer], mode: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Without the authority of the tests among the trusted ones the certificate is refused."""
    other = CertificateAuthority(tmp_path / "other")
    monkeypatch.setenv("SSL_CERT_FILE", str(other.ca_file))
    server = servers[mode]
    with pytest.raises(MailError, match="SSLCertVerificationError"):
        send_mail(settings_for(server, mode), "anna@example.test", "Hello", "Body")
    assert server.messages == []


@pytest.mark.parametrize("mode", [*MODES, "none"])
def test_a_value_smtplib_refuses_with_value_error_is_a_failed_mail(
    servers: dict[str, MailServer], mode: str
) -> None:
    settings = settings_for(servers["tls"], mode, host="mail..example.test")
    with pytest.raises(MailError, match=r"^Unicode"):
        send_mail(settings, "anna@example.test", "Hello", "Body")


@pytest.mark.parametrize("mode", MODES)
def test_an_invitation_is_mailed_over_tls_and_a_wrong_name_answers_502(
    servers: dict[str, MailServer], mode: str, clean_db: str
) -> None:
    server = servers[mode]
    for host, status in (("localhost", 201), ("127.0.0.1", 502)):
        settings = settings_for(
            server,
            mode,
            host=host,
            database_url=clean_db,
            base_url="http://testserver",
        )
        app = create_app(settings, announce_setup_key=False)
        engine = make_engine(clean_db)
        try:
            with TestClient(app, raise_server_exceptions=False) as admin:
                if status == 201:
                    key = auth.ensure_setup_key(engine)
                    setup = {"setupKey": key, **ADMIN}
                    assert admin.post("/api/setup", json=setup, headers=csrf(admin)).is_success
                else:
                    login = {"email": ADMIN["email"], "password": ADMIN["password"]}
                    assert admin.post("/api/auth/login", json=login, headers=csrf(admin)).is_success
                answer = admin.post(
                    "/api/admin/invitations",
                    json={"email": f"{mode}-{status}@example.test"},
                    headers=csrf(admin),
                )
                assert answer.status_code == status, answer.text
                if status == 502:
                    assert answer.json()["detail"] == {"code": "mail_failed"}
            with engine.connect() as db:
                stored = db.scalar(select(func.count()).select_from(Invitation))
        finally:
            engine.dispose()
        assert stored == 1  # the failed one was not kept
    assert len(server.messages) == 1
    assert server.tls_mails == 1


def csrf(client: TestClient) -> dict:
    return {"X-CSRF-Token": client.get("/api/session").json()["csrfToken"]}
