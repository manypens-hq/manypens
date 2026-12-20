"""Events of the platform and its tools, and the receivers that get them (`EventSink`).

An event says that something happened: an account signed in, a member was added, a board was
created. Every event has a fixed name that starts with the name of its tool and a dot (`core.` for
the platform itself, `draw.` for ManyPens Draw), a version, an ID, the time it happened, and its
data. The data is what JSON represents without loss: text, numbers, true and false, null, lists,
and objects with text keys. Times are ISO-8601 text in UTC, IDs are text. An event never holds a
secret (no password, token, link with a token, or key).

The names and fields of the events are a promise to the receivers: a field that is added or whose
meaning changes makes a new version of the event. The platform declares its events here
(`CORE_EVENTS`); a tool declares its own in `Tool.event_types` (manypens.core.registry), and it can
only report the events it declared, all of them with its own name in front.

Receivers come from the configuration (`events`, manypens.core.providers); the built-in receiver is
the admin log (manypens.core.adminlog), which keeps the events of `ADMIN_EVENTS`. Every receiver
gets every event. A receiver that fails is logged; neither the request nor the other receivers
notice it.

The admin log gets an event within the request that reports it, so that an administrator sees the
entry with the answer. Every other receiver gets it from a thread of the application that delivers
the events one after the other, in the order they were reported: a slow receiver does not hold up
a request. That thread keeps at most QUEUE_MAX events that wait for it; once they are that many, a
further event is dropped, with a warning in the log. When the application ends, it waits up to
DRAIN_S for the events that still wait, and logs how many it may not have delivered.
"""

from __future__ import annotations

import contextlib
import copy
import logging
import math
import queue
import re
import threading
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from starlette.concurrency import run_in_threadpool

log = logging.getLogger("manypens.events")

# The most events that wait for the receivers outside the request; a further one is dropped.
QUEUE_MAX = 10_000
# How long the end of the application waits for the events that still wait for the receivers (s).
DRAIN_S = 5.0
# How often at most the log says that events were dropped (s); the first drop is logged at once.
DROP_LOG_INTERVAL_S = 60.0

# The name of an event: the name of its tool, then words of lower case letters, digits, and
# underscores, separated by dots (core.account.signed_in).
NAME = re.compile(r"[a-z][a-z0-9]*(\.[a-z][a-z0-9_]*)+")
NAME_MAX = 64


@dataclass(frozen=True)
class EventType:
    """An event as it is declared: its name (with the name of its tool in front), its version, the
    names of the fields of its data, what it means, and the names of its optional fields: those
    that are only there where they apply (otherwise missing, not null)."""

    name: str
    version: int
    fields: tuple[str, ...]
    description: str = ""
    optional: tuple[str, ...] = ()

    @property
    def owner(self) -> str:
        """The tool that reports it (`core` for the platform)."""
        return self.name.split(".", 1)[0]


def type_problem(event_type: object) -> str | None:
    """What is wrong with a declared event type, or None."""
    if not isinstance(event_type, EventType):
        return f"{event_type!r} is not a {EventType.__module__}.{EventType.__qualname__}"
    name = event_type.name
    if not isinstance(name, str) or not NAME.fullmatch(name) or len(name) > NAME_MAX:
        return (
            f"{name!r} cannot be the name of an event (the name of its tool and words of lower "
            "case letters, digits, and underscores, separated by dots, at most "
            f"{NAME_MAX} characters)"
        )
    if type(event_type.version) is not int or event_type.version < 1:
        return f"the event {name} has no version (a whole number from 1 on): {event_type.version!r}"
    fields = event_type.fields
    if (
        not isinstance(fields, tuple)
        or not all(isinstance(f, str) and f for f in fields)
        or len(set(fields)) != len(fields)
    ):
        return f"the fields of the event {name} are not a tuple of distinct names"
    optional = event_type.optional
    if (
        not isinstance(optional, tuple)
        or not all(isinstance(f, str) and f for f in optional)
        or len(set(optional)) != len(optional)
        or set(optional) & set(fields)
    ):
        return (
            f"the optional fields of the event {name} are not a tuple of distinct names apart "
            "from its other fields"
        )
    return None


@dataclass(frozen=True)
class Event:
    """An event as the receivers get it. `as_json()` is its JSON form."""

    id: str
    name: str
    version: int
    at: str  # ISO-8601 in UTC
    data: Mapping[str, Any] = field(default_factory=dict)

    def as_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "at": self.at,
            "data": dict(self.data),
        }


class EventSink(ABC):
    """A receiver of every event. `receive` runs in the thread that delivers the events of the
    application, after the change the event reports is stored and apart from the request that
    reported it; it gets the events one at a time, in the order they were reported. It should not
    take long all the same: the events of the whole application wait for it (a receiver that sends
    the event elsewhere hands it on to a queue of its own). An exception is logged and goes no
    further."""

    @abstractmethod
    def receive(self, event: Event) -> None: ...


def json_problem(value: object, where: str = "data") -> str | None:
    """Where a value is not what JSON represents without loss, or None: only str, int, finite
    float, bool, None, lists, and dicts with str keys (no tuples, datetimes, UUIDs, or other
    objects)."""
    if value is None or isinstance(value, str | bool | int):
        return None
    if isinstance(value, float):
        return None if math.isfinite(value) else f"{where} is not a finite number"
    if isinstance(value, list):
        for i, item in enumerate(value):
            if (problem := json_problem(item, f"{where}[{i}]")) is not None:
                return problem
        return None
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                return f"{where} has a key that is not text: {key!r}"
            if (problem := json_problem(item, f"{where}.{key}")) is not None:
                return problem
        return None
    return f"{where} is a {type(value).__name__}, which JSON does not represent as it is"


def now() -> str:
    """The current time as ISO-8601 text in UTC."""
    return datetime.now(UTC).isoformat()


def actor(kind: str, actor_id: object | None, name: str) -> dict[str, Any]:
    """Who acted: an account, an access key (`key`), or the platform (`system`), with its ID as
    text and its name at that time."""
    return {"kind": kind, "id": None if actor_id is None else str(actor_id), "name": name}


def ref(item_id: object | None, name: str | None) -> dict[str, Any]:
    """An account, workspace, or item of a tool: its ID as text and its name at that time."""
    return {"id": None if item_id is None else str(item_id), "name": name}


_STOP = object()  # tells the delivery thread to end


class _Delivery:
    """The queue of one delivery thread, and under `lock` whether the application ended for it.
    The thread decides under the lock whether to hand on the next event, and close ends it and
    counts the events left under the same lock, so that no event is left out of the count without
    being handed on."""

    def __init__(self, maxsize: int) -> None:
        self.queue: queue.Queue = queue.Queue(maxsize=maxsize)
        self.lock = threading.Lock()
        self.ended = False


class Bus:
    """The events of an application (app.state.events): the declared event types and the
    receivers: `immediate` within the request that reports an event (the admin log), `sinks`
    from the delivery thread of the bus."""

    def __init__(
        self,
        types: Iterable[EventType],
        sinks: Sequence[EventSink],
        immediate: Sequence[EventSink] = (),
        queue_max: int = QUEUE_MAX,
        clock=time.monotonic,
    ) -> None:
        self.types: dict[str, EventType] = {}
        for event_type in types:
            if (problem := type_problem(event_type)) is not None:
                raise ValueError(problem)
            if event_type.name in self.types:
                raise ValueError(f"The event {event_type.name} is declared twice")
            self.types[event_type.name] = event_type
        self.immediate = tuple(immediate)
        self.sinks = tuple(sinks)
        self.queue_max = queue_max
        self.clock = clock
        # The events that wait for the delivery thread, and the thread; it starts with the first
        # event, and again after the end of the application (close) with a queue of its own
        self._lock = threading.Lock()
        self._delivery = _Delivery(queue_max)
        self._thread: threading.Thread | None = None
        # Events dropped because the queue was full: since the start, since the last line in the
        # log about it, and when that line was written
        self.dropped = 0
        self._dropped_unlogged = 0
        self._drop_logged: float | None = None
        # The latest time.monotonic() at which the process ends after a stop signal (stop_limit)
        self._ends_by: float | None = None

    @property
    def receivers(self) -> tuple[EventSink, ...]:
        """Every receiver: those within the request first."""
        return (*self.immediate, *self.sinks)

    def emitter(self, owner: str) -> Emitter:
        """What the tool `owner` (`core` for the platform) reports its events with."""
        return Emitter(self, owner)

    def deliver(self, event: Event) -> None:
        """Hand the event to the receivers within the request, then put it in the queue of the
        delivery thread for the others."""
        self._hand(self.immediate, event)
        if self.sinks:
            self._put(replace(event, data=copy.deepcopy(dict(event.data))))

    @staticmethod
    def _hand(sinks: Iterable[EventSink], event: Event) -> None:
        """Hand the event to every receiver of `sinks`; a failing one is logged, the others get it
        all the same. Each receiver gets a copy of its data of its own: what one receiver changes in
        it, the next one and the one who reported the event do not see."""
        for sink in sinks:
            try:
                sink.receive(replace(event, data=copy.deepcopy(dict(event.data))))
            except Exception:
                log.exception(
                    "The receiver %s failed on the event %s", type(sink).__name__, event.name
                )

    def _put(self, event: Event) -> None:
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._run,
                    args=(self._delivery,),
                    name="events",
                    daemon=True,
                )
                self._thread.start()
            try:
                self._delivery.queue.put_nowait(event)
                return
            except queue.Full:
                self.dropped += 1
                self._dropped_unlogged += 1
                now = self.clock()
                if self._drop_logged is not None and now - self._drop_logged < DROP_LOG_INTERVAL_S:
                    return
                count, total = self._dropped_unlogged, self.dropped
                self._dropped_unlogged, self._drop_logged = 0, now
        log.warning(
            "%d event(s) dropped: %d wait for the receivers already, which do not keep up (the "
            "last dropped: %s %s; %d dropped since the start)",
            count,
            self.queue_max,
            event.name,
            event.id,
            total,
        )

    def _run(self, delivery: _Delivery) -> None:
        """The delivery thread: the events of its queue to the receivers, one after the other,
        until it is told to end. Once the application ended for it, it delivers none of the
        events left in its queue: they are counted as not delivered, and a thread of the next
        start of the application may run already (two threads would hand events to the same
        receivers at once, out of order)."""
        events = delivery.queue
        while True:
            event = events.get()
            try:
                with delivery.lock:
                    if event is _STOP or delivery.ended:
                        return
                self._hand(self.sinks, event)
            finally:
                events.task_done()

    def wait_delivered(self, timeout: float) -> int:
        """Wait up to `timeout` seconds until the receivers got every event put in the queue so
        far. The number of events that still wait (0: all delivered)."""
        events = self._delivery.queue
        deadline = time.monotonic() + timeout
        with events.all_tasks_done:
            while events.unfinished_tasks and (left := deadline - time.monotonic()) > 0:
                events.all_tasks_done.wait(left)
            return events.unfinished_tasks

    def stop_limit(self, ends_by: float) -> None:
        """The server begins to stop (`manypens serve`) and its process ends by `ends_by`
        (time.monotonic()): the events keep going to the receivers meanwhile, and `close` waits for
        the rest only until then."""
        self._ends_by = ends_by

    def close(self, timeout: float = DRAIN_S) -> int:
        """At the end of the application: wait up to `timeout` seconds for the events that still
        wait, but not beyond the end of the process after a stop signal (stop_limit); log how many
        could not be delivered, and end the delivery thread. An event reported after that starts a
        new one (an application may start again). The number of events that may not have been
        delivered: those still in the queue, including those reported during the wait, and the one
        a receiver may hold (the process may end before it is handed on), so never too few."""
        with self._lock:
            ends_by, self._ends_by = self._ends_by, None
        if ends_by is not None:
            timeout = max(0.0, min(timeout, ends_by - time.monotonic()))
        self.wait_delivered(timeout)
        with self._lock:
            # From here on, new events go to the queue of a new thread
            delivery, thread = self._delivery, self._thread
            self._delivery = _Delivery(self.queue_max)
            self._thread = None
        with delivery.lock:
            delivery.ended = True
            left = delivery.queue.unfinished_tasks
        if left:
            log.warning(
                "At most %d event(s) not delivered to the receivers: the application ended before "
                "they were",
                left,
            )
        if thread is not None:
            # A delivery thread that is still busy ends after the receiver it waits for (`ended`);
            # the events behind it are not delivered any more (counted above). One that waits for
            # an event gets _STOP; a full queue needs none, the thread finds `ended` at the next
            # event. The thread is a daemon: the process does not wait for it.
            with contextlib.suppress(queue.Full):
                delivery.queue.put_nowait(_STOP)
            if not left:
                thread.join(timeout)
        return left


class Emitter:
    """Reports the events of one tool: only those it declared, whose names start with its name."""

    def __init__(self, bus: Bus, owner: str) -> None:
        self.bus = bus
        self.owner = owner

    def event(self, event_type: EventType, **data: Any) -> Event:
        """The event of `event_type` with `data`, checked: a type of this tool, declared, every
        field, optional fields only where they apply, no other, and data that JSON represents
        without loss. Raises ValueError otherwise."""
        if event_type.owner != self.owner:
            raise ValueError(
                f"The tool {self.owner} cannot report the event {event_type.name}: the events of "
                f"a tool start with its name ({self.owner}.)"
            )
        if self.bus.types.get(event_type.name) is not event_type:
            raise ValueError(f"The event {event_type.name} is not declared")
        if not set(event_type.fields) <= set(data) <= {*event_type.fields, *event_type.optional}:
            optional = ", ".join(event_type.optional)
            optional = f" (optional: {optional})" if optional else ""
            raise ValueError(
                f"The event {event_type.name} has the fields {', '.join(event_type.fields)}"
                f"{optional}, not {', '.join(sorted(data))}"
            )
        if (problem := json_problem(data)) is not None:
            raise ValueError(f"The event {event_type.name}: {problem}")
        return Event(
            id=str(uuid.uuid4()),
            name=event_type.name,
            version=event_type.version,
            at=now(),
            data=data,
        )

    def emit(self, event_type: EventType, **data: Any) -> Event:
        """Report an event from a thread of the thread pool (or any code outside the event
        loop)."""
        event = self.event(event_type, **data)
        self.bus.deliver(event)
        return event

    async def publish(self, event_type: EventType, **data: Any) -> Event:
        """Report an event from the event loop: the receivers run in the thread pool."""
        event = self.event(event_type, **data)
        await run_in_threadpool(self.bus.deliver, event)
        return event


# --- The events of the platform -------------------------------------------------------------------
#
# The fields that name someone or something are objects: `actor` {kind, id, name} (kind account,
# key, system, or agent; manypens.core.models.ACTOR_KINDS), `account`, `agent`, and `workspace`
# {id, name}, with the name at that time.

SIGNED_IN = EventType(
    "core.account.signed_in",
    1,
    ("actor", "method"),
    "An account signed in; method is the name of the authentication (password, or that of a "
    "provider).",
)
MEMBER_ADDED = EventType(
    "core.member.added",
    1,
    ("actor", "workspace", "account", "role"),
    "An account became a member of a workspace with a role (owner, editor, viewer).",
)
ROLE_CHANGED = EventType(
    "core.member.role_changed",
    1,
    ("actor", "workspace", "account", "role_before", "role"),
    "The role of a member in a workspace changed.",
)
MEMBER_REMOVED = EventType(
    "core.member.removed",
    1,
    ("actor", "workspace", "account", "role_before"),
    "A member was removed from a workspace, also one who left it; role_before is the role it had.",
)
WORKSPACE_RENAMED = EventType(
    "core.workspace.renamed",
    1,
    ("actor", "workspace", "name_before"),
    "An owner gave a workspace a new name; workspace names it with the new name, name_before is "
    "the name it had.",
)
MCP_CALLED = EventType(
    "core.mcp.called",
    1,
    ("actor", "workspace_id", "tool", "action", "target", "result"),
    "An MCP tool was called with an access key (also a refused call): the tool of the platform, "
    "the MCP tool, the target ({id, name} or null), and the result as in the action log; agent "
    "({id, name}) is the agent the key acted as (only if it acted as one).",
    optional=("agent",),
)
RESET_LINK_CREATED = EventType(
    "core.account.reset_link_created",
    1,
    ("actor", "account"),
    "An administrator created a password reset link for an account (the link is not part of the "
    "event).",
)
ACCOUNT_DISABLED = EventType(
    "core.account.disabled",
    1,
    ("actor", "account", "revoked_keys"),
    "An administrator disabled an account; revoked_keys is the number of its access keys that "
    "were revoked with it, revoked_connections that of its OAuth connections (only if there were "
    "any).",
    optional=("revoked_connections",),
)
ACCOUNT_ENABLED = EventType(
    "core.account.enabled",
    1,
    ("actor", "account"),
    "An administrator enabled a disabled account.",
)

AGENT_CREATED = EventType(
    "core.agent.created",
    1,
    ("actor", "workspace", "agent", "role"),
    "An agent was created in a workspace with a role (editor, viewer), by a person or by an agent "
    "over MCP.",
)
AGENT_UPDATED = EventType(
    "core.agent.updated",
    1,
    ("actor", "workspace", "agent", "changed"),
    "An agent was changed: changed lists what (name, color, role, may_manage_agents, mcp_managed, "
    "enabled).",
)
AGENT_DISABLED = EventType(
    "core.agent.disabled",
    1,
    ("actor", "workspace", "agent"),
    "An agent was disabled: its sessions ended, and no key acts as it until it is enabled again.",
)
AGENT_INSTRUCTIONS_CHANGED = EventType(
    "core.agent.instructions_changed",
    1,
    ("actor", "workspace", "agent", "version"),
    "The instructions of an agent were changed; version is the number of the new version (the text "
    "is not part of the event).",
)

DEMO_SET = EventType(
    "core.demo.set",
    1,
    ("actor", "workspace", "reset_minutes", "new"),
    "An administrator made a workspace the demo (new true), or changed the interval of its reset "
    "in minutes (new false).",
)
DEMO_ENDED = EventType(
    "core.demo.ended",
    1,
    ("actor", "workspace", "removed_guests"),
    "An administrator ended the demo; removed_guests is the number of guest accounts deleted with "
    "it (the workspace and its content stay).",
)
DEMO_SEED_SAVED = EventType(
    "core.demo.seed_saved",
    1,
    ("actor", "workspace", "tools"),
    "An administrator saved the content of the demo workspace as the state every reset puts back; "
    "tools names the tools that saved their part.",
)
DEMO_RESET = EventType(
    "core.demo.reset",
    1,
    ("actor", "workspace", "tools"),
    "The demo workspace was put back to its saved state, at its interval (actor system) or by an "
    "administrator; tools names the tools whose content was put back.",
)

CORE_EVENTS = (
    SIGNED_IN,
    MEMBER_ADDED,
    ROLE_CHANGED,
    MEMBER_REMOVED,
    WORKSPACE_RENAMED,
    MCP_CALLED,
    RESET_LINK_CREATED,
    ACCOUNT_DISABLED,
    ACCOUNT_ENABLED,
    AGENT_CREATED,
    AGENT_UPDATED,
    AGENT_DISABLED,
    AGENT_INSTRUCTIONS_CHANGED,
    DEMO_SET,
    DEMO_ENDED,
    DEMO_SEED_SAVED,
    DEMO_RESET,
)
# The events the admin log keeps (manypens.core.adminlog): what an administrator did to an
# account, every change of a role in a workspace, the end of a membership included, every change
# of an agent, and what an administrator did to the demo (its resets go to the log of the server:
# one at every interval would crowd out the rest).
ADMIN_EVENTS = (
    RESET_LINK_CREATED,
    ACCOUNT_DISABLED,
    ACCOUNT_ENABLED,
    ROLE_CHANGED,
    MEMBER_REMOVED,
    AGENT_CREATED,
    AGENT_UPDATED,
    AGENT_DISABLED,
    AGENT_INSTRUCTIONS_CHANGED,
    DEMO_SET,
    DEMO_ENDED,
    DEMO_SEED_SAVED,
)
