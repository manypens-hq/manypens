"""The helper that reports how the server answers an attack must not depend on timing.

The server refuses an attack by closing the connection. The close can reach the client
before the helper has sent its follow-up message; the helper must then report the close
code exactly as it does when the close arrives while it waits for the answer."""

import threading
from types import SimpleNamespace

from pycrdt import Doc, create_sync_message, handle_sync_message
from websockets.sync.server import serve

import channel_attacks


def test_close_before_the_follow_up_message_is_reported_as_close_code(monkeypatch):
    closed = threading.Event()

    def refuse_first_update(connection):
        doc = Doc()
        connection.send(handle_sync_message(connection.recv(timeout=5)[1:], doc))  # answer to sync step 1
        connection.recv(timeout=5)  # the update under test
        connection.close(4422)  # returns once the client has acknowledged the close
        closed.set()

    calls = []

    def sync_message_after_close(doc):
        calls.append(1)
        if len(calls) == 2:  # the first call opens the channel, the second one is the follow-up
            assert closed.wait(5)
        return create_sync_message(doc)

    monkeypatch.setattr(channel_attacks, "create_sync_message", sync_message_after_close)
    with serve(refuse_first_update, "127.0.0.1", 0) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.socket.getsockname()[1]
        client = SimpleNamespace(base_url=f"http://127.0.0.1:{port}", cookies={})
        code = channel_attacks.attempt(client, "any-board", lambda doc: doc.get_update())
        server.shutdown()

    assert len(calls) == 2
    assert code == 4422
