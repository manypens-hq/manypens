"""The quiet hours of a workspace: a window of the day, in a time zone, during which runs with
nothing to do poll rarely (manypens_projects.pickup), so that idle sessions do not keep calling
through the night.

Owners read and change them over REST; a workspace that never set them has the defaults: the window
from DEFAULT_START to DEFAULT_END in the time zone of the server setting MP_PROJECTS_TIMEZONE, or in
UTC without it. A window whose start is later than its end runs over midnight; one that starts when
it ends is no window at all (no quiet hours).

The window is read in local time, so it follows the changes to and from daylight saving time: a
window from 23:00 to 07:00 in Europe/Berlin is 22:00 to 06:00 UTC in winter and 21:00 to 05:00 UTC
in summer. An end that the clocks skip when they go forward (02:30 in Europe/Berlin on the last
Sunday of March) is reached the moment they skip it.

A workspace whose stored time zone the zone database of the server no longer knows (after an
update of tzdata that dropped a name) has the defaults; the server logs that once per workspace and
zone, and the quiet hours name the stored zone (`unknown_timezone`), so that the dialog tells the
owners to set them again."""

from __future__ import annotations

import logging
import os
import re
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time, timedelta
from functools import cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session as DbSession

from .models import TIMEZONE_MAX, WorkspaceSettings

log = logging.getLogger(__name__)

# The server setting with the time zone of the workspaces that have not set their own.
TIMEZONE_SETTING = "MP_PROJECTS_TIMEZONE"
FALLBACK_TIMEZONE = "UTC"
# The window of a workspace that has not set its own, in minutes after midnight.
DEFAULT_START = 23 * 60
DEFAULT_END = 7 * 60

# A time of the day as the API takes and gives it: HH:MM, 00:00 to 23:59.
_CLOCK = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])")
# What an IANA name of a time zone is made of; anything else (a path, a blank) is refused before
# the zone database is asked.
_ZONE_NAME = re.compile(r"[A-Za-z0-9_+\-]+(/[A-Za-z0-9_+\-]+)*")


@dataclass(frozen=True)
class QuietHours:
    """The quiet hours of a workspace: the window from `start` to `end` (minutes after midnight)
    in `timezone`, and whether they are the defaults (the workspace has not set its own)."""

    timezone: str
    start: int
    end: int
    default: bool = False
    # The time zone the workspace set, when the server does not know it (the defaults hold then).
    unknown_timezone: str | None = None

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def json(self) -> dict[str, object]:
        return {
            "timezone": self.timezone,
            "start": clock(self.start),
            "end": clock(self.end),
            "default": self.default,
            "unknownTimezone": self.unknown_timezone,
        }


def zone_of(name: object) -> ZoneInfo | None:
    """The time zone with this IANA name (e.g. Europe/Berlin or UTC); None if there is none."""
    if not isinstance(name, str) or not 0 < len(name) <= TIMEZONE_MAX:
        return None
    if _ZONE_NAME.fullmatch(name) is None:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return None


def minutes_of(value: object) -> int | None:
    """The minutes after midnight of a time of the day written HH:MM; None if it is not one."""
    if not isinstance(value, str):
        return None
    found = _CLOCK.fullmatch(value)
    if found is None:
        return None
    return int(found[1]) * 60 + int(found[2])


def clock(minutes: int) -> str:
    """Minutes after midnight written HH:MM."""
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


@cache
def default_timezone() -> str:
    """The time zone of the workspaces that have not set their own: the server setting
    MP_PROJECTS_TIMEZONE, or UTC without it. A setting that names no time zone is logged once and
    UTC is used, so that a typo does not stop the server."""
    given = os.environ.get(TIMEZONE_SETTING, "").strip()
    if not given:
        return FALLBACK_TIMEZONE
    if zone_of(given) is None:
        log.warning(
            "%s names no time zone the server knows; the quiet hours use %s",
            TIMEZONE_SETTING,
            FALLBACK_TIMEZONE,
        )
        return FALLBACK_TIMEZONE
    return given


def defaults() -> QuietHours:
    return QuietHours(default_timezone(), DEFAULT_START, DEFAULT_END, default=True)


def of_workspace(db: DbSession, workspace_id: uuid.UUID) -> QuietHours:
    """The quiet hours of the workspace: its own, or the defaults."""
    found = db.get(WorkspaceSettings, workspace_id)
    if found is None:
        return defaults()
    if zone_of(found.timezone) is None:
        # A zone that the zone database of this server no longer knows counts as none set; the
        # owners learn it from the quiet hours, the operator from the log.
        _log_unknown(workspace_id, found.timezone)
        return replace(defaults(), unknown_timezone=found.timezone)
    return QuietHours(found.timezone, found.quiet_start, found.quiet_end)


# The workspaces and zones whose unknown zone has been logged since the server started.
_logged_unknown: set[tuple[uuid.UUID, str]] = set()


def _log_unknown(workspace_id: uuid.UUID, name: str) -> None:
    """Log once per workspace and zone that its stored time zone is unknown: the quiet hours are
    read on every call of a run, and one line is enough to tell the operator."""
    if (workspace_id, name) in _logged_unknown:
        return
    _logged_unknown.add((workspace_id, name))
    log.warning(
        "The time zone %r of the quiet hours of workspace %s is unknown to the server; "
        "the defaults hold until an owner sets them again",
        name,
        workspace_id,
    )


def time_left(hours: QuietHours, at: datetime) -> timedelta | None:
    """How long the quiet hours go on after `at` (a time in UTC), if `at` is inside them; None if
    it is not, or if the window is empty (a window that starts when it ends holds no minute)."""
    zone = hours.zone
    local = at.astimezone(zone)
    minute = local.hour * 60 + local.minute
    over_midnight = hours.start > hours.end
    inside = (
        (minute >= hours.start or minute < hours.end)
        if over_midnight
        else hours.start <= minute < hours.end
    )
    if not inside:
        return None
    day = local.date() + timedelta(days=1) if minute >= hours.end else local.date()
    # Compared in UTC: between two local times of one zone Python counts wall-clock time, which is
    # off by an hour across a change of daylight saving time.
    left = first_moment(datetime.combine(day, _time_of(hours.end)), zone) - at.astimezone(UTC)
    return max(left, timedelta(0))


def first_moment(local: datetime, zone: ZoneInfo) -> datetime:
    """The first moment, in UTC, at which the clocks in `zone` show the naive time `local` or a
    later one: that time itself, the first of the two for a time the clocks show twice when they
    go back, and for a time they skip when they go forward the moment they skip it."""
    early = local.replace(tzinfo=zone, fold=1).astimezone(UTC)
    late = local.replace(tzinfo=zone, fold=0).astimezone(UTC)
    if early >= late:
        # A time the clocks show (once, or twice: fold 0 is the first).
        return late
    # A skipped time: fold 1 reads it with the offset after the change, which lands before the
    # change, and fold 0 with the offset before, which lands after it. The change lies between, on
    # a whole second; find it.
    before, after = int(early.timestamp()), int(late.timestamp())
    while after - before > 1:
        middle = (before + after) // 2
        if datetime.fromtimestamp(middle, zone).replace(tzinfo=None) >= local:
            after = middle
        else:
            before = middle
    return datetime.fromtimestamp(after, UTC)


def _time_of(minutes: int) -> time:
    return time(minutes // 60, minutes % 60)
