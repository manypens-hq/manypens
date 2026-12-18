"""The start prompt of a coding session in a context, the very text the button "Copy start prompt"
of the dashboard copies: what the agent has to do with Projects, with the readable ID of the context
put in, and the assignment of the context (its title, its description or goal, the open tasks of a
mission, and the notes for the worker).

The texts live in the locales of the web interface; its build writes them next to the bundle
(static/start-prompt.json, see web/vite.projects.config.mjs), and the server puts the prompt
together for the dashboard and for the main session alike, so the two cannot differ. The prompt
names the agent of the worker access the context is released to, which the session starts as
(agent_start) before projects_start. It holds no key and no token: the agent signs in with the
connection of its session, agent_start gives the token of the agent, and projects_start hands it
the token of its run. A text of a context that holds one is refused (`holds_secret`)."""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from manypens.extensions import Agent

from . import access as rules
from .access import Context
from .models import OPEN, Access, Task

LANGUAGES = ("en", "de")
TEXTS = Path(__file__).parent / "static" / "start-prompt.json"

# A description or a goal longer than this is shortened, with a pointer to projects_context, so
# that a long backlog entry does not crowd out the rest of the prompt.
DESCRIPTION_SHOWN = 2_000
# The most open tasks of a mission the prompt lists; the others are counted.
TASKS_SHOWN = 50

# What looks like a key or a token of the platform: an access key (mp_), or the client secret,
# code, access token, or refresh token of an OAuth connection (mps_, mpk_, mpa_, mpr_). Each is
# its prefix and 43 random URL-safe characters; a name in code with such a prefix (mp_render_png)
# is shorter or has neither capitals nor digits, and passes.
_PLATFORM_SECRET = re.compile(r"\bmp[skar]?_(?=[A-Za-z0-9_-]*[0-9A-Z])[A-Za-z0-9_-]{40,}")
_PLACEHOLDER = re.compile(r"\{(\w+)\}")


class Missing(Exception):
    """The web interface is not built, so its texts are not there."""


@cache
def _texts() -> dict[str, dict[str, str]]:
    try:
        found: dict[str, dict[str, str]] = json.loads(TEXTS.read_text(encoding="utf-8"))
    except FileNotFoundError as missing:
        raise Missing(str(TEXTS)) from missing
    return found


def available() -> bool:
    """Whether the texts are there (the web interface is built)."""
    try:
        _texts()
    except Missing:
        return False
    return True


def _text(language: str, key: str, **values: object) -> str:
    """The text `key` in `language` with the values in place of their {name}, as the web interface
    fills its texts."""
    found = _texts()[language][key]
    return _PLACEHOLDER.sub(lambda m: str(values[m[1]]) if m[1] in values else m[0], found)


def holds_secret(db: DbSession, text: str) -> bool:
    """Whether `text` holds the token of a run or something that looks like a key or a token of
    the platform: neither may reach a start prompt, which people copy into other places."""
    return _PLATFORM_SECRET.search(text) is not None or rules.holds_run_token(db, [text])


def shorten(language: str, text: str) -> str:
    """A description or a goal for the prompt: as it is up to DESCRIPTION_SHOWN characters, longer
    ones cut at the last line break or space before that and marked as shortened."""
    if len(text) <= DESCRIPTION_SHOWN:
        return text
    cut = text[:DESCRIPTION_SHOWN]
    at = max(cut.rfind("\n"), cut.rfind(" "))
    if at > DESCRIPTION_SHOWN // 2:
        cut = cut[:at]
    return cut.rstrip() + "\n" + _text(language, "prompt.shortened")


def general_part(language: str, ref: str, agent: str | None) -> str:
    """What the agent has to do with Projects in the context `ref` (T-<n> or M-<n>), in
    `language`, with the ID in backticks: start as the agent with the handle `agent` first (without
    one, as the worker agent of the project)."""
    named = f"`{agent}`" if agent else _text(language, "prompt.someAgent")
    return _text(language, "prompt.text", ref=f"`{ref}`", agent=named)


def agent_of(db: DbSession, access: Access | None) -> str | None:
    """The handle of the agent of a worker access, which the prompt names."""
    if access is None or access.agent_id is None:
        return None
    agent = db.get(Agent, access.agent_id)
    return None if agent is None else agent.handle


def start_prompt(
    db: DbSession, context: Context, language: str, worker: Access | None = None
) -> str:
    """The whole start prompt for `context` in `language`, for the worker access `worker`: the
    general part, then the assignment. A mission lists its open tasks in the order of their
    numbers."""
    item = context.item
    parts = [
        general_part(language, context.ref, agent_of(db, worker)),
        _text(language, "prompt.assignment", ref=context.ref, title=item.title),
    ]
    described = item.description if isinstance(item, Task) else item.goal
    if described:
        parts.append(shorten(language, described))
    if not context.is_task:
        tasks = db.scalars(
            select(Task).where(Task.mission_id == item.id, Task.state == OPEN).order_by(Task.number)
        ).all()
        if tasks:
            lines = [_text(language, "prompt.openTasks")]
            lines += [f"- T-{t.number} {t.title}" for t in tasks[:TASKS_SHOWN]]
            if len(tasks) > TASKS_SHOWN:
                lines.append(_text(language, "prompt.moreTasks", count=len(tasks) - TASKS_SHOWN))
            parts.append("\n".join(lines))
    if item.worker_notes:
        parts.append(_text(language, "prompt.notes") + "\n" + item.worker_notes)
    return "\n\n".join(parts)
