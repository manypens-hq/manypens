#!/usr/bin/env python3
"""Load test: 5,000 elements, 19 simulated participants, latency and frame rate.

  uv run python scripts/load_test.py --url https://board.example.org --email loadtest@... --password ...
      [--participants 19] [--warmup 30] [--duration 120] [--browser chromium|firefox|none] [--headed]
      [--out run.json] [--browser-log arrivals.json]

Sequence: create a board with 5,000 elements (fixed seed, grid of 100 × 50 cells of 200 × 200 units each), run
19 participants as pycrdt clients over the realtime channel (pointer at 10 Hz, one change every 2 s each: moving or
recoloring a random element), 30 s warm-up, 120 s latency measurement, then 30 s of frame counting in the measuring
browser (scripts/frame_counter.js) while the load keeps running. Output: median latency, number of evaluated
changes, average frames per second; raw data as JSON. The measuring browser needs an instance with the test build of
the web interface (npm run build:test, as scripts/dev.sh builds it): an installed package has no measuring interface,
so against one run it with --browser none.

Latency: time from sending a change until it arrives at the next simulated participant (index + 1) and, if a
measuring browser runs, there. Clocks: participants and the measuring browser run on the same machine (Date.now()
and time.time() read the same clock); if the measuring browser runs on another machine, the clocks have to be
synchronized via NTP, and its arrivals are added with --browser-log.
"""

# ruff: noqa: S311  (randomness only for reproducible test data and time offsets, not for security)
from __future__ import annotations

import argparse
import asyncio
import json
import math
import platform
import random
import ssl
import statistics
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import httpx
from pycrdt import Doc, Map, MapEvent, YSyncMessageType, create_sync_message, create_update_message, handle_sync_message
from websockets.asyncio.client import connect

ROOT = Path(__file__).resolve().parent.parent
SEED = 4711
COLS, ROWS, CELL = 100, 50, 200
# 20 cells per pattern, 5 patterns per row, 50 rows: 1,500 R, 750 E, 500 D, 750 A, 250 L, 500 F, 750 T
PATTERN = "RAERADRAETFRLDTFERTR"
TYPES = {"R": "rectangle", "E": "ellipse", "D": "diamond", "A": "arrow", "L": "line", "F": "freehand", "T": "text"}
PATTERNS = [{"color": None, "pattern": "hachure"}, {"color": "#a5d8ff", "pattern": "solid"},
            {"color": "#b2f2bb", "pattern": "hachure"}, {"color": "#ffec99", "pattern": "cross-hatch"}]
STROKES = ["#1e1e1e", "#e03131", "#2f9e44", "#1971c2", "#f08c00"]
MOVABLE = ("text", "freehand", "line")  # only elements without bindings are moved, so no bound arrow has to follow
POINTER_HZ = 10
CHANGE_EVERY_S = 2.0
WORKSPACE_NAME = "Load test"


# --- Board ------------------------------------------------------------------------------------------------------


def element_id(rng: random.Random) -> str:
    return str(uuid.UUID(int=rng.getrandbits(128), version=4))


def board_elements(seed: int = SEED) -> list[dict]:
    """The 5,000 elements of the load test board (deterministic)."""
    rng = random.Random(seed)
    ids = [[element_id(rng) for _ in range(COLS)] for _ in range(ROWS)]
    out = []
    z = 0
    for row in range(ROWS):
        for col in range(COLS):
            kind = TYPES[PATTERN[col % len(PATTERN)]]
            x0, y0 = col * CELL, row * CELL
            z += 1
            base = {"id": ids[row][col], "type": kind, "angle": 0, "z": z, "groupIds": [],
                    "seed": rng.randint(1, 2**31 - 1),
                    "style": {"strokeColor": rng.choice(STROKES), "fill": rng.choice(PATTERNS),
                              "strokeWidth": rng.choice([1, 2, 4]), "strokeStyle": "solid", "opacity": 1}}
            if kind in ("rectangle", "ellipse", "diamond"):
                out.append({**base, "x": x0 + 30, "y": y0 + 50, "width": 140, "height": 100,
                            "label": {"text": f"{kind[0].upper()}{row}-{col}", "fontSize": 20}})
            elif kind == "arrow":
                # from the right edge of the shape on the left to the left edge of the shape on the right
                # (neighboring cells)
                out.append({**base, "x": x0 - 30, "y": y0 + 100, "width": 260, "height": 0,
                            "points": [[0, 0], [260, 0]], "label": {"text": "→", "fontSize": 20},
                            "startBinding": {"elementId": ids[row][col - 1], "anchor": [1, 0.5]},
                            "endBinding": {"elementId": ids[row][col + 1], "anchor": [0, 0.5]},
                            "startArrowhead": "none", "endArrowhead": "arrow"})
            elif kind == "line":
                out.append({**base, "x": x0 + 20, "y": y0 + 40, "width": 160, "height": 120,
                            "points": [[0, 0], [80, 120], [160, 0]]})
            elif kind == "freehand":
                pts = [[round(i * 4, 2), round(60 + 50 * math.sin(i / 4 + col), 2), round(0.3 + (i % 10) / 20, 2)]
                       for i in range(40)]
                ys = [p[1] for p in pts]
                top = min(ys)
                pts = [[p[0], round(p[1] - top, 2), p[2]] for p in pts]
                out.append({**base, "x": x0 + 20, "y": y0 + 40 + top, "width": 156,
                            "height": round(max(ys) - top, 2), "points": pts})
            else:
                out.append({**base, "x": x0 + 20, "y": y0 + 85, "width": 160, "height": 30,
                            "text": f"Note {row}-{col}", "fontSize": 20, "textAlign": "left"})
    return out


def to_ymap(el: dict) -> Map:
    fields = {k: v for k, v in el.items() if k != "style"}
    fields["style"] = Map(dict(el["style"]))
    return Map(fields)


# --- HTTP and channel --------------------------------------------------------------------------------------------


class TestCa:
    """With --ca: the participants trust the test CA, and the measuring browser accepts the certificate."""
    active = False
    context: ssl.SSLContext | None = None

    @classmethod
    def ws(cls, url: str) -> dict:
        return {"ssl": cls.context} if cls.context and url.startswith("wss") else {}


def login(url: str, email: str, password: str) -> httpx.Client:
    client = httpx.Client(base_url=url, timeout=30, verify=TestCa.context or True)
    csrf = client.get("/api/session").json()["csrfToken"]
    client.post("/api/auth/login", json={"email": email, "password": password},
                headers={"X-CSRF-Token": csrf}).raise_for_status()
    return client


def csrf(client: httpx.Client) -> dict:
    return {"X-CSRF-Token": client.get("/api/session").json()["csrfToken"]}


def create_board(client: httpx.Client, workspace: str | None) -> tuple[str, str]:
    if workspace is None:
        workspace = client.post("/api/workspaces", json={"name": WORKSPACE_NAME}, headers=csrf(client)).json()["id"]
    name = f"Load test {datetime.now().strftime('%Y-%m-%d %H:%M')}"
    r = client.post(f"/api/workspaces/{workspace}/boards", json={"name": name}, headers=csrf(client))
    r.raise_for_status()
    return workspace, r.json()["id"]


def ws_url(base: str, board: str) -> str:
    return base.rstrip("/").replace("http", "ws", 1) + f"/ws/boards/{board}"


def cookie_header(client: httpx.Client) -> str:
    return "; ".join(f"{k}={v}" for k, v in client.cookies.items())


async def sync(ws, doc: Doc) -> None:
    await ws.send(create_sync_message(doc))
    while True:
        msg = await ws.recv()
        if msg[0] != 0:
            continue
        reply = handle_sync_message(msg[1:], doc)
        if reply:
            await ws.send(reply)
        if msg[1] == YSyncMessageType.SYNC_STEP2:
            return


async def fill_board(base: str, client: httpx.Client, board: str, elements: list[dict]) -> None:
    async with connect(ws_url(base, board), additional_headers={"Cookie": cookie_header(client)}, origin=base,
                       **TestCa.ws(ws_url(base, board)),
                       max_size=None, open_timeout=30) as ws:
        doc = Doc()
        await sync(ws, doc)
        if "elements" not in doc.keys():
            doc["elements"] = Map()
        target = doc.get("elements", type=Map)
        for start in range(0, len(elements), 500):  # in chunks, so that no update exceeds the limit of the server
            before = doc.get_state()
            with doc.transaction():
                for el in elements[start:start + 500]:
                    target[el["id"]] = to_ymap(el)
            await ws.send(create_update_message(doc.get_update(before)))
        await ws.send(create_sync_message(doc))  # round trip: everything has been processed
        while True:
            msg = await ws.recv()
            if msg[0] == 0 and msg[1] == YSyncMessageType.SYNC_STEP2:
                return


# --- Participants ------------------------------------------------------------------------------------------------


def awareness_message(client_id: int, clock: int, state: dict) -> bytes:
    def uint(n: int) -> bytes:
        out = bytearray()
        while True:
            b = n & 0x7F
            n >>= 7
            out.append(b | 0x80 if n else b)
            if not n:
                return bytes(out)

    raw = json.dumps(state).encode()
    update = uint(1) + uint(client_id) + uint(clock) + uint(len(raw)) + raw
    return uint(1) + uint(len(update)) + update


class Run:
    """Shared state of all participants in the process."""

    def __init__(self, participants: int, elements: list[dict], seed: int) -> None:
        self.n = participants
        self.rng = random.Random(seed + 1)
        self.elements = elements
        self.movable = [e for e in elements if e["type"] in MOVABLE]
        self.seq = 0
        # values of its own for each run: arrivals of an earlier run (same seed) never match this one that way
        self.salt = random.SystemRandom().randint(1, 999)
        self.t0 = time.time() + 1.0  # shared schedule: participant i sends at t0 + i·2 s/n + k·2 s
        self.sent: dict[tuple, tuple[float, int]] = {}  # (id, field, value) → (time sent, sender)
        self.arrivals: dict[tuple, dict[int, float]] = {}  # (id, field, value) → {receiver: time}
        self.window: tuple[float, float] | None = None
        self.stop = asyncio.Event()
        self.errors: list[str] = []

    def next_change(self) -> tuple[str, str, object]:
        self.seq += 1
        if self.seq % 2:
            el = self.rng.choice(self.movable)
            return el["id"], "x", round(el["x"] + self.seq * 0.001 + self.salt * 0.000001, 6)
        el = self.rng.choice(self.elements)
        return el["id"], "style.strokeColor", f"#{(self.seq * 7919 + self.salt * 104729) % 0xFFFFFF:06x}"


async def participant(run: Run, index: int, base: str, cookie: str, board: str) -> None:
    doc = Doc()
    try:
        async with connect(ws_url(base, board), additional_headers={"Cookie": cookie}, origin=base, max_size=None,
                           **TestCa.ws(ws_url(base, board)),
                           open_timeout=30, ping_interval=None) as ws:
            await sync(ws, doc)
            elements = doc.get("elements", type=Map)

            def observe(events) -> None:
                now = time.time()
                for ev in events:
                    if not isinstance(ev, MapEvent) or not ev.path:
                        continue
                    eid = ev.path[0]
                    prefix = ".".join(str(p) for p in ev.path[1:])
                    for key, info in ev.keys.items():
                        field = f"{prefix}.{key}" if prefix else key
                        k = (eid, field, info.get("newValue"))
                        if k in run.sent:
                            run.arrivals.setdefault(k, {}).setdefault(index, now)

            elements.observe_deep(observe)

            async def receive() -> None:
                async for msg in ws:
                    if msg[0] == 0:
                        handle_sync_message(msg[1:], doc)

            async def pointer() -> None:
                clock = 0
                phase = random.random() * 2 * math.pi
                while not run.stop.is_set():
                    clock += 1
                    t = time.time()
                    x = 10000 + 3000 * math.cos(t / 3 + phase)
                    y = 5000 + 2000 * math.sin(t / 2 + phase)
                    await ws.send(awareness_message(doc.client_id, clock, {"pointer": {"x": x, "y": y}}))
                    await asyncio.sleep(1 / POINTER_HZ)

            async def change() -> None:
                # fixed schedule instead of "2 s after the last send": the number of changes stays the same under
                # load
                k = 0
                while not run.stop.is_set():
                    due = run.t0 + index * CHANGE_EVERY_S / run.n + k * CHANGE_EVERY_S
                    k += 1
                    await asyncio.sleep(max(0.0, due - time.time()))
                    if run.stop.is_set():
                        return
                    eid, field, value = run.next_change()
                    before = doc.get_state()
                    with doc.transaction():
                        target = elements[eid]
                        if field == "x":
                            target["x"] = value
                        else:
                            target["style"]["strokeColor"] = value
                    run.sent[(eid, field, value)] = (time.time(), index)
                    await ws.send(create_update_message(doc.get_update(before)))

            tasks = [asyncio.create_task(c()) for c in (receive, pointer, change)]
            await run.stop.wait()
            for t in tasks:
                t.cancel()
    except Exception as exc:  # noqa: BLE001
        run.errors.append(f"Participant {index}: {exc!r}")


# --- Measuring browser (Playwright) ------------------------------------------------------------------------------


class Browser:
    def __init__(self, kind: str, headed: bool, base: str, email: str, password: str, board: str) -> None:
        from playwright.async_api import async_playwright
        self.kind, self.headed, self.base, self.email, self.password, self.board = (kind, headed, base, email,
                                                                                    password, board)
        self._pw = async_playwright()

    async def start(self) -> None:
        self.pw = await self._pw.start()
        self.browser = await getattr(self.pw, self.kind).launch(headless=not self.headed)
        self.ctx = await self.browser.new_context(viewport={"width": 1600, "height": 1000}, device_scale_factor=1,
                                                  locale="en-US", ignore_https_errors=TestCa.active)
        page = await self.ctx.new_page()
        await page.goto(f"{self.base}/login")
        await page.get_by_label("Email").fill(self.email)
        await page.get_by_label("Password").fill(self.password)
        await page.get_by_role("button", name="Sign in").click()
        await page.wait_for_url(lambda u: "/login" not in u)
        await page.goto(f"{self.base}/draw/b/{self.board}")
        await page.get_by_test_id("board-sync").and_(page.locator('[data-synced="true"]')).wait_for(timeout=120000)
        # through the browser automation instead of a <script> element: the Content Security Policy of the instance
        # (script-src 'self') forbids inline scripts, and the measurement does not change that
        await page.evaluate((ROOT / "scripts" / "frame_counter.js").read_text(encoding="utf-8"))
        self.page = page
        self.version = self.browser.version

    async def probe_start(self) -> None:
        await self.page.evaluate("manypensProbeStart()")

    async def probe_stop(self) -> list[dict]:
        return await self.page.evaluate("manypensProbeStop()")

    async def frames(self, screenshot: str | None) -> dict:
        result = await self.page.evaluate("manypensFrames()")
        # plausibility: this many elements the measuring browser had, and this is how the view looked at the end
        result["elementsInBrowser"] = await self.page.evaluate("window.__manypensElements().length")
        if screenshot:
            await self.page.screenshot(path=screenshot)
        return result

    async def close(self) -> None:
        await self.browser.close()
        await self.pw.stop()


# --- Evaluation --------------------------------------------------------------------------------------------------


def collect(run: Run) -> list[dict]:
    """For each change in the measurement window: time sent, sender, latency to the next and to all participants
    (ms)."""
    start, end = run.window
    raw = []
    for k, (t_sent, sender) in run.sent.items():
        if not start <= t_sent < end:
            continue
        arrivals = run.arrivals.get(k, {})
        nxt = (sender + 1) % run.n
        raw.append({"id": k[0], "field": k[1], "value": k[2], "sent": t_sent, "sender": sender,
                    "toNext": round((arrivals[nxt] - t_sent) * 1000, 2) if nxt in arrivals else None,
                    "toAll": {str(i): round((t - t_sent) * 1000, 2) for i, t in arrivals.items()}})
    return raw


def add_browser(raw: list[dict], window: tuple[float, float], arrivals: list[dict]) -> dict:
    """Assigns the arrivals of the measuring browser to the changes. An arrival only counts if it lies after the
    send and at most 30 s after the measurement window; everything else (another run, wrong clock) is rejected and
    reported."""
    first: dict[tuple, float] = {}
    for a in arrivals:
        first.setdefault((a["id"], a["field"], a["value"]), a["t"] / 1000)
    late = window[1] + 30
    matched = rejected = 0
    for entry in raw:
        t = first.get((entry["id"], entry["field"], entry["value"]))
        entry["toBrowser"] = None
        if t is None:
            continue
        if entry["sent"] <= t <= late:
            entry["toBrowser"] = round((t - entry["sent"]) * 1000, 2)
            matched += 1
        else:
            rejected += 1
    return {"browserArrivals": len(arrivals), "browserMatched": matched, "browserRejected": rejected}


def summary(raw: list[dict], participants: int, duration: float) -> dict:
    sim = [e["toNext"] for e in raw if e["toNext"] is not None]
    browser = [e["toBrowser"] for e in raw if e.get("toBrowser") is not None]
    has_browser = any("toBrowser" in e for e in raw)
    all_receivers = [ms for e in raw for ms in e["toAll"].values()]

    def p95(values):
        return round(statistics.quantiles(values, n=20)[18], 1) if len(values) >= 20 else None

    return {
        "changes": len(raw),
        "evaluatedSim": len(sim),
        "medianSimMs": round(statistics.median(sim), 1) if sim else None,
        "p95SimMs": p95(sim),
        "medianAllReceiversMs": round(statistics.median(all_receivers), 1) if all_receivers else None,
        "evaluatedBrowser": len(browser) if has_browser else None,
        "medianBrowserMs": round(statistics.median(browser), 1) if browser else None,
        "p95BrowserMs": p95(browser),
        # a full run (19 participants, 120 s) is valid if at least 1,100 of about 1,140 changes were evaluated
        "valid": (len(sim) >= 1100 and (not has_browser or len(browser) >= 1100))
        if participants == 19 and duration == 120 else None,
    }


def print_report(report: dict, out: str | None) -> None:
    valid = report["valid"]
    print()
    print(f"Changes in the measurement window: {report['changes']}")
    print(f"Evaluated (next participant):      {report['evaluatedSim']}"
          + ("" if valid is None else ("  (valid)" if valid else "  (INVALID: < 1,100)")))
    print(f"Median latency, participants:      {report['medianSimMs']} ms (95 %: {report['p95SimMs']} ms)")
    if report["evaluatedBrowser"] is not None:
        print(f"Median latency, measuring browser: {report['medianBrowserMs']} ms "
              f"(95 %: {report['p95BrowserMs']} ms, {report['evaluatedBrowser']} evaluated)")
        if report.get("browserRejected"):
            print(f"  rejected: {report['browserRejected']} arrivals outside the measurement window (another run?)")
    if report.get("frames"):
        f = report["frames"]
        print(f"Frames per second (average):       {f['fps']}  (per second: {f['perSecond']})")
    if report.get("errors"):
        print("Errors:", *report["errors"], sep="\n  ")
    if out:
        print(f"Raw data: {out}")


def write(report: dict, out: str | None) -> None:
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(json.dumps(report, ensure_ascii=False, indent=1))


def load_test_workspace(client: httpx.Client) -> str | None:
    """Reuses an existing workspace named WORKSPACE_NAME instead of creating a new one for every run."""
    for ws in client.get("/api/workspaces").json().get("workspaces", []):
        if ws.get("name") == WORKSPACE_NAME and ws.get("role") in ("owner", "editor"):
            return ws["id"]
    return None


async def main_async(a) -> int:
    base = a.url.rstrip("/")
    owner = login(base, a.email, a.password)
    elements = board_elements(SEED)
    workspace, board = create_board(owner, a.workspace or load_test_workspace(owner))
    print(f"Board {board}: writing {len(elements)} elements ...", flush=True)
    t0 = time.time()
    await fill_board(base, owner, board, elements)
    print(f"  written in {time.time() - t0:.1f} s", flush=True)

    browser = None
    if a.browser != "none":
        browser = Browser(a.browser, a.headed, base, a.email, a.password, board)
        await browser.start()
        print(f"Measuring browser {a.browser} {browser.version} open", flush=True)

    run = Run(a.participants, elements, SEED)
    sessions = [login(base, a.email, a.password) for _ in range(a.participants)]
    tasks = [asyncio.create_task(participant(run, i, base, cookie_header(s), board)) for i, s in enumerate(sessions)]
    print(f"{a.participants} participants running; {a.warmup} s warm-up ...", flush=True)
    await asyncio.sleep(a.warmup)
    if browser:
        await browser.probe_start()
    window_start = time.time()
    print(f"Latency measurement {a.duration} s (start {datetime.now().strftime('%H:%M:%S')}) ...", flush=True)
    await asyncio.sleep(a.duration)
    run.window = (window_start, time.time())
    print(f"End of the latency measurement {datetime.now().strftime('%H:%M:%S')}", flush=True)
    browser_arrivals = await browser.probe_stop() if browser else None
    frames = None
    if browser:
        print("Frame counter, 30 s under load ...", flush=True)
        frames = await browser.frames(a.screenshot)
    elif a.keep_running:
        print(f"Load keeps running for {a.keep_running} s (frame counter by hand) ...", flush=True)
        await asyncio.sleep(a.keep_running)
    await asyncio.sleep(2)  # let the last changes arrive
    run.stop.set()
    await asyncio.gather(*tasks)
    if browser:
        await browser.close()
    raw = collect(run)
    browser_info = add_browser(raw, run.window, browser_arrivals) if browser_arrivals is not None else {}
    report = {
        "runId": f"{board}/{run.salt}", "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "url": base, "board": board, "workspace": workspace, "seed": SEED, "elements": len(elements),
        "participants": a.participants, "warmupS": a.warmup, "durationS": a.duration, "window": run.window,
        "pointerHz": POINTER_HZ, "changeEveryS": CHANGE_EVERY_S,
        "client": {"python": platform.python_version(), "platform": platform.platform()},
        "browser": {"kind": a.browser, "version": getattr(browser, "version", None)} if browser else None,
        "errors": run.errors, "frames": frames, **browser_info,
        **summary(raw, a.participants, a.duration), "raw": raw,
    }
    write(report, a.out)
    print_report(report, a.out)
    if browser is None:
        print("\nTo evaluate the arrivals of a measuring browser afterwards:\n"
              f"  load_test.py --evaluate {a.out or '<raw-data.json>'} --browser-log arrivals.json"
              + ("" if a.out else "  (pass --out for that)"))
    return 1 if run.errors or report["valid"] is False else 0


def evaluate_file(a) -> int:
    """Evaluates an earlier run with the arrivals of a browser that was measured by hand."""
    report = json.loads(Path(a.evaluate).read_text())
    if not a.browser_log:
        print("--browser-log is missing")
        return 2
    arrivals = json.loads(Path(a.browser_log).read_text())
    report.update(add_browser(report["raw"], tuple(report["window"]), arrivals))
    report.update(summary(report["raw"], report["participants"], report["durationS"]))
    if a.frames_log:
        report["frames"] = json.loads(Path(a.frames_log).read_text())
    out = a.out or a.evaluate
    write(report, out)
    print_report(report, out)
    if report["browserMatched"] == 0:
        print("No arrival matches this run: the file is from another run or the clocks are not synchronized.")
        return 1
    return 1 if report["valid"] is False else 0


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--url")
    p.add_argument("--email")
    p.add_argument("--password")
    p.add_argument("--workspace", help=f'existing workspace (otherwise "{WORKSPACE_NAME}", created if needed)')
    p.add_argument("--participants", type=int, default=19)
    p.add_argument("--warmup", type=float, default=30)
    p.add_argument("--duration", type=float, default=120)
    p.add_argument("--browser", choices=["chromium", "firefox", "none"], default="chromium")
    p.add_argument("--headed", action="store_true", help="show the measuring browser (recommended for the measurement)")
    p.add_argument("--keep-running", type=float, default=0,
                   help="without an automated browser: keep the load running for this many seconds after the "
                   "latency measurement")
    p.add_argument("--out", help="raw data as JSON")
    p.add_argument("--screenshot", help="screenshot of the measuring browser after the frame counter (PNG)")
    p.add_argument("--ca", help="certificate of your own test CA (PEM): the simulated participants trust it, and "
                   "the measuring browser accepts the certificate of the instance. Not needed for an instance "
                   "with a publicly trusted certificate.")
    p.add_argument("--evaluate", help="evaluate the raw data of an earlier run (with --browser-log)")
    p.add_argument("--browser-log", help="arrivals from the browser measured by hand (manypensProbeStop)")
    p.add_argument("--frames-log", help="result of the frame counter run by hand (manypensFrames)")
    a = p.parse_args(argv)
    if a.evaluate:
        return evaluate_file(a)
    if not (a.url and a.email and a.password):
        p.error("--url, --email and --password are required (except with --evaluate)")
    if a.ca:
        TestCa.active = True
        TestCa.context = ssl.create_default_context(cafile=a.ca)
    try:
        return asyncio.run(main_async(a))
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        hint = {401: "sign-in failed (email or password)", 403: "no permission",
                404: "workspace not found"}.get(code, "request refused")
        print(f"Error: {hint} - {exc.request.method} {exc.request.url.path} → HTTP {code}")
        return 2
    except httpx.HTTPError as exc:
        print(f"Error: server not reachable ({exc})")
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
