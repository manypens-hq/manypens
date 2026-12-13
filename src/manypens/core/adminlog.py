"""The admin log: what administrators did to accounts, and every change of a role in a workspace
(the removal of a member included).

It is the built-in receiver of the events of the platform (manypens.core.events) and keeps those of
`ADMIN_EVENTS` in the table admin_actions: the time, who acted, the event as the code of the action,
and the account it was about, both with their names at that time. The other fields of the event go
into `details`. Administrators read it in the administration area (GET /api/admin/actions,
manypens.core.admin). It is deliberately small: no export, no rules for keeping or deleting entries.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from .events import ADMIN_EVENTS, Event, EventSink
from .models import AdminAction

if TYPE_CHECKING:
    from sqlalchemy.orm import Session as DbSession
    from sqlalchemy.orm import sessionmaker

NAMES = frozenset(event_type.name for event_type in ADMIN_EVENTS)
# The fields of an admin event that have columns of their own; every other field goes into
# `details`.
COLUMNS = ("actor", "account")


class AdminLog(EventSink):
    """Writes the admin events into admin_actions, each in a transaction of its own."""

    def __init__(self, sessions: sessionmaker[DbSession]) -> None:
        self.sessions = sessions

    def receive(self, event: Event) -> None:
        if event.name not in NAMES:
            return
        data = event.data
        acting, account = data["actor"], data["account"]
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
