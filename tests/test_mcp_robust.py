"""MCP that holds up: a job that hangs is stopped after its time limit, its caller gets a clear
error, and the jobs after it run; an internal error tells whether the change may have been saved;
draw_read_board describes only the images that belong to the board, and an agent sees an image by
rendering its element; a valid key works from an address that is throttled for invalid
keys; and refused calls above the limit of a key are recorded once per time window.

Tests with time limits (jobs stopped after 4 s, waits of a few seconds): tests/conftest.py,
SERIAL_MODULES. The time limit of a job includes the start of a new worker process (about 1 s), so
the jobs here first start the workers they need.
"""

import asyncio
import base64
import io
import os
import socket
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from board_tools import login, read_elements, write_elements
from mcp_client import Agent, image_of, text_of
from PIL import Image as PilImage
from sqlalchemy.orm import Session as DbSession

from manypens.core import mcp_server, security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.models import Account
from manypens.draw import agent_edits, mcp_jobs, mcp_tools
from manypens.main import create_app

PASSWORD = "a-long-password"
LIMIT_S = 4.0  # the time limit of a job in these tests


# --- Jobs (run in the worker processes) -----------------------------------------------------------


def hang(*_: Any) -> None:
    time.sleep(3600)


def pid_after(seconds: float, marks: str) -> int:
    """Wait, then give the process ID; every start leaves a line in the file `marks`."""
    with Path(marks).open("a", encoding="utf-8") as f:
        f.write(f"{os.getpid()}\n")
    time.sleep(seconds)
    return os.getpid()


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def until(condition: Callable[[], bool], timeout: float = 10) -> bool:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True


@pytest.fixture
def short_limit(monkeypatch) -> None:
    monkeypatch.setattr(mcp_jobs, "JOB_TIMEOUT_S", LIMIT_S)


def test_a_hanging_png_job_is_stopped_and_the_jobs_after_it_run(short_limit, tmp_path):
    """A PNG job that hangs holds the only PNG worker. After the time limit its caller gets
    TimedOut, its worker process is gone, and the job of another key that waited behind it runs."""
    marks = str(tmp_path / "marks")

    async def scenario() -> tuple[float, int]:
        await mcp_jobs.render(
            ["key:w"], pid_after, 0, str(tmp_path / "warm")
        )  # the worker is running
        start = time.monotonic()
        stuck = asyncio.create_task(mcp_jobs.render(["key:a"], pid_after, 3600, marks))
        await asyncio.sleep(0.2)
        after = asyncio.create_task(mcp_jobs.render(["key:b"], pid_after, 0, marks))
        with pytest.raises(mcp_jobs.TimedOut):
            await asyncio.wait_for(stuck, 20)
        stopped_after = time.monotonic() - start
        pid = await asyncio.wait_for(after, 20)
        assert await asyncio.wait_for(mcp_jobs.render(["key:a"], pid_after, 0, marks), 20) == pid
        return stopped_after, pid

    stopped_after, pid = asyncio.run(scenario())
    assert LIMIT_S <= stopped_after < LIMIT_S + 5, stopped_after
    first = int(Path(marks).read_text(encoding="utf-8").split()[0])
    assert first != pid  # the next jobs ran in a new worker process
    assert until(lambda: not alive(first)), "the worker of the hanging job is still running"
    assert mcp_jobs._render_jobs == 0
    assert not mcp_jobs._render_queued
    assert not mcp_jobs._workers["render"].stopped  # the stopped pool is not kept


def test_a_hanging_read_job_is_stopped_and_the_job_beside_it_runs_again(short_limit, tmp_path):
    """Two read workers: one job hangs, another runs beside it. Stopping the hanging one ends the
    pool; the other job is started again once in a new pool and gives its result."""
    marks = str(tmp_path / "marks")

    async def scenario() -> int:
        # both workers are running and have this module loaded
        warm = str(tmp_path / "warm")
        await asyncio.gather(
            *(mcp_jobs.read([f"key:w{i}"], pid_after, 0.5, warm) for i in range(2))
        )
        stuck = asyncio.create_task(mcp_jobs.read(["key:a"], hang))
        await asyncio.sleep(LIMIT_S - 1)
        beside = asyncio.create_task(mcp_jobs.read(["key:b"], pid_after, 2.0, marks))
        with pytest.raises(mcp_jobs.TimedOut):
            await asyncio.wait_for(stuck, 20)
        pid = await asyncio.wait_for(beside, 30)
        assert await asyncio.wait_for(mcp_jobs.read(["key:a"], os.getpid), 20) > 0
        return pid

    pid = asyncio.run(scenario())
    starts = [int(line) for line in Path(marks).read_text(encoding="utf-8").split()]
    # started twice, the second time in another process
    assert len(starts) == 2
    assert starts[1] == pid
    assert starts[0] != pid
    assert not mcp_jobs._workers["read"].stopped  # every job of the stopped pool has its answer


def test_the_time_limit_counts_from_the_start_of_a_job_not_from_its_wait(short_limit, tmp_path):
    """Two PNG jobs of 2.5 s each, one worker: the second waits 2.5 s and runs 2.5 s, more than the
    time limit together, and still gives its result."""
    marks = str(tmp_path / "marks")

    async def scenario() -> tuple[float, list[int]]:
        await mcp_jobs.render(
            ["key:w"], pid_after, 0, str(tmp_path / "warm")
        )  # the worker is running
        start = time.monotonic()
        pids = await asyncio.wait_for(
            asyncio.gather(
                mcp_jobs.render(["key:a"], pid_after, 2.5, marks),
                mcp_jobs.render(["key:b"], pid_after, 2.5, marks),
            ),
            30,
        )
        return time.monotonic() - start, pids

    took, pids = asyncio.run(scenario())
    assert took > LIMIT_S
    assert pids[0] == pids[1]


# --- Through MCP --------------------------------------------------------------------------------


def png(color: tuple[int, int, int]) -> str:
    out = io.BytesIO()
    PilImage.new("RGB", (32, 24), color).save(out, "PNG")
    return base64.b64encode(out.getvalue()).decode()


def image_element(element_id: str, image_id: str, x: float) -> dict[str, Any]:
    return {
        "id": element_id,
        "type": "image",
        "x": x,
        "y": 0,
        "width": 96,
        "height": 72,
        "angle": 0,
        "z": 1,
        "groupIds": [],
        "seed": 1,
        "imageId": image_id,
        "style": {
            "strokeColor": "#1e1e1e",
            "fill": {"color": None, "pattern": "hachure"},
            "strokeWidth": 2,
            "strokeStyle": "solid",
            "opacity": 1,
        },
    }


@pytest.fixture
def site(clean_db) -> Iterator[dict[str, Any]]:
    """The application under uvicorn in a thread of this process (so that the tests can change it
    while it runs), the invalid-key limit at 3. Anna owns "Team" with the board "Plan" and an
    access key (editor); Ben owns "Other" with the board "Secret"."""
    settings = Settings(
        database_url=clean_db,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://127.0.0.1",
        smtp_host="",
        invalid_key_max=3,
    )
    engine = make_engine(clean_db)
    with DbSession(engine) as db, db.begin():
        for name in ("Anna", "Ben"):
            db.add(
                Account(
                    email=f"{name.lower()}@example.test",
                    name=name,
                    password_hash=security.hash_password(PASSWORD),
                )
            )
    engine.dispose()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    app = create_app(settings, announce_setup_key=False)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run)
    thread.start()
    url = f"http://127.0.0.1:{port}"
    try:
        assert until(lambda: server.started, 30)
        anna = login(url, "anna@example.test", PASSWORD)
        ben = login(url, "ben@example.test", PASSWORD)

        def csrf(c: httpx.Client) -> dict[str, str]:
            return {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}

        ws = anna.post("/api/workspaces", json={"name": "Team"}, headers=csrf(anna)).json()["id"]
        board = anna.post(
            f"/api/workspaces/{ws}/boards", json={"name": "Plan"}, headers=csrf(anna)
        ).json()["id"]
        other = ben.post("/api/workspaces", json={"name": "Other"}, headers=csrf(ben)).json()["id"]
        secret = ben.post(
            f"/api/workspaces/{other}/boards", json={"name": "Secret"}, headers=csrf(ben)
        ).json()["id"]

        def new_key(name: str) -> dict[str, Any]:
            r = anna.post(
                f"/api/workspaces/{ws}/keys",
                json={"name": name, "role": "editor", "expiresInDays": 30},
                headers=csrf(anna),
            )
            r.raise_for_status()
            return r.json()

        key = new_key("Agent")
        yield {
            "app": app,
            "url": url,
            "anna": anna,
            "ben": ben,
            "ws": ws,
            "board": board,
            "secret": secret,
            "key": key,
            "new_key": new_key,
            "agent": Agent(url, key["key"]),
        }
        anna.close()
        ben.close()
    finally:
        server.should_exit = True
        thread.join(30)


def log_of(site: dict[str, Any]) -> list[dict[str, Any]]:
    r = site["anna"].get(f"/api/workspaces/{site['ws']}/agent-log")
    r.raise_for_status()
    return list(r.json()["actions"])


def test_a_png_and_a_read_that_take_too_long_get_a_clear_error_and_the_next_ones_run(
    site, short_limit, monkeypatch
):
    agent, board = site["agent"], site["board"]
    write_elements(
        site["anna"],
        board,
        [image_element(str(uuid.uuid4()), "img", 0)],
        {"img": {"mimeType": "image/png", "data": png((255, 0, 0))}},
    )
    monkeypatch.setattr(mcp_jobs, "render_job", hang)
    res = agent.call("draw_render_png", {"board_id": board})
    assert res.is_error
    assert text_of(res) == (
        "The PNG took longer than 4 s and was stopped. Render a smaller area or use a lower scale."
    )
    monkeypatch.setattr(mcp_jobs, "read_job", hang)
    res = agent.call("draw_read_board", {"board_id": board})
    assert res.is_error
    assert text_of(res) == (
        "Reading the board took longer than 4 s and was stopped; nothing changed. Try again later."
    )
    monkeypatch.undo()
    assert image_of(agent.call("draw_render_png", {"board_id": board})) is not None
    assert not agent.call("draw_read_board", {"board_id": board}).is_error
    entries = [(a["action"], a["result"]) for a in log_of(site)]
    assert entries[:4] == [
        ("draw_read_board", "ok"),
        ("draw_render_png", "ok"),
        ("draw_read_board", "error"),
        ("draw_render_png", "error"),
    ]


def test_an_internal_error_before_storing_says_that_nothing_changed(site, monkeypatch):
    agent, board = site["agent"], site["board"]

    def broken(*_: Any) -> None:
        raise RuntimeError("broken before storing")

    monkeypatch.setattr(agent_edits, "create", broken)
    res = agent.call(
        "draw_create_elements",
        {
            "board_id": board,
            "elements": [{"type": "rectangle", "x": 0, "y": 0, "width": 10, "height": 10}],
        },
    )
    assert res.is_error
    assert text_of(res) == "Internal error, nothing changed"
    assert read_elements(site["anna"], board) == {}
    assert (log_of(site)[0]["result"], log_of(site)[0]["message"]) == ("error", "internal error")


@pytest.mark.parametrize("where", ["while storing", "after storing", "while sending"])
def test_an_internal_error_once_storing_began_says_that_the_change_may_be_saved(
    site, monkeypatch, where
):
    """The change is stored, then something fails: the agent learns that the change may have been
    saved and how to check it, and the change is indeed on the board. "while storing": the store
    itself fails after writing (as a commit whose answer is lost), so the marker has to come before
    the store, not after it."""
    agent, board = site["agent"], site["board"]
    hub = type(site["app"].state.hub)

    def broken(*_: Any) -> None:
        raise RuntimeError(f"broken {where}")

    if where == "while storing":
        store = hub._append

        def written_then_broken(*args: Any) -> None:
            store(*args)
            raise RuntimeError("broken while storing")

        monkeypatch.setattr(hub, "_append", written_then_broken)
    elif where == "after storing":
        monkeypatch.setattr(mcp_tools, "_describe", broken)
    else:
        monkeypatch.setattr(hub, "_take_over", broken)
    res = agent.call(
        "draw_create_elements",
        {
            "board_id": board,
            "elements": [{"type": "rectangle", "x": 0, "y": 0, "width": 10, "height": 10}],
        },
    )
    assert res.is_error
    assert text_of(res) == (
        "Internal error while or after storing the change: the change may have been saved. "
        "Read the "
        "board with draw_read_board to see whether it was saved before you try again."
    )
    monkeypatch.undo()
    stored = list(read_elements(site["anna"], board).values())
    assert [e["type"] for e in stored] == ["rectangle"]
    entry = log_of(site)[0]
    assert (entry["result"], entry["message"]) == ("error", "internal error after storing began")


def test_read_board_describes_only_the_images_of_the_board_and_how_to_see_them(site):
    """An image uploaded to the board and shown by an element: type, size, and the element that
    shows it; an element that names an image of another workspace gets nothing about it. The image
    address of the web client is no use with an access key; rendering the element shows the
    image."""
    anna, ben, board, agent = site["anna"], site["ben"], site["board"], site["agent"]
    write_elements(
        ben,
        site["secret"],
        [image_element(str(uuid.uuid4()), "img", 0)],
        {"img": {"mimeType": "image/png", "data": png((0, 0, 255))}},
    )
    secret_image = next(iter(read_elements(ben, site["secret"]).values()))["imageId"]
    shown, foreign = str(uuid.uuid4()), str(uuid.uuid4())
    write_elements(
        anna,
        board,
        [image_element(shown, "img", 0), image_element(foreign, secret_image, 200)],
        {"img": {"mimeType": "image/png", "data": png((255, 0, 0))}},
    )
    data = agent.call("draw_read_board", {"board_id": board}).structured_content
    own_image = next(e["imageId"] for e in data["board"]["elements"] if e["id"] == shown)
    assert data["images"] == {
        own_image: {"mimeType": "image/png", "width": 32, "height": 24, "elementIds": [shown]}
    }
    # The address of the web client needs a session or a read link; an access key gets 401
    r = httpx.get(
        f"{site['url']}/api/boards/{board}/images/{own_image}",
        headers={"Authorization": f"Bearer {site['key']['key']}"},
    )
    assert r.status_code == 401
    # Rendering the element shows the image: the PNG is red where the image is
    picture = image_of(agent.call("draw_render_png", {"board_id": board, "element_ids": [shown]}))
    assert picture is not None
    pixels = PilImage.open(io.BytesIO(picture)).convert("RGB")
    red = sum(1 for p in pixels.get_flattened_data() if p[0] > 200 and p[1] < 60 and p[2] < 60)
    assert red > 96 * 72 * 0.8, red


def test_a_valid_key_works_while_the_address_is_throttled(site):
    """Three invalid keys throttle the address (429 for further ones). A valid key works from
    there meanwhile, whether it worked from there before or was never used from there; an invalid
    key stays refused until the window has passed."""
    agent, key = site["agent"], site["key"]
    assert not agent.call("draw_list_boards").is_error
    fresh = site["new_key"]("Fresh")

    def post(token: str) -> int:
        return httpx.post(
            f"{site['url']}/mcp",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            },
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        ).status_code

    assert [post(f"mp_wrong{i}") for i in range(3)] == [401, 401, 401]
    assert post("mp_wrong3") == 429
    assert post(fresh["key"]) == 200  # never used from here
    assert post(key["key"]) == 200
    res = agent.call("draw_list_boards")
    assert not res.is_error
    assert "Plan" in text_of(res)
    assert post("mp_wrong4") == 429
    # Revoked meanwhile: it is checked on every request and is refused like any invalid key
    r = site["anna"].delete(
        f"/api/workspaces/{site['ws']}/keys/{key['id']}",
        headers={"X-CSRF-Token": site["anna"].get("/api/session").json()["csrfToken"]},
    )
    r.raise_for_status()
    assert post(key["key"]) == 429
    assert post(fresh["key"]) == 200


def post_mcp(site: dict[str, Any], *tokens: str, method: str = "tools/call") -> httpx.Response:
    """An MCP request with one Authorization header per token, in this order: draw_list_boards."""
    headers = [("Authorization", f"Bearer {t}") for t in tokens] + [
        ("Accept", "application/json, text/event-stream"),
        ("Content-Type", "application/json"),
    ]
    body = {"jsonrpc": "2.0", "id": 1, "method": method}
    if method == "tools/call":
        body["params"] = {"name": "draw_list_boards", "arguments": {}}
    return httpx.post(f"{site['url']}/mcp", headers=headers, json=body)


def test_a_request_with_more_than_one_key_is_refused_and_counted(site):
    """Two Authorization headers, a guessed key first and a valid one last or the other way round:
    400 invalid_request, no tool runs, nothing is recorded, and each such request counts as one
    with an invalid key (three throttle the address). With the address throttled such a request
    is answered 429 like every request without a valid key. A valid key works from there alone,
    not with a second header."""
    key = site["key"]["key"]
    fresh = site["new_key"]("Fresh")["key"]
    assert post_mcp(site, key).status_code == 200  # works from this address
    pairs = [("mp_guessed1", key), (key, "mp_guessed2"), (fresh, key)]
    for tokens in pairs:
        r = post_mcp(site, *tokens)
        assert r.status_code == 400, r.text
        assert r.json()["error"] == "invalid_request"
        assert r.headers["www-authenticate"] == 'Bearer error="invalid_request"'
    # the three requests counted as invalid keys: the address is throttled now
    assert post_mcp(site, "mp_guessed3").status_code == 429
    assert post_mcp(site, fresh).status_code == 200
    assert post_mcp(site, key).status_code == 200
    for tokens in [*pairs, ("mp_guessed4", fresh)]:  # while throttled
        assert post_mcp(site, *tokens).status_code == 429
    assert post_mcp(site, "mp_guessed5").status_code == 429
    calls = [a for a in log_of(site) if a["action"] == "draw_list_boards"]
    # the three calls with a single valid key, nothing else (newest first)
    assert [(a["keyName"], a["result"]) for a in calls] == [
        ("Agent", "ok"),
        ("Fresh", "ok"),
        ("Agent", "ok"),
    ]


def test_refused_calls_above_the_limit_are_recorded_once_per_window(site):
    """A key above its limit: every refused call is refused, but only the first one of each window
    is recorded (and reported as an event); the number of the others is added to that entry. Each
    key has a window of its own."""
    app = site["app"]
    now = [1000.0]
    limiter = app.state.limits.mcp
    limiter.rule = type(limiter.rule)(2, 60.0)
    limiter.clock = lambda: now[0]
    audit = next(
        m for m in app.state.mcp._lowlevel_server.middleware if isinstance(m, mcp_server.Audit)
    )
    audit.clock = lambda: now[0]
    agent = site["agent"]
    other = Agent(site["url"], site["new_key"]("Other")["key"])
    results = [agent.call("draw_list_boards").is_error for _ in range(6)]
    assert results == [False, False, True, True, True, True]
    assert [other.call("draw_list_boards").is_error for _ in range(4)] == [False, False, True, True]

    def refused() -> list[tuple[str, str]]:
        return [(a["keyName"], a["message"]) for a in log_of(site) if a["result"] == "rate_limited"]

    assert [name for name, _ in refused()] == ["Other", "Agent"]  # one entry per key and window
    assert all(
        m.startswith("Too many requests: at most 2 tool calls in 60 s") for _, m in refused()
    )
    now[0] += 61
    assert [agent.call("draw_list_boards").is_error for _ in range(4)] == [False, False, True, True]
    entries = refused()
    assert [name for name, _ in entries] == ["Agent", "Other", "Agent"]
    # the window that has passed got its number when the next refusal came
    assert entries[2][1].endswith("(3 further calls were refused within 60 s and not recorded.)")
    assert "further" not in entries[0][1]


def test_concurrent_refused_calls_of_a_key_write_one_entry_per_window(site, monkeypatch):
    """Twenty calls of one key at the same time, two within its limit: the refused ones write one
    entry together, not one each while the first is still being written (writing it takes a while
    here), and the number of the others is added to it."""
    app = site["app"]
    now = [1000.0]
    limiter = app.state.limits.mcp
    limiter.rule = type(limiter.rule)(2, 60.0)
    limiter.clock = lambda: now[0]
    audit = next(
        m for m in app.state.mcp._lowlevel_server.middleware if isinstance(m, mcp_server.Audit)
    )
    audit.clock = lambda: now[0]
    record = mcp_server.record

    def slow_record(*args: Any) -> int:
        if args[7] == "rate_limited":
            time.sleep(0.5)
        return record(*args)

    monkeypatch.setattr(mcp_server, "record", slow_record)
    key = site["key"]["key"]
    start = threading.Barrier(20)

    def call() -> bool:
        start.wait()
        r = post_mcp(site, key)
        assert r.status_code == 200, r.text
        return "Too many requests" in r.text

    with ThreadPoolExecutor(max_workers=20) as pool:
        refused = sum(pool.map(lambda _: call(), range(20)))
    assert refused == 18

    def entries() -> list[str]:
        return [a["message"] for a in log_of(site) if a["result"] == "rate_limited"]

    assert len(entries()) == 1
    now[0] += 61
    assert ["Too many" in post_mcp(site, key).text for _ in range(3)] == [False, False, True]
    first = entries()[-1]
    assert first.endswith("(17 further calls were refused within 60 s and not recorded.)"), first
    assert len(entries()) == 2


def test_the_number_of_left_out_refusals_is_added_at_the_end_of_the_window(site):
    """No refusal follows the window: its number is added to its entry when the window ends."""
    limiter = site["app"].state.limits.mcp
    limiter.rule = type(limiter.rule)(1, 1.0)
    agent = site["agent"]
    assert [agent.call("draw_list_boards").is_error for _ in range(3)] == [False, True, True]
    expected = "(1 further call was refused within 1 s and not recorded.)"
    deadline = time.monotonic() + 10
    while True:
        (message,) = [a["message"] for a in log_of(site) if a["result"] == "rate_limited"]
        if message.endswith(expected) or time.monotonic() > deadline:
            break
        time.sleep(0.2)
    assert message.endswith(expected), message
