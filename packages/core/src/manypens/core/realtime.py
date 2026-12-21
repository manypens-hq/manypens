"""Foundation of the realtime channels: rooms of connections, their presence (names and pointers,
Yjs awareness), agents as participants, and the end of connections whose account lost its session or
its role.

A room holds the connections to one board; the board channel (manypens.draw.realtime) builds on the
rooms and the hub here and adds the content of the board. The other parts of the platform reach the
hubs of the tools through the registry of the application (app.state.registry,
manypens.core.registry.Events) when an account is disabled or gets a new password, a role changes,
or an access key is revoked.
"""

import asyncio
import contextlib
import time
import uuid
from urllib.parse import urlsplit

from fastapi import WebSocket

from . import permissions, presence
from .permissions import Action, Role

# Heartbeat: y-websocket in the browser closes the connection and reconnects when no message has
# arrived for 30 s. Someone who is alone on a board would otherwise get nothing from the server
# (pointers only go to the others). The board channel therefore sends every connection an empty
# awareness message (no participants, changes nothing) every HEARTBEAT_S, on its own clock and not
# in answer to the browser: browsers throttle the timers of hidden tabs (Chrome to once a minute),
# so a background tab renews its awareness only about once a minute, and an answer to it would come
# too rarely for the check of y-websocket. Receiving a message (onmessage) is not throttled, so the
# heartbeat of the server keeps the connection of a hidden tab alive.
HEARTBEAT = b"\x01\x01\x00"
HEARTBEAT_S = 10.0

# Close codes (4000-4999 are free for applications)
CLOSE_FORBIDDEN = 4403
CLOSE_NOT_FOUND = 4404
CLOSE_INVALID = 4400  # message cannot be read
CLOSE_REJECTED = 4422  # update rejected: the editor discards its state and reloads the board
CLOSE_SESSION_ENDED = (
    4401  # account disabled: the session is no longer valid, the editor goes to the login
)
CLOSE_LINK_REVOKED = 4410  # read link revoked: the view loses access and shows a notice
CLOSE_ROLE_CHANGED = (
    4409  # role in the workspace changed: the editor reloads and continues with the new role
)
CLOSE_RESET = (
    4412  # the content was put back to a saved state (the demo workspace): the editor reloads
)


class RecentEnds:
    """What ended a short while ago (the sessions of an account, an access key, a read link), with
    the time it ended (`clock`, time.monotonic()). It is needed for a connection or a call that was
    checked before the end and acts only afterward (joins its room, shows its agent): such a gap
    lasts seconds, a call of an agent at most minutes. An entry is kept for KEPT_S, far beyond that,
    and then forgotten, so that the table does not grow with every account, key, and link that ever
    ended while the server runs. What a later end can still do: a call of an agent that ran longer
    than KEPT_S and began before its key was revoked shows the agent once more, until it is idle (no
    rights come with that; the next call is refused)."""

    KEPT_S = 3600.0

    def __init__(self, clock=time.monotonic) -> None:
        self.clock = clock
        self.ended: dict = {}  # item → time it ended; in the order of the ends, the oldest first

    def add(self, item) -> None:
        now = self.clock()
        self.ended.pop(item, None)  # ended again: it moves to the end of the order
        self.ended[item] = now
        while self.ended:  # the oldest entries whose time has passed go
            first = next(iter(self.ended))
            if now - self.ended[first] < self.KEPT_S:
                break
            del self.ended[first]

    def at(self, item) -> float | None:
        """When the item ended, or None (it did not end, or so long ago that it is forgotten)."""
        ended = self.ended.get(item)
        if ended is None or self.clock() - ended >= self.KEPT_S:
            return None
        return ended

    def __contains__(self, item) -> bool:
        return self.at(item) is not None

    def __len__(self) -> int:
        return len(self.ended)


class AgentPresence:
    """An agent in a board: identity, pointer, timer until it disappears."""

    def __init__(self, identity: presence.Identity) -> None:
        self.identity = identity
        self.pointer: dict | None = None
        self.timer: asyncio.TimerHandle | None = None


class Room:
    """The connections to one board and their presence. pointer_limit: the largest absolute
    coordinate of a pointer on the board, given by the tool whose board it is."""

    def __init__(self, board_id: uuid.UUID, pointer_limit: float = presence.POINTER_LIMIT) -> None:
        self.board_id = board_id
        self.clients: set[WebSocket] = set()
        self.lock = asyncio.Lock()
        self.presence = presence.Board(pointer_limit)  # names and pointers
        self.presence_flush: asyncio.TimerHandle | None = None


class Hub:
    """All rooms of the process."""

    def __init__(self, sessionmaker) -> None:
        self.sessionmaker = sessionmaker
        self.rooms: dict[uuid.UUID, Room] = {}
        # Accounts whose sessions ended (disabled, new password set), with the time
        # (time.monotonic()) it happened. Also closes a connection that was between the check of its
        # session and joining (session_ended_since).
        self.sessions_ended = RecentEnds()
        # Single sessions that ended (signed out), by the SHA-256 of their token, for the same gap
        self.session_ended = RecentEnds()
        # revoked API keys, and keys that no longer act as an agent ((key ID, agent ID)): a call
        # that is still running does not enter the agent again
        self.revoked_keys = RecentEnds()
        # active agents per board: participant (`agent_participant`) → (identity, pointer, expiry
        # timer)
        self.agents: dict[uuid.UUID, dict[str, AgentPresence]] = {}
        self.agent_idle_s = presence.AGENT_IDLE_S

    # --- Ending connections -----------------------------------------------------------------------

    async def disconnect_account(self, account_id: uuid.UUID) -> int:
        """Close all connections of a disabled account with CLOSE_SESSION_ENDED. Returns their
        number."""
        return await self.end_sessions(account_id)

    async def end_sessions(self, account_id: uuid.UUID) -> int:
        """Close all connections of the account with CLOSE_SESSION_ENDED, after its sessions were
        deleted and committed (account disabled, new password set). Returns their number.

        Without a gap: a connection already in a room is closed here; one whose session was checked
        before this call but that joins only afterward is closed by board_channel after joining
        (session_ended_since)."""
        self.sessions_ended.add(account_id)
        affected = [
            c
            for room in list(self.rooms.values())
            for c in list(room.clients)
            if getattr(c.state, "account_id", None) == account_id
        ]
        # Before the first await, as in role_changed: an update that already waits for the lock or
        # sits in the receive buffer is rejected afterward.
        for client in affected:
            client.state.can_edit = False
        for client in affected:
            with contextlib.suppress(Exception):
                await client.close(code=CLOSE_SESSION_ENDED)
        return len(affected)

    async def end_session(self, account_id: uuid.UUID, session_hash: str) -> int:
        """Close the connections opened with one session of the account (its token hash, as stored
        in the sessions table) with CLOSE_SESSION_ENDED, after it was deleted and committed (signed
        out). The connections of its other sessions, in other browsers, stay. Returns their number.
        A connection that was checked before and joins only afterward is closed by board_channel
        (session_ended_since)."""
        self.session_ended.add(session_hash)
        affected = [
            c
            for room in list(self.rooms.values())
            for c in list(room.clients)
            if getattr(c.state, "account_id", None) == account_id
            and getattr(c.state, "session_hash", None) == session_hash
        ]
        for client in affected:
            client.state.can_edit = False
        for client in affected:
            with contextlib.suppress(Exception):
                await client.close(code=CLOSE_SESSION_ENDED)
        return len(affected)

    def session_ended_since(
        self, account_id: uuid.UUID, checked_at: float, session_hash: str | None = None
    ) -> bool:
        """Whether the sessions of the account, or the one session `session_hash`, ended at or after
        `checked_at` (time.monotonic())."""
        ended = self.sessions_ended.at(account_id)
        if ended is not None and ended >= checked_at:
            return True
        one = None if session_hash is None else self.session_ended.at(session_hash)
        return one is not None and one >= checked_at

    async def role_changed(
        self, account_id: uuid.UUID, workspace_id: uuid.UUID, role: Role | None
    ) -> int:
        """The role of an account in a workspace changed, or its membership was removed (role None).
        From now on the new permission applies to every further update (can_edit, set before the
        first await); the connections are closed: with CLOSE_ROLE_CHANGED (the editor reloads with
        the new role) or CLOSE_FORBIDDEN (no access)."""
        affected = [
            c
            for room in list(self.rooms.values())
            for c in list(room.clients)
            if getattr(c.state, "account_id", None) == account_id
            and getattr(c.state, "workspace_id", None) == workspace_id
        ]
        for client in affected:
            client.state.can_edit = permissions.allowed(role, Action.EDIT_CONTENT)
        for client in affected:
            with contextlib.suppress(Exception):
                await client.close(code=CLOSE_ROLE_CHANGED if role is not None else CLOSE_FORBIDDEN)
        return len(affected)

    # --- Presence ---------------------------------------------------------------------------------

    def awareness(self, room: Room, sender: WebSocket, message: bytes) -> None:
        """Accept the awareness of a participant (checked, name set by the server) and distribute it
        in batches."""
        if room.presence.receive(sender, sender.state.identity, message):
            self._schedule_presence(room)

    def _schedule_presence(self, room: Room, delay: float = presence.FLUSH_INTERVAL_S) -> None:
        if room.presence_flush is None:
            loop = asyncio.get_running_loop()
            room.presence_flush = loop.call_later(
                delay, lambda: asyncio.ensure_future(self._flush_presence(room))
            )

    async def _flush_presence(self, room: Room) -> None:
        room.presence_flush = None
        dirty = room.presence.take_dirty()
        if not dirty:
            return

        def message_for(client):
            entries = [(cid, e.clock, e.state) for cid, e in dirty if e.owner is not client]
            return presence.encode(entries) if entries else None

        await presence.send_all(room.clients, message_for)

    async def presence_gone(self, room: Room, ws: WebSocket) -> None:
        """Connection ended: its entries disappear for all others at once."""
        if room.presence.drop(ws):
            if room.presence_flush is not None:
                room.presence_flush.cancel()
                room.presence_flush = None
            await self._flush_presence(room)

    # --- Agents as participants -------------------------------------------------------------------

    def agent_active(
        self,
        board_id: uuid.UUID,
        key_id: str,
        name: str,
        pointer: dict | None,
        agent_id: str | None = None,
        via: str = "",
        color: str = "",
    ) -> None:
        """An API key has worked in the board, on its own or as the agent `agent_id`
        (manypens.core.agents): participant with a name (that of the agent, if it acted as one),
        pointer at the element it edited last (pointer None: the pointer stays where it was). After
        AGENT_IDLE_S without a further action it disappears. Each agent of a key is a participant of
        its own; `via` names the key or connection an agent works through, `color` is the own color
        of the agent."""
        if key_id in self.revoked_keys or (key_id, agent_id) in self.revoked_keys:
            # the call was still running when the key was revoked or stopped acting as the agent
            return
        participant = agent_participant(key_id, agent_id)
        agents = self.agents.setdefault(board_id, {})
        agent = agents.get(participant)
        if agent is None:
            agent = agents[participant] = AgentPresence(
                presence.Identity(
                    id=f"agent:{participant}", name=name, agent=True, via=via, own_color=color
                )
            )
        if pointer is not None:
            agent.pointer = pointer
        if agent.timer:
            agent.timer.cancel()
        loop = asyncio.get_running_loop()
        agent.timer = loop.call_later(self.agent_idle_s, self._agent_idle, board_id, participant)
        room = self.rooms.get(board_id)
        if room is not None:
            room.presence.put_agent(
                presence.agent_client_id(participant), agent.identity, agent.pointer, agent
            )
            self._schedule_presence(room, 0)

    def _agent_idle(self, board_id: uuid.UUID, participant: str) -> None:
        agents = self.agents.get(board_id, {})
        agents.pop(participant, None)
        if not agents:
            self.agents.pop(board_id, None)
        room = self.rooms.get(board_id)
        if room is not None and room.presence.remove_agent(presence.agent_client_id(participant)):
            self._schedule_presence(room, 0)

    def agent_gone(self, key_id: str, agent_id: str | None = None) -> None:
        """The key no longer acts as the agent `agent_id`, or, with None, the key was revoked: the
        participant (with None every participant of the key, on its own and as any agent) disappears
        in all boards at once and does not come back, not even through a call that was still running
        at that moment. A key that may act as the agent again shows it again once RecentEnds.KEPT_S
        have passed."""
        self.revoked_keys.add(key_id if agent_id is None else (key_id, agent_id))
        gone = (
            (lambda p: p.split(":", 1)[0] == key_id)
            if agent_id is None
            else (lambda p: p == agent_participant(key_id, agent_id))
        )
        for board_id in list(self.agents):
            for participant in [p for p in self.agents.get(board_id, {}) if gone(p)]:
                agent = self.agents[board_id].get(participant)
                if agent and agent.timer:
                    agent.timer.cancel()
                self._agent_idle(board_id, participant)


def agent_participant(key_id: str, agent_id: str | None) -> str:
    """The participant of a key in the realtime channels: the key itself (its ID), or the key as an
    agent (`<key ID>:<agent ID>`)."""
    return key_id if agent_id is None else f"{key_id}:{agent_id}"


DEFAULT_PORTS = {"http": 80, "https": 443}


def _origin(url: str) -> tuple[str, str, int] | None:
    """Scheme, host, and port of an origin or URL, the default port filled in; None if it is none of
    http and https (for example the origin "null" of a sandboxed page)."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:  # a port that is no number or out of range
        return None
    scheme = parts.scheme.lower()
    if scheme not in DEFAULT_PORTS or not parts.hostname:
        return None
    return scheme, parts.hostname, port or DEFAULT_PORTS[scheme]


def origin_ok(ws: WebSocket) -> bool:
    """Protection against cross-site WebSocket hijacking: the page that opens the connection must
    come from this server. Its origin (scheme, host, and port) must be that of the base URL, or that
    of the request itself: the address in Host with the scheme of the connection, which behind a
    trusted reverse proxy is the one the proxy forwarded (manypens.core.proxy). Under an https base
    URL an http origin is never accepted: a page that came unencrypted could have been changed on
    its way."""
    origin = _origin(ws.headers.get("origin", ""))
    if origin is None:
        return False
    base = _origin(ws.app.state.settings.base_url)
    if base is not None and base[0] == "https" and origin[0] != "https":
        return False
    if origin == base:
        return True
    host = ws.headers.get("host", "")
    scheme = "https" if ws.scope.get("scheme") == "wss" else "http"
    return bool(host) and origin == _origin(f"{scheme}://{host}")
