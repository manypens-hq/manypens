"""When an access key is revoked, the agent disappears from the participant list of all boards at once
(Hub.agent_gone), not only after the idle time."""

from test_workspaces import add, app, team  # noqa: F401  (fixtures)

from manypens.draw import realtime


def test_revoking_a_key_removes_the_agent_from_presence(team, app, monkeypatch):  # noqa: F811
    ws, anna, ben, carla, dora = team
    gone: list[str] = []
    monkeypatch.setattr(realtime.Hub, "agent_gone", lambda self, key_id, agent_id=None: gone.append(key_id))
    key = anna.post(f"/api/workspaces/{ws}/keys", {"name": "Build agent", "role": "editor", "expiresInDays": 30})
    assert key.status_code == 201, key.text
    key_id = key.json()["id"]
    assert anna.delete(f"/api/workspaces/{ws}/keys/{key_id}").status_code == 200
    assert gone == [key_id]


def test_agent_gone_removes_the_entry_from_open_rooms():
    """The hub side: an active agent is listed in the presence of an open room and is gone after agent_gone."""
    import asyncio
    import uuid

    from manypens.core import presence

    async def scenario():
        hub = realtime.Hub(sessionmaker=None)
        board_id = uuid.uuid4()
        room = realtime.Room(board_id)
        hub.rooms[board_id] = room
        hub.agent_active(board_id, "key-1", "Build agent", None)
        assert room.presence.remove_agent(presence.agent_client_id("key-1")) is True  # was listed
        hub.agent_active(board_id, "key-1", "Build agent", None)
        hub.agent_gone("key-1")
        assert board_id not in hub.agents
        assert room.presence.remove_agent(presence.agent_client_id("key-1")) is False  # already removed

    asyncio.run(scenario())


def test_agent_gone_with_an_agent_removes_only_that_agent_of_the_key():
    """A key acting as two agents shows both; ending one of them (its grant removed, the agent disabled) takes only
    that one out, ending the key takes out every one of them."""
    import asyncio
    import uuid

    from manypens.core import presence
    from manypens.core.realtime import agent_participant

    async def scenario():
        hub = realtime.Hub(sessionmaker=None)
        board_id = uuid.uuid4()
        room = realtime.Room(board_id)
        hub.rooms[board_id] = room
        hub.agent_active(board_id, "key-1", "Writer", None, agent_id="agent-a")
        hub.agent_active(board_id, "key-1", "Reviewer", None, agent_id="agent-b")
        writer = presence.agent_client_id(agent_participant("key-1", "agent-a"))
        reviewer = presence.agent_client_id(agent_participant("key-1", "agent-b"))
        hub.agent_gone("key-1", "agent-a")
        assert room.presence.remove_agent(writer) is False  # already removed
        assert room.presence.remove_agent(reviewer) is True  # still listed
        hub.agent_active(board_id, "key-1", "Writer", None, agent_id="agent-a")  # gone a moment ago: stays away
        hub.agent_gone("key-1")
        assert board_id not in hub.agents
        assert room.presence.remove_agent(writer) is False

    asyncio.run(scenario())
