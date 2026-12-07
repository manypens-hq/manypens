"""`manypens serve` takes forwarding headers only from trusted_proxies. uvicorn has a handling of its own, which by
default believes X-Forwarded-For from this machine (or from the addresses in the environment variable
FORWARDED_ALLOW_IPS); under `manypens serve` it is switched off, so neither changes anything. With trusted_proxies
the access log shows the address of the client, and without an https base URL the start warns."""

import re

import httpx
import pytest

from conftest import _free_port, cli_environment, create_database, drop_database, start_serve, stop_serve

SECRET_KEY = "k" * 10 + "Random-1234567890-abcdefghijklmnop"
WARNING = "trusted_proxies is set, but the base URL is not https"


@pytest.fixture
def serve(tmp_path):
    """Starts `manypens serve` with these environment variables; returns (URL, log file)."""
    started = []

    def start(extra: dict[str, str]) -> tuple[str, str]:
        db_url = create_database()
        port = _free_port()
        env = {**cli_environment(tmp_path / "home"), "MP_SECRET_KEY": SECRET_KEY, "MP_DATABASE_URL": db_url,
               "MP_DATA_DIR": str(tmp_path / "data"), "MP_SMTP_HOST": "", "MP_INVALID_KEY_MAX": "2", **extra}
        log = tmp_path / f"serve-{port}.log"
        proc, url = start_serve(["--port", str(port)], env, log, port)
        started.append((proc, db_url))
        assert proc.poll() is None, log.read_text()[-3000:]
        return url, log

    yield start
    for proc, db_url in started:
        stop_serve(proc)
        drop_database(db_url)


def invalid_key(url: str, forwarded_for: str) -> int:
    return httpx.post(f"{url}/mcp", json={}, timeout=10,
                      headers={"Authorization": "Bearer mp_invalid", "X-Forwarded-For": forwarded_for,
                               "Accept": "application/json, text/event-stream"}).status_code


def test_forwarded_allow_ips_of_uvicorn_changes_nothing(serve):
    url, log = serve({"FORWARDED_ALLOW_IPS": "*"})
    codes = [invalid_key(url, f"203.0.113.{n}") for n in range(1, 4)]
    assert codes == [401, 401, 429]  # one client, 127.0.0.1, whatever it claims
    text = log.read_text()
    assert re.search(r'127\.0\.0\.1:\d+ - "POST /mcp HTTP/1\.1" 429', text), text[-3000:]
    assert "203.0.113." not in text
    assert WARNING not in text


def test_trusted_proxies_under_manypens_serve(serve):
    url, log = serve({"MP_TRUSTED_PROXIES": "127.0.0.1"})
    assert [invalid_key(url, "203.0.113.1") for _ in range(3)] == [401, 401, 429]
    assert invalid_key(url, "203.0.113.2") == 401
    text = log.read_text()
    assert re.search(r'203\.0\.113\.1:\d+ - "POST /mcp HTTP/1\.1" 429', text), text[-3000:]
    assert "Trusted proxies (their X-Forwarded-For and X-Forwarded-Proto count): 127.0.0.1" in text
    assert re.search(rf"WARNING: +manypens: {WARNING} \(http://127\.0\.0\.1:\d+\)", text), text[-3000:]
