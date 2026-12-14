"""Images that no board shows any more, and image files without a row, are removed
(manypens.draw.unused).

An image is shown by the boards it was uploaded or imported to. When the last of them is deleted,
by itself or with its workspace, the image (its row and its file) only took room; now the removal
takes it away, and keeps an image that another board still shows. An import that ends between
saving its files and its commit leaves files without a row, and a save that never ended a file of
its own (`*.tmp`): both go once they are older than FILES_KEPT. An upload of the same content
while the removal takes an image away waits for it and then stores the image anew.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import os
import threading
import time
import uuid
from datetime import timedelta
from typing import Any

import pytest
from conftest import SQLITE
from PIL import Image as PilImage
from sqlalchemy import delete, select
from sqlalchemy.orm import Session as DbSession
from test_import_recheck import EXAMPLE, Site, site, stored  # noqa: F401  (site: fixture)

from manypens.core.db import make_engine
from manypens.core.models import Workspace, utcnow
from manypens.draw import images, unused
from manypens.draw.models import BoardImage, Image

LATER = timedelta(minutes=1)  # past FILES_KEPT when added to it


def remove(instance: Site, after: timedelta = timedelta(0)) -> dict[str, int]:
    """The removal, as at `after` from now."""
    return unused.remove_unused(
        instance.app.state.sessionmaker, instance.app.state.images, utcnow() + after
    )


def import_new(instance: Site, name: str = "Imported") -> dict[str, Any]:
    body = EXAMPLE.read_text().replace('"name": "Example board"', f'"name": "{name}"')
    r = instance.editor.post(
        f"/api/workspaces/{instance.ws}/boards/import",
        content=body.encode(),
        headers={"content-type": "application/json"},
    )
    assert r.status_code == 201, r.text
    return r.json()


def images_of(instance: Site) -> tuple[set[str], set[str], set[tuple[str, str]], list[str]]:
    """The ids of the images, the names of their files, the links to boards, and every file in the
    folder of the images."""
    engine = make_engine(instance.db_url)
    try:
        with DbSession(engine) as db:
            rows = set(db.scalars(select(Image.id)).all())
            links = {
                (str(b), i) for b, i in db.execute(select(BoardImage.board_id, BoardImage.image_id))
            }
    finally:
        engine.dispose()
    folder = instance.data / "images"
    files = sorted(p.name for p in folder.iterdir()) if folder.exists() else []
    return rows, {f.split(".", 1)[0] for f in files}, links, files


def png(color: tuple[int, int, int] = (200, 30, 30)) -> bytes:
    out = io.BytesIO()
    PilImage.new("RGB", (40, 30), color).save(out, "PNG")
    return out.getvalue()


def upload(instance: Site, board: str, content: bytes) -> Any:
    return instance.editor.post(
        f"/api/boards/{board}/images", files={"file": ("a.png", content, "image/png")}
    )


def test_the_image_of_a_deleted_board_is_removed_with_its_file(
    site: Site,  # noqa: F811
) -> None:
    board = import_new(site)
    rows, files, _, _ = images_of(site)
    assert len(rows) == 1
    assert rows == files
    assert site.admin.delete(f"/api/boards/{board['id']}").status_code in (200, 204)
    assert remove(site)["images"] == 1
    rows, files, links, everything = images_of(site)
    assert (rows, files, links, everything) == (set(), set(), set(), [])


def test_an_image_another_board_still_shows_stays(
    site: Site,  # noqa: F811
) -> None:
    first, second = import_new(site, "First"), import_new(site, "Second")
    [image] = images_of(site)[0]
    assert site.admin.delete(f"/api/boards/{first['id']}").status_code in (200, 204)
    assert remove(site)["images"] == 0
    rows, files, links, _ = images_of(site)
    assert rows == files == {image}
    assert links == {(second["id"], image)}
    r = site.editor.get(f"/api/boards/{second['id']}/images/{image}")
    assert r.status_code == 200


def test_the_images_of_a_deleted_workspace_are_removed(
    site: Site,  # noqa: F811
) -> None:
    """A workspace takes its boards along (ON DELETE CASCADE), and they their links to images."""
    import_new(site)
    engine = make_engine(site.db_url)
    try:
        with DbSession(engine) as db, db.begin():
            db.execute(delete(Workspace).where(Workspace.id == uuid.UUID(site.ws)))
    finally:
        engine.dispose()
    assert remove(site)["images"] == 1
    assert images_of(site) == (set(), set(), set(), [])


def test_a_new_board_whose_import_fails_after_saving_its_image_leaves_nothing_for_long(
    site: Site,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The import fails after the file of its image was saved, before its commit (as when the
    commit fails or the process ends there): no board, no row, no link; the file without a row
    stays while it is recent (it could belong to a commit still to come) and goes after
    FILES_KEPT."""
    before = stored(site)
    images = site.app.state.images
    save = images.save

    def save_then_fail(name: str, content: bytes) -> None:
        save(name, content)
        raise OSError("the disk is full")

    monkeypatch.setattr(images, "save", save_then_fail)
    with pytest.raises(OSError, match="the disk is full"):
        site.editor.post(
            f"/api/workspaces/{site.ws}/boards/import",
            content=EXAMPLE.read_bytes(),
            headers={"content-type": "application/json"},
        )
    monkeypatch.undo()
    after = stored(site)
    assert {k: v for k, v in after.items() if k != "files"} == {
        k: v for k, v in before.items() if k != "files"
    }
    rows, files, _, _ = images_of(site)
    assert rows == set()
    assert len(files) == 1
    assert remove(site) == {"images": 0, "files": 0, "unfinished": 0}
    assert remove(site, unused.FILES_KEPT + LATER)["files"] == 1
    assert images_of(site) == (set(), set(), set(), [])


def test_unfinished_files_go_once_they_are_old(
    site: Site,  # noqa: F811
) -> None:
    """A save that never ended (the process ended while it wrote) leaves `<name>.<random>.tmp`."""
    import_new(site)
    folder = site.data / "images"
    [kept] = [p.name for p in folder.iterdir()]
    old, recent = folder / f"{kept}.0a1b.tmp", folder / f"{kept}.2c3d.tmp"
    old.write_bytes(b"half an image")
    recent.write_bytes(b"half an image")
    past = time.time() - unused.FILES_KEPT.total_seconds() - 60
    os.utime(old, (past, past))
    assert remove(site) == {"images": 0, "files": 0, "unfinished": 1}
    assert sorted(p.name for p in folder.iterdir()) == sorted([kept, recent.name])
    assert remove(site, unused.FILES_KEPT + LATER)["unfinished"] == 1
    assert [p.name for p in folder.iterdir()] == [kept]


def test_a_file_saved_again_is_recent_again(
    site: Site,  # noqa: F811
) -> None:
    """The file of an image that is uploaded again (the same content) counts from then on: an
    import that saved it again right before its commit does not lose it to the removal."""
    import_new(site)
    folder = site.data / "images"
    [name] = [p.name for p in folder.iterdir()]
    past = time.time() - unused.FILES_KEPT.total_seconds() - 60
    os.utime(folder / name, (past, past))
    assert site.app.state.images.saved_before(utcnow() - unused.FILES_KEPT) == [name]
    site.app.state.images.save(name, b"not read: the name is there")
    assert site.app.state.images.saved_before(utcnow() - unused.FILES_KEPT) == []


def test_an_upload_while_the_removal_takes_its_image_away_stores_it_anew(
    site: Site,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The image of a deleted board is uploaded again while the removal holds its row (after it
    deleted it, before its commit): the upload waits, and then stores row, link and file anew."""
    content = png()
    first = site.admin.post(f"/api/workspaces/{site.ws}/boards", json={"name": "Gone"}).json()
    r = upload(site, first["id"], content)
    assert r.status_code == 201, r.text
    image = r.json()["imageId"]
    assert site.admin.delete(f"/api/boards/{first['id']}").status_code in (200, 204)
    store = site.app.state.images
    remove_file = store.remove
    answers: list[Any] = []

    def meanwhile(name: str, *args: Any, **kwargs: Any) -> bool:
        removed = remove_file(name, *args, **kwargs)
        thread = threading.Thread(target=lambda: answers.append(upload(site, site.board, content)))
        thread.start()
        thread.join(1.0)  # the upload waits for the row the removal holds
        assert not answers, "the upload did not wait for the removal"
        threads.append(thread)
        return removed

    threads: list[threading.Thread] = []
    monkeypatch.setattr(store, "remove", meanwhile)
    assert remove(site)["images"] == 1
    [thread] = threads
    thread.join(30)
    [answer] = answers
    assert answer.status_code == 201, answer.text
    rows, files, links, _ = images_of(site)
    assert rows == files == {image}
    assert links == {(site.board, image)}
    assert site.editor.get(f"/api/boards/{site.board}/images/{image}").status_code == 200


@pytest.mark.skipif(SQLITE, reason="SQLite: the removal waits for the write lock of the upload")
def test_the_removal_passes_over_an_image_an_upload_holds(
    site: Site,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The image of a deleted board is uploaded again, and the removal runs after the upload took
    its row and before it linked it to the board: the removal leaves it, the upload stores it."""
    content = png((30, 160, 60))
    first = site.admin.post(f"/api/workspaces/{site.ws}/boards", json={"name": "Gone"}).json()
    image = upload(site, first["id"], content).json()["imageId"]
    assert site.admin.delete(f"/api/boards/{first['id']}").status_code in (200, 204)
    keep_row = images.keep_row
    removed: list[dict[str, int]] = []

    def then_remove(*args: Any, **kwargs: Any) -> None:
        keep_row(*args, **kwargs)
        thread = threading.Thread(target=lambda: removed.append(remove(site)))
        thread.start()
        thread.join(30)

    monkeypatch.setattr(images, "keep_row", then_remove)
    answer = upload(site, site.board, content)
    assert removed == [{"images": 0, "files": 0, "unfinished": 0}]
    assert answer.status_code == 201, answer.text
    rows, files, links, _ = images_of(site)
    assert rows == files == {image}
    assert links == {(site.board, image)}


@pytest.mark.skipif(SQLITE, reason="SQLite: the removal waits for the write lock of the upload")
@pytest.mark.parametrize("by", ["upload", "import"])
def test_a_file_saved_for_a_board_is_not_removed_before_its_row_is_committed(
    site: Site,  # noqa: F811
    by: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The image of a deleted board is stored again, and the removal runs right after the new
    file was saved, before the commit: the row is held from before the file was saved, so the
    removal leaves row and file alone, and the image is shown with its file."""
    if by == "upload":
        content = png((90, 40, 160))
        first = site.admin.post(f"/api/workspaces/{site.ws}/boards", json={"name": "Gone"}).json()
        image = upload(site, first["id"], content).json()["imageId"]
        board = first["id"]
    else:
        board = import_new(site, "Gone")["id"]
        [image] = images_of(site)[0]
    assert site.admin.delete(f"/api/boards/{board}").status_code in (200, 204)
    assert (site.data / "images").exists()
    store = site.app.state.images
    save = store.save
    removed: list[dict[str, int]] = []

    def then_remove(name: str, data: bytes) -> None:
        save(name, data)
        thread = threading.Thread(target=lambda: removed.append(remove(site)))
        thread.start()
        thread.join(30)

    monkeypatch.setattr(store, "save", then_remove)
    if by == "upload":
        answer = upload(site, site.board, content)
    else:
        answer = site.editor.post(
            f"/api/boards/{site.board}/import",
            content=EXAMPLE.read_bytes(),
            headers={"content-type": "application/json"},
        )
    assert answer.status_code in (200, 201), answer.text
    assert removed == [{"images": 0, "files": 0, "unfinished": 0}]
    rows, files, links, _ = images_of(site)
    assert rows == files == {image}
    assert links == {(site.board, image)}


class _State:
    """Stands in for the state of an application: `running` only hands both on to the removal."""

    sessionmaker = None
    images = None


class _App:
    state = _State()


def slow_removal(
    monkeypatch: pytest.MonkeyPatch, seconds: float
) -> tuple[threading.Event, threading.Event, list[bool]]:
    """remove_unused takes `seconds` in its thread; the events tell when it has started and ended,
    the list holds one entry per removal that started."""
    started, ended = threading.Event(), threading.Event()
    runs: list[bool] = []

    def slow(*args: Any, **kwargs: Any) -> dict[str, int]:
        runs.append(True)
        started.set()
        time.sleep(seconds)
        ended.set()
        return {}

    monkeypatch.setattr(unused, "remove_unused", slow)
    return started, ended, runs


def test_the_stop_waits_for_a_removal_that_is_running(monkeypatch):
    """A stop while the removal works in its thread: `running` ends only after the removal, so the
    application disposes its pool after the connection of the removal went back into it (a
    connection put back into a pool that is gone stays open until the process ends)."""
    started, ended, _ = slow_removal(monkeypatch, 0.2)

    async def stop_while_removing() -> bool:
        async with unused.running(_App()):
            assert await asyncio.to_thread(started.wait, 5)
        return ended.is_set()

    assert asyncio.run(stop_while_removing())


def test_no_removal_starts_after_the_stop(monkeypatch):
    """The interval ends with the stop: no further removal starts once the application stops."""
    monkeypatch.setattr(unused, "INTERVAL_S", 0.0)
    started, _, runs = slow_removal(monkeypatch, 0.2)

    async def stop_while_removing() -> None:
        async with unused.running(_App()):
            assert await asyncio.to_thread(started.wait, 5)

    asyncio.run(stop_while_removing())
    time.sleep(0.3)
    assert runs == [True]


def test_a_cancelled_stop_leaves_no_task_of_the_removal(monkeypatch):
    """The stop itself is cancelled while it waits for the removal: the task of the removal is
    cancelled too, and nothing of it is left in the event loop."""
    started, ended, _ = slow_removal(monkeypatch, 0.5)

    async def cancel_the_stop() -> list[str]:
        async def stop_while_removing() -> None:
            async with unused.running(_App()):
                assert await asyncio.to_thread(started.wait, 5)

        stopping = asyncio.create_task(stop_while_removing())
        await asyncio.to_thread(started.wait, 5)
        await asyncio.sleep(0.05)  # the stop has begun to wait for the removal
        stopping.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await stopping
        return [t.get_name() for t in asyncio.all_tasks() if t is not asyncio.current_task()]

    assert asyncio.run(cancel_the_stop()) == []
    assert ended.wait(5)


def test_the_stop_waits_for_a_removal_only_for_a_short_time(monkeypatch):
    """A removal that takes longer than STOP_WAIT_S does not hold up the stop of the application:
    `running` ends after that time and leaves the thread to finish."""
    monkeypatch.setattr(unused, "STOP_WAIT_S", 0.1)
    started, ended, _ = slow_removal(monkeypatch, 3.0)

    async def stop_while_removing() -> float:
        async with unused.running(_App()):
            assert await asyncio.to_thread(started.wait, 5)
            begin = time.monotonic()
        return time.monotonic() - begin

    assert asyncio.run(stop_while_removing()) < 2.0
    assert not ended.is_set()
    assert ended.wait(5)
