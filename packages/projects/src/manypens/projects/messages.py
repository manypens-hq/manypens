"""Messages to the runs of a mission or a task (`N-<n>`), from the people of the project in the
dashboard or from the main session with its manager access.

A message has exactly one addressee, the mission or the task it was sent to, and is never passed on
to another; which runs it reaches is decided in manypens_projects.pickup. A message tells, it does
not decide: it answers no question and closes nothing, and it never changes. Its sender is kept
with the label it had when the message was sent; who picked it up, and when, is recorded per run.

No text of a message holds the token of a run: a message reaches agents, and a token there would
let them act as that run."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session as DbSession

from . import pickup
from .access import Context
from .models import PICKUP_MESSAGE, SENDER_LABEL_MAX, Message, Mission, Task


def message_ref(number: int) -> str:
    return f"N-{number}"


def send(
    db: DbSession,
    context: Context,
    text: str,
    now: datetime,
    *,
    account_id: uuid.UUID | None = None,
    key_id: uuid.UUID | None = None,
    label: str,
) -> Message:
    """Store a message to `context` from a person (`account_id`) or a key (`key_id`), under the lock
    of the workspace (lock_workspace), which hands out its number."""
    # Imported here: the routes of the projects import this module through the history.
    from .api import take_message_number

    if (account_id is None) == (key_id is None):
        raise ValueError("a message has one sender: a person or a key")
    message = Message(
        workspace_id=context.item.workspace_id,
        number=take_message_number(db, context.item.workspace_id),
        mission_id=context.mission_id,
        task_id=context.task_id,
        sender_kind="account" if account_id is not None else "key",
        sender_account_id=account_id,
        sender_key_id=key_id,
        sender_label=label[:SENDER_LABEL_MAX],
        text=text,
        created_at=now,
    )
    db.add(message)
    db.flush()
    return message


def sender_json(message: Message) -> dict[str, Any]:
    """Who sent a message: a person or the main session (a key), with the label it had then."""
    return {
        "kind": "person" if message.sender_kind == "account" else "main_session",
        "label": message.sender_label,
    }


def message_json(
    message: Message, about: dict[str, Any], pickups: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """A message as people read it: what it is about, its text, its sender, and which runs picked it
    up when (`pickups`, earliest first; `pickedUpAt` the earliest)."""
    picked = pickups or []
    return {
        "id": str(message.id),
        "ref": message_ref(message.number),
        "about": about,
        "text": message.text,
        "sender": sender_json(message),
        "sentAt": message.created_at.isoformat(),
        "pickedUpAt": picked[0]["at"] if picked else None,
        "pickups": picked,
    }


def messages_to(
    db: DbSession,
    missions: Sequence[Mission],
    tasks: Sequence[Task],
    about: dict[uuid.UUID, dict[str, Any]],
    since: datetime | None = None,
    limit: int | None = None,
    start: datetime | None = None,
    above: int | None = None,
    after_start: bool = False,
) -> list[dict[str, Any]]:
    """The messages to these missions and tasks, oldest first, with their pickups; only those sent
    after `since`, only those sent at `start` or later (at `start` itself only those numbered above
    `above`, if given, and none with `after_start`), and only the first `limit` of them, if
    given."""
    if not missions and not tasks:
        return []
    query = select(Message).where(
        Message.mission_id.in_([m.id for m in missions])
        | Message.task_id.in_([t.id for t in tasks])
    )
    if since is not None:
        query = query.where(Message.created_at > since)
    if start is not None and after_start:
        query = query.where(Message.created_at > start)
    elif start is not None:
        query = query.where(
            Message.created_at >= start
            if above is None
            else or_(
                Message.created_at > start,
                and_(Message.created_at == start, Message.number > above),
            )
        )
    query = query.order_by(Message.created_at, Message.number)
    if limit is not None:
        query = query.limit(limit)
    found = db.scalars(query).all()
    pickups = pickup.pickups_of(db, [m.id for m in found], PICKUP_MESSAGE)
    return [
        message_json(m, about[m.task_id or m.mission_id], pickups.get(m.id))  # type: ignore[index]
        for m in found
    ]
