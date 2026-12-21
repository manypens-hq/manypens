"""Removal of the images that no board shows any more, and of image files without a row. An image
the saved state of the demo workspace shows (manypens.draw.demo) counts as shown.

An image (a row in draw_images and its file in the image store, manypens.core.images) is shown by
the boards it was uploaded or imported to (draw_board_images). When the last of them is deleted, by
itself or with its workspace, the links go with it (ON DELETE CASCADE) and the image is left: no
board shows it, nobody can fetch it (an image is served only from a board that holds it), and it
only takes room. An import or an upload that ends between saving a file and its commit (the
process stops or crashes, the commit fails) leaves a file without a row, and a save that never
ended leaves a file under a name of its own (`*.tmp`).

`remove_unused` removes them, at the start of the application and then every `INTERVAL_S` seconds
(`running`; the same task removes the suggestions decided long ago, manypens.draw.suggestions):

- Rows that no board links to, with their files, in short transactions of at most `BATCH` rows.
  An upload or an import of the same content may be linking the image at that moment. It holds its
  row (manypens.draw.images.keep_row) before it saves the file and links the board; the removal
  locks the rows it removes and passes over those that are held (FOR UPDATE SKIP LOCKED), and then
  looks for links again in a statement of its own, which sees every link committed meanwhile. An
  upload that comes to a row the removal holds waits until it has removed the row and the file and
  then stores both anew. On SQLite one writer at a time does the same.
- Files without a row and unfinished files, once they are older than `FILES_KEPT`: an import saves
  its files right before the commit that inserts their rows, so a recent file may belong to a row
  that is not committed yet. A file saved again meanwhile counts as recent (manypens.core.images).

Another image store than the built-in one removes and lists what its own methods allow
(manypens.core.images.ImageStore); the rows are removed in any case.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta

from sqlalchemy import delete, exists, select
from sqlalchemy.orm import Session as DbSession
from starlette.concurrency import run_in_threadpool

from manypens.core.images import ImageStore
from manypens.core.models import utcnow

from . import suggestions
from .images import EXTENSIONS, file_name
from .models import BoardImage, DemoImage, Image

log = logging.getLogger("manypens")

INTERVAL_S = 3600.0
# How old a file without a row or an unfinished file must be before it is removed: far longer than
# the commit of any import that saved it (seconds), short enough that nothing stays for long.
FILES_KEPT = timedelta(hours=1)
BATCH = 500
# How long the stop of the application waits for a removal that is running (see `running`)
STOP_WAIT_S = 0.3


def remove_unused(
    sessionmaker: Callable[[], DbSession], store: ImageStore, now: datetime | None = None
) -> dict[str, int]:
    """Remove the images no board shows, the files without a row, and the unfinished files (see
    the module); the number removed of each. Runs in a thread."""
    now = now or utcnow()
    removed = {
        "images": _remove_unlinked(sessionmaker, store),
        "files": _remove_files_without_row(sessionmaker, store, now - FILES_KEPT),
        "unfinished": store.remove_unfinished(now - FILES_KEPT),
    }
    if any(removed.values()):
        log.info(
            "Removed unused images: %d image(s) no board shows, %d file(s) without an image, "
            "%d unfinished file(s)",
            removed["images"],
            removed["files"],
            removed["unfinished"],
        )
    return removed


def _remove_unlinked(sessionmaker: Callable[[], DbSession], store: ImageStore) -> int:
    # An image the saved state of the demo workspace shows is kept (manypens.draw.demo)
    unlinked = ~exists().where(BoardImage.image_id == Image.id) & ~exists().where(
        DemoImage.image_id == Image.id
    )
    removed = 0
    while True:
        with sessionmaker() as db, db.begin():
            held = db.execute(
                select(Image.id, Image.mime_type)
                .where(unlinked)
                .limit(BATCH)
                .with_for_update(skip_locked=True)
            ).all()
            # Linked meanwhile (committed after the statement above began): kept
            ids = [r.id for r in held]
            linked = set(
                db.scalars(select(BoardImage.image_id).where(BoardImage.image_id.in_(ids))).all()
            ) | set(db.scalars(select(DemoImage.image_id).where(DemoImage.image_id.in_(ids))).all())
            gone = [r for r in held if r.id not in linked]
            if gone:
                db.execute(delete(Image).where(Image.id.in_([r.id for r in gone])))
                # Before the commit: an upload of the same content waits for it and saves its
                # file after this
                for row in gone:
                    if row.mime_type in EXTENSIONS:
                        store.remove(file_name(row.id, row.mime_type))
        removed += len(gone)
        if len(held) < BATCH or not gone:
            return removed


def _remove_files_without_row(
    sessionmaker: Callable[[], DbSession], store: ImageStore, before: datetime
) -> int:
    names = store.saved_before(before)
    removed = 0
    for start in range(0, len(names), BATCH):
        batch = names[start : start + BATCH]
        ids = {name.split(".", 1)[0] for name in batch}
        with sessionmaker() as db:
            rows = db.execute(select(Image.id, Image.mime_type).where(Image.id.in_(ids))).all()
        kept = {file_name(r.id, r.mime_type) for r in rows if r.mime_type in EXTENSIONS}
        for name in batch:
            if name not in kept and store.remove(name, unless_saved_since=before):
                removed += 1
    return removed


async def _every_interval(
    sessionmaker: Callable[[], DbSession], store: ImageStore, stop: asyncio.Event
) -> None:
    while not stop.is_set():
        try:
            await run_in_threadpool(remove_unused, sessionmaker, store)
        except Exception:
            # Tried again at the next interval (a database that is briefly unreachable)
            log.exception("Removing unused images failed")
        try:
            # Suggestions decided long ago (manypens.draw.suggestions): at the same interval
            if removed := await run_in_threadpool(suggestions.remove_decided, sessionmaker):
                log.info("Removed %d decided suggestion(s)", removed)
        except Exception:
            log.exception("Removing decided suggestions failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), INTERVAL_S)


@contextlib.asynccontextmanager
async def running(app) -> AsyncIterator[None]:
    """The removal at the start and then every INTERVAL_S seconds, while the application runs.

    When the application stops, a removal that is running is waited for (at most STOP_WAIT_S)
    before the application goes on and disposes its pool: the thread of a removal cannot be
    cancelled, and one that still worked then would put its connection back into a pool that is
    gone, where it stays open until the process ends."""
    stop = asyncio.Event()
    task = asyncio.create_task(
        _every_interval(app.state.sessionmaker, app.state.images, stop),
        name="remove-unused-images",
    )
    try:
        yield
    finally:
        stop.set()
        try:
            await asyncio.wait_for(asyncio.shield(task), STOP_WAIT_S)
        except TimeoutError:
            pass
        finally:
            # Not done in time, or the stop itself was cancelled: the task ends now (the thread
            # of a removal it waits for works on)
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
