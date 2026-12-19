"""Outgoing mail (invitations and password resets).

With an SMTP server (smtp_host is set), mail goes through it. Without one, nothing is sent: the
application writes the recipient, the subject, and the link of the mail as one line to its log
(`log_unsent_mail`), so that an administrator can pass the link on. The application has no other
outbound channel.

When the server stops, a mail still being sent then is stopped (`stop_sending`): its connection to
the SMTP server is shut down, so that a mail server that does not answer does not hold the stop up.
That reaches the mail in every step: the connection is known before it is set up and before TLS
shakes hands (`_Sending.reach`), so a host that drops the packets and a server that never ends the
handshake are stopped as well. So is the lookup of the address of the host (DNS), and of the name of
this host that the mail gives the server (EHLO): each runs in a thread of its own, and the mail
waits for its answer or for the stop (`_stoppable`). The mail is not sent, and not sent again after
the restart.

A mail has smtp_timeout_seconds in all (`send_mail`): the lookups, the connection, the handshake,
and every exchange with the server together. When that time is up, the mail is stopped the same way
(`_Sending.expire`) and send_mail raises MailError, so that a mail server that does not answer holds
a request (an invitation) no longer than that.

TLS (smtp_tls "tls" and "starttls") checks the certificate of the server against the certificate
authorities of the system and its name against smtp_host (ssl.create_default_context)."""

import asyncio
import contextlib
import errno
import itertools
import logging
import os
import selectors
import smtplib
import socket
import ssl
import threading
from collections.abc import Iterator
from email.message import EmailMessage
from typing import Any

from .config import Settings

log = logging.getLogger("manypens.mail")


class MailError(Exception):
    pass


def smtp_configured(settings: Settings) -> bool:
    """Whether mail is sent: an SMTP server is configured (smtp_host is not empty)."""
    return bool(settings.smtp_host.strip())


def log_unsent_mail(to: str, subject: str, link: str) -> None:
    """Without an SMTP server: the mail is not sent; its recipient, subject, and link go to the log
    instead. The link is the only secret in the line, and it is what an administrator passes on."""
    log.warning(
        'MAIL (not sent, no SMTP server configured) to=%s subject="%s" link=%s', to, subject, link
    )


class _Sending:
    """One mail on its way: the socket of its connection once there is one, and whether it was
    stopped (`stop_sending`)."""

    def __init__(self) -> None:
        self.number = next(_numbers)  # names the mail in the log, without its address
        self.sock: socket.socket | None = None
        self.stopped = False
        self.expired = False  # stopped because its time (smtp_timeout_seconds) was up
        self.waiting: threading.Event | None = (
            None  # set by stop_sending: the lookup of the host is not awaited
        )

    def reach(self, sock: socket.socket) -> None:
        """`sock` is the connection of the mail from now on, before it connects or shakes hands:
        stop_sending shuts it down, which also ends a connect or a handshake that waits.
        SMTPServerDisconnected if the mail was stopped already."""
        with _sending_lock:
            self.sock = sock
            stopped = self.stopped
        if stopped:
            raise smtplib.SMTPServerDisconnected("stopped")

    def check(self) -> None:
        if self.stopped:
            raise smtplib.SMTPServerDisconnected("stopped")

    def halt(self) -> socket.socket | None:
        """Mark the mail stopped and end a wait for a lookup (lock held); its connection, if it has
        one yet."""
        self.stopped = True
        if self.waiting is not None:
            self.waiting.set()
        return self.sock

    def expire(self) -> None:
        """The time of the mail is up (a timer of send_mail): stopped like by stop_sending, without
        its warning."""
        with _sending_lock:
            if self.stopped:
                return
            self.expired = True
            sock = self.halt()
        _shut_down(sock)


def _shut_down(sock: socket.socket | None) -> None:
    """Shut the connection of a mail down, also under TLS: it ends a connect, a handshake, and a
    wait for an answer in the thread of the mail."""
    if sock is not None:
        with contextlib.suppress(OSError):  # not connected yet, or closed already
            socket.socket.shutdown(sock, socket.SHUT_RDWR)


_numbers = itertools.count(1)
_sending: set[_Sending] = set()
_sending_lock = threading.Lock()
# Mails and what their senders do when one fails (an invitation puts the earlier state back), see
# `settling`
_settling = 0
# connect_ex of a non-blocking socket: the connection is being set up
_IN_PROGRESS = {
    errno.EINPROGRESS,
    errno.EWOULDBLOCK,
    getattr(errno, "WSAEWOULDBLOCK", errno.EWOULDBLOCK),
}


def stop_sending() -> int:
    """Stop every mail being sent now (when the server stops): its connection to the SMTP server is
    shut down, and send_mail raises MailError. One warning per mail, without its address. The number
    of mails stopped."""
    with _sending_lock:
        # A mail whose time is up (expire) is stopped already: no warning, and not counted
        stopping = [(mail, mail.halt()) for mail in _sending if not mail.stopped]
    for mail, sock in stopping:
        log.warning(
            "Mail %d stopped because the server stops: it is not sent, and not sent again after "
            "the restart",
            mail.number,
        )
        _shut_down(sock)
    return len(stopping)


@contextlib.contextmanager
def settling() -> Iterator[None]:
    """Around a mail and what its sender does when the mail fails (create_invitation puts the
    earlier state back): the end of the application waits for it after stop_sending (`settled`),
    within the time of the stop."""
    global _settling
    with _sending_lock:
        _settling += 1
    try:
        yield
    finally:
        with _sending_lock:
            _settling -= 1


def settled() -> bool:
    """Whether no mail and no work around one (`settling`) is going on."""
    with _sending_lock:
        return not _sending and not _settling


async def wait_settled(seconds: float) -> bool:
    """Wait until `settled`, at most `seconds`; whether it is."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while not settled() and loop.time() < deadline:
        await asyncio.sleep(0.01)
    return settled()


def _stoppable(mail: _Sending, look_up: Any, *args: Any) -> Any:
    """`look_up(*args)` (a lookup of a name, which waits for a name server) in a daemon thread: the
    mail waits for its answer or for stop_sending, whichever comes first. A name server that never
    answers holds only that thread, which does not hold the end of the process up, until the
    resolver of the system gives up. An exception of the lookup (OSError, UnicodeError) is raised in
    the thread of the mail."""
    answer: dict[str, Any] = {}
    done = threading.Event()

    def run() -> None:
        try:
            answer["result"] = look_up(*args)
        except Exception as exc:
            answer["error"] = exc
        finally:
            done.set()

    with _sending_lock:
        mail.waiting = done
        stopped = mail.stopped
    if stopped:
        raise smtplib.SMTPServerDisconnected("stopped")
    try:
        threading.Thread(target=run, name="mail-resolve", daemon=True).start()
    except RuntimeError:  # no thread can be started now: look it up here, out of reach of a stop
        run()
    done.wait()  # set by run, or by stop_sending
    mail.check()
    if "error" in answer:
        raise answer["error"]
    return answer["result"]


def _own_name() -> str:
    """The name of this host in EHLO/HELO, found exactly as smtplib.SMTP finds it without
    local_hostname (RFC 5321): the fully qualified name if it has a domain, else the address of the
    host as a literal ([192.0.2.1])."""
    fqdn = socket.getfqdn()
    if "." in fqdn:
        return fqdn
    address = "127.0.0.1"
    with contextlib.suppress(socket.gaierror):
        address = socket.gethostbyname(socket.gethostname())
    return f"[{address}]"


def _resolve(mail: _Sending, host: str, port: int) -> list:
    """The addresses of the mail server (socket.getaddrinfo), reachable by stop_sending
    (`_stoppable`)."""
    return _stoppable(mail, socket.getaddrinfo, host, port, 0, socket.SOCK_STREAM)


def _connect(
    mail: _Sending, host: str, port: int, timeout: float, source_address: Any
) -> socket.socket:
    """Like socket.create_connection, but the socket is known to `mail` before it connects
    (`_Sending.reach`), and it connects without blocking, so that it notices a stop that came before
    the connection was asked for."""
    error: OSError | None = None
    for family, kind, proto, _, address in _resolve(mail, host, port):
        sock = socket.socket(family, kind, proto)
        try:
            mail.reach(sock)
            if source_address:
                sock.bind(source_address)
            sock.setblocking(False)
            code = sock.connect_ex(address)
            mail.check()  # a stop between reach and connect_ex found no connection to shut down
            if code in _IN_PROGRESS:
                with selectors.DefaultSelector() as selector:
                    selector.register(sock, selectors.EVENT_WRITE)
                    ready = selector.select(timeout)
                mail.check()
                if not ready:
                    raise TimeoutError("timed out")
                code = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
            if code:
                raise OSError(code, os.strerror(code))
            sock.settimeout(timeout)
            return sock
        except smtplib.SMTPServerDisconnected:
            sock.close()
            raise
        except OSError as exc:
            sock.close()
            error = exc
    raise error or OSError(f"no address for {host}")


def _handshake(
    mail: _Sending, context: ssl.SSLContext, hostname: str, sock: socket.socket
) -> ssl.SSLSocket:
    """TLS on `sock`, with the certificate checked against `hostname`; known to `mail` before the
    handshake."""
    tls = context.wrap_socket(sock, server_hostname=hostname, do_handshake_on_connect=False)
    mail.reach(tls)
    tls.do_handshake()
    mail.check()
    return tls


class _StartTLS:
    """The context smtplib.SMTP.starttls wraps the connection with: the handshake of `_handshake`,
    with the name of the host of the settings (smtplib's own name of the host is empty on Python
    3.12 when the client connects after it was made)."""

    def __init__(self, mail: _Sending, context: ssl.SSLContext, hostname: str) -> None:
        self.mail = mail
        self.context = context
        self.hostname = hostname

    def wrap_socket(self, sock: socket.socket, server_hostname: str | None = None) -> ssl.SSLSocket:
        return _handshake(self.mail, self.context, self.hostname, sock)


def send_mail(settings: Settings, to: str, subject: str, body: str) -> None:
    """Send the mail through the configured SMTP server; MailError if that fails, takes longer than
    smtp_timeout_seconds in all (MailError("TimeoutError")), or the server stops meanwhile."""
    msg = EmailMessage()
    msg["From"] = settings.smtp_from
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    hostname = settings.smtp_host
    context = ssl.create_default_context()  # checks the certificate and that it names hostname
    mail = _Sending()
    timeout = settings.smtp_timeout_seconds
    with _sending_lock:
        _sending.add(mail)
    # Ends the mail when its time is up, wherever it waits (see the module)
    timer = threading.Timer(timeout, mail.expire)
    timer.daemon = True
    try:
        # When the interpreter ends no new thread starts: the mail is then limited by the timeout of
        # its socket
        with contextlib.suppress(RuntimeError):
            timer.start()
        # The name of this host in EHLO/HELO, as smtplib finds it (`_own_name`), but reachable by
        # stop_sending: without local_hostname smtplib looks it up itself, which waits for a name
        # server when the name of the host is not in /etc/hosts
        local_hostname = _stoppable(mail, _own_name)
        if settings.smtp_tls == "tls":
            smtp: smtplib.SMTP = smtplib.SMTP_SSL(
                timeout=timeout, context=context, local_hostname=local_hostname
            )
        else:
            smtp = smtplib.SMTP(timeout=timeout, local_hostname=local_hostname)
        implicit_tls = settings.smtp_tls == "tls"

        def get_socket(host: str, port: int, timeout: float) -> socket.socket:
            # The connection of the client, reachable by stop_sending in every step (see the module)
            sock = _connect(mail, host, port, timeout, smtp.source_address)
            return _handshake(mail, context, hostname, sock) if implicit_tls else sock

        smtp._get_socket = get_socket  # type: ignore[method-assign]
        with smtp:
            code, message = smtp.connect(hostname, settings.smtp_port or 0)
            mail.check()
            if code != 220:
                raise smtplib.SMTPConnectError(code, message)
            if settings.smtp_tls == "starttls":
                smtp.starttls(context=_StartTLS(mail, context, hostname))  # type: ignore[arg-type]
            if settings.smtp_user:
                smtp.login(settings.smtp_user, settings.smtp_password)
            smtp.send_message(msg)
    # ValueError: smtplib and ssl raise it for what the settings or the server got wrong (a name of
    # a host that is no valid IDNA, a header smtplib refuses), which is a failed mail as well
    except (OSError, smtplib.SMTPException, ValueError) as exc:
        if mail.expired:
            raise MailError("TimeoutError") from exc
        raise MailError(type(exc).__name__) from exc
    finally:
        timer.cancel()
        with _sending_lock:
            _sending.discard(mail)
