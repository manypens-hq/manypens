"""Previews of the boards: GET /api/boards/{id}/preview, a small PNG of the whole board for the
members of its workspace.

One preview is stored per board (manypens.draw.models.BoardPreview) with the updatedAt of the
board it was drawn from. A preview is current while the board has not changed since; a board that
changed is drawn again once nobody has changed it for QUIET_S seconds, so that a board in use is
not drawn after every stroke. Drawing starts when a preview is asked for, not at the start of the
application.

The drawing uses the PNG code the server has for agents (manypens.draw.render), in a worker process
of its own (manypens.draw.mcp_jobs, kind "preview") with a time limit of PREVIEW_TIME_LIMIT_S: the
workers and the PNG slots of agents are never taken by previews. A drawing that runs out of time is
stopped together with its worker process, and the board is stored as too large for that updatedAt:
it is tried again only after it has changed. The same holds for a drawing whose worker died (out
of memory) or that failed otherwise, which would fail again for the same state. The queue has one
slot: one board is drawn at a time, further boards wait, each once, at most WAITING_MAX of them.

Answers: the PNG (200, image/png) with the header X-Preview-State, "current" or "outdated" (an
older picture while the board waits to be drawn again); otherwise JSON {"state": ...} that says why
there is no picture: "drawing" (202, with Retry-After), "empty", or "too_large" (200). Read links
get no previews: the address needs an account. The preview goes with its board and its workspace
(ON DELETE CASCADE).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import uuid
from collections.abc import AsyncIterator
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from manypens.core.auth import error
from manypens.core.models import utcnow
from manypens.core.permissions import Action, Forbidden, NotFound
from manypens.core.workspaces import Me

from . import images, mcp_jobs
from .boards import check_board
from .models import Board, BoardPreview

log = logging.getLogger("manypens")

router = APIRouter(prefix="/api")

# The size the picture is fitted into: twice the area of a board card, for sharp screens.
WIDTH = 480
HEIGHT = 270
# How long a board has to stay unchanged before it is drawn again
QUIET_S = 30.0
# Boards that wait for the slot; one asked for beyond that is asked for again by a later request
WAITING_MAX = 64
# The wait a client is told for a picture that is being drawn
RETRY_S = 5

OK, EMPTY, TOO_LARGE, DRAWING = "ok", "empty", "too_large", "drawing"


@dataclass(frozen=True)
class Stored:
    """What the request needs of the board and of its stored preview."""

    updated_at: datetime
    state: str | None = None
    drawn_from: datetime | None = None
    png: bytes | None = None

    @property
    def current(self) -> bool:
        return self.drawn_from is not None and self.drawn_from >= self.updated_at


class Previews:
    """The queue of the previews of an application (app.state.previews): one board is drawn at a
    time, by a task in the event loop that runs while boards wait."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.waiting: dict[uuid.UUID, None] = {}  # in the order they were asked for
        self.drawing: uuid.UUID | None = None
        self.task: asyncio.Task | None = None
        self.stopped = False

    def ask(self, board_id: uuid.UUID) -> None:
        """Queue the board, unless it is being drawn, waits already, or the queue is full."""
        if self.stopped or board_id == self.drawing or board_id in self.waiting:
            return
        if len(self.waiting) >= WAITING_MAX:
            return
        self.waiting[board_id] = None
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._work(), name="draw-board-previews")

    async def _work(self) -> None:
        while self.waiting and not self.stopped:
            board_id = next(iter(self.waiting))
            del self.waiting[board_id]
            self.drawing = board_id
            try:
                await self.draw(board_id)
            except Exception:
                # The next board is drawn all the same; this one is asked for again by a request
                log.exception("Drawing the preview of board %s failed", board_id)
            finally:
                self.drawing = None

    async def draw(self, board_id: uuid.UUID) -> None:
        """Draw the preview of the board and store it, if the stored one is not current."""
        stamp = await run_in_threadpool(self._to_draw, board_id)
        if stamp is None:
            return
        # The state is taken after the updatedAt it is stored with, so the picture is at least that
        # new; a change after it makes the stored preview outdated, and it is drawn again.
        state = await self.app.state.hub.snapshot(board_id)
        files: dict | None = None
        result: tuple[str, Any] = (TOO_LARGE, None)
        for _ in range(2):  # the second time with the files of the images on the board
            try:
                result = await mcp_jobs.run(
                    mcp_jobs.preview_job, state, files, WIDTH, HEIGHT, kind="preview"
                )
            except (mcp_jobs.TimedOut, BrokenProcessPool):
                # Out of time, or the worker died (out of memory): the board is too large to draw
                result = (TOO_LARGE, None)
            except Exception:
                # Any other failure of the drawing would fail again for the same state: the board
                # gets no preview until it changes, instead of being drawn again at every request
                log.exception("Drawing the preview of board %s failed", board_id)
                result = (TOO_LARGE, None)
            if result[0] != "images":
                break
            files = await run_in_threadpool(
                images.board_image_files,
                self.app.state.sessionmaker,
                self.app.state.images,
                board_id,
                result[1],
            )
        status, drawn = result
        png = drawn[0] if status == OK else None
        await run_in_threadpool(self._store, board_id, stamp, status, png)

    def _to_draw(self, board_id: uuid.UUID) -> datetime | None:
        """The updatedAt of the board, or None if the board is gone or its preview is current."""
        with self.app.state.sessionmaker() as db:
            updated_at = db.scalar(select(Board.updated_at).where(Board.id == board_id))
            if updated_at is None:
                return None
            row = db.get(BoardPreview, board_id)
            if row is not None and row.drawn_from >= updated_at:
                return None
            return updated_at

    def _store(self, board_id: uuid.UUID, stamp: datetime, state: str, png: bytes | None) -> None:
        """Store the preview, unless a newer one is stored already. A board deleted meanwhile keeps
        no preview: the insert finds no board."""
        try:
            with self.app.state.sessionmaker() as db, db.begin():
                row = db.get(BoardPreview, board_id, with_for_update=True)
                if row is None:
                    db.add(BoardPreview(board_id=board_id, drawn_from=stamp, state=state, png=png))
                elif row.drawn_from < stamp:
                    row.drawn_from, row.state, row.png = stamp, state, png
                    row.created_at = utcnow()
        except IntegrityError:
            pass

    async def stop(self) -> None:
        """End the queue: boards that wait are forgotten, a drawing that runs is cancelled (its job
        ends with the worker processes, manypens.draw.mcp_jobs.running)."""
        self.stopped = True
        self.waiting.clear()
        if self.task is not None and not self.task.done():
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task


@contextlib.asynccontextmanager
async def running(app: Any) -> AsyncIterator[None]:
    """The queue of the previews while the application runs (app.state.previews)."""
    app.state.previews = Previews(app)
    try:
        yield
    finally:
        await app.state.previews.stop()


def _look(app: Any, account_id: uuid.UUID, board_id: uuid.UUID) -> Stored:
    """The board, if the account may view it, and its stored preview. Runs in a thread."""
    with app.state.sessionmaker() as db:
        try:
            board, _ = check_board(db, account_id, board_id, Action.VIEW)
        except NotFound:
            raise error(404, "not_found") from None
        except Forbidden:
            raise error(403, "forbidden") from None
        row = db.get(BoardPreview, board_id)
        if row is None:
            return Stored(board.updated_at)
        return Stored(board.updated_at, row.state, row.drawn_from, row.png)


def _png(png: bytes, current: bool) -> Response:
    return Response(
        png,
        media_type="image/png",
        headers={
            "Cache-Control": "private, no-cache",
            "X-Preview-State": "current" if current else "outdated",
        },
    )


def _state(state: str, status: int = 200, retry_s: int | None = None) -> JSONResponse:
    headers = {"Cache-Control": "private, no-store"}
    if retry_s is not None:
        headers["Retry-After"] = str(retry_s)
    return JSONResponse({"state": state}, status_code=status, headers=headers)


@router.get("/boards/{board_id}/preview")
async def get_preview(board_id: uuid.UUID, request: Request, me: Me) -> Response:
    """The preview of the board for a member of its workspace (see the module)."""
    stored = await run_in_threadpool(_look, request.app, me.id, board_id)
    if stored.current:
        if stored.state == OK and stored.png is not None:
            return _png(stored.png, current=True)
        return _state(stored.state or TOO_LARGE)
    quiet_for = (utcnow() - stored.updated_at).total_seconds()
    if quiet_for >= QUIET_S:
        request.app.state.previews.ask(board_id)
        retry_s = RETRY_S
    else:
        retry_s = max(1, math.ceil(QUIET_S - quiet_for))
    if stored.state == OK and stored.png is not None:
        return _png(stored.png, current=False)
    return _state(DRAWING, 202, retry_s)
