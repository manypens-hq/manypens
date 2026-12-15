"""Throttling and request limits.

For the tests the limits are set low through environment variables (windows of a few seconds), so that "after the
time window has passed" happens within the test. test_defaults checks the default values.
"""

import os
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from mcp.shared.exceptions import MCPError
from test_realtime_clients import Client, rect, uid

from board_tools import login, read_elements
from conftest import ADMIN_PASSWORD, Instance, _free_port, api_create_accounts, create_database, drop_database
from leftovers import register_instance, unregister_instance
from manypens.core.mcp_server import RATE_LIMITED
from mcp_client import Agent, text_of

ROOT = Path(__file__).resolve().parents[2]
WINDOW = 4


def csrf(c: httpx.Client) -> dict:
    return {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}


def start(tmp_path: Path, env: dict, proxy: bool = False):
    """An instance of its own with its own limits; with proxy it runs as behind a reverse proxy on this machine
    (trusted_proxies = 127.0.0.1), so X-Forwarded-For names the client."""
    db_url = create_database()
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    log = tmp_path / f"app-{port}.log"
    args = [sys.executable, "-m", "uvicorn", "manypens.main:app", "--host", "127.0.0.1", "--port", str(port),
            "--no-proxy-headers"]
    full_env = {**os.environ, "MP_DATABASE_URL": db_url, "MP_BASE_URL": url, **env}
    if proxy:
        full_env["MP_TRUSTED_PROXIES"] = "127.0.0.1"
    with log.open("w") as out:
        proc = subprocess.Popen(args, cwd=ROOT, env=full_env, stdout=out, stderr=subprocess.STDOUT)
    register_instance(proc.pid)
    for _ in range(100):
        try:
            if httpx.get(f"{url}/api/health", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    key = re.search(r"Setup key[^:]*: (\S+)", log.read_text()).group(1)
    return Instance(url=url, database_url=db_url, setup_key=key, log=log), proc


@pytest.fixture
def instance(tmp_path, request):
    env = getattr(request, "param", {})
    inst, proc = start(tmp_path, env, proxy=env.pop("_proxy", False) if isinstance(env, dict) else False)
    yield inst
    proc.terminate()
    proc.wait(timeout=10)
    unregister_instance(proc.pid)
    drop_database(inst.database_url)


def wait_window():
    time.sleep(WINDOW + 0.5)


# --- Sign-in --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("instance", [{"MP_LOGIN_WINDOW_SECONDS": str(WINDOW)}], indirect=True)
def test_login_throttled_after_ten_failures(instance):
    emails = api_create_accounts(instance, ["Anna", "Ben"])
    c = httpx.Client(base_url=instance.url)
    c.get("/api/session")

    def attempt(email, password):
        return c.post("/api/auth/login", json={"email": email, "password": password}, headers=csrf(c))

    for _ in range(10):
        r = attempt(emails["Anna"], "wrong-password")
        assert r.status_code == 401 and r.json()["detail"]["code"] == "invalid_credentials"
    r = attempt(emails["Anna"], ADMIN_PASSWORD)  # eleventh attempt, correct password
    assert r.status_code == 429 and r.json()["detail"]["code"] == "rate_limited"
    assert 1 <= int(r.headers["Retry-After"]) <= WINDOW
    assert attempt(emails["Ben"], ADMIN_PASSWORD).status_code == 200  # another account is not affected
    wait_window()
    assert attempt(emails["Anna"], ADMIN_PASSWORD).status_code == 200


def test_defaults():
    """The default values of the limits."""
    from manypens.core.config import Settings

    s = Settings(database_url="postgresql://x/y", secret_key="x" * 40)
    assert (s.login_max_failures, s.login_window_seconds) == (10, 900)
    assert (s.api_rate_limit, s.api_rate_window_seconds) == (300, 60)
    assert (s.mcp_rate_limit, s.mcp_rate_window_seconds) == (120, 60)
    assert (s.invalid_key_max, s.invalid_key_window_seconds) == (10, 600)


# --- API requests per account ---------------------------------------------------------------------------------


@pytest.mark.parametrize("instance", [{"MP_API_RATE_LIMIT": "20", "MP_API_RATE_WINDOW_SECONDS": str(WINDOW)}],
                         indirect=True)
def test_api_limit_per_account(instance):
    emails = api_create_accounts(instance, ["Anna", "Ben"])
    anna = login(instance.url, emails["Anna"], ADMIN_PASSWORD)
    ben = login(instance.url, emails["Ben"], ADMIN_PASSWORD)
    ws = anna.post("/api/workspaces", json={"name": "Team"}, headers=csrf(anna)).json()["id"]
    board = anna.post(f"/api/workspaces/{ws}/boards", json={"name": "B"}, headers=csrf(anna)).json()["id"]
    channel = Client(anna, board)
    channel.connect()
    wait_window()
    codes = [anna.get("/api/workspaces").status_code for _ in range(25)]
    assert codes.count(200) == 20 and codes.count(429) == 5, codes
    r = anna.get("/api/workspaces")
    assert r.status_code == 429 and r.json()["detail"]["code"] == "rate_limited" and "Retry-After" in r.headers
    assert all(ben.get("/api/workspaces").status_code == 200 for _ in range(10))  # another account
    for i in range(30):  # the realtime channel does not count
        channel.change(lambda els, i=i: els.__setitem__(uid(f"r{i}"), rect(uid(f"r{i}"), x=float(i))))
    time.sleep(1)
    channel.close()
    wait_window()
    assert anna.get("/api/workspaces").status_code == 200
    assert len(read_elements(anna, board)) == 30


# --- MCP calls per key ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("instance", [{"MP_MCP_RATE_LIMIT": "5", "MP_MCP_RATE_WINDOW_SECONDS": str(WINDOW)}],
                         indirect=True)
def test_mcp_limit_per_key(instance):
    emails = api_create_accounts(instance, ["Anna"])
    anna = login(instance.url, emails["Anna"], ADMIN_PASSWORD)
    ws = anna.post("/api/workspaces", json={"name": "Team"}, headers=csrf(anna)).json()["id"]
    keys = [anna.post(f"/api/workspaces/{ws}/keys", json={"name": n, "role": "viewer", "expiresInDays": 1},
                      headers=csrf(anna)).json() for n in ("One", "Two")]
    one, two = (Agent(instance.url, k["key"]) for k in keys)
    results = [one.call("draw_list_boards") for _ in range(7)]
    assert [r.is_error for r in results] == [False] * 5 + [True] * 2
    assert "Too many requests" in text_of(results[-1])
    assert not any(two.call("draw_list_boards").is_error for _ in range(5))
    wait_window()
    assert not one.call("draw_list_boards").is_error
    log = anna.get(f"/api/workspaces/{ws}/agent-log", params={"key": keys[0]["id"]}).json()["actions"]
    # Refused calls of a key are recorded once per window (the second one is only counted)
    assert [a["result"] for a in log].count("rate_limited") == 1


@pytest.mark.parametrize("instance", [{"MP_MCP_RATE_LIMIT": "4", "MP_MCP_RATE_WINDOW_SECONDS": "60"}],
                         indirect=True)
def test_mcp_limit_counts_prompt_requests_without_recording_them(instance):
    """A request for a prompt counts against the limit of the key, together with the tool calls: three prompts use up
    three of four calls, so that the second tool call is refused; above the limit a prompt request gets a JSON-RPC
    error with the time to wait. Prompt requests are not in the action log."""
    emails = api_create_accounts(instance, ["Anna"])
    anna = login(instance.url, emails["Anna"], ADMIN_PASSWORD)
    ws = anna.post("/api/workspaces", json={"name": "Team"}, headers=csrf(anna)).json()["id"]
    key = anna.post(f"/api/workspaces/{ws}/keys", json={"name": "One", "role": "viewer", "expiresInDays": 1},
                    headers=csrf(anna)).json()
    agent = Agent(instance.url, key["key"])
    for _ in range(3):
        assert agent.prompt("draw_guide").messages
    assert not agent.call("draw_list_boards").is_error
    refused = agent.call("draw_list_boards")
    assert refused.is_error and "Too many requests" in text_of(refused)
    with pytest.raises(ExceptionGroup) as raised:
        agent.prompt("draw_guide")
    assert raised.group_contains(MCPError, match=r"^Too many requests: .* Try again in \d+ s\.$", depth=2)
    (group,) = raised.value.exceptions
    assert [exc.error.code for exc in group.exceptions if isinstance(exc, MCPError)] == [RATE_LIMITED]
    log = anna.get(f"/api/workspaces/{ws}/agent-log", params={"key": key["id"]}).json()["actions"]
    assert [a["action"] for a in log] == ["draw_list_boards", "draw_list_boards"]
    assert [a["result"] for a in log].count("rate_limited") == 1


# --- Invalid keys per address ---------------------------------------------------------------------------------


def raw(instance, key: str, ip: str | None = None) -> httpx.Response:
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
               "Authorization": f"Bearer {key}"}
    if ip:
        headers["X-Forwarded-For"] = ip
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "t", "version": "1"}}}
    return httpx.post(f"{instance.url}/mcp", json=body, headers=headers)


@pytest.mark.parametrize("instance", [{"MP_INVALID_KEY_WINDOW_SECONDS": str(WINDOW), "_proxy": True}], indirect=True)
def test_invalid_keys_throttle_the_address(instance):
    emails = api_create_accounts(instance, ["Anna"])
    anna = login(instance.url, emails["Anna"], ADMIN_PASSWORD)
    ws = anna.post("/api/workspaces", json={"name": "Team"}, headers=csrf(anna)).json()["id"]
    good = anna.post(f"/api/workspaces/{ws}/keys", json={"name": "Build agent", "role": "editor", "expiresInDays": 1},
                     headers=csrf(anna)).json()["key"]
    for _ in range(10):
        assert raw(instance, "mp_wrong", "203.0.113.7").status_code == 401
    # A valid key works from the throttled address, also one never used from there; an invalid one waits
    assert raw(instance, good, "203.0.113.7").status_code == 200
    r = raw(instance, "mp_wrong", "203.0.113.7")
    assert r.status_code == 429 and 1 <= int(r.headers["Retry-After"]) <= WINDOW
    assert raw(instance, good, "203.0.113.7").status_code == 200
    assert raw(instance, good, "198.51.100.9").status_code == 200  # another address
    assert raw(instance, good).status_code == 200  # the address of the proxy itself is not blocked
    wait_window()
    assert raw(instance, "mp_wrong", "203.0.113.7").status_code == 401
    assert raw(instance, good, "203.0.113.7").status_code == 200


@pytest.mark.parametrize("instance", [{"MP_LOGIN_WINDOW_SECONDS": "60"}], indirect=True)
def test_concurrent_login_attempts_do_not_bypass_the_limit(instance):
    """30 concurrent failed attempts check at most 10 passwords; after that the correct one gets 429 as well."""
    from concurrent.futures import ThreadPoolExecutor

    email = api_create_accounts(instance, ["Anna"])["Anna"]

    def attempt(password):
        c = httpx.Client(base_url=instance.url)
        try:
            return c.post("/api/auth/login", json={"email": email, "password": password}, headers=csrf(c)).status_code
        finally:
            c.close()

    with ThreadPoolExecutor(max_workers=30) as pool:
        codes = list(pool.map(attempt, ["wrong-wrong-wrong"] * 30))
    assert codes.count(401) <= 10 and codes.count(429) >= 20, codes
    assert attempt(ADMIN_PASSWORD) == 429


@pytest.mark.parametrize("instance", [{"MP_INVALID_KEY_WINDOW_SECONDS": "60", "_proxy": True}], indirect=True)
def test_concurrent_invalid_keys_do_not_bypass_the_limit(instance):
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=30) as pool:
        codes = list(pool.map(lambda _: raw(instance, "mp_wrong", "203.0.113.9").status_code, range(30)))
    assert codes.count(401) == 10 and codes.count(429) == 20, codes


def test_limits_must_be_positive():
    from pydantic import ValidationError

    from manypens.core.config import Settings

    with pytest.raises(ValidationError):
        Settings(database_url="postgresql://x/y", secret_key="s" * 40, login_max_failures=0)


@pytest.mark.parametrize("instance", [{"MP_API_RATE_LIMIT": "5", "MP_API_RATE_WINDOW_SECONDS": "60"}],
                         indirect=True)
def test_api_limit_not_bypassed_by_cookie_spelling(instance):
    """A cookie value in quotation marks or an additional cookie count just the same."""
    email = api_create_accounts(instance, ["Anna"])["Anna"]
    anna = login(instance.url, email, ADMIN_PASSWORD)
    token = anna.cookies.get("mp_session")
    time.sleep(0.1)
    variants = [f'mp_session="{token}"', f"__Host-mp_session=wrong; mp_session={token}",
                f"mp_session={token}; mp_session=wrong"]
    codes = []
    for i in range(12):
        r = httpx.get(f"{instance.url}/api/workspaces", headers={"Cookie": variants[i % 3]})
        codes.append(r.status_code)
    assert 429 in codes and codes.count(200) <= 5, codes


@pytest.mark.parametrize("instance", [{"MP_API_RATE_LIMIT": "5", "MP_API_RATE_WINDOW_SECONDS": "60"}],
                         indirect=True)
def test_api_limit_not_bypassed_by_two_cookie_headers(instance):
    """Two cookie headers (first an invalid one, then a valid one) count like one cookie."""
    import http.client
    from urllib.parse import urlsplit

    email = api_create_accounts(instance, ["Anna"])["Anna"]
    token = login(instance.url, email, ADMIN_PASSWORD).cookies.get("mp_session")
    parts = urlsplit(instance.url)
    codes = []
    for _ in range(10):
        conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=10)
        conn.putrequest("GET", "/api/workspaces")
        conn.putheader("Cookie", "mp_session=wrong")
        conn.putheader("Cookie", f"mp_session={token}")
        conn.endheaders()
        codes.append(conn.getresponse().status)
        conn.close()
    assert 429 in codes and codes.count(200) <= 5, codes


@pytest.mark.parametrize("instance", [{"MP_MCP_RATE_LIMIT": "5", "MP_MCP_RATE_WINDOW_SECONDS": "60"}],
                         indirect=True)
def test_mcp_limit_counts_invalid_and_unknown_calls(instance):
    """Calls with invalid arguments and calls of unknown tools count as well."""
    emails = api_create_accounts(instance, ["Anna"])
    anna = login(instance.url, emails["Anna"], ADMIN_PASSWORD)
    ws = anna.post("/api/workspaces", json={"name": "Team"}, headers=csrf(anna)).json()["id"]
    key = anna.post(f"/api/workspaces/{ws}/keys", json={"name": "One", "role": "viewer", "expiresInDays": 1},
                    headers=csrf(anna)).json()
    agent = Agent(instance.url, key["key"])
    texts = []
    for i in range(8):
        try:
            res = agent.call("draw_read_board" if i % 2 else "does_not_exist", {})
            texts.append(text_of(res))
        except Exception as exc:  # noqa: BLE001
            texts.append(str(exc))
    assert sum("Too many requests" in t for t in texts) >= 3, texts
    log = anna.get(f"/api/workspaces/{ws}/agent-log", params={"key": key["id"]}).json()["actions"]
    # Refused calls of a key are recorded once per window, the others are only counted
    assert [a["result"] for a in log].count("rate_limited") == 1


def test_oversized_login_input_is_refused_before_it_reaches_the_limiter(instance):
    """A huge email address (1 MB) is refused instead of ending up as a key in the limiter: its body is above the limit
    of every request (413 before it is read, manypens.core.bodylimit); a long one within that limit with 422; normal
    failed attempts still count."""
    c = httpx.Client(base_url=instance.url, timeout=30)
    huge = "a" * 1_000_000 + "@example.test"
    r = c.post("/api/auth/login", json={"email": huge, "password": "x"}, headers=csrf(c))
    assert r.status_code == 413, r.status_code
    assert r.json() == {"detail": {"code": "body_too_large", "limit": 65536}}
    r = c.post("/api/auth/login", json={"email": "a" * 255 + "@x.test", "password": "x"}, headers=csrf(c))
    assert r.status_code == 422
    r = c.post("/api/auth/login", json={"email": "nobody@example.test", "password": "x" * 2000}, headers=csrf(c))
    assert r.status_code == 422
    r = c.post("/api/auth/login", json={"email": "nobody@example.test", "password": "wrong"}, headers=csrf(c))
    assert r.status_code == 401
    c.close()
