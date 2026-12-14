"""`manypens serve` stops within its time also when the mail server does not answer.

A mail server that accepts the connection and then never answers (here a TCP server that only
accepts) holds every mail up to its time (smtp_timeout_seconds, here longer than the stop). Two
mails are on their way when the server stops: an invitation, sent in its request, and the mail of
a password reset, sent in the background some seconds after its request
(manypens.core.passwords). The request of the invitation is cancelled like every request still
running at cli.SHUTDOWN_GRACE_S - SHUTDOWN_END_S after the signal, and both mails are stopped then
(manypens.core.mail.stop_sending): the whole stop takes less than STOP_LIMIT_S, also after Ctrl+C
(SIGINT, after which Python waits for the threads that still run), each stopped mail and the
stopped reset are one warning in the log, and no line of the stop names an address.

Time limits: in SERIAL_MODULES of tests/conftest.py.
"""

from __future__ import annotations

import contextlib
import os
import re
import signal
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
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

from manypens import cli

PASSWORD = "a-really-long-password"
ADMIN = "admin@example.test"
INVITEE = "invitee@example.test"
# The whole stop (cli.SHUTDOWN_GRACE_S, 8 s) with a reserve, below the 10 s of Docker
STOP_LIMIT_S = 9


class SilentMailServer:
    """Accepts connections and never answers; `accepted` counts them."""

    def __init__(self) -> None:
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.connections: list[socket.socket] = []
        self.thread = threading.Thread(target=self._accept, daemon=True)
        self.thread.start()

    @property
    def accepted(self) -> int:
        return len(self.connections)

    def _accept(self) -> None:
        with contextlib.suppress(OSError):
            while True:
                connection, _ = self.listener.accept()
                self.connections.append(connection)

    def close(self) -> None:
        self.listener.close()
        for connection in self.connections:
            connection.close()


@pytest.fixture
def silent_mail_server() -> Iterator[SilentMailServer]:
    server = SilentMailServer()
    try:
        yield server
    finally:
        server.close()


def wait_for(condition, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


@pytest.mark.parametrize("stop_signal", ["SIGTERM", "SIGINT to the process group"])
def test_mails_that_hang_are_stopped_within_the_time_of_the_stop(
    tmp_path: Path, silent_mail_server: SilentMailServer, stop_signal: str
) -> None:
    env = {
        **cli_environment(tmp_path / "home"),
        "MP_SMTP_HOST": "127.0.0.1",
        "MP_SMTP_PORT": str(silent_mail_server.port),
        "MP_SMTP_TLS": "none",
        # Longer than the stop: the mails still wait for the server when it stops
        "MP_SMTP_TIMEOUT_SECONDS": "60",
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

        def invite() -> None:
            # The request waits for the mail server: it is still running when the server stops
            client = api_client(url)
            client.cookies = admin.cookies
            try:
                body = {"email": INVITEE}
                inviting.append(client.post("/api/admin/invitations", json=body, timeout=30))
            except httpx.HTTPError as exc:
                inviting.append(type(exc).__name__)

        threading.Thread(target=invite, daemon=True).start()
        # A reset for the admin: its mail goes out in the background some seconds later
        guest = api_client(url)
        reset = guest.post("/api/auth/password-reset/request", json={"email": ADMIN})
        assert reset.status_code == 200, reset.text
        # Both mails wait for the greeting of the mail server
        assert wait_for(lambda: silent_mail_server.accepted >= 2, 15), silent_mail_server.accepted

        began = time.monotonic()
        before = len(log.read_text().splitlines())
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
    text = log.read_text()
    stop = text.splitlines()[before:]
    assert took < STOP_LIMIT_S, (took, "\n".join(stop))
    assert took > cli.SHUTDOWN_GRACE_S - cli.SHUTDOWN_END_S - 0.5, took  # it waited for them
    assert code == (-signal.SIGTERM if stop_signal == "SIGTERM" else 0), "\n".join(stop)
    warnings = [line for line in stop if re.search(r"\bWARNING:", line)]
    # Each stopped mail, and the stopped reset, is one warning
    mails = [
        line for line in warnings if re.search(r"Mail \d+ stopped because the server stops", line)
    ]
    assert len(mails) == 2, "\n".join(stop)
    resets = [
        line
        for line in warnings
        if re.search(r"Password reset request \d+ stopped because the server stops", line)
    ]
    assert len(resets) == 1, "\n".join(stop)
    # The request of the invitation was cancelled with the others
    cancelled = "Cancelled POST /api/admin/invitations"
    assert any(cancelled in line for line in warnings), "\n".join(stop)
    # No address in the log of the stop
    for address in (ADMIN, INVITEE, "@example.test"):
        assert not any(address in line for line in stop), "\n".join(stop)
    for bad in ("Traceback", "Exception in ASGI application", "leaked semaphore"):
        assert bad not in text, text[-3000:]
    assert "Application shutdown complete." in text, "\n".join(stop)


def _answers(url: str) -> bool:
    with contextlib.suppress(httpx.HTTPError):
        return httpx.get(f"{url}/api/health", timeout=1).status_code == 200
    return False
