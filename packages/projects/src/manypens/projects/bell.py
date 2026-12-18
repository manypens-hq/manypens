"""Waking the calls of projects_inbox that wait for something new in their projects.

A waiting call listens to the projects it reads (`Bell.listen`); every change that becomes an
entry of the inbox rings the bell of its project once it is stored (`ring`), from the event loop or
from a thread of the thread pool. A ring only wakes the call: it reads the database again itself,
so a ring too many costs one read, and one that never comes (a change in another process, a
question that goes to people when its time is up) is caught by the next look the call takes on its
own. No call holds a connection to the database while it waits."""

from __future__ import annotations

import asyncio
import contextlib
import threading
import uuid
from collections.abc import Iterable, Iterator
from typing import Any


class Ear:
    """The ear of one waiting call: the projects it listens to and the event that wakes it."""

    def __init__(self, loop: asyncio.AbstractEventLoop, projects: Iterable[uuid.UUID]) -> None:
        self.loop = loop
        self.projects = frozenset(projects)
        self.event = asyncio.Event()

    def clear(self) -> None:
        """Forget earlier rings: called right before the call reads the database again."""
        self.event.clear()

    async def wait(self, seconds: float) -> bool:
        """Wait until a project of the ear rings or `seconds` have passed; whether it rang."""
        if seconds <= 0:
            return self.event.is_set()
        try:
            await asyncio.wait_for(self.event.wait(), seconds)
        except TimeoutError:
            return False
        return True


class Bell:
    """The ears of the waiting calls of one application."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ears: set[Ear] = set()

    @contextlib.contextmanager
    def listen(self, projects: Iterable[uuid.UUID]) -> Iterator[Ear]:
        """An ear for these projects, from now until the end of the block. The call listens before
        it reads, so that a change stored between its read and its wait still wakes it."""
        ear = Ear(asyncio.get_running_loop(), projects)
        with self._lock:
            self._ears.add(ear)
        try:
            yield ear
        finally:
            with self._lock:
                self._ears.discard(ear)

    def ring(self, project: uuid.UUID | str | None) -> None:
        """Wake every call that listens to this project. Safe from any thread."""
        if project is None:
            return
        found = project if isinstance(project, uuid.UUID) else uuid.UUID(str(project))
        with self._lock:
            ears = [e for e in self._ears if found in e.projects]
        for ear in ears:
            with contextlib.suppress(RuntimeError):
                # A loop that has closed meanwhile has no call left to wake.
                ear.loop.call_soon_threadsafe(ear.event.set)


_MADE = threading.Lock()


def bell_of(app: Any) -> Bell:
    """The bell of the application, made on first use."""
    with _MADE:
        found: Bell | None = getattr(app.state, "projects_bell", None)
        if found is None:
            found = Bell()
            app.state.projects_bell = found
        return found


def ring_event(app: Any, data: dict[str, Any]) -> None:
    """Ring the bell of the project an event of Projects names (its field project, {id, name})."""
    project = data.get("project")
    if isinstance(project, dict):
        bell_of(app).ring(project.get("id"))
