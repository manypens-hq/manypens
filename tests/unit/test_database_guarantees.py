"""What the application relies on from its database, on PostgreSQL and on SQLite alike (manypens.core.db).

Locks: `with_for_update()` keeps what it read until the commit, also against a writer of another process, concurrent
read-modify-write cycles lose nothing, a transaction that has read can still write after another one committed,
readers never wait for a writer, and the write lock is given back on commit, rollback, and close. Writes that wait
for something slow (a mail, image processing in the thread pool) do not hold up other writers. An insert of the same
row at the same time stores it once. Foreign keys delete and unlink rows, and rows created one after the other are
ordered by their creation time (also in the lists of access keys and invitations); a change in the realtime channel
sets the time of the board.

Every test runs on the database of the run (MP_TEST_DATABASE). Tests with time limits: tests/conftest.py,
SERIAL_MODULES."""

import io
import sqlite3
import threading
import time
from datetime import datetime

import sqlalchemy
from PIL import Image as PILImage
from pycrdt import Doc, create_update_message
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session as DbSession
from test_board_content import FIRST, ORIGIN, element_update, sync
from test_board_import_export import do_import, example
from test_invitations import ctx, invite  # noqa: F401  (fixture)
from test_workspaces import account_id, app, team  # noqa: F401  (fixtures)

from conftest import SQLITE, _db_name, unique_email
from leftovers import database_file
from manypens.core import invitations, security
from manypens.core.db import SQLITE_BUSY_TIMEOUT_MS, insert_ignore, make_engine
from manypens.core.models import Account, Workspace, utcnow
from manypens.draw import boardio
from manypens.draw.models import Board, BoardImage, Image

# A writer that waits for a lock that is never given back fails after the busy timeout. Everything below this bound
# counts as "did not wait for a lock".
NO_WAIT_S = 2.0
assert NO_WAIT_S < SQLITE_BUSY_TIMEOUT_MS / 1000


def png(color: tuple[int, int, int]) -> bytes:
    out = io.BytesIO()
    PILImage.new("RGB", (8, 8), color).save(out, "PNG")
    return out.getvalue()


def test_engine_has_the_settings_the_locks_are_written_for(clean_db):
    engine = make_engine(clean_db)
    try:
        with engine.connect() as conn:
            if SQLITE:
                settings = {p: conn.exec_driver_sql(f"PRAGMA {p}").scalar()
                            for p in ("journal_mode", "foreign_keys", "busy_timeout", "synchronous")}
                assert settings == {"journal_mode": "wal", "foreign_keys": 1, "busy_timeout": SQLITE_BUSY_TIMEOUT_MS,
                                    "synchronous": 1}  # 1 = NORMAL
            else:
                assert conn.exec_driver_sql("SHOW transaction_isolation").scalar() == "read committed"
    finally:
        engine.dispose()


def test_a_transaction_that_has_read_can_write_after_another_one_committed(clean_db):
    """On SQLite a transaction that reads first and writes later must not fail because another one committed in
    between (SQLITE_BUSY_SNAPSHOT, which no busy timeout helps against)."""
    engine = make_engine(clean_db)
    try:
        with DbSession(engine) as first:
            assert first.scalar(select(func.count()).select_from(Workspace)) == 0
            with DbSession(engine) as second, second.begin():
                second.add(Workspace(name="Second"))
            first.add(Workspace(name="First"))
            first.commit()
        with DbSession(engine) as db:
            assert sorted(db.scalars(select(Workspace.name))) == ["First", "Second"]
    finally:
        engine.dispose()


def test_locked_read_modify_write_cycles_lose_no_update(clean_db):
    """Four threads count up the same value, each step reading it with with_for_update() and writing it back."""
    engine = make_engine(clean_db)
    try:
        with DbSession(engine) as db, db.begin():
            ws = Workspace(name="0")
            db.add(ws)
            db.flush()
            ws_id = ws.id
        errors: list[BaseException] = []

        def count_up() -> None:
            try:
                for _ in range(10):
                    with DbSession(engine) as db, db.begin():
                        row = db.scalar(select(Workspace).where(Workspace.id == ws_id).with_for_update())
                        value = int(row.name)
                        time.sleep(0.002)  # a little work between reading and writing
                        row.name = str(value + 1)
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=count_up) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == []
        with DbSession(engine) as db:
            assert db.get(Workspace, ws_id).name == "40"
    finally:
        engine.dispose()


def test_reads_do_not_wait_for_a_writing_transaction(team, app):  # noqa: F811
    """While a transaction has written and not yet committed, the application still answers requests that only read
    the database. The request runs while the test thread holds the writing transaction open."""
    ws, anna, *_ = team
    with app.state.sessionmaker() as writer:
        writer.add(Workspace(name="Not committed"))
        writer.flush()  # holds the write lock (SQLite) or the new row (PostgreSQL)
        start = time.monotonic()
        r = anna.get("/api/workspaces")
        took = time.monotonic() - start
        assert r.status_code == 200, r.text
        assert [w["name"] for w in r.json()["workspaces"]] == ["Team A"]
        r = anna.get(f"/api/workspaces/{ws}")
        assert r.status_code == 200
        writer.rollback()
    assert took < NO_WAIT_S, f"a read waited {took:.1f} s for a writing transaction"


def test_the_lock_is_given_back_on_commit_rollback_and_close(clean_db):
    """After a writing transaction ends in any of the three ways, the next one gets the lock of the same row at once
    (NOWAIT: PostgreSQL fails at once, SQLite would wait for the busy timeout and then fail)."""
    engine = make_engine(clean_db)
    try:
        with DbSession(engine) as db, db.begin():
            ws = Workspace(name="Row")
            db.add(ws)
            db.flush()
            ws_id = ws.id
        for end in ("commit", "rollback", "close"):
            db = DbSession(engine)
            db.scalar(select(Workspace).where(Workspace.id == ws_id).with_for_update())
            db.add(Workspace(name=end))
            db.flush()
            getattr(db, end)()
            start = time.monotonic()
            with DbSession(engine) as other, other.begin():
                assert other.scalar(select(Workspace).where(Workspace.id == ws_id).with_for_update(nowait=True))
            assert time.monotonic() - start < NO_WAIT_S, end
            db.close()
    finally:
        engine.dispose()


def test_the_same_row_inserted_at_once_is_stored_once(clean_db):
    """insert_ignore in two transactions that are open at the same time: both succeed, one row is stored."""
    engine = make_engine(clean_db)
    image_id = "a" * 64
    started = threading.Barrier(2)
    errors: list[BaseException] = []

    def store() -> None:
        try:
            with DbSession(engine) as db:
                started.wait(timeout=10)
                insert_ignore(db, Image, id=image_id, mime_type="image/png", width=8, height=8, size=100)
                time.sleep(0.2)  # still open while the other one inserts
                db.commit()
        except BaseException as exc:
            errors.append(exc)

    try:
        threads = [threading.Thread(target=store) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == []
        with DbSession(engine) as db:
            assert db.scalar(select(func.count()).select_from(Image)) == 1
    finally:
        engine.dispose()


def test_the_same_image_uploaded_at_once_is_stored_once(team, app):  # noqa: F811
    """Several members upload the same image to the same board at the same time: every upload succeeds with the same
    image, and the database holds it once."""
    ws, anna, ben, *_ = team
    board = anna.post(f"/api/workspaces/{ws}/boards", {"name": "Board"}).json()["id"]
    data = png((10, 200, 30))
    results: list[tuple[int, str]] = []

    def upload(user) -> None:
        r = user.c.post(f"/api/boards/{board}/images", files={"file": ("same.png", data, "image/png")},
                        headers=user.csrf())
        results.append((r.status_code, r.json().get("imageId", r.text)))

    threads = [threading.Thread(target=upload, args=(u,)) for u in (anna, ben, anna, ben)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [s for s, _ in results] == [201] * 4, results
    assert len({i for _, i in results}) == 1
    with app.state.sessionmaker() as db:
        assert db.scalar(select(func.count()).select_from(Image)) == 1
        assert db.scalar(select(func.count()).select_from(BoardImage)) == 1


def test_other_writes_go_on_while_an_invitation_mail_is_sent(ctx, monkeypatch):  # noqa: F811
    """Sending the invitation mail can take seconds. Meanwhile the invitation holds no write lock: another write
    completes before the mail is out."""
    admin, _, engine, _ = ctx
    sending, release = threading.Event(), threading.Event()
    original = invitations.send_mail

    def slow_mail(*args, **kwargs) -> None:
        sending.set()
        release.wait(timeout=30)
        original(*args, **kwargs)

    monkeypatch.setattr(invitations, "send_mail", slow_mail)
    result: list[int] = []
    inviting = threading.Thread(target=lambda: result.append(invite(admin, unique_email("slow")).status_code))
    inviting.start()
    try:
        assert sending.wait(timeout=30), "the invitation mail was not sent"
        start = time.monotonic()
        with DbSession(engine) as db, db.begin():
            db.add(Workspace(name="Meanwhile"))
        took = time.monotonic() - start
    finally:
        release.set()
        inviting.join()
    assert result == [201]
    assert took < NO_WAIT_S, f"a write waited {took:.1f} s for the invitation mail"


def test_an_import_with_images_does_not_block_the_event_loop(team, monkeypatch):  # noqa: F811
    """An import stores its images in the thread pool. A request of the same client that writes in the event loop
    (a role change) and comes in right then waits only for the images, not for the busy timeout."""
    ws, anna, ben, *_ = team
    board = anna.post(f"/api/workspaces/{ws}/boards", {"name": "Import"}).json()["id"]
    ben_id = account_id(ben)
    stored = threading.Event()
    original = boardio.store_images

    def store_then_linger(*args, **kwargs):
        ids = original(*args, **kwargs)
        stored.set()
        time.sleep(0.5)  # the role change arrives while the image rows are written but not yet committed
        return ids

    monkeypatch.setattr(boardio, "store_images", store_then_linger)
    doc = example()
    assert doc["images"]
    result: list[int] = []
    importing = threading.Thread(target=lambda: result.append(do_import(anna, board, doc).status_code))
    importing.start()
    try:
        assert stored.wait(timeout=30), "the import stored no images"
        start = time.monotonic()
        r = anna.patch(f"/api/workspaces/{ws}/members/{ben_id}", {"role": "viewer"})
        took = time.monotonic() - start
    finally:
        importing.join()
    assert r.status_code == 200, r.text
    assert result == [200]
    assert took < NO_WAIT_S, f"the role change waited {took:.1f} s behind the import"


def test_foreign_keys_delete_and_unlink_rows(clean_db):
    """ON DELETE CASCADE and SET NULL take effect in the database itself (on SQLite only with foreign_keys=ON)."""
    engine = make_engine(clean_db)
    try:
        with DbSession(engine) as db, db.begin():
            anna = Account(email="anna@example.test", name="Anna", password_hash=security.hash_password("x" * 12))
            gone, kept = Workspace(name="Gone"), Workspace(name="Kept")
            db.add_all([anna, gone, kept])
            db.flush()
            db.add_all([Board(workspace_id=gone.id, name="A", created_by=anna.id),
                        Board(workspace_id=kept.id, name="B", created_by=anna.id)])
            gone_id, anna_id = gone.id, anna.id
        with engine.begin() as conn:
            conn.execute(delete(Workspace).where(Workspace.id == gone_id))
            conn.execute(delete(Account).where(Account.id == anna_id))
        with DbSession(engine) as db:
            boards = db.execute(select(Board.name, Board.created_by)).all()
        assert boards == [("B", None)]
    finally:
        engine.dispose()


def test_rows_created_one_after_the_other_are_ordered_newest_first(clean_db):
    """Creation times have fractions of a second on both databases: rows created within the same second keep their
    order (lists such as invitations and access keys show the newest first)."""
    engine = make_engine(clean_db)
    try:
        for name in ("first", "second", "third"):
            with DbSession(engine) as db, db.begin():
                db.add(Workspace(name=name))
        with DbSession(engine) as db:
            names = db.scalars(select(Workspace.name).order_by(Workspace.created_at.desc())).all()
            times = db.scalars(select(Workspace.created_at)).all()
        assert names == ["third", "second", "first"]
        assert len(set(times)) == 3
    finally:
        engine.dispose()


def test_a_writer_of_another_process_waits_for_a_locked_transaction(clean_db):
    """A writer outside this process (here a connection that does not use manypens.core.db, so it does not know the lock
    of the process) wants to change a row between the locked read and the write of a transaction of the
    application. It waits until the transaction has committed, and both changes are kept. On SQLite this needs
    BEGIN IMMEDIATE: with a plain BEGIN the other writer would commit first and the transaction of the application
    would then fail at its first write (SQLITE_BUSY_SNAPSHOT)."""
    engine = make_engine(clean_db)
    try:
        with DbSession(engine) as db, db.begin():
            ws = Workspace(name="0")
            db.add(ws)
            db.flush()
            ws_id = ws.id
        other: list[str] = []

        def other_process() -> None:
            try:
                if SQLITE:
                    con = sqlite3.connect(database_file(_db_name(clean_db)), timeout=10, isolation_level=None)
                    try:
                        con.execute("BEGIN IMMEDIATE")
                        con.execute("UPDATE workspaces SET name = name || '-other'")
                        con.execute("COMMIT")
                    finally:
                        con.close()
                else:
                    plain = sqlalchemy.create_engine(clean_db)
                    try:
                        with plain.begin() as conn:
                            conn.execute(text("UPDATE workspaces SET name = name || '-other'"))
                    finally:
                        plain.dispose()
                other.append("committed")
            except Exception as exc:
                other.append(f"failed: {exc}")

        thread = threading.Thread(target=other_process)
        with DbSession(engine) as db:
            row = db.scalar(select(Workspace).where(Workspace.id == ws_id).with_for_update())
            thread.start()
            time.sleep(0.3)  # the other writer is waiting now
            row.name = row.name + "-app"
            db.commit()
        thread.join()
        assert other == ["committed"]
        with DbSession(engine) as db:
            assert db.get(Workspace, ws_id).name == "0-app-other"
    finally:
        engine.dispose()


def _in_the_first_half_of_a_second() -> None:
    """Waits for the first half of a second, so that what follows ends within the same second."""
    while utcnow().microsecond > 400_000:
        time.sleep(0.01)


def test_access_keys_are_listed_newest_first(team):  # noqa: F811
    """Keys created within the same second: the list of the owner (and the key filter of the action log) shows the
    newest first."""
    ws, anna, *_ = team
    _in_the_first_half_of_a_second()
    for name in ("first", "second", "third"):
        r = anna.post(f"/api/workspaces/{ws}/keys", {"name": name, "role": "editor", "expiresInDays": 30})
        assert r.status_code == 201, r.text
    assert [k["name"] for k in anna.get(f"/api/workspaces/{ws}/keys").json()["keys"]] == ["third", "second", "first"]
    log = anna.get(f"/api/workspaces/{ws}/agent-log").json()
    assert [k["name"] for k in log["keys"]] == ["third", "second", "first"]


def test_invitations_are_listed_newest_first(ctx):  # noqa: F811
    admin, *_ = ctx
    emails = [unique_email(n) for n in ("first", "second", "third")]
    _in_the_first_half_of_a_second()
    for email in emails:
        assert invite(admin, email).status_code == 201
    listed = admin.get("/api/admin/invitations").json()["invitations"]
    assert [i["email"] for i in listed] == emails[::-1]


def test_a_change_in_the_realtime_channel_sets_the_time_of_the_board(team):  # noqa: F811
    """The time of the last change of a board (updatedAt) is that of the change, with fractions of a second, also
    when it comes through the realtime channel."""
    ws, anna, *_ = team
    board = anna.post(f"/api/workspaces/{ws}/boards", {"name": "Live"}).json()["id"]
    _in_the_first_half_of_a_second()
    before = utcnow()
    with anna.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as conn, \
            anna.c.websocket_connect(f"/ws/boards/{board}", headers=ORIGIN) as watcher:
        doc, seen = Doc(), Doc()
        sync(conn, doc)
        sync(watcher, seen)
        conn.send_bytes(create_update_message(element_update(doc, FIRST)))
        watcher.receive_bytes()  # distributed, so it is stored (the update is stored first)
    updated = datetime.fromisoformat(anna.get(f"/api/boards/{board}").json()["updatedAt"])
    assert updated > before, f"updatedAt {updated} is before the change at {before}"
