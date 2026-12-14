"""Previews of the boards (GET /api/boards/{id}/preview, manypens.draw.previews).

Members of the workspace (owner, editor, viewer) get a small PNG of the board; an account outside the
workspace, a client without an account, and a guest of a read link get none. A board that changed is
drawn again once it has been quiet for QUIET_S seconds; until then the older picture is served as
outdated. A drawing that runs out of time ends its worker process, and the board counts as too large
for that state, until it changes. The queue has one slot, waits each board once and is bounded, and an
agent's PNG does not wait behind a preview. Previews go with their board and their workspace.

The tests that draw take seconds (a worker process starts): tests/conftest.py, SERIAL_MODULES.
"""

import asyncio
import io
import json
import os
import time
import uuid
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
from PIL import Image as PILImage
from sqlalchemy import delete, select, update
from test_workspaces import app, team  # noqa: F401  (fixtures)

from manypens.core.models import Workspace, utcnow
from manypens.draw import mcp_jobs, previews
from manypens.draw.models import Board, BoardPreview
from worker_jobs import mark_and_fail, mark_and_hang, pid_after

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = json.loads((ROOT / "schema" / "examples" / "example-board.json").read_text(encoding="utf-8"))


def until(condition: Callable[[], object], timeout: float = 60) -> object:
    deadline = time.monotonic() + timeout
    while not (result := condition()):
        if time.monotonic() > deadline:
            raise AssertionError("not reached in time")
        time.sleep(0.1)
    return result


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def quiet(app, board: str) -> None:  # noqa: F811
    """The board was last changed long enough ago to be drawn."""
    with app.state.sessionmaker() as db, db.begin():
        db.execute(update(Board).where(Board.id == uuid.UUID(board))
                   .values(updated_at=utcnow() - timedelta(seconds=previews.QUIET_S + 5)))


def stored(app, board: str) -> BoardPreview | None:  # noqa: F811
    with app.state.sessionmaker() as db:
        return db.get(BoardPreview, uuid.UUID(board))


def board_with(user, ws: str, doc: dict | None = None) -> str:
    board = user.post(f"/api/workspaces/{ws}/boards", {"name": "Sketch"}).json()["id"]
    if doc is not None:
        r = user.c.post(f"/api/boards/{board}/import", json=doc, headers=user.csrf())
        assert r.status_code == 200, r.text
    return board


def drawn(user, board: str):
    """Ask for the preview until it is no longer being drawn; the last answer."""
    def answer():
        r = user.get(f"/api/boards/{board}/preview")
        return r if r.status_code != 202 else None
    return until(answer)


def image_size(png: bytes) -> tuple[int, int]:
    with PILImage.open(io.BytesIO(png)) as im:
        assert im.format == "PNG"
        return im.size


def test_members_get_the_preview_and_nobody_else(app, team):  # noqa: F811
    ws, anna, ben, carla, dora = team
    board = board_with(anna, ws, EXAMPLE)
    quiet(app, board)
    first = anna.get(f"/api/boards/{board}/preview")
    assert first.status_code == 202 and first.json() == {"state": "drawing"}
    assert first.headers["retry-after"] == str(previews.RETRY_S)
    r = drawn(anna, board)
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.headers["x-preview-state"] == "current" and r.headers["cache-control"] == "private, no-cache"
    width, height = image_size(r.content)
    assert width <= previews.WIDTH and height <= previews.HEIGHT
    assert previews.WIDTH in (width, height) or previews.HEIGHT in (width, height)  # fitted, not smaller
    for member in (ben, carla):  # editor and viewer
        same = member.get(f"/api/boards/{board}/preview")
        assert same.status_code == 200 and same.content == r.content
    # An account outside the workspace, a client without an account, a board that does not exist
    # (as for the board itself, the board of another workspace is not found)
    assert dora.get(f"/api/boards/{board}").status_code == 404
    assert dora.get(f"/api/boards/{board}/preview").status_code == 404
    with TestClient(app) as nobody:
        assert nobody.get(f"/api/boards/{board}/preview").status_code == 401
    assert anna.get(f"/api/boards/{uuid.uuid4()}/preview").status_code == 404
    # A guest of a read link sees the board, but gets no preview
    token = anna.post(f"/api/boards/{board}/read-links", {}).json()["token"]
    with TestClient(app) as guest:
        csrf = {"X-CSRF-Token": guest.get("/api/session").json()["csrfToken"]}
        assert guest.post("/api/read-links/open", json={"token": token}, headers=csrf).status_code == 200
        image_id = next(iter(anna.get(f"/api/boards/{board}/export").json()["images"]))
        assert guest.get(f"/api/boards/{board}/images/{image_id}").status_code == 200  # a guest
        assert guest.get(f"/api/boards/{board}/preview").status_code == 401


def test_an_outdated_preview_is_served_until_the_board_is_quiet_and_drawn_again(app, team):  # noqa: F811
    ws, anna, *_ = team
    board = board_with(anna, ws, EXAMPLE)
    quiet(app, board)
    anna.get(f"/api/boards/{board}/preview")
    before = drawn(anna, board)
    assert before.headers["x-preview-state"] == "current"
    drawn_from = stored(app, board).drawn_from
    # A change: the older picture is served as outdated, and nothing is drawn while the board is in use
    smaller = {**EXAMPLE, "elements": [e for e in EXAMPLE["elements"] if e["type"] == "rectangle"],
               "images": {}}
    r = anna.c.post(f"/api/boards/{board}/import", json=smaller, headers=anna.csrf())
    assert r.status_code == 200, r.text
    outdated = anna.get(f"/api/boards/{board}/preview")
    assert outdated.status_code == 200 and outdated.headers["x-preview-state"] == "outdated"
    assert outdated.content == before.content
    assert not app.state.previews.waiting and app.state.previews.drawing is None
    time.sleep(0.5)
    assert stored(app, board).drawn_from == drawn_from
    # Quiet: drawn again from the new state
    quiet(app, board)
    assert anna.get(f"/api/boards/{board}/preview").headers["x-preview-state"] == "outdated"
    after = until(lambda: (r := anna.get(f"/api/boards/{board}/preview")).headers.get("x-preview-state")
                  == "current" and r)
    assert after.content != before.content
    assert stored(app, board).drawn_from > drawn_from


def test_an_empty_board_says_so(app, team):  # noqa: F811
    ws, anna, *_ = team
    board = board_with(anna, ws)
    quiet(app, board)
    assert anna.get(f"/api/boards/{board}/preview").status_code == 202
    r = drawn(anna, board)
    assert r.status_code == 200 and r.json() == {"state": "empty"}
    assert stored(app, board).png is None


def test_a_drawing_out_of_time_is_stopped_and_not_tried_again_until_the_board_changes(
        app, team, monkeypatch, tmp_path):  # noqa: F811
    ws, anna, *_ = team
    marks = tmp_path / "marks"
    monkeypatch.setenv("MP_TEST_MARKS", str(marks))
    monkeypatch.setattr(mcp_jobs, "PREVIEW_TIME_LIMIT_S", 3.0)
    monkeypatch.setattr(mcp_jobs, "preview_job", mark_and_hang)
    board = board_with(anna, ws, EXAMPLE)
    quiet(app, board)
    started = time.monotonic()
    assert anna.get(f"/api/boards/{board}/preview").status_code == 202
    r = drawn(anna, board)
    assert r.status_code == 200 and r.json() == {"state": "too_large"}
    assert time.monotonic() - started < 30
    # The work was stopped, not only its result dropped: the worker process is gone
    pid = int(marks.read_text().split()[0])
    until(lambda: not alive(pid), 10)
    row = stored(app, board)
    with app.state.sessionmaker() as db:
        assert row.state == "too_large" and row.drawn_from == db.get(Board, uuid.UUID(board)).updated_at
    # The same state is not tried again
    for _ in range(3):
        assert anna.get(f"/api/boards/{board}/preview").json() == {"state": "too_large"}
    time.sleep(0.5)
    assert len(marks.read_text().split()) == 1 and not app.state.previews.waiting
    # After a change it is
    r = anna.c.post(f"/api/boards/{board}/import", json=EXAMPLE, headers=anna.csrf())
    assert r.status_code == 200, r.text
    quiet(app, board)
    assert anna.get(f"/api/boards/{board}/preview").json() == {"state": "drawing"}
    until(lambda: len(marks.read_text().split()) == 2, 30)


def test_a_drawing_that_fails_is_not_tried_again_until_the_board_changes(
        app, team, monkeypatch, tmp_path, caplog):  # noqa: F811
    """Another failure than the time limit would fail again for the same state: the board gets no
    preview until it changes, instead of a new drawing at every request."""
    ws, anna, *_ = team
    marks = tmp_path / "marks"
    monkeypatch.setenv("MP_TEST_MARKS", str(marks))
    monkeypatch.setattr(mcp_jobs, "preview_job", mark_and_fail)
    board = board_with(anna, ws, EXAMPLE)
    quiet(app, board)
    assert anna.get(f"/api/boards/{board}/preview").status_code == 202
    assert drawn(anna, board).json() == {"state": "too_large"}
    assert f"Drawing the preview of board {board} failed" in caplog.text
    for _ in range(3):
        assert anna.get(f"/api/boards/{board}/preview").json() == {"state": "too_large"}
    time.sleep(0.5)
    assert len(marks.read_text().split()) == 1 and not app.state.previews.waiting


def test_an_agent_png_does_not_wait_behind_a_preview(app, team, monkeypatch, tmp_path):  # noqa: F811
    """A preview that runs holds its own worker; the PNG of an agent starts at once in the PNG
    worker of the agents."""
    ws, anna, *_ = team
    marks = tmp_path / "marks"
    monkeypatch.setenv("MP_TEST_MARKS", str(marks))
    monkeypatch.setattr(mcp_jobs, "PREVIEW_TIME_LIMIT_S", 60.0)
    monkeypatch.setattr(mcp_jobs, "preview_job", mark_and_hang)
    board = board_with(anna, ws, EXAMPLE)
    quiet(app, board)
    assert anna.get(f"/api/boards/{board}/preview").status_code == 202
    until(lambda: marks.exists() and marks.read_text().strip(), 30)  # the preview is being drawn

    async def agent_png() -> float:
        start = time.monotonic()
        await asyncio.wait_for(mcp_jobs.render(["key:agent"], pid_after, 0, str(tmp_path / "agent")),
                               timeout=30)
        return time.monotonic() - start

    assert asyncio.run(agent_png()) < 20
    assert app.state.previews.drawing == uuid.UUID(board)  # the preview still runs


def test_the_queue_has_one_slot_takes_each_board_once_and_is_bounded(monkeypatch):
    queue = previews.Previews(SimpleNamespace())
    order: list[uuid.UUID] = []
    running: list[int] = []
    go_on = asyncio.Event()

    async def draw(board_id: uuid.UUID) -> None:
        running.append(1)
        assert len(running) == 1  # one at a time
        order.append(board_id)
        await go_on.wait()
        running.pop()

    monkeypatch.setattr(queue, "draw", draw)
    first, *others = [uuid.uuid4() for _ in range(previews.WAITING_MAX + 10)]

    async def scenario() -> None:
        queue.ask(first)
        queue.ask(first)
        assert list(queue.waiting) == [first]
        while queue.drawing != first:
            await asyncio.sleep(0)
        queue.ask(first)  # being drawn: not again
        assert first not in queue.waiting
        for board in others:
            queue.ask(board)
            queue.ask(board)
        assert list(queue.waiting) == others[:previews.WAITING_MAX]  # in order, each once, bounded
        go_on.set()
        await queue.task
        await queue.stop()

    asyncio.run(scenario())
    assert order == [first, *others[:previews.WAITING_MAX]]


def test_previews_go_with_their_board_and_their_workspace(app, team):  # noqa: F811
    ws, anna, *_ = team
    kept, deleted, of_workspace = (board_with(anna, ws) for _ in range(3))
    other_ws = anna.post("/api/workspaces", {"name": "Other"}).json()["id"]
    in_other = board_with(anna, other_ws)
    queue = app.state.previews
    for board in (kept, deleted, of_workspace, in_other):
        queue._store(uuid.UUID(board), utcnow(), "ok", b"png")
    assert anna.delete(f"/api/boards/{deleted}").status_code == 200
    assert stored(app, deleted) is None and stored(app, kept) is not None
    with app.state.sessionmaker() as db, db.begin():
        db.execute(delete(Workspace).where(Workspace.id == uuid.UUID(other_ws)))
    assert stored(app, in_other) is None and stored(app, kept) is not None
    # A preview drawn for a board deleted meanwhile is not kept
    queue._store(uuid.UUID(deleted), utcnow(), "ok", b"png")
    assert stored(app, deleted) is None
    with app.state.sessionmaker() as db:
        assert set(db.scalars(select(BoardPreview.board_id)).all()) == {uuid.UUID(kept), uuid.UUID(of_workspace)}
