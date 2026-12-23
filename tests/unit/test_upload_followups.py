"""Edge cases of image uploads and embedded images: an image that is too large in the JSON import names the maximum
size; a JPEG in MPO format (cameras, phones) is accepted and stored as JPEG; large and concurrent uploads do not
block the application."""

import base64
import contextlib
import io
import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import HTTPException
from PIL import Image

from manypens.draw import boardio, images

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = json.loads((ROOT / "schema" / "examples" / "example-board.json").read_text(encoding="utf-8"))


def test_mpo_is_accepted_as_jpeg():
    first, second = Image.new("RGB", (40, 30), (200, 10, 10)), Image.new("RGB", (40, 30), (10, 10, 200))
    out = io.BytesIO()
    first.save(out, "MPO", save_all=True, append_images=[second])
    content, mime, width, height = images.reencode(out.getvalue())
    assert mime == "image/jpeg" and (width, height) == (40, 30)
    assert Image.open(io.BytesIO(content)).format == "JPEG"


def test_oversized_embedded_image_names_the_limit():
    doc = json.loads(json.dumps(EXAMPLE))
    key = next(iter(doc["images"]))
    doc["images"][key]["data"] = base64.b64encode(b"\x89PNG" + b"0" * 10_500_000).decode()
    with pytest.raises(HTTPException) as exc:
        boardio.check_document(doc)
    assert exc.value.detail["kind"] == "image_too_large"
    assert exc.value.detail["path"] == f'$.images["{key}"].data' or exc.value.detail["path"].endswith(".data")


def test_embedded_image_of_exactly_the_limit_is_not_called_too_large():
    """An image of exactly 10,000,000 bytes is allowed (as for an upload); 10,000,001 bytes are not."""
    for size, too_large in ((images.MAX_BYTES, False), (images.MAX_BYTES - 1, False), (images.MAX_BYTES + 1, True)):
        doc = json.loads(json.dumps(EXAMPLE))
        key = next(iter(doc["images"]))
        doc["images"][key]["data"] = base64.b64encode(b"\x89PNG" + b"0" * (size - 4)).decode()
        try:
            boardio.check_document(doc)
            kind = None
        except HTTPException as exc:
            kind = exc.detail["kind"]
        assert (kind == "image_too_large") == too_large, (size, kind)


def test_photo_that_grows_when_reencoded_is_still_accepted():
    """A valid JPEG below 10 MB that would grow beyond the limit when re-encoded with quality 90 is cleaned with a
    lower quality and accepted."""
    from PIL import ImageFilter

    img = Image.effect_noise((4400, 4400), 60).convert("RGB").filter(ImageFilter.GaussianBlur(0.6))
    original, at_90 = io.BytesIO(), io.BytesIO()
    img.save(original, "JPEG", quality=75)
    img.save(at_90, "JPEG", quality=90)
    assert len(original.getvalue()) < images.MAX_BYTES < len(at_90.getvalue())  # the case this test is about
    content, mime, width, height = images.reencode(original.getvalue())
    assert mime == "image/jpeg" and (width, height) == (4400, 4400)
    assert len(content) <= images.MAX_BYTES


def test_large_upload_does_not_block_the_application(fresh_instance):
    """While a large image is being cleaned (several seconds), the application keeps answering (re-encoding runs in
    the thread pool instead of the event loop)."""
    import threading
    import time

    import httpx
    from PIL import ImageFilter

    from board_tools import login
    from conftest import ADMIN_PASSWORD, api_create_accounts, no_garbage_collection

    email = api_create_accounts(fresh_instance, ["Anna"])["Anna"]
    anna = login(fresh_instance.url, email, ADMIN_PASSWORD)
    csrf = {"X-CSRF-Token": anna.get("/api/session").json()["csrfToken"]}
    ws = anna.post("/api/workspaces", json={"name": "W"}, headers=csrf).json()["id"]
    board = anna.post(f"/api/workspaces/{ws}/boards", json={"name": "B"}, headers=csrf).json()["id"]
    # 40 megapixels of noise: every re-encoding takes about 1 s, all quality steps together several seconds
    img = Image.effect_noise((6300, 6300), 60).convert("RGB").filter(ImageFilter.GaussianBlur(0.6))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=40)
    data = out.getvalue()
    assert len(data) < images.MAX_BYTES
    result = {}

    def upload():
        start = time.monotonic()
        r = anna.post(f"/api/boards/{board}/images", files={"file": ("photo.jpg", data, "image/jpeg")},
                      headers=csrf, timeout=120)
        result["status"], result["seconds"] = r.status_code, time.monotonic() - start

    worker = threading.Thread(target=upload)
    worst = 0.0
    # One client, made before the measurement: making one takes tens of milliseconds of this process
    with httpx.Client(timeout=30) as health, no_garbage_collection():
        worker.start()
        time.sleep(0.3)
        while worker.is_alive():
            start = time.monotonic()
            health.get(f"{fresh_instance.url}/api/health").raise_for_status()
            worst = max(worst, time.monotonic() - start)
            time.sleep(0.1)
        worker.join()
    # The result is 201 or 413 (the cleaned image may exceed the size limit); what counts here is that the
    # application answers
    assert result["status"] in (201, 413), result
    assert worst < 0.5, f"the application did not answer for {worst:.1f} s (upload {result['seconds']:.1f} s)"


def test_at_most_two_images_are_reencoded_at_once(monkeypatch):
    """Concurrent uploads re-encode at most two images at the same time (memory)."""
    import threading
    import time

    running, peak, lock = [0], [0], threading.Lock()

    def slow(data):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.2)
        with lock:
            running[0] -= 1
        return data, "image/png", 1, 1

    monkeypatch.setattr(images, "_reencode", slow)
    threads = [threading.Thread(target=images.reencode, args=(b"x",)) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert peak[0] == 2, peak[0]


def test_waiting_uploads_do_not_hold_threads(monkeypatch):
    """Waiting uploads wait in the event loop, not in the thread pool. If the limit of two concurrent re-encodings
    were enforced inside the thread pool, every waiting upload would hold a thread of the shared pool (40), which
    also serves all synchronous routes and the realtime channel. At most two run in the thread pool."""
    import asyncio
    import threading
    import time

    active, peak, lock = 0, 0, threading.Lock()

    def slow_reencode(data):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.1)
        with lock:
            active -= 1
        return b"x", "image/png", 1, 1

    monkeypatch.setattr(images, "reencode", slow_reencode)

    async def main():
        await asyncio.gather(*(images.reencode_limited(b"") for _ in range(12)))

    asyncio.run(main())
    assert peak <= images.UPLOAD_SLOTS, f"{peak} threads of the thread pool were occupied at the same time"


@contextlib.contextmanager
def instance_in_this_process(tmp_path: Path) -> Iterator[tuple]:
    """An instance with its own database, served by uvicorn in a thread of the test process, and its application: a
    test can replace functions of the application (monkeypatch) and read its state."""
    import threading
    import time

    import uvicorn

    from conftest import Instance, _free_port, create_database, drop_database
    from manypens.core import auth
    from manypens.core.config import Settings
    from manypens.main import create_app

    db_url = create_database()
    url = f"http://127.0.0.1:{_free_port()}"
    app = create_app(Settings(database_url=db_url, base_url=url), announce_setup_key=False)
    key = auth.ensure_setup_key(app.state.engine)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=int(url.rsplit(":", 1)[1]), log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 30
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server.started, "the instance does not start"
        yield Instance(url=url, database_url=db_url, setup_key=key, log=tmp_path / "app.log"), app
    finally:
        server.should_exit = True
        thread.join(timeout=30)
        drop_database(db_url)


@pytest.fixture
def instance_and_held_connections(request, tmp_path):
    """An instance and a function that counts the database connections the instance holds in an open transaction.

    PostgreSQL: a fresh instance in its own process; its connections show in pg_stat_activity. SQLite has no list
    of the connections of another process (and a session that only reads has no open SQLite transaction, see
    manypens.core.db), so there the instance runs with uvicorn in a thread of the test process, and the count is the
    number of connections its sessions have taken from the pool."""
    from sqlalchemy import text
    from sqlalchemy.engine import make_url

    from conftest import DEV_DB_URL, SQLITE
    from manypens.core.db import make_engine

    if not SQLITE:
        instance = request.getfixturevalue("fresh_instance")
        database = make_url(instance.database_url).database
        admin = make_engine(DEV_DB_URL, isolation_level="AUTOCOMMIT")
        with admin.connect() as conn:
            yield instance, lambda: conn.execute(text(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = :d AND state = 'idle in transaction'"),
                {"d": database}).scalar()
        admin.dispose()
        return

    with instance_in_this_process(tmp_path) as (instance, app):
        yield instance, app.state.engine.pool.checkedout


def test_many_waiting_uploads_do_not_hold_the_database_pool(instance_and_held_connections):
    """A waiting upload returns its database connection before it waits for one of the two re-encoding slots. If each
    waiting upload held a connection of the database pool (5 + 10) in an open transaction, about 20 concurrent large
    uploads would stall the application for many seconds. While 24 uploads wait, the instance holds only a few
    connections in an open transaction, and requests that need the database are answered."""
    import threading
    import time

    from PIL import ImageFilter

    from board_tools import login
    from conftest import ADMIN_PASSWORD, api_create_accounts

    instance, held_connections = instance_and_held_connections
    email = api_create_accounts(instance, ["Anna"])["Anna"]
    anna = login(instance.url, email, ADMIN_PASSWORD)
    csrf = {"X-CSRF-Token": anna.get("/api/session").json()["csrfToken"]}
    ws = anna.post("/api/workspaces", json={"name": "W"}, headers=csrf).json()["id"]
    board = anna.post(f"/api/workspaces/{ws}/boards", json={"name": "B"}, headers=csrf).json()["id"]
    img = Image.effect_noise((3200, 3200), 60).convert("RGB").filter(ImageFilter.GaussianBlur(0.6))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=40)
    data = out.getvalue()
    statuses = []

    def upload():
        r = anna.post(f"/api/boards/{board}/images", files={"file": ("photo.jpg", data, "image/jpeg")},
                      headers=csrf, timeout=180)
        statuses.append(r.status_code)

    workers = [threading.Thread(target=upload) for _ in range(24)]
    for w in workers:
        w.start()
    held, worst = [], 0.0
    while any(w.is_alive() for w in workers):
        held.append(held_connections())
        start = time.monotonic()
        anna.get("/api/workspaces", timeout=60).raise_for_status()
        worst = max(worst, time.monotonic() - start)
        time.sleep(0.1)
    for w in workers:
        w.join()
    assert statuses.count(201) == 24, statuses
    # Median of the samples: if waiting uploads kept their connections, the instance would hold all 15 connections
    # permanently; short peaks caused by running requests (up to 8 were seen under load) do not count
    held.sort()
    median = held[len(held) // 2]
    assert median <= 4, f"a median of {median} connections in an open transaction while uploads wait: {held}"
    assert worst < 2.0, f"a request that needs the database waited {worst:.1f} s behind the uploads"


def test_upload_rights_are_checked_again_after_waiting(tmp_path, monkeypatch):
    """The upload returns the database connection before waiting and checks the rights again afterwards. If someone
    becomes a viewer while their upload waits for a slot, their image does not end up in the board.

    The order is fixed by events of the application instead of waiting times: Anna's two uploads hold both slots
    until the test lets them go, Ben's upload has passed the first check, has been read, and waits for a slot when
    his role changes."""
    import threading

    from sqlalchemy import text

    from board_tools import login
    from conftest import ADMIN_PASSWORD, api_create_accounts, api_create_workspace
    from manypens.core.db import make_engine

    def picture(width: int) -> bytes:
        buf = io.BytesIO()
        Image.new("RGB", (width, 40), (30, 120, 200)).save(buf, "JPEG")
        return buf.getvalue()

    annas, bens = picture(120), picture(160)  # Ben's image is recognizable by its width of 160
    in_slot = threading.Semaphore(0)  # one release per upload of Anna's that holds a slot
    let_go = threading.Event()
    ben_waits = threading.Event()
    reencode, reencode_limited = images.reencode, images.reencode_limited

    def holding_reencode(data: bytes):
        if data == annas:
            in_slot.release()
            assert let_go.wait(60), "the test did not let the slots go"
        return reencode(data)

    async def watched_reencode_limited(data: bytes):
        if data == bens:
            ben_waits.set()  # after the first check and the body, before the slot
        return await reencode_limited(data)

    monkeypatch.setattr(images, "reencode", holding_reencode)
    monkeypatch.setattr(images, "reencode_limited", watched_reencode_limited)

    with instance_in_this_process(tmp_path) as (instance, _):
        emails = api_create_accounts(instance, ["Anna", "Ben"])
        anna, ben = (login(instance.url, emails[n], ADMIN_PASSWORD) for n in ("Anna", "Ben"))
        a_csrf = {"X-CSRF-Token": anna.get("/api/session").json()["csrfToken"]}
        b_csrf = {"X-CSRF-Token": ben.get("/api/session").json()["csrfToken"]}
        ws = api_create_workspace(instance.url, "W", emails["Anna"], {emails["Ben"]: "editor"})
        ben_id = next(m["accountId"] for m in anna.get(f"/api/workspaces/{ws}").json()["members"]
                      if m["email"] == emails["Ben"])
        board = anna.post(f"/api/workspaces/{ws}/boards", json={"name": "B"}, headers=a_csrf).json()["id"]
        statuses: dict[str, list[int]] = {"anna": [], "ben": []}

        def post(client, headers, data, who):
            r = client.post(f"/api/boards/{board}/images", files={"file": ("photo.jpg", data, "image/jpeg")},
                            headers=headers, timeout=120)
            statuses[who].append(r.status_code)

        uploads = [threading.Thread(target=post, args=(anna, a_csrf, annas, "anna"))
                   for _ in range(images.UPLOAD_SLOTS)]
        try:
            for t in uploads:
                t.start()
            for _ in uploads:
                assert in_slot.acquire(timeout=60), "Anna's uploads did not take the slots"
            uploads.append(threading.Thread(target=post, args=(ben, b_csrf, bens, "ben")))
            uploads[-1].start()
            assert ben_waits.wait(60), "Ben's upload did not reach the wait for a slot"
            anna.patch(f"/api/workspaces/{ws}/members/{ben_id}", json={"role": "viewer"},
                       headers=a_csrf).raise_for_status()
        finally:
            let_go.set()
            for t in uploads:
                t.join(120)
        engine = make_engine(instance.database_url)
        try:
            with engine.connect() as conn:
                linked = conn.execute(text(
                    "SELECT count(*) FROM draw_board_images bi JOIN draw_images i ON i.id = bi.image_id "
                    "WHERE bi.board_id = :b AND i.width = :w"), {"b": board, "w": 160}).scalar()
        finally:
            engine.dispose()
        anna.close()
        ben.close()
    assert statuses["anna"] == [201] * images.UPLOAD_SLOTS, statuses
    assert statuses["ben"] in ([403], [404]), statuses
    assert linked == 0, "the image is in the board although the rights were withdrawn"
