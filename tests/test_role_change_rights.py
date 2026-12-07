"""A changed role takes effect on the realtime channel at once (Hub.role_changed of
manypens.core.realtime): before any connection of the account in that workspace is closed, each one
may edit exactly when the new role allows it, so an update that already waits is judged by the new
role. Connections of the
account in other workspaces and of other accounts stay as they are."""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest

from manypens.core.permissions import Role
from manypens.core.realtime import CLOSE_FORBIDDEN, CLOSE_ROLE_CHANGED, Hub, Room


class Connection:
    """A connection of the realtime channel: its state, and what it could do when it was closed."""

    def __init__(self, account: uuid.UUID, workspace: uuid.UUID, can_edit: bool) -> None:
        self.state = SimpleNamespace(account_id=account, workspace_id=workspace, can_edit=can_edit)
        self.closed: tuple[int, bool] | None = None

    async def close(self, code: int) -> None:
        self.closed = (code, self.state.can_edit)


@pytest.mark.parametrize(
    ("before", "role", "can_edit", "code"),
    [
        (False, Role.EDITOR, True, CLOSE_ROLE_CHANGED),
        (False, Role.OWNER, True, CLOSE_ROLE_CHANGED),
        (True, Role.VIEWER, False, CLOSE_ROLE_CHANGED),
        (True, None, False, CLOSE_FORBIDDEN),
        (True, Role.EDITOR, True, CLOSE_ROLE_CHANGED),
        (False, Role.VIEWER, False, CLOSE_ROLE_CHANGED),
    ],
)
def test_the_new_role_decides_before_the_connection_closes(
    before: bool, role: Role | None, can_edit: bool, code: int
) -> None:
    account, other, workspace, elsewhere = (uuid.uuid4() for _ in range(4))
    hub = Hub(sessionmaker=None)
    affected = [Connection(account, workspace, before) for _ in range(2)]
    unaffected = [Connection(account, elsewhere, before), Connection(other, workspace, before)]
    for board, clients in (
        (uuid.uuid4(), [affected[0], unaffected[0]]),
        (uuid.uuid4(), [affected[1], *unaffected[1:]]),
    ):
        room = hub.rooms[board] = Room(board)
        room.clients.update(clients)  # type: ignore[arg-type]

    assert asyncio.run(hub.role_changed(account, workspace, role)) == 2
    for connection in affected:
        assert connection.state.can_edit is can_edit
        assert connection.closed == (code, can_edit)  # set before the close
    for connection in unaffected:
        assert connection.state.can_edit is before
        assert connection.closed is None
