"""The event draw.board.content_changed: the elements of a board changed.

The editor stores every stroke as a change of its own, many per second; one event per change would
flood the receivers of the events. So the hub of the boards (manypens.draw.realtime.Hub) tells this
module of every stored change (`ContentChanges.changed`, in the event loop, without waiting), and
the event follows DELAY_S seconds after the first change of a board that is not reported yet: one
event for every change within that time. Reading the name of the board and reporting the event
happen in a task of their own, apart from the change and its request.

When the application stops, what has not been reported yet is reported at once (`running`, the
lifespan of a router of the tool), before the receivers of the events get their last events.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

from starlette.concurrency import run_in_threadpool

from manypens.core import events

from .events import BOARD_CONTENT_CHANGED
from .models import Board

log = logging.getLogger("manypens")

# How long after the first change of a board its event follows (s); changes within that time share
# the event.
DELAY_S = 5.0


class ContentChanges:
    """The boards whose change waits to be reported (app.state.draw_changes)."""

    def __init__(self, app: Any, delay_s: float = DELAY_S) -> None:
        self.app = app
        self.delay_s = delay_s
        self.pending: dict[uuid.UUID, asyncio.TimerHandle] = {}
        self.tasks: set[asyncio.Task] = set()

    def changed(self, board_id: uuid.UUID) -> None:
        """A change of the board was stored (in the event loop): its event follows within
        `delay_s`."""
        if board_id in self.pending:
            return
        loop = asyncio.get_running_loop()
        self.pending[board_id] = loop.call_later(self.delay_s, self._due, board_id)

    def _due(self, board_id: uuid.UUID) -> None:
        self.pending.pop(board_id, None)
        task = asyncio.ensure_future(self._report(board_id))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _report(self, board_id: uuid.UUID) -> None:
        def board() -> tuple[uuid.UUID, str] | None:
            with self.app.state.sessionmaker() as db:
                row = db.get(Board, board_id)
                return None if row is None else (row.workspace_id, row.name)

        try:
            found = await run_in_threadpool(board)
            if found is None:  # deleted meanwhile: draw.board.deleted says so
                return
            await self.app.state.events.emitter("draw").publish(
                BOARD_CONTENT_CHANGED,
                workspace_id=str(found[0]),
                board=events.ref(board_id, found[1]),
            )
        except Exception:
            log.exception("The change of the board %s could not be reported", board_id)

    async def flush(self) -> None:
        """Report every change that waits, now, and wait for the reports under way."""
        waiting = list(self.pending)
        for board_id in waiting:
            self.pending.pop(board_id).cancel()
        await asyncio.gather(*(self._report(b) for b in waiting), *self.tasks)


@contextlib.asynccontextmanager
async def running(app: Any) -> AsyncIterator[None]:
    """The lifespan of the reports: at the end, what waits is reported at once."""
    yield
    changes: ContentChanges | None = getattr(app.state, "draw_changes", None)
    if changes is not None:
        await changes.flush()
