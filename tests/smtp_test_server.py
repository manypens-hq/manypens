"""An SMTP server for the tests of mail over TLS and of a stop while a mail hangs, and a certificate
authority of the tests.

`CertificateAuthority` makes a certificate authority and a certificate for the name `localhost`,
signed by it, when a test needs them (nothing secret is stored in the repository). A test trusts the
authority only for itself, through SSL_CERT_FILE, which the default context of the product reads
(ssl.create_default_context): the product checks certificates and names as it does with a real
mail server.

`MailServer` listens on 127.0.0.1 and treats each connection as the next entry of `behaviors` (the
last one repeats):
- "answer": a short but complete SMTP dialog that keeps every mail (`messages`), with STARTTLS
  offered if the server has a certificate and implicit TLS is off;
- "silent": accepts and never answers, not even the TLS handshake of implicit TLS;
- "silent after STARTTLS": greets, answers EHLO, says "220 Ready" to STARTTLS and then nothing.
`drop_new_connections()` stops accepting and fills the queue of the listener, so that a further
connection is never set up (its SYN is dropped, as by a host that drops the packets).
"""

from __future__ import annotations

import contextlib
import datetime
import socket
import ssl
import threading
import time
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

ANSWER = "answer"
SILENT = "silent"
SILENT_AFTER_STARTTLS = "silent after STARTTLS"


class CertificateAuthority:
    """A certificate authority in `folder` (ca.pem) and a certificate for `name` signed by it
    (server.pem, server-key.pem)."""

    def __init__(self, folder: Path, name: str = "localhost") -> None:
        folder.mkdir(parents=True, exist_ok=True)
        now = datetime.datetime.now(datetime.UTC)
        ca_key = ec.generate_private_key(ec.SECP256R1())
        ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ManyPens test authority")])
        ca_ski = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
        ca = (
            x509.CertificateBuilder()
            .subject_name(ca_name)
            .issuer_name(ca_name)
            .public_key(ca_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=2))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(_key_usage(sign_certificates=True), critical=True)
            .add_extension(ca_ski, critical=False)
            .sign(ca_key, hashes.SHA256())
        )
        key = ec.generate_private_key(ec.SECP256R1())
        server = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
            .issuer_name(ca_name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=2))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(_key_usage(sign_certificates=False), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_ski),
                critical=False,
            )
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
            )
            .sign(ca_key, hashes.SHA256())
        )
        self.ca_file = folder / "ca.pem"
        self.ca_file.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
        self.cert_file = folder / "server.pem"
        self.cert_file.write_bytes(server.public_bytes(serialization.Encoding.PEM))
        self.key_file = folder / "server-key.pem"
        self.key_file.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )

    def server_context(self) -> ssl.SSLContext:
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        context.load_cert_chain(self.cert_file, self.key_file)
        return context


def _key_usage(*, sign_certificates: bool) -> x509.KeyUsage:
    return x509.KeyUsage(
        digital_signature=not sign_certificates,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=sign_certificates,
        crl_sign=sign_certificates,
        encipher_only=False,
        decipher_only=False,
    )


class MailServer:
    """See the module. `accepted` counts the connections, `messages` holds the mails received,
    `tls_mails` how many of them came over TLS, `hellos` the names the clients gave in EHLO or
    HELO."""

    def __init__(
        self,
        behaviors: list[str],
        *,
        tls: ssl.SSLContext | None = None,
        implicit_tls: bool = False,
    ) -> None:
        self.behaviors = behaviors
        self.tls = tls
        self.implicit_tls = implicit_tls
        self.listener = socket.create_server(("127.0.0.1", 0), backlog=0)
        self.listener.settimeout(0.05)
        self.port = self.listener.getsockname()[1]
        self.accepted = 0
        self.messages: list[bytes] = []
        self.tls_mails = 0
        self.hellos: list[str] = []
        self.held: list[socket.socket] = []
        self.accepting = True
        self.closed = False
        self.thread = threading.Thread(target=self._accept, daemon=True)
        self.thread.start()

    def _accept(self) -> None:
        while not self.closed:
            if not self.accepting:
                time.sleep(0.05)
                continue
            try:
                connection, _ = self.listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            connection.settimeout(None)
            behavior = self.behaviors[min(self.accepted, len(self.behaviors) - 1)]
            self.accepted += 1
            self.held.append(connection)
            threading.Thread(target=self._serve, args=(connection, behavior), daemon=True).start()

    def _serve(self, connection: socket.socket, behavior: str) -> None:
        with contextlib.suppress(OSError, ValueError):
            if behavior == SILENT:
                return  # held open until the server closes
            if self.implicit_tls:
                assert self.tls is not None
                connection = self.tls.wrap_socket(connection, server_side=True)
                self.held.append(connection)
            self._dialog(connection, behavior)

    def _dialog(self, connection: socket.socket, behavior: str) -> None:
        reader = connection.makefile("rb")
        connection.sendall(b"220 localhost ESMTP test server\r\n")
        while line := reader.readline():
            command = line.strip().upper()
            secure = isinstance(connection, ssl.SSLSocket)
            if command.startswith((b"EHLO", b"HELO")):
                self.hellos.append(line.strip()[5:].decode(errors="replace"))
                offer = self.tls is not None and not secure
                hello = b"250-localhost\r\n250 STARTTLS\r\n" if offer else b"250 localhost\r\n"
                connection.sendall(hello)
            elif command == b"STARTTLS" and self.tls is not None and not secure:
                connection.sendall(b"220 Ready to start TLS\r\n")
                if behavior == SILENT_AFTER_STARTTLS:
                    return  # held open until the server closes
                connection = self.tls.wrap_socket(connection, server_side=True)
                self.held.append(connection)
                reader = connection.makefile("rb")
            elif command == b"DATA":
                connection.sendall(b"354 End data with <CR><LF>.<CR><LF>\r\n")
                body = b""
                while (data := reader.readline()) not in (b".\r\n", b""):
                    body += data
                self.messages.append(body)
                self.tls_mails += secure
                connection.sendall(b"250 OK\r\n")
            elif command == b"QUIT":
                connection.sendall(b"221 Bye\r\n")
                return
            else:  # MAIL, RCPT, RSET, NOOP
                connection.sendall(b"250 OK\r\n")

    def drop_new_connections(self) -> None:
        """Accept no more connections and fill the queue of the listener: the SYN of a further
        connection is dropped, so it is never set up."""
        self.accepting = False
        time.sleep(0.1)  # the accept loop has stopped
        for _ in range(3):
            filler = socket.socket()
            filler.setblocking(False)
            with contextlib.suppress(BlockingIOError):
                filler.connect(self.listener.getsockname())
            self.held.append(filler)
        time.sleep(0.3)  # their handshakes are done

    def close(self) -> None:
        self.closed = True
        self.listener.close()
        for connection in self.held:
            with contextlib.suppress(OSError):
                connection.close()
