"""The name of this host that a mail gives the mail server (EHLO) is the one smtplib found before
(socket.getfqdn, or the address of the host as a literal if that name has no domain), and a mail
whose lookup of it hangs is stopped like every other mail.

smtplib looks the name up itself when the client is made without local_hostname, out of reach of
manypens.core.mail.stop_sending; a name of the host that is not in /etc/hosts makes it wait for a
name server. The product looks it up in a daemon thread (manypens.core.mail._stoppable) and gives it
to smtplib as local_hostname.

Here the lookup that hangs is put in by the test only:
- in this process (monkeypatch), socket.getfqdn or, for a name of the host without a domain,
  socket.gethostbyname: stop_sending ends the mail at once with MailError;
- in the process of `manypens serve`, socket.getfqdn (a sitecustomize module in a folder of the
  test, through PYTHONPATH): it hangs once a file of the test exists. An invitation whose lookup
  hangs when the server stops is stopped within the time of the stop, with one warning without an
  address, and the invitations are as they were before its request.

Time limits: in SERIAL_MODULES of tests/conftest.py.
"""

from __future__ import annotations

import contextlib
import os
import re
import signal
import smtplib
import socket
import sqlite3
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from conftest import (
    MANYPENS_COMMAND,
    _free_port,
    api_client,
    cli_environment,
    register_instance,
    unregister_instance,
)
from smtp_test_server import ANSWER, CertificateAuthority, MailServer

from manypens import cli
from manypens.core import mail
from manypens.core.config import Settings

PASSWORD = "a-really-long-password"
ADMIN = "admin@example.test"
INVITEE = "invitee@example.test"
# The whole stop (cli.SHUTDOWN_GRACE_S, 8 s) with a reserve, below the 10 s of Docker
STOP_LIMIT_S = 9
# A lookup of the own name that never ends once the file HANG exists
SITECUSTOMIZE = """
import os
import socket
import threading

_getfqdn = socket.getfqdn


def getfqdn(name=""):
    if os.path.exists(os.environ["HANG_FILE_OF_THE_TEST"]):
        threading.Event().wait()
    return _getfqdn(name)


socket.getfqdn = getfqdn
"""


def wait_for(condition: Callable[[], bool], seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


@pytest.mark.parametrize("name", ["of this machine", "with a domain", "without a domain"])
@pytest.mark.parametrize("mode", ["none", "tls"])
def test_the_name_in_ehlo_is_the_name_smtplib_finds(
    mode: str, name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The name is the one smtplib.SMTP finds itself, as before: socket.getfqdn() if it has a
    domain (many mail servers refuse a name without one), else the address of the host as a
    literal. Besides the name of this machine, both kinds of name are given by the test."""
    if name == "with a domain":
        monkeypatch.setattr(socket, "getfqdn", lambda _name="": "client.mail-test.example")
    elif name == "without a domain":
        monkeypatch.setattr(socket, "getfqdn", lambda _name="": "client")
        monkeypatch.setattr(socket, "gethostbyname", lambda _name: "192.0.2.7")
    expected = smtplib.SMTP(timeout=1).local_hostname  # found by smtplib itself
    authority = CertificateAuthority(tmp_path / "authority")
    monkeypatch.setenv("SSL_CERT_FILE", str(authority.ca_file))
    server = MailServer(
        [ANSWER],
        tls=authority.server_context() if mode == "tls" else None,
        implicit_tls=mode == "tls",
    )
    try:
        settings = Settings(
            secret_key="k" * 64, smtp_host="localhost", smtp_port=server.port, smtp_tls=mode
        )
        mail.send_mail(settings, INVITEE, "Hello", "Body")
    finally:
        server.close()
    assert len(server.messages) == 1
    assert server.hellos == [expected]
    if name == "with a domain":
        assert expected == "client.mail-test.example"
    elif name == "without a domain":
        assert expected == "[192.0.2.7]"


@pytest.mark.parametrize("hanging", ["getfqdn", "gethostbyname"])
def test_stop_sending_ends_a_mail_whose_lookup_of_the_own_name_never_ends(
    hanging: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Either lookup may wait for a name server: socket.getfqdn, and socket.gethostbyname, which
    finds the address of the host when its name has no domain."""
    asked = threading.Event()
    release = threading.Event()

    def never_answers(name: str = "") -> str:
        asked.set()
        release.wait()  # a name server that never answers
        return "never.example.test" if hanging == "getfqdn" else "192.0.2.7"

    if hanging == "gethostbyname":
        monkeypatch.setattr(socket, "getfqdn", lambda _name="": "client")  # a name without a domain
    monkeypatch.setattr(socket, hanging, never_answers)
    settings = Settings(secret_key="k" * 64, smtp_host="127.0.0.1", smtp_port=25)
    ended: list[str] = []

    def send() -> None:
        try:
            mail.send_mail(settings, INVITEE, "Hello", "Body")
            ended.append("sent")
        except mail.MailError as exc:
            ended.append(str(exc))

    sending = threading.Thread(target=send, daemon=True)
    sending.start()
    try:
        assert asked.wait(10), "the lookup did not begin"
        time.sleep(0.2)
        assert ended == []  # it waits for the name server
        began = time.monotonic()
        assert mail.stop_sending() == 1
        sending.join(5)
        took = time.monotonic() - began
    finally:
        release.set()
    assert ended == ["SMTPServerDisconnected"]
    assert took < 1, took
    assert mail.settled()


def invitations(data: Path) -> list[tuple]:
    with contextlib.closing(sqlite3.connect(data / "manypens.sqlite3")) as db:
        return db.execute(
            "SELECT id, email, token_hash, used_at FROM invitations ORDER BY id"
        ).fetchall()


@pytest.mark.parametrize("stop_signal", ["SIGTERM", "SIGINT to the process group"])
def test_an_invitation_whose_lookup_of_the_own_name_hangs_is_stopped_within_the_time(
    tmp_path: Path, stop_signal: str
) -> None:
    server = MailServer([ANSWER])
    name_server = tmp_path / "name-server"
    name_server.mkdir()
    (name_server / "sitecustomize.py").write_text(SITECUSTOMIZE)
    hang = tmp_path / "hang"
    env = {
        **cli_environment(tmp_path / "home"),
        "MP_SMTP_HOST": "127.0.0.1",
        "MP_SMTP_PORT": str(server.port),
        "MP_SMTP_TLS": "none",
    }
    data = tmp_path / "data"
    init = subprocess.run(
        [str(MANYPENS_COMMAND), "init", "--data-dir", str(data)],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert init.returncode == 0, init.stderr
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    log = tmp_path / "serve.log"
    with log.open("w") as out:
        proc = subprocess.Popen(
            [str(MANYPENS_COMMAND), "serve", "--data-dir", str(data), "--port", str(port)],
            cwd=tmp_path,
            env={**env, "PYTHONPATH": str(name_server), "HANG_FILE_OF_THE_TEST": str(hang)},
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    register_instance(proc.pid)
    try:
        assert wait_for(lambda: _answers(url), 30), log.read_text()[-3000:]
        found = re.search(r"Setup key[^:]*: (\S+)", log.read_text())
        assert found, log.read_text()[-3000:]
        admin = api_client(url)
        setup = {"setupKey": found.group(1), "email": ADMIN, "name": "Ada", "password": PASSWORD}
        admin.post("/api/setup", json=setup).raise_for_status()
        # The first invitation goes out: its lookup is answered
        first = admin.post("/api/admin/invitations", json={"email": INVITEE}, timeout=30)
        assert first.status_code == 201, first.text
        assert len(server.messages) == 1
        before = invitations(data)
        assert len(before) == 1
        hang.touch()  # from now on the lookup of the own name hangs

        def invite() -> None:
            client = api_client(url)
            client.cookies = admin.cookies
            with contextlib.suppress(httpx.HTTPError):
                client.post("/api/admin/invitations", json={"email": INVITEE}, timeout=30)

        threading.Thread(target=invite, daemon=True).start()
        # The second one replaced the first and waits for the name server
        assert wait_for(lambda: invitations(data) != before, 10)
        time.sleep(0.5)
        began = time.monotonic()
        start_of_stop = len(log.read_text().splitlines())
        if stop_signal == "SIGTERM":
            proc.send_signal(signal.SIGTERM)
        else:
            os.killpg(proc.pid, signal.SIGINT)
        code = proc.wait(timeout=60)
        took = time.monotonic() - began
    finally:
        if proc.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=10)
        unregister_instance(proc.pid)
        server.close()
    text = log.read_text()
    stop = text.splitlines()[start_of_stop:]
    assert took < STOP_LIMIT_S, (took, "\n".join(stop))
    assert took > cli.SHUTDOWN_GRACE_S - cli.SHUTDOWN_END_S - 0.5, took  # it waited for it
    assert code == (-signal.SIGTERM if stop_signal == "SIGTERM" else 0), "\n".join(stop)
    warnings = [line for line in stop if re.search(r"\bWARNING:", line)]
    mails = [line for line in warnings if re.search(r"Mail \d+ stopped because the server", line)]
    assert len(mails) == 1, "\n".join(stop)
    cancelled = "Cancelled POST /api/admin/invitations"
    assert any(cancelled in line for line in warnings), "\n".join(stop)
    for address in (ADMIN, INVITEE, "@example.test"):
        assert not any(address in line for line in stop), "\n".join(stop)
    for bad in ("Traceback", "Exception in ASGI application", "leaked semaphore"):
        assert bad not in text, text[-3000:]
    assert "Application shutdown complete." in text, "\n".join(stop)
    assert invitations(data) == before, "\n".join(stop)
    assert len(server.messages) == 1


def _answers(url: str) -> bool:
    with contextlib.suppress(httpx.HTTPError):
        return httpx.get(f"{url}/api/health", timeout=1).status_code == 200
    return False
