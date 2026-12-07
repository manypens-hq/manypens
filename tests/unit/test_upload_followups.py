"""Edge cases of image uploads and embedded images: an image that is too large in the JSON import names the maximum
size; a JPEG in MPO format (cameras, phones) is accepted and stored as JPEG; large and concurrent uploads do not
block the application."""

import base64
import io
import json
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
    from conftest import ADMIN_PASSWORD, api_create_accounts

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
    worker.start()
    worst = 0.0
    time.sleep(0.3)
    while worker.is_alive():
        start = time.monotonic()
        httpx.get(f"{fresh_instance.url}/api/health", timeout=30).raise_for_status()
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


@pytest.fixture
def instance_and_held_connections(request, tmp_path):
    """An instance and a function that counts the database connections the instance holds in an open transaction.

    PostgreSQL: a fresh instance in its own process; its connections show in pg_stat_activity. SQLite has no list
    of the connections of another process (and a session that only reads has no open SQLite transaction, see
    manypens.core.db), so there the instance runs with uvicorn in a thread of the test process, and the count is the
    number of connections its sessions have taken from the pool."""
    from sqlalchemy import text
    from sqlalchemy.engine import make_url

    from conftest import DEV_DB_URL, SQLITE, Instance, _free_port, create_database, drop_database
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

    import threading
    import time

    import uvicorn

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
        yield Instance(url=url, database_url=db_url, setup_key=key, log=tmp_path / "app.log"), \
            app.state.engine.pool.checkedout
    finally:
        server.should_exit = True
        thread.join(timeout=30)
        drop_database(db_url)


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


def test_upload_rights_are_checked_again_after_waiting(fresh_instance):
    """The upload returns the database connection before waiting and checks the rights again afterwards. If someone
    becomes a viewer during the re-encoding, their image does not end up in the board."""
    import threading
    import time

    from PIL import ImageFilter
    from sqlalchemy import text

    from board_tools import login
    from conftest import ADMIN_PASSWORD, api_create_accounts, api_create_workspace
    from manypens.core.db import make_engine

    emails = api_create_accounts(fresh_instance, ["Anna", "Ben"])
    anna, ben = (login(fresh_instance.url, emails[n], ADMIN_PASSWORD) for n in ("Anna", "Ben"))
    a_csrf = {"X-CSRF-Token": anna.get("/api/session").json()["csrfToken"]}
    b_csrf = {"X-CSRF-Token": ben.get("/api/session").json()["csrfToken"]}
    ws = api_create_workspace(fresh_instance.url, "W", emails["Anna"], {emails["Ben"]: "editor"})
    ben_id = next(m["accountId"] for m in anna.get(f"/api/workspaces/{ws}").json()["members"]
                  if m["email"] == emails["Ben"])
    # Anna occupies both slots with large, noisy images; Ben's image is large as well. The order is fixed instead of
    # relying on fixed waiting times: the test continues only when all uploads are sent completely. Otherwise, under
    # load, Ben's upload could still be uploading at the role change, so that the first check (not the repeated
    # one) refuses it, or a small image could be finished before the change (201).
    def noisy(side: int) -> bytes:
        buf = io.BytesIO()
        Image.effect_noise((side, side), 60).convert("RGB").filter(ImageFilter.GaussianBlur(0.6)).save(
            buf, "JPEG", quality=40)
        return buf.getvalue()

    out = io.BytesIO(noisy(6300))
    small = io.BytesIO(noisy(4000))  # Ben's image (stays below 10 MB when cleaned), recognizable by its width of 4000

    def multipart(name: str, data: bytes, sent: threading.Event):
        """Multipart content as a stream; `sent` is set when the last part is sent. This makes sure that the server
        has the file (and is no longer busy uploading) before the test continues."""
        boundary = "mpTestBoundary7f3a"
        head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
                "Content-Type: image/jpeg\r\n\r\n").encode()

        def body():
            yield head
            for i in range(0, len(data), 1 << 20):
                yield data[i:i + (1 << 20)]
            yield f"\r\n--{boundary}--\r\n".encode()
            sent.set()
        return body(), {"Content-Type": f"multipart/form-data; boundary={boundary}"}

    def scenario(board: str) -> dict:
        result: dict = {}

        def post(client, headers, name, data, sent, key=None):
            content, ctype = multipart(name, data, sent)
            r = client.post(f"/api/boards/{board}/images", content=content, headers={**headers, **ctype}, timeout=120)
            if key:
                result["status"], result["done"] = r.status_code, time.monotonic()

        sent_big = [threading.Event() for _ in range(8)]
        blockers = [threading.Thread(target=post, args=(anna, a_csrf, "large.jpg", out.getvalue(), e))
                    for e in sent_big]  # two are computing, six wait ahead of Ben (about 0.7 s of re-encoding each)
        for t in blockers:
            t.start()
        assert all(e.wait(60) for e in sent_big), "the large uploads were not sent"
        time.sleep(0.5)  # the server has accepted them; two are computing, six wait for a slot
        sent_ben = threading.Event()
        worker = threading.Thread(target=post, args=(ben, b_csrf, "ben.jpg", small.getvalue(), sent_ben, "ben"))
        worker.start()
        engine = make_engine(fresh_instance.database_url)
        try:
            assert sent_ben.wait(60), "Ben's upload was not sent"
            # Ben's upload has passed the first check and waits for a slot behind six uploads (the first check can be
            # delayed under load, because the re-encoding in the threads slows down the event loop)
            time.sleep(1.5)
            result["patch"] = time.monotonic()
            anna.patch(f"/api/workspaces/{ws}/members/{ben_id}", json={"role": "viewer"},
                       headers=a_csrf).raise_for_status()
            result["patched"] = time.monotonic()  # the role change is stored
            worker.join()
            for t in blockers:
                t.join()
            with engine.connect() as conn:
                result["linked"] = conn.execute(text(
                    "SELECT count(*) FROM draw_board_images bi JOIN draw_images i ON i.id = bi.image_id "
                    "WHERE bi.board_id = :b AND i.width = 4000"), {"b": board}).scalar()
        finally:
            engine.dispose()
        return result

    board = anna.post(f"/api/workspaces/{ws}/boards", json={"name": "B"}, headers=a_csrf).json()["id"]
    result = scenario(board)
    assert result["status"] in (403, 404), result
    assert result["linked"] == 0, "the image is in the board although the rights were withdrawn"
