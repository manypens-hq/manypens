"""nginx in front of a test instance, configured with the example of docs/reverse-proxy.md.

The configuration is taken from the documentation itself (the first ```nginx block); only the
address nginx listens on and the port of ManyPens are replaced, so the documentation and the tests
cannot drift apart. With a certificate, nginx listens with TLS, as after certbot (the section TLS of
the documentation) added https to the block: the listen directive gets `ssl` and the certificate,
nothing else changes. nginx runs from a local binary (MP_NGINX_BIN, else "nginx" on the PATH or in
/usr/sbin) or, with MP_NGINX_IMAGE set, in that Docker image with the host network.
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from leftovers import register_instance, unregister_instance

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "reverse-proxy.md"
UPSTREAM = "http://127.0.0.1:8100"
LISTEN = "listen 80;"
LISTEN_IPV6 = "listen [::]:80;"
TEMP_PATHS = ("client_body", "proxy", "fastcgi", "uwsgi", "scgi")
# Directory names of the proxies started here (tests/leftovers.py recognizes them by it).
PREFIX = "manypens-nginx-"


class NginxMissing(RuntimeError):
    pass


def doc_config() -> str:
    """The nginx configuration of the documentation, as it stands there."""
    match = re.search(r"^```nginx\n(.*?)^```", DOC.read_text(encoding="utf-8"), re.S | re.M)
    if match is None:
        raise AssertionError(f"{DOC} has no ```nginx block")
    return match.group(1)


def size_in_bytes(value: str) -> int:
    """An nginx size (100m, 10k, 1g, or bytes) in bytes."""
    match = re.fullmatch(r"(\d+)([kmg]?)", value.strip().lower())
    if match is None:
        raise ValueError(f"not an nginx size: {value!r}")
    return int(match.group(1)) * {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3}[match.group(2)]


def duration_in_seconds(value: str) -> int:
    """An nginx time (1h, 5m, 30s, or seconds) in seconds."""
    match = re.fullmatch(r"(\d+)([smhd]?)", value.strip().lower())
    if match is None:
        raise ValueError(f"not an nginx time: {value!r}")
    return int(match.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[match.group(2)]


def locations(config: str) -> dict[str, str]:
    """The location blocks of the server block: path (with "~ " for a regular expression) -> the
    directives in it."""
    return dict(re.findall(r"^    location ((?:~ )?\S+) \{\n(.*?)^    \}", config, re.S | re.M))


def directive(block: str, name: str) -> str | None:
    """The value of a directive in a block (the first one), or None."""
    match = re.search(rf"^\s*{re.escape(name)} ([^;]*);", block, re.M)
    return match.group(1) if match else None


def proxy_config(app_port: int, listen_port: int, directory: Path, tls: bool = False) -> str:
    """A complete nginx.conf around the block of the documentation: it listens on
    127.0.0.1:listen_port and passes the requests to ManyPens on 127.0.0.1:app_port. Logs, pid file
    and temporary files go to `directory`; with `tls`, nginx listens with TLS and takes its
    certificate and key from server.pem and server-key.pem there."""
    block = doc_config()
    counts = {LISTEN: block.count(LISTEN), LISTEN_IPV6: block.count(LISTEN_IPV6)}
    if counts != {LISTEN: 1, LISTEN_IPV6: 1} or UPSTREAM not in block:
        raise AssertionError(
            f"the example in {DOC} no longer has the expected form "
            f"({LISTEN!r} and {LISTEN_IPV6!r} once each, upstream {UPSTREAM}): {counts}"
        )
    listen = f"listen 127.0.0.1:{listen_port};"
    if tls:
        listen = (
            f"listen 127.0.0.1:{listen_port} ssl;\n"
            f"    ssl_certificate {directory / 'server.pem'};\n"
            f"    ssl_certificate_key {directory / 'server-key.pem'};"
        )
    block = block.replace(LISTEN, listen).replace(LISTEN_IPV6, "")
    block = block.replace(UPSTREAM, f"http://127.0.0.1:{app_port}")
    temp = "\n".join(f"    {name}_temp_path {directory / 'temp' / name};" for name in TEMP_PATHS)
    return (
        "worker_processes 1;\n"
        f"pid {directory / 'nginx.pid'};\n"
        f"error_log {directory / 'error.log'} info;\n"
        "events { worker_connections 256; }\n"
        "http {\n"
        f"    access_log {directory / 'access.log'};\n"
        f"{temp}\n"
        f"{block}"
        "}\n"
    )


def nginx_binary() -> str | None:
    given = os.environ.get("MP_NGINX_BIN")
    if given:
        return given
    return shutil.which("nginx") or next(
        (p for p in ("/usr/sbin/nginx", "/usr/local/sbin/nginx") if os.access(p, os.X_OK)), None
    )


def missing_message() -> str:
    return (
        "nginx is needed for the reverse proxy tests: install it (for example "
        "`apt-get install nginx`), set MP_NGINX_BIN to its path, or set MP_NGINX_IMAGE to a "
        "Docker image of nginx"
    )


class Nginx:
    """nginx with the configuration of the documentation in front of ManyPens on app_port; listens
    on 127.0.0.1:port. With `certificate` and `key` (files of a certificate for the name localhost
    and its key) it listens with TLS, and its address is https://localhost:port. Use as a context
    manager."""

    def __init__(
        self, app_port: int, port: int, certificate: Path | None = None, key: Path | None = None
    ) -> None:
        self.app_port = app_port
        self.port = port
        self.tls = (certificate, key) if certificate and key else None
        self.url = f"https://localhost:{port}" if self.tls else f"http://127.0.0.1:{port}"
        self.image = os.environ.get("MP_NGINX_IMAGE", "")
        self.binary = None if self.image else nginx_binary()
        if not self.image and self.binary is None:
            raise NginxMissing(missing_message())
        # Not in a private temporary directory of pytest: the worker processes of nginx may run as
        # another user, and they write large request bodies into temp/.
        self.dir = Path(tempfile.mkdtemp(prefix=PREFIX))
        self.dir.chmod(0o755)
        self.container = f"{PREFIX}{secrets.token_hex(4)}"
        self.proc: subprocess.Popen[bytes] | None = None

    @property
    def access_log(self) -> str:
        path = self.dir / "access.log"
        return path.read_text(errors="replace") if path.exists() else ""

    @property
    def error_log(self) -> str:
        path = self.dir / "error.log"
        return path.read_text(errors="replace") if path.exists() else ""

    def __enter__(self) -> Nginx:
        for name in TEMP_PATHS:
            (self.dir / "temp" / name).mkdir(parents=True)
            (self.dir / "temp" / name).chmod(0o777)
        if self.tls:
            # In the directory of nginx, which a container of nginx sees as well
            shutil.copyfile(self.tls[0], self.dir / "server.pem")
            shutil.copyfile(self.tls[1], self.dir / "server-key.pem")
        conf = self.dir / "nginx.conf"
        conf.write_text(proxy_config(self.app_port, self.port, self.dir, tls=self.tls is not None))
        args = [
            "-p",
            str(self.dir),
            "-c",
            str(conf),
            "-e",
            str(self.dir / "error.log"),
            "-g",
            "daemon off;",
        ]
        out = (self.dir / "nginx.out").open("wb")
        if self.image:
            command = [
                "docker",
                "run",
                "--rm",
                "--name",
                self.container,
                "--network",
                "host",
                "-v",
                f"{self.dir}:{self.dir}",
                self.image,
                "nginx",
                *args,
            ]
        else:
            assert self.binary is not None
            command = [self.binary, *args]
        self.proc = subprocess.Popen(command, stdout=out, stderr=subprocess.STDOUT)
        out.close()
        if not self.image:
            register_instance(self.proc.pid)
        try:
            self._wait()
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def _wait(self) -> None:
        deadline = time.monotonic() + 60  # the first start of a container may pull the image
        assert self.proc is not None
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                break
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=1):
                    return
            except OSError:
                time.sleep(0.1)
        output = (self.dir / "nginx.out").read_text(errors="replace")
        raise RuntimeError(f"nginx does not start:\n{output[-2000:]}\n{self.error_log[-2000:]}")

    def __exit__(self, *exc: object) -> None:
        if self.image:
            subprocess.run(["docker", "rm", "-f", self.container], capture_output=True, check=False)
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        if self.proc is not None and not self.image:
            unregister_instance(self.proc.pid)
        shutil.rmtree(self.dir, ignore_errors=True)
