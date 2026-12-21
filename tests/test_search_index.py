"""The shared search of the platform (manypens.core.search) with the whiteboard as a source:

- the text of the index is folded (case, accents, readable IDs) and a hit shows an excerpt around
  the first word it matched;
- the names of boards, the labels of shapes and arrows, and the text elements are found in the web
  interface (members of the workspace, every role) and with the MCP tool `search` (every key of the
  workspace), with the board, the element, its position, and the address that opens the board at
  the element; nobody finds anything of another workspace;
- a change of the elements of a board reaches the index through draw.board.content_changed, at most
  one event per board within the delay of the reports; a renamed board is found by its new name,
  a deleted one no more;
- the index is rebuilt when asked, at the start of the application for the tools whose source has
  another version, after events that did not fit into its queue or failed, and with
  `manypens search rebuild`;
- the tool `search` refuses a query without words and an unknown tool.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any, ClassVar

import pytest
import uvicorn
from conftest import _db_url, cli_environment, create_named_database, drop_named_database
from fastapi.testclient import TestClient
from leftovers import database_name
from projects.agents import Agent, access_key
from projects.support import SECRET_KEY, LiveClient, Person, free_port, new_workspace
from projects.test_work_items import create_project, create_task
from sqlalchemy import delete, func, inspect, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.orm import sessionmaker

from manypens.app import create_app
from manypens.core import registry, search
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.events import Event, EventSink
from manypens.core.migrate import upgrade
from manypens.core.models import SearchDocument, SearchSourceState, Workspace
from manypens.draw import mcp_jobs
from manypens.draw import search as draw_search
from manypens.draw.search import DrawSearch
from manypens.extensions import Changes, Document, SearchSource, Viewer

WAIT_S = 30
# The delay of the reports of changed boards in these tests (s), and in the test of that delay
DELAY_S = 0.3
THROTTLE_S = 3.0
STYLE = {
    "strokeColor": "#1e1e1e",
    "strokeWidth": 2,
    "strokeStyle": "solid",
    "opacity": 1,
    "fill": {"color": None, "pattern": "solid"},
}


# --- Folding and excerpts -------------------------------------------------------------------------


def test_text_is_folded_to_words_without_case_and_accents() -> None:
    assert search.fold("Ångstrem, CAFÉ-crème; Niño!") == "angstrem cafe creme nino"
    # A readable ID is one word, so that T-1 finds neither T-12 nor every "t" and "1"
    assert search.fold("Done: T-42 and M-7 (re-run 3-4)") == "done t42 and m7 re run 3 4"
    assert search.words("  Plan plan PLAN T-1 ") == ["plan", "t1"]
    assert search.words("a b c d e f g h i j k l") == list("abcdefghij")
    assert search.words("— !? …") == []


def test_an_excerpt_shows_the_first_matched_word() -> None:
    short = "A short text\non two lines"
    assert search.excerpt(short, ["two"]) == "A short text on two lines"
    long = " ".join(f"word{i}" for i in range(100)) + " Ålesund harbour " + "tail " * 60
    found = search.excerpt(long, ["alesund"])
    assert "Ålesund harbour" in found
    assert found.startswith("…")
    assert found.endswith("…")
    assert len(found) <= search.EXCERPT_MAX
    # Without a match, the start of the text
    start = search.excerpt(long, ["nothing"])
    assert start.startswith("word0 word1")
    assert start.endswith("…")
    assert len(start) <= search.EXCERPT_MAX


def test_a_document_opens_only_a_page_of_this_server() -> None:
    def path_problem(path: str) -> str | None:
        return search.problem(Document(key="k", kind="note", title="T", path=path))

    assert path_problem("") is None
    assert path_problem("/notes/k?at=2") is None
    for elsewhere in ("notes/k", "//other.example/k", "/\\other.example/k", "https://x.example/"):
        assert path_problem(elsewhere) is not None, elsewhere
    assert path_problem("/" + "x" * search.PATH_MAX) is not None


# --- An application on a database of the test ---------------------------------------------------


@pytest.fixture
def database_url() -> Iterator[str]:
    name = database_name("test", secrets.token_hex(4))
    create_named_database(name)
    try:
        yield _db_url(name)
    finally:
        drop_named_database(name)


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    return Settings(database_url=database_url, secret_key=SECRET_KEY, data_dir=tmp_path / "data")


class Recorder(EventSink):
    def __init__(self) -> None:
        self.events: list[Event] = []

    def receive(self, event: Event) -> None:
        self.events.append(event)


@pytest.fixture
def live(settings: Settings) -> Iterator[LiveClient]:
    """The application on a migrated database, served by uvicorn in a thread of the test, with a
    short delay of the reports of changed boards and a recorder of every event."""
    upgrade(settings)
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    served = Settings(
        database_url=settings.database_url,
        secret_key=SECRET_KEY,
        data_dir=settings.data_dir,
        base_url=url,
    )
    app = create_app(served, announce_setup_key=False)
    app.state.draw_changes.delay_s = DELAY_S
    app.state.recorder = Recorder()
    app.state.events.sinks = (*app.state.events.sinks, app.state.recorder)
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 30
        while not server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("The server does not start")
            time.sleep(0.02)
        with LiveClient(url, app) as client:
            yield client
    finally:
        server.should_exit = True
        thread.join(timeout=15)


def settle(client: LiveClient) -> None:
    """Wait until the changes of the boards are reported and the index handled every event."""
    changes = client.app.state.draw_changes
    deadline = time.monotonic() + WAIT_S
    while changes.pending or changes.tasks:
        assert time.monotonic() < deadline, "the changes of the boards were not reported"
        time.sleep(0.05)
    assert client.app.state.events.wait_delivered(WAIT_S) == 0
    assert client.app.state.search.wait_idle(WAIT_S)


def searched(person: Person, workspace_id: object, query: str, **options: str) -> Any:
    params = "&".join(f"{k}={v}" for k, v in {"q": query, **options}.items())
    return person.get(f"/api/workspaces/{workspace_id}/search?{params}")


def hits(person: Person, workspace_id: object, query: str, **options: str) -> list[dict]:
    response = searched(person, workspace_id, query, app="draw", **options)
    assert response.status_code == 200, response.text
    found: list[dict] = response.json()["hits"]
    return found


def titles(person: Person, workspace_id: object, query: str, **options: str) -> list[str]:
    return [hit["title"] for hit in hits(person, workspace_id, query, **options)]


def called(agent: Agent, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    result = agent.call(tool, args)
    assert not result.is_error, result.text
    assert result.data is not None
    return result.data


def new_board(person: Person, workspace_id: object, name: str) -> str:
    response = person.post(f"/api/workspaces/{workspace_id}/boards", {"name": name})
    assert response.status_code == 201, response.text
    board_id: str = response.json()["id"]
    return board_id


def text_element(text: str, x: int, y: int) -> dict[str, Any]:
    return {
        **{"id": str(uuid.uuid4()), "type": "text", "x": x, "y": y, "width": 300, "height": 40},
        **{"angle": 0, "z": 1, "groupIds": [], "seed": 1, "style": STYLE},
        **{"text": text, "fontSize": 20, "textAlign": "left"},
    }


@pytest.fixture
def team(live: LiveClient) -> Any:
    """A workspace with a board "Roadmap" with a labeled shape and a text, and an editor key."""
    workspace = new_workspace(live, "Team")
    board = new_board(workspace.owner, workspace.id, "Roadmap")
    key = access_key(workspace.owner, workspace.id, "Drawing agent")
    created = called(
        key,
        "draw_create_elements",
        {
            "board_id": board,
            "elements": [
                {
                    "type": "rectangle",
                    "x": 100,
                    "y": 200,
                    "width": 200,
                    "height": 80,
                    "label": {"text": "Ship the café\nin spring"},
                },
                {"type": "text", "x": 400, "y": 40, "text": "Notes about the budget"},
            ],
        },
    )
    settle(live)

    class Team:
        client = live
        id = workspace.id
        owner = workspace.owner
        editor = workspace.editor
        viewer = workspace.viewer
        outsider = workspace.outsider
        board_id = board
        agent = key
        elements = created

    return Team


def test_boards_labels_and_texts_are_found_by_every_member(team: Any) -> None:
    for member in (team.owner, team.editor, team.viewer):
        assert titles(member, team.id, "roadmap", kind="board") == ["Roadmap"]
        assert titles(member, team.id, "cafe spring") == ["Ship the café"]
        assert titles(member, team.id, "budget") == ["Notes about the budget"]
    [label] = hits(team.viewer, team.id, "SHIP")
    assert label["kind"] == "label"
    assert label["context"] == "Roadmap"
    assert label["excerpt"] == "Ship the café in spring"
    element = label["ref"]["element"]
    assert element["type"] == "rectangle"
    assert label["ref"]["board"] == {"id": team.board_id, "name": "Roadmap", "folder": None}
    assert (label["ref"]["x"], label["ref"]["y"]) == (100, 200)
    assert label["path"] == f"/draw/b/{team.board_id}?element={element['id']}"
    [board] = hits(team.viewer, team.id, "roadmap", kind="board")
    assert board["path"] == f"/draw/b/{team.board_id}"
    # Prefixes of every word of the query, in any order
    assert titles(team.owner, team.id, "budg not") == ["Notes about the budget"]
    assert titles(team.owner, team.id, "budget winter") == []
    # Without app, every tool; the answer names the tools and their kinds
    body = searched(team.owner, team.id, "roadmap").json()
    assert {hit["app"] for hit in body["hits"]} == {"draw"}
    assert body["apps"]["draw"]["kinds"]["label"] == DrawSearch.kinds["label"]
    assert body["apps"]["draw"]["title"]["en"]


def test_nobody_finds_anything_of_another_workspace(team: Any) -> None:
    assert searched(team.outsider, team.id, "roadmap").status_code == 404
    other = new_workspace(team.client, "Other")
    new_board(other.owner, other.id, "Roadmap secret")
    settle(team.client)
    assert titles(other.owner, other.id, "roadmap") == ["Roadmap secret"]
    assert titles(team.owner, team.id, "secret") == []
    assert searched(team.owner, other.id, "roadmap").status_code == 404
    found = called(team.agent, "search", {"query": "secret"})
    assert found["hits"] == []


def test_the_mcp_tool_finds_what_the_web_finds(team: Any) -> None:
    viewer_key = access_key(team.owner, team.id, "Reader", role="viewer")
    for agent in (team.agent, viewer_key):
        found = called(agent, "search", {"query": "café", "app": "draw"})
        [hit] = found["hits"]
        assert hit["title"] == "Ship the café"
        assert hit["ref"]["board"]["name"] == "Roadmap"
        element = hit["ref"]["element"]["id"]
        assert hit["url"] == f"{team.client.url}/draw/b/{team.board_id}?element={element}"
        assert "path" not in hit
    result = team.agent.call("search", {"query": "budget"})
    assert not result.is_error, result.text
    assert "\ndraw:\n" in result.text
    assert "Notes about the budget" in result.text
    limited = called(team.agent, "search", {"query": "t", "limit": 1})
    assert len(limited["hits"]) == 1
    # The limit is a number, not a text that holds one
    as_text = team.agent.call("search", {"query": "t", "limit": "1"})
    assert as_text.is_error
    assert as_text.text == (
        "Invalid arguments for search, nothing changed: limit must be an integer (got a string "
        "of 1 character)."
    )
    texts = called(team.agent, "search", {"query": "notes", "kind": "text"})
    assert [hit["kind"] for hit in texts["hits"]] == ["text"]


def test_the_mcp_tool_refuses_what_it_cannot_search(team: Any) -> None:
    empty = team.agent.call("search", {"query": "?!"})
    assert empty.is_error
    assert "word" in empty.text
    unknown = team.agent.call("search", {"query": "roadmap", "app": "nowhere"})
    assert unknown.is_error
    assert "nowhere" in unknown.text
    # A kind no tool has, or one the named tool does not have, is refused with the kinds of each
    # tool rather than answered with no hits.
    bogus = team.agent.call("search", {"query": "roadmap", "kind": "bogus"})
    assert bogus.is_error
    assert bogus.text.startswith("bogus is no kind of a searchable tool, nothing was searched")
    assert "draw: board, label, text" in bogus.text
    mismatch = team.agent.call("search", {"query": "roadmap", "app": "draw", "kind": "task"})
    assert mismatch.is_error
    assert mismatch.text == (
        "task is no kind of the tool draw, nothing was searched (kinds: draw: board, label, text)."
    )
    found = team.agent.call("search", {"query": "roadmap", "app": "draw", "kind": "board"})
    assert not found.is_error


def test_changes_of_a_board_reach_the_index(team: Any) -> None:
    [label] = [e for e in team.elements["elements"] if e["type"] == "rectangle"]
    recorder: Recorder = team.client.app.state.recorder
    team.client.app.state.draw_changes.delay_s = THROTTLE_S
    before = len(recorder.events)
    called(
        team.agent,
        "draw_update_elements",
        {"board_id": team.board_id, "elements": [{"id": label["id"], "label": {"text": "Sell"}}]},
    )
    called(
        team.agent,
        "draw_create_elements",
        {
            "board_id": team.board_id,
            "elements": [{"type": "text", "x": 0, "y": 0, "text": "Hiring"}],
        },
    )
    settle(team.client)
    assert titles(team.owner, team.id, "sell") == ["Sell"]
    assert titles(team.owner, team.id, "spring") == []
    assert titles(team.owner, team.id, "hiring") == ["Hiring"]
    # Both changes within the delay: one event
    changed = [e for e in recorder.events[before:] if e.name == "draw.board.content_changed"]
    assert len(changed) == 1
    assert changed[0].data == {
        "workspace_id": str(team.id),
        "board": {"id": team.board_id, "name": "Roadmap"},
    }

    renamed = team.owner.patch(f"/api/boards/{team.board_id}", {"name": "Plan 2027"})
    assert renamed.status_code == 200, renamed.text
    settle(team.client)
    assert titles(team.owner, team.id, "plan 2027", kind="board") == ["Plan 2027"]
    assert titles(team.owner, team.id, "roadmap") == []
    assert [hit["context"] for hit in hits(team.owner, team.id, "hiring")] == ["Plan 2027"]

    assert team.owner.delete(f"/api/boards/{team.board_id}").status_code == 200
    settle(team.client)
    assert titles(team.owner, team.id, "hiring") == []
    assert titles(team.owner, team.id, "plan") == []


def test_a_hit_names_the_folder_of_its_board(team: Any) -> None:
    created = team.owner.post(f"/api/workspaces/{team.id}/folders", {"name": "Plans"})
    assert created.status_code == 201, created.text
    folder = created.json()["id"]
    moved = team.owner.put(f"/api/boards/{team.board_id}/folder", {"folderId": folder})
    assert moved.status_code == 200, moved.text
    settle(team.client)
    [label] = hits(team.owner, team.id, "spring")
    assert label["context"] == "Plans / Roadmap"
    assert label["ref"]["board"]["folder"] == {"id": folder, "name": "Plans"}
    [board] = hits(team.owner, team.id, "roadmap", kind="board")
    assert board["context"] == "Plans"
    # The names of folders are not searched themselves
    assert titles(team.owner, team.id, "plans") == []

    renamed = team.owner.patch(f"/api/folders/{folder}", {"name": "Ideas"})
    assert renamed.status_code == 200, renamed.text
    settle(team.client)
    assert [hit["context"] for hit in hits(team.owner, team.id, "budget")] == ["Ideas / Roadmap"]

    assert team.owner.delete(f"/api/folders/{folder}").status_code == 200
    settle(team.client)
    assert [hit["context"] for hit in hits(team.owner, team.id, "budget")] == ["Roadmap"]
    [board] = hits(team.owner, team.id, "roadmap", kind="board")
    assert (board["context"], board["ref"]["board"]["folder"]) == ("", None)


def test_a_board_that_cannot_be_read_is_found_by_its_name_in_a_rebuild(
    team: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = new_board(team.owner, team.id, "Broken plans")
    settle(team.client)
    app = team.client.app
    workspace_id = uuid.UUID(str(team.id))
    read = draw_search.elements_of
    failure: list[Exception] = [mcp_jobs.UnreadableBoard("damaged")]

    def elements_of(db: DbSession, board_id: uuid.UUID, **options: Any) -> list[dict]:
        if str(board_id) == broken:
            raise failure[0]
        return read(db, board_id, **options)

    monkeypatch.setattr(draw_search, "elements_of", elements_of)
    with app.state.sessionmaker() as db:
        db.execute(delete(SearchDocument).where(SearchDocument.app == "draw"))
        db.commit()
    app.state.search.rebuild("draw", workspace_id)
    settle(team.client)
    assert titles(team.owner, team.id, "broken", kind="board") == ["Broken plans"]
    assert titles(team.owner, team.id, "spring") == ["Ship the café"]
    # Another failure (the workers end, the database fails) ends the rebuild instead
    failure[0] = RuntimeError("the workers ended")
    with app.state.sessionmaker() as db, pytest.raises(RuntimeError):
        list(DrawSearch().documents(db, workspace_id))


def test_only_a_large_board_is_read_in_a_worker_process(
    team: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A small board is read in the thread of the index, so that an instance with small boards
    starts no worker process for the search; a large one in a worker process."""
    read: list[str] = []
    wait = mcp_jobs.wait

    def recorded(fn: Any, *args: Any, kind: str, after_end: bool = True) -> Any:
        read.append(kind)
        return wait(fn, *args, kind=kind, after_end=after_end)

    monkeypatch.setattr(mcp_jobs, "wait", recorded)
    board_id = uuid.UUID(team.board_id)
    with team.client.app.state.sessionmaker() as db:
        small = draw_search.elements_of(db, board_id)
        assert read == []
        monkeypatch.setattr(draw_search, "IN_THREAD_BYTES", 0)
        assert draw_search.elements_of(db, board_id) == small
        assert read == ["search"]

        # In a rebuild, the end of the workers ends the rebuild
        def ended(fn: Any, *args: Any, kind: str, after_end: bool = True) -> Any:
            raise mcp_jobs.WorkersEnded(kind)

        monkeypatch.setattr(mcp_jobs, "wait", ended)
        with pytest.raises(search.RebuildStopped):
            draw_search.elements_of(db, board_id, in_rebuild=True)
    assert {el["type"] for el in small} == {"rectangle", "text"}


def test_after_the_end_of_the_workers_the_search_reads_in_its_own_thread() -> None:
    """The index of the platform closes after the workers of Draw: the boards changed last are
    read without starting new workers in a process that is ending."""

    async def application() -> None:
        async with mcp_jobs.running(None):
            pass

    before = dict(mcp_jobs._apps)
    asyncio.run(application())
    try:
        assert mcp_jobs.wait(os.getpid, kind="search") == os.getpid()
        # A rebuild does not read in the thread: the end ends it, and the next start does it again
        with pytest.raises(mcp_jobs.WorkersEnded):
            mcp_jobs.wait(os.getpid, kind="search", after_end=False)
    finally:
        mcp_jobs._apps.update(before)


def test_the_texts_of_a_damaged_board_cannot_be_read() -> None:
    with pytest.raises(mcp_jobs.UnreadableBoard):
        mcp_jobs.texts_job([b"not an update of a board"])


def test_an_imported_board_is_found_with_its_texts(team: Any) -> None:
    doc = {
        "format": "manypens-board/v1",
        "name": "Imported ideas",
        "elements": [text_element("Lighthouse keeper", 20, 40)],
    }
    response = team.owner.post(f"/api/workspaces/{team.id}/boards/import", doc)
    assert response.status_code == 201, response.text
    settle(team.client)
    assert titles(team.owner, team.id, "lighthouse") == ["Lighthouse keeper"]
    assert titles(team.owner, team.id, "ideas", kind="board") == ["Imported ideas"]


def test_the_index_is_rebuilt_when_asked_and_at_the_start(team: Any) -> None:
    app = team.client.app
    with app.state.sessionmaker() as db:
        db.execute(delete(SearchDocument))
        db.commit()
    assert titles(team.owner, team.id, "budget") == []
    app.state.search.rebuild("draw", uuid.UUID(str(team.id)))
    assert app.state.search.wait_idle(WAIT_S)
    assert titles(team.owner, team.id, "budget") == ["Notes about the budget"]

    # The source has another version than the index was built with: the start rebuilds it
    with app.state.sessionmaker() as db:
        db.execute(delete(SearchDocument))
        db.execute(
            update(SearchSourceState).where(SearchSourceState.app == "draw").values(version=0)
        )
        db.commit()
    app.state.search.start()
    assert app.state.search.wait_idle(WAIT_S)
    assert titles(team.owner, team.id, "budget") == ["Notes about the budget"]
    with app.state.sessionmaker() as db:
        version = db.scalar(
            select(SearchSourceState.version).where(SearchSourceState.app == "draw")
        )
    assert version == app.state.search.sources["draw"].version


# --- The index on its own ------------------------------------------------------------------------


class Gate(SearchSource):
    """A source of one document per workspace ("gate <n>", n counting the reads), whose events wait
    for a signal of the test, and fail when it says so."""

    version = 1
    kinds: ClassVar[Mapping[str, Mapping[str, str]]] = {"gate": {"en": "Gate"}}

    def __init__(self) -> None:
        self.open = threading.Event()
        self.fail = False
        self.reads = 0

    def documents(self, db: DbSession, workspace_id: uuid.UUID) -> Iterable[Document]:
        self.reads += 1
        yield Document(key="gate", kind="gate", title=f"gate {self.reads}")

    def changed(self, db: DbSession, event: Event) -> Changes | None:
        self.open.wait(WAIT_S)
        if self.fail:
            raise RuntimeError("this source fails")
        self.reads += 1
        workspace_id = uuid.UUID(event.data["workspace_id"])
        return Changes(
            workspace_id, documents=[Document(key="gate", kind="gate", title=f"gate {self.reads}")]
        )


def event(workspace_id: uuid.UUID) -> Event:
    return Event(
        id=str(uuid.uuid4()),
        name="gate.thing.changed",
        version=1,
        at="2026-01-01T00:00:00+00:00",
        data={"workspace_id": str(workspace_id)},
    )


def gate_titles(index: search.SearchIndex, db: DbSession, workspace_id: uuid.UUID) -> list[str]:
    viewer = Viewer(workspace_id=workspace_id, role="viewer", account_id=uuid.uuid4())
    return [hit.title for hit in index.search(db, viewer, "gate")]


def test_a_change_writes_only_the_documents_that_changed(settings: Settings) -> None:
    """A group (such as a large board) is replaced by the documents of its source; those that did
    not change keep their entries, the others are written again, and those that are gone go."""
    upgrade(settings)
    engine = make_engine(settings.database_url)
    try:
        with sessionmaker(engine)() as db:
            workspace = Workspace(name="Diff")
            db.add(workspace)
            db.commit()

            def note(key: str, title: str, scopes: tuple[str, ...] = ()) -> Document:
                return Document(key=key, kind="note", title=title, group="g", scopes=scopes)

            def entries() -> dict[str, tuple[int, str]]:
                rows = db.execute(
                    select(SearchDocument.key, SearchDocument.id, SearchDocument.title)
                )
                return {key: (row_id, title) for key, row_id, title in rows}

            first = [note("a", "Alpha"), note("b", "Beta", ("s1",)), note("c", "Gamma")]
            steps: list[int] = []
            search.store(db, "notes", Changes(workspace.id, documents=first, groups=["g"]))
            db.commit()
            before = entries()
            second = [note("a", "Alpha"), note("b", "Beta", ("s2",)), note("d", "Delta")]
            changes = Changes(workspace.id, documents=second, groups=["g"])
            search.store(db, "notes", changes, step=lambda: steps.append(1))
            db.commit()
            after = entries()
            assert sorted(after) == ["a", "b", "d"]
            assert after["a"] == before["a"]  # unchanged: the same entry
            assert after["b"][0] != before["b"][0]  # another scope: written again
            assert steps  # a step after the batches that were written
            # A key that is removed and given again, unchanged, stays in the index
            again = Changes(workspace.id, documents=second, removed=["a"], groups=["g"])
            search.store(db, "notes", again)
            db.commit()
            assert sorted(entries()) == ["a", "b", "d"]
    finally:
        engine.dispose()


class Slow(SearchSource):
    """A source that writes to the database from another session while it reads its documents, as
    a request of the running server would, and measures how long that write waited."""

    version = 1
    kinds: ClassVar[Mapping[str, Mapping[str, str]]] = {"note": {"en": "Note"}}

    def __init__(self, make_session: Any) -> None:
        self.make_session = make_session
        self.waited: float | None = None

    def documents(self, db: DbSession, workspace_id: uuid.UUID) -> Iterable[Document]:
        yield Document(key="first", kind="note", title="First")
        started = time.monotonic()
        with self.make_session() as other:
            other.add(Workspace(name="Meanwhile"))
            other.commit()
        self.waited = time.monotonic() - started
        yield Document(key="second", kind="note", title="Second")

    def changed(self, db: DbSession, event: Event) -> Changes | None:
        return None


def test_a_rebuild_reads_its_documents_before_it_writes(settings: Settings) -> None:
    """Reading the documents of a workspace can take long (large boards); the rebuild writes only
    afterwards, so other writers do not wait for it (on SQLite one writer holds the database)."""
    upgrade(settings)
    engine = make_engine(settings.database_url)
    make_session = sessionmaker(engine)
    try:
        with make_session() as db:
            workspace = Workspace(name="Slow")
            db.add(workspace)
            db.commit()
            search.store(
                db,
                "notes",
                Changes(workspace.id, documents=[Document(key="old", kind="note", title="Old")]),
            )
            db.commit()
            source = Slow(make_session)
            assert search.rebuild(db, "notes", source, workspace.id) == 2
            assert source.waited is not None
            assert source.waited < 2
            # The same for a rebuild of every workspace
            source.waited = None
            search.rebuild(db, "notes", source)
            assert source.waited is not None
            assert source.waited < 2
            keys = db.scalars(select(SearchDocument.key).where(SearchDocument.app == "notes"))
            assert sorted(keys) == ["first", "second"]
    finally:
        engine.dispose()


class Endless(SearchSource):
    """A source whose documents take long to read: a rebuild of it runs until it is stopped."""

    version = 1
    kinds: ClassVar[Mapping[str, Mapping[str, str]]] = {"note": {"en": "Note"}}

    def __init__(self) -> None:
        self.read = threading.Event()

    def documents(self, db: DbSession, workspace_id: uuid.UUID) -> Iterable[Document]:
        for number in range(1000):
            self.read.set()
            time.sleep(0.05)
            yield Document(key=f"note-{number}", kind="note", title=f"Note {number}")

    def changed(self, db: DbSession, event: Event) -> Changes | None:
        return None


def test_the_end_of_the_application_ends_a_rebuild_early(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    """A rebuild at the start of a large installation does not hold up the end: it ends between two
    documents, and the version of the source is not noted, so the next start rebuilds again."""
    upgrade(settings)
    engine = make_engine(settings.database_url)
    make_session = sessionmaker(engine)
    try:
        with make_session() as db:
            db.add(Workspace(name="Endless"))
            db.commit()
        source = Endless()
        index = search.SearchIndex(make_session, {"notes": source})
        index.start()
        assert source.read.wait(WAIT_S)
        began = time.monotonic()
        index.close()
        assert time.monotonic() - began < 2
        with make_session() as db:
            assert db.get(SearchSourceState, "notes") is None
            with pytest.raises(search.RebuildStopped):
                search.rebuild(db, "notes", source, stop=lambda: True)
            assert db.get(SearchSourceState, "notes") is None
            workspace_id = db.scalars(select(Workspace.id)).one()
        # A repair the end stops stays noted, and the end warns about it
        index._dirty.add(("notes", workspace_id))
        index._repair(lambda: True)
        assert index._dirty == {("notes", workspace_id)}
        with caplog.at_level(logging.WARNING, logger="manypens"):
            index.close()
        assert "run `manypens search rebuild`" in caplog.text
    finally:
        engine.dispose()


def test_events_that_did_not_fit_or_failed_are_repaired(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    upgrade(settings)
    engine = make_engine(settings.database_url)
    make_session = sessionmaker(engine)
    try:
        with make_session() as db:
            workspace = Workspace(name="Gate")
            db.add(workspace)
            db.commit()
            workspace_id = workspace.id
        source = Gate()
        index = search.SearchIndex(make_session, {"gate": source}, queue_max=1)
        # Its start builds the index of the new source ("gate 1"); the count starts again after it
        index.start()
        assert index.wait_idle(WAIT_S)
        source.reads = 0
        # The first event waits in the source, the second fills the queue, the third does not fit
        for _ in range(3):
            index.receive(event(workspace_id))
            time.sleep(0.1)
        assert index.dropped == 1
        source.open.set()
        assert index.wait_idle(WAIT_S)
        # Two events handled, then the workspace rebuilt for the one that did not fit
        with make_session() as db:
            assert gate_titles(index, db, workspace_id) == ["gate 3"]

        source.fail = True
        index.receive(event(workspace_id))
        assert index.wait_idle(WAIT_S)
        with make_session() as db:
            assert gate_titles(index, db, workspace_id) == ["gate 4"]
        assert "the index of its workspace is rebuilt" in caplog.text
        index.close()
    finally:
        engine.dispose()


def test_the_lines_of_a_rebuild_count_one_entry_in_the_singular(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from manypens.core import search

    counts = {"draw": 1, "projects": 0, "other": 2}
    monkeypatch.setattr(search, "forget_others", lambda db, sources: None)
    monkeypatch.setattr(search, "rebuild", lambda db, app, source, workspace_id: counts[app])
    said: list[str] = []
    search.rebuild_all(None, dict.fromkeys(counts), say=said.append)  # type: ignore[arg-type]
    assert said == [
        "Search index of draw rebuilt: 1 entry",
        "Search index of projects rebuilt: 0 entries",
        "Search index of other rebuilt: 2 entries",
    ]


def test_the_command_rebuilds_the_index(team: Any, settings: Settings, tmp_path: Path) -> None:
    with team.client.app.state.sessionmaker() as db:
        db.execute(delete(SearchDocument))
        db.commit()
    env = {
        **cli_environment(tmp_path / "home"),
        "MP_DATABASE_URL": settings.database_url,
        "MP_SECRET_KEY": SECRET_KEY,
    }
    command = [str(Path(sys.executable).with_name("manypens")), "search", "rebuild"]
    one = subprocess.run(
        [*command, "--data-dir", str(tmp_path / "data"), "--workspace", str(team.id)],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert one.returncode == 0, one.stderr
    assert "Search index of draw rebuilt: 3 entries" in one.stdout + one.stderr
    assert titles(team.owner, team.id, "budget") == ["Notes about the budget"]
    with team.client.app.state.sessionmaker() as db:
        assert db.scalar(select(func.count()).select_from(SearchDocument)) == 3

    wrong = subprocess.run(
        [*command, "--data-dir", str(tmp_path / "data"), "--workspace", str(uuid.uuid4())],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert wrong.returncode != 0
    assert "There is no workspace" in wrong.stdout + wrong.stderr


def test_the_command_names_a_conflict_with_the_running_server(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server may change the same entries while the command rebuilds them: the command says
    so and asks to run it again, without a traceback."""
    from manypens import cli
    from manypens.core.config import ConfigError

    def conflicting(*args: Any, **kwargs: Any) -> dict[str, int]:
        raise IntegrityError("INSERT INTO core_search_documents", {}, Exception("duplicate key"))

    monkeypatch.setattr(search, "rebuild_all", conflicting)
    with pytest.raises(ConfigError, match=r"changed while it was rebuilt.*run the command again"):
        cli.rebuild_search(settings, print)


def test_the_events_of_the_boards_are_reported_at_the_end(live: LiveClient) -> None:
    """What waits when the application stops is reported at once (the lifespan of the tool)."""
    changes = live.app.state.draw_changes
    workspace = new_workspace(live, "End")
    board = new_board(workspace.owner, workspace.id, "Last words")
    changes.delay_s = 60
    key = access_key(workspace.owner, workspace.id, "Agent")
    called(
        key,
        "draw_create_elements",
        {"board_id": board, "elements": [{"type": "text", "x": 0, "y": 0, "text": "Goodbye"}]},
    )
    assert uuid.UUID(board) in changes.pending
    recorder: Recorder = live.app.state.recorder
    asyncio.run(changes.flush())
    assert not changes.pending
    assert live.app.state.events.wait_delivered(WAIT_S) == 0
    assert [
        e.data["board"]["id"] for e in recorder.events if e.name.endswith("content_changed")
    ] == [board]


# --- An update to the version with the search -----------------------------------------------------


def migrate_command(settings: Settings, tmp_path: Path, *args: str) -> subprocess.CompletedProcess:
    env = {
        **cli_environment(tmp_path / "home"),
        "MP_SECRET_KEY": SECRET_KEY,
        "MP_DATABASE_URL": settings.database_url,
    }
    return subprocess.run(
        [
            str(Path(sys.executable).with_name("manypens")),
            "migrate",
            "--data-dir",
            str(tmp_path / "data"),
            *args,
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        stdin=subprocess.DEVNULL,
        check=False,
    )


def test_an_update_builds_the_index_of_what_is_there(settings: Settings, tmp_path: Path) -> None:
    """A database of the version before the search (the platform at core_0004) with boards and
    projects: `manypens migrate` creates the tables of the index and fills them."""
    upgrade(settings)
    with TestClient(create_app(settings, announce_setup_key=False)) as client:
        workspace = new_workspace(client, "Before")
        doc = {
            "format": "manypens-board/v1",
            "name": "Old ideas",
            "elements": [text_element("Windmill repair", 0, 0)],
        }
        imported = workspace.owner.post(f"/api/workspaces/{workspace.id}/boards/import", doc)
        assert imported.status_code == 201, imported.text
        project = create_project(workspace.owner, workspace.id, "Harbor")
        create_task(workspace.owner, project, "Paint the boats")
    back = migrate_command(settings, tmp_path, "--to", "core_0004", "--yes")
    assert back.returncode == 0, back.stdout + back.stderr
    engine = make_engine(settings.database_url)
    try:
        assert "core_search_documents" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()

    forward = migrate_command(settings, tmp_path)
    assert forward.returncode == 0, forward.stdout + forward.stderr
    assert "Search index of draw rebuilt: 2 entries" in forward.stdout
    assert "Search index of projects rebuilt: 2 entries" in forward.stdout
    engine = make_engine(settings.database_url)
    try:
        with DbSession(engine) as db:
            viewer = Viewer(
                workspace_id=workspace.id, role="viewer", account_id=workspace.viewer.id
            )
            sources = search.sources_of(registry.installed())
            found = [hit.title for hit in search.search(db, viewer, "windmill boats", sources)]
            assert found == []
            assert [h.title for h in search.search(db, viewer, "windmill", sources)] == [
                "Windmill repair"
            ]
            assert [h.title for h in search.search(db, viewer, "boats", sources)] == [
                "T-1 Paint the boats"
            ]
        # A second run finds the index up to date and rebuilds nothing
        again = migrate_command(settings, tmp_path)
        assert again.returncode == 0, again.stdout + again.stderr
        assert "Search index" not in again.stdout
    finally:
        engine.dispose()
