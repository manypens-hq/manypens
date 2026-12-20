"""The admin log: what administrators did to accounts, every change of a role in a workspace (the
removal of a member included), and every change of an agent.

It is the built-in receiver of the events of the platform (manypens.core.events) and keeps those of
`ADMIN_EVENTS` in the table admin_actions: the time, who acted, the event as the code of the action,
and the account (or agent, or for the demo the workspace) it was about, both with their names at
that time. The other fields of the event go
into `details`. Administrators read it in the administration area (GET /api/admin/actions,
manypens.core.admin). It is deliberately small: no export, no rules for keeping or deleting entries.

An entry is written within the request that reports its event. If writing it fails, it is tried
once more after RETRY_S; if that fails too, the entry is missing: the log says so at the level
ERROR with the event, and the admin log counts the missing entries since the start of the server,
which GET /api/admin/actions shows (`missedEntries`).
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

from .events import ADMIN_EVENTS, Event, EventSink, now
from .models import AdminAction

if TYPE_CHECKING:
    from sqlalchemy.orm import Session as DbSession
    from sqlalchemy.orm import sessionmaker

log = logging.getLogger("manypens.adminlog")

# The pause before the second attempt to write an entry (s)
RETRY_S = 0.2
NAMES = frozenset(event_type.name for event_type in ADMIN_EVENTS)
# The fields of an admin event that have columns of their own; every other field goes into
# `details`. The target is the account of the event, or its agent, or else its workspace (the
# events of the demo), which `details` keeps as well.
COLUMNS = ("actor", "account", "agent")


class AdminLog(EventSink):
    """Writes the admin events into admin_actions, each in a transaction of its own."""

    def __init__(self, sessions: sessionmaker[DbSession]) -> None:
        self.sessions = sessions
        # Entries that could not be written since the start, and the time of the last one
        self._lock = threading.Lock()
        self.missed = 0
        self.last_missed: str | None = None

    def receive(self, event: Event) -> None:
        if event.name not in NAMES:
            return
        try:
            self._write(event)
            return
        except Exception as exc:
            log.warning(
                "The admin log could not keep the event %s %s (%s: %s); trying once more",
                event.name,
                event.id,
                type(exc).__name__,
                exc,
            )
        time.sleep(RETRY_S)
        try:
            self._write(event)
        except Exception:
            with self._lock:
                self.missed += 1
                self.last_missed = now()
                missed = self.missed
            log.exception(
                "The admin log could not keep the event %s %s: its entry is missing (%d missing "
                "since the start)",
                event.name,
                event.id,
                missed,
            )

    def missed_json(self) -> dict[str, Any]:
        """The entries that could not be written since the start: how many, and when the last one
        was due (ISO-8601 in UTC, null if none)."""
        with self._lock:
            return {"count": self.missed, "lastAt": self.last_missed}

    def _write(self, event: Event) -> None:
        data = event.data
        acting = data["actor"]
        account = data.get("account") or data.get("agent") or data["workspace"]
        with self.sessions() as db, db.begin():
            db.add(
                AdminAction(
                    created_at=datetime.fromisoformat(event.at),
                    actor_kind=acting["kind"],
                    actor_id=acting["id"],
                    actor_name=acting["name"][:100],
                    action=event.name,
                    target_id=account["id"],
                    target_name=(account["name"] or "")[:100] or None,
                    details={k: v for k, v in data.items() if k not in COLUMNS},
                )
            )


def entry_json(entry: AdminAction) -> dict[str, Any]:
    return {
        "id": entry.id,
        "createdAt": entry.created_at.isoformat(),
        "actor": {"kind": entry.actor_kind, "id": entry.actor_id, "name": entry.actor_name},
        "action": entry.action,
        "target": {"id": entry.target_id, "name": entry.target_name},
        "details": entry.details,
    }
