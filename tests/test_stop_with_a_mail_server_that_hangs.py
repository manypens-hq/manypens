"""`manypens serve` stops within its time wherever a mail hangs, and a stopped invitation leaves the
invitations as they were before its request.

Three mail servers that never get on (smtp_test_server), each with an invitation that waits for it
when the server stops:
- implicit TLS (smtp_tls "tls"): the server accepts and never answers the TLS handshake;
- STARTTLS: the server greets, says "220 Ready" to STARTTLS, and never answers the handshake;
- none: the connection itself is never set up (the queue of the listener is full, its SYN is
  dropped, as by a host that drops the packets).
The mail is stopped in each step (manypens.core.mail.stop_sending shuts its socket down, which is
known before it connects and before TLS shakes hands): the whole stop takes less than STOP_LIMIT_S,
also after Ctrl+C (SIGINT, after which Python waits for the thread of the request), with one warning
without an address.

Before, the same address got an invitation whose mail went out. A new invitation replaces it while
its mail is on its way; stopped, the new one is removed and the older one is back
(manypens.core.invitations.create_invitation), before the process ends (mail.wait_settled), also
after SIGTERM, after which the process ends at once.

Time limits: in SERIAL_MODULES of tests/conftest.py.
"""

from __future__ import annotations

import contextlib
import os
import re
import signal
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
from smtp_test_server import (
    ANSWER,
    SILENT,
    SILENT_AFTER_STARTTLS,
    CertificateAuthority,
    MailServer,
)

from manypens import cli

PASSWORD = "a-really-long-password"
ADMIN = "admin@example.test"
INVITEE = "invitee@example.test"
# The whole stop (cli.SHUTDOWN_GRACE_S, 8 s) with a reserve, below the 10 s of Docker
STOP_LIMIT_S = 9
CASES = {
    # smtp_tls, host, behavior of the second connection
    "TLS handshake": ("tls", "localhost", SILENT),
    "STARTTLS handshake": ("starttls", "localhost", SILENT_AFTER_STARTTLS),
    "connection never set up": ("none", "127.0.0.1", None),
}


def wait_for(condition: Callable[[], bool], seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


def invitations(data: Path) -> list[tuple]:
    with contextlib.closing(sqlite3.connect(data / "manypens.sqlite3")) as db:
        return db.execute(
            "SELECT id, email, token_hash, used_at FROM invitations ORDER BY id"
        ).fetchall()


@pytest.mark.parametrize("stop_signal", ["SIGTERM", "SIGINT to the process group"])
@pytest.mark.parametrize("case", list(CASES))
def test_a_mail_that_hangs_is_stopped_within_the_time_and_the_invitations_are_as_before(
    tmp_path: Path, case: str, stop_signal: str
) -> None:
    mode, host, hang = CASES[case]
    authority = CertificateAuthority(tmp_path / "authority")
    tls = authority.server_context() if mode != "none" else None
    server = MailServer([ANSWER, hang or ANSWER], tls=tls, implicit_tls=mode == "tls")
    env = {
        **cli_environment(tmp_path / "home"),
        "MP_SMTP_HOST": host,
        "MP_SMTP_PORT": str(server.port),
        "MP_SMTP_TLS": mode,
        # Longer than the stop: the mails still wait for the server when it stops
        "MP_SMTP_TIMEOUT_SECONDS": "60",
        "SSL_CERT_FILE": str(authority.ca_file),  # the authority of the test, for this server only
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
            env=env,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    register_instance(proc.pid)
    inviting: list[object] = []
    try:
        assert wait_for(lambda: _answers(url), 30), log.read_text()[-3000:]
        found = re.search(r"Setup key[^:]*: (\S+)", log.read_text())
        assert found, log.read_text()[-3000:]
        admin = api_client(url)
        setup = {"setupKey": found.group(1), "email": ADMIN, "name": "Ada", "password": PASSWORD}
        admin.post("/api/setup", json=setup).raise_for_status()
        # The first invitation goes out (over TLS where the case has it)
        first = admin.post("/api/admin/invitations", json={"email": INVITEE}, timeout=30)
        assert first.status_code == 201, first.text
        assert len(server.messages) == 1
        before = invitations(data)
        assert len(before) == 1
        if hang is None:
            server.drop_new_connections()

        def invite() -> None:
            client = api_client(url)
            client.cookies = admin.cookies
            try:
                body = {"email": INVITEE}
                inviting.append(client.post("/api/admin/invitations", json=body, timeout=30))
            except httpx.HTTPError as exc:
                inviting.append(type(exc).__name__)

        threading.Thread(target=invite, daemon=True).start()
        # The second invitation waits for the mail server: in the handshake, or in the connect
        if hang is None:
            time.sleep(1.0)
        else:
            assert wait_for(lambda: server.accepted >= 2, 15), server.accepted
            time.sleep(0.5)
        assert invitations(data) != before  # it replaced the first one while its mail is on its way

        began = time.monotonic()
        start_of_stop = len(log.read_text().splitlines())
        if stop_signal == "SIGTERM":
            proc.send_signal(signal.SIGTERM)
        else:
            os.killpg(proc.pid, signal.SIGINT)
        code = proc.wait(timeout=30)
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
    # The stopped invitation is gone, the first one is back as it was
    assert invitations(data) == before, "\n".join(stop)
    assert len(server.messages) == 1


def _answers(url: str) -> bool:
    with contextlib.suppress(httpx.HTTPError):
        return httpx.get(f"{url}/api/health", timeout=1).status_code == 200
    return False
