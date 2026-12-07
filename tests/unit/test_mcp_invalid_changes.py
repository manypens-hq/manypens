"""A change of an MCP tool that is refused as invalid input (the rules of the editor, agent_edits.EditError, or the
check of the realtime channel, yupdate.Invalid) answers with the same message as before and is recorded in the action
log as `invalid`, not as an internal error.

The frame of the call (Tools.run) runs as it is, with the board tools of the application; only the access key and the
board are given. The action log is a migrated database of its own, of the kind the tests run on (MP_TEST_DATABASE).
"""

import asyncio
import secrets
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from conftest import TEST_DATABASE, _admin_execute, _db_url, _migrate, drop_database
from leftovers import database_name
from manypens.core.db import make_engine
from manypens.core.events import CORE_EVENTS, Bus
from manypens.core.models import AgentAction, ApiKey, Workspace, utcnow
from manypens.core.permissions import Action, Role
from manypens.draw import agent_edits, yupdate
from manypens.draw.mcp_tools import BoardTools

KEY = {"id": uuid.uuid4(), "workspace_id": uuid.uuid4(), "name": "Build agent", "prefix": "mp_AbC123",
       "role": Role.EDITOR, "parties": ["key:test"]}
BOARD = (uuid.uuid4(), "Sketch", set())


class GivenKeyAndBoard(BoardTools):
    def _key(self, token):
        return KEY if token == "mp_valid" else None

    def _board(self, key, board_id):
        return BOARD


@pytest.fixture
def tools(tmp_path):
    if TEST_DATABASE == "postgresql":
        name = database_name("test", secrets.token_hex(4))
        _admin_execute(f'CREATE DATABASE "{name}"')
        url = _db_url(name)
    else:
        url = f"sqlite:///{tmp_path / 'log.db'}"
    try:
        _migrate(url)
        engine = make_engine(url)
        maker = sessionmaker(engine, expire_on_commit=False)
        with maker() as db, db.begin():  # the workspace and the key the entries refer to
            db.add(Workspace(id=KEY["workspace_id"], name="Team"))
            db.flush()
            db.add(ApiKey(id=KEY["id"], workspace_id=KEY["workspace_id"], name=KEY["name"], role="editor",
                          key_hash=secrets.token_hex(32), prefix=KEY["prefix"],
                          expires_at=utcnow() + timedelta(days=1)))
        # The frame reports every call as an event too (manypens.core.events): no receivers here
        yield GivenKeyAndBoard(SimpleNamespace(state=SimpleNamespace(sessionmaker=maker,
                                                                     events=Bus(CORE_EVENTS, ()))))
        engine.dispose()
    finally:
        if TEST_DATABASE == "postgresql":
            drop_database(url)


def refused_change(tools, error: Exception):
    async def work(key, board):
        raise error

    ctx = SimpleNamespace(headers={"authorization": "Bearer mp_valid"})
    return asyncio.run(tools.run(ctx, "draw_create_elements", Action.EDIT_CONTENT, str(BOARD[0]), work))


@pytest.mark.parametrize("error", [
    agent_edits.EditError("$.elements[0].points", "points must be a list of points"),
    yupdate.Invalid("too many elements"),
], ids=["editor rules", "realtime check"])
def test_a_refused_change_is_invalid_input_with_the_same_message(tools, error):
    result = refused_change(tools, error)

    assert result.is_error is True
    assert [c.text for c in result.content] == [f"Invalid element data, nothing changed: {error}"]
    with tools.sessionmaker() as db:
        (entry,) = db.scalars(select(AgentAction)).all()
    assert (entry.result, entry.message, entry.action) == ("invalid", str(error), "draw_create_elements")
    assert (entry.target_id, entry.target_name, entry.key_name) == (BOARD[0], "Sketch", "Build agent")


def test_another_failure_stays_an_internal_error(tools):
    result = refused_change(tools, RuntimeError("database gone"))

    assert [c.text for c in result.content] == ["Internal error, nothing changed"]
    with tools.sessionmaker() as db:
        (entry,) = db.scalars(select(AgentAction)).all()
    assert (entry.result, entry.message) == ("error", "internal error")


def test_an_mcp_tool_with_a_name_of_64_characters_is_recorded_with_its_whole_name(tools):
    """64 characters is the longest name of an MCP tool (manypens.core.registry.MCP_NAME_MAX); the action log keeps all
    of them, for a call that succeeds and for one that is refused."""
    name = "draw_" + "x" * 59
    assert len(name) == 64

    async def work(key, board):
        return "done", ["a"]

    async def refused(key, board):
        raise agent_edits.EditError("$.elements", "no elements")

    ctx = SimpleNamespace(headers={"authorization": "Bearer mp_valid"})
    assert asyncio.run(tools.run(ctx, name, Action.EDIT_CONTENT, str(BOARD[0]), work)) == "done"
    assert asyncio.run(tools.run(ctx, name, Action.EDIT_CONTENT, str(BOARD[0]), refused)).is_error
    with tools.sessionmaker() as db:
        entries = db.scalars(select(AgentAction).order_by(AgentAction.id)).all()
    assert [(e.action, e.result) for e in entries] == [(name, "ok"), (name, "invalid")]
