"""The shared search of a workspace: one index of what the tools hold, searched by people in the
web interface (GET /api/workspaces/{id}/search) and by agents over MCP (the MCP tool `search`).

A tool becomes searchable with a search source (`SearchSource`, `Tool.search`). The source
describes its content as documents (`Document`): a title, a text, where it is (`context`), the
address that opens it, and the data an agent needs to find it again (`ref`). The platform keeps the
documents in its own tables (manypens.core.models.SearchDocument) and keeps them current from the
events of the tool (manypens.core.events): the index gets every event, hands those of a tool to its
source (`SearchSource.changed`), and stores what the source answers. Events hold no texts; the
source reads the current content from the database. `SearchSource.documents` gives everything a
tool holds in a workspace, for a rebuild.

What a viewer finds is decided per source, when the search runs: `SearchSource.visible` names the
scopes the viewer may see (None: the whole workspace). A document carries the scopes it belongs to
(`project:<id>`, `task:<id>`), and a viewer finds it if one of them is among those of the viewer.
Every search is bound to one workspace.

The full-text index depends on the database: an FTS5 table on SQLite, a GIN index of a text search
vector on PostgreSQL (made by the migration core_0005). Both find the same: titles and texts are
folded in Python (`fold`: lower case, without accents, words of letters and digits), and every word
of a query has to begin a word of the title or the text of a document. The excerpt of a hit is cut
from its text in Python as well.

The index works in a thread of its own (`SearchIndex`), apart from the requests and from the other
receivers of the events: events and rebuilds are handled one after the other, in the order they
came. At its start it rebuilds the index of every tool whose source has a version the index was not
built with (also a new tool, and the empty index after the upgrade). An event that does not fit into
its queue, or whose handling fails, makes the index rebuild that tool in that workspace afterward.
`manypens search rebuild` rebuilds the index from the command line.
"""

from __future__ import annotations

import contextlib
import logging
import queue
import re
import threading
import time
import unicodedata
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar

import sqlalchemy as sa
from sqlalchemy import delete, func, insert, literal_column, or_, select
from sqlalchemy.orm import Session as DbSession

from .events import Event, EventSink
from .models import SearchDocument, SearchScope, SearchSourceState, utcnow

log = logging.getLogger("manypens.search")

# Limits of a document: longer texts are cut (a document is found by the start of its text then).
KEY_MAX = 200
KIND_MAX = 40
TITLE_MAX = 300
TEXT_MAX = 20_000
CONTEXT_MAX = 300
PATH_MAX = 500
SCOPE_MAX = 200
# A query: at most this many characters and words (further words are left out).
QUERY_MAX = 200
QUERY_WORDS_MAX = 10
# Hits of one search: the default and the most.
LIMIT_DEFAULT = 20
LIMIT_MAX = 50
# The length of the excerpt of a hit.
EXCERPT_MAX = 200
# Events and rebuilds that wait for the index; a further event makes the index rebuild its tool in
# its workspace instead (`SearchIndex`).
QUEUE_MAX = 10_000
# How long the end of the application waits for the index to handle what still waits (s).
DRAIN_S = 5.0
# How many documents a rebuild writes in one transaction.
BATCH = 500

# The name of a kind of documents: lower case letters, digits, and underscores.
KIND = re.compile(r"[a-z][a-z0-9_]*")

# The text search vector of a document on PostgreSQL: the folded words of its title weigh more than
# those of its text. The GIN index of the migration core_0005 has the same expression, so that
# PostgreSQL uses it.
PG_VECTOR = (
    "(setweight(to_tsvector('simple'::regconfig, core_search_documents.title_terms), "
    "'A'::\"char\") "
    "|| setweight(to_tsvector('simple'::regconfig, core_search_documents.text_terms), "
    "'B'::\"char\"))"
)


@dataclass(frozen=True)
class Document:
    """Something a tool holds, as the search knows it.

    - `key`: its name in the tool, unique within the tool (an ID, or the IDs of a board and an
      element), at most KEY_MAX characters;
    - `kind`: what it is (`board`, `task`), lower case letters, digits, and underscores; the source
      names its kinds with their titles in `SearchSource.kinds`;
    - `title` and `text`: what is searched, the words of the title weigh more; a hit shows the title
      and an excerpt of the text;
    - `context`: where it is, for people (the name of its board, its project), shown with a hit;
    - `group`: documents that go together (the board and its elements), which a source can replace
      or drop as a whole (`Changes.groups`); empty: the document stands alone;
    - `scopes`: what a viewer must be allowed to see to find it (`SearchSource.visible`); none: it
      is found by every viewer who may see the whole workspace in the tool;
    - `ref`: the data an agent gets with the hit to find it again with the MCP tools of the tool
      (IDs, a position), what JSON represents without loss;
    - `path`: the address of the page that opens it in the web interface (`/draw/b/<id>`), starting
      with a slash; the MCP tool gives it as a link with the address of the server."""

    key: str
    kind: str
    title: str
    text: str = ""
    context: str = ""
    group: str = ""
    scopes: tuple[str, ...] = ()
    ref: Mapping[str, Any] = field(default_factory=dict)
    path: str = ""


@dataclass(frozen=True)
class Changes:
    """What a source changes in the index of one workspace after an event: the documents of
    `groups` and those named in `removed` go, then `documents` are stored (a document replaces the
    one with the same key)."""

    workspace_id: uuid.UUID
    documents: Sequence[Document] = ()
    removed: Sequence[str] = ()
    groups: Sequence[str] = ()


@dataclass(frozen=True)
class Viewer:
    """Who searches, in one workspace: a member (`account_id`, with the `role` in the workspace),
    or an access key of the workspace over MCP (`key_id`) with the agent it acts as (`agent_id`,
    None if it acts as none) and the role it works with."""

    workspace_id: uuid.UUID
    role: str
    account_id: uuid.UUID | None = None
    key_id: uuid.UUID | None = None
    agent_id: uuid.UUID | None = None


class SearchSource(ABC):
    """How a tool is searched (`Tool.search`). The methods get a session of the database and run in
    the thread of the index (`documents`, `changed`) or of the search (`visible`); they read and
    change nothing but what they read.

    - `version`: a whole number; a source that changes what it puts into its documents raises it,
      and the index of the tool is rebuilt at the next start;
    - `kinds`: the kinds of its documents with their titles per language (at least English),
      `{"task": {"en": "Task", "de": "Task"}}`, in the order the web interface shows them (a
      language without a title gets the English one)."""

    version: int = 1
    kinds: ClassVar[Mapping[str, Mapping[str, str]]] = {}

    @abstractmethod
    def documents(self, db: DbSession, workspace_id: uuid.UUID) -> Iterable[Document]:
        """Every document of the tool in the workspace, for a rebuild of its index."""

    @abstractmethod
    def changed(self, db: DbSession, event: Event) -> Changes | None:
        """What changes in the index after an event of the tool (one whose name starts with the name
        of the tool), read from the database as it is now; None if nothing does."""

    def visible(self, db: DbSession, viewer: Viewer) -> Collection[str] | None:
        """The scopes of documents the viewer may find in its workspace; None: every document of the
        tool in the workspace (the default, for a tool whose content every member may see)."""
        return None


# --- Folding --------------------------------------------------------------------------------------


def _fold_char(char: str) -> str:
    """One character folded: lower case, without accents; a character that is neither a letter nor
    a digit becomes a space."""
    if not char.isalnum():
        return " "
    decomposed = unicodedata.normalize("NFKD", char.casefold())
    kept = "".join(c for c in decomposed if not unicodedata.combining(c))
    return "".join(c if c.isalnum() else " " for c in kept) or " "


def _folded(text: str) -> Iterator[tuple[str, int]]:
    """The characters of the text folded, each with its place in the text. The hyphen of a readable
    ID (a single letter, a hyphen, and digits: T-42, M-7) is left out, so that the ID is one word
    (t42) that a query for it finds, and not every "t" and every "42"."""
    for i, char in enumerate(text):
        if (
            char == "-"
            and 0 < i < len(text) - 1
            and text[i - 1].isalpha()
            and text[i + 1].isdigit()
            and (i == 1 or not text[i - 2].isalnum())
        ):
            continue
        for folded in _fold_char(char):
            yield folded, i


def fold(text: str) -> str:
    """Text as the full-text index holds it: lower case, without accents, words of letters and
    digits separated by single spaces."""
    return " ".join("".join(c for c, _ in _folded(text)).split())


def words(query: str) -> list[str]:
    """The words of a query, folded, at most QUERY_WORDS_MAX of them and each once."""
    found: list[str] = []
    for word in fold(query[:QUERY_MAX]).split():
        if word not in found:
            found.append(word)
    return found[:QUERY_WORDS_MAX]


def excerpt(text: str, query_words: Sequence[str], limit: int = EXCERPT_MAX) -> str:
    """A part of `text` of at most `limit` characters around the first word that begins with one of
    the words of the query, on one line; the start of the text if none does. "…" marks what is
    left out."""
    flat = " ".join(text.split())
    if len(flat) <= limit:
        return flat
    # The folded text, character by character, with the place of each folded character in `flat`
    folded: list[str] = []
    places: list[int] = []
    for c, i in _folded(flat):
        folded.append(c)
        places.append(i)
    joined = "".join(folded)
    start = None
    for word in query_words:
        for match in re.finditer(re.escape(word), joined):
            at = match.start()
            if at == 0 or joined[at - 1] == " ":
                start = places[at] if start is None else min(start, places[at])
                break
    if start is None:
        return flat[: limit - 1].rstrip() + "…"
    begin = max(0, start - limit // 4)
    if begin > 0:
        # Begin at the start of a word
        space = flat.rfind(" ", 0, begin)
        begin = space + 1 if space >= 0 and start - space <= limit // 2 else begin
    end = begin + limit - (1 if begin > 0 else 0)
    if end >= len(flat):
        end = len(flat)
        begin = max(0, end - limit + 1)
    part = flat[begin:end]
    if end < len(flat):
        # End after a whole word, unless that leaves out much
        space = part.rfind(" ")
        part = (part[:space] if space > len(part) * 3 // 4 else part[:-1]).rstrip() + "…"
    if begin > 0:
        part = "…" + part.lstrip()
    return part


# --- Storing --------------------------------------------------------------------------------------


def problem(document: object) -> str | None:
    """What is wrong with a document a source gave, or None."""
    if not isinstance(document, Document):
        return f"{document!r} is not a {Document.__module__}.{Document.__qualname__}"
    if not isinstance(document.key, str) or not document.key or len(document.key) > KEY_MAX:
        return f"the key of a document is not a text of 1 to {KEY_MAX} characters: {document.key!r}"
    if not isinstance(document.kind, str) or not KIND.fullmatch(document.kind):
        return f"the document {document.key} has no kind of lower case letters: {document.kind!r}"
    if len(document.kind) > KIND_MAX:
        return f"the kind of the document {document.key} is longer than {KIND_MAX} characters"
    for name in ("title", "text", "context", "group", "path"):
        if not isinstance(getattr(document, name), str):
            return f"the {name} of the document {document.key} is not a text"
    if len(document.group) > KEY_MAX:
        return f"the group of the document {document.key} is longer than {KEY_MAX} characters"
    path = document.path
    # A path of this server: "//host" and "/\\host" would lead a browser to another one
    if path and (not path.startswith("/") or path[1:2] in ("/", "\\") or len(path) > PATH_MAX):
        return f"the path of the document {document.key} is not a path of this server or too long"
    scopes = document.scopes
    if not isinstance(scopes, tuple) or not all(
        isinstance(s, str) and s and len(s) <= SCOPE_MAX for s in scopes
    ):
        return f"the scopes of the document {document.key} are not a tuple of texts"
    if not isinstance(document.ref, Mapping):
        return f"the ref of the document {document.key} is not a mapping"
    return None


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _row(app: str, workspace_id: uuid.UUID, document: Document) -> dict[str, Any]:
    title = _cut(" ".join(document.title.split()), TITLE_MAX)
    text = document.text[:TEXT_MAX]
    return {
        "workspace_id": workspace_id,
        "app": app,
        "key": document.key,
        "grp": document.group or document.key,
        "kind": document.kind,
        "title": title,
        "text": text,
        "context": _cut(" ".join(document.context.split()), CONTEXT_MAX),
        "ref": dict(document.ref),
        "path": document.path,
        "title_terms": fold(title),
        "text_terms": fold(text),
        "updated_at": utcnow(),
    }


# What a stored document consists of, to tell whether a document of a source changed
_CONTENT = ("workspace_id", "grp", "kind", "title", "text", "context", "ref", "path")


def _content(row: Mapping[str, Any], scopes: Iterable[str]) -> tuple:
    return (*(row[name] for name in _CONTENT), tuple(sorted(set(scopes))))


def store(
    db: DbSession, app: str, changes: Changes, step: Callable[[], None] | None = None
) -> None:
    """Apply the changes of a source of the tool `app` to the index (without committing). A
    document that is not valid is left out, with a line in the log.

    Of the groups the changes replace, only the documents that changed are written: an edit of a
    large board changes a few of its thousands of documents. `step` (such as a commit) runs after
    every batch that was written, so that no single transaction holds the database for long."""
    workspace_id = changes.workspace_id
    documents: dict[str, Document] = {}
    for document in changes.documents:
        if (found := problem(document)) is not None:
            log.warning(
                "The search source of the tool %s gave a document that is not valid: %s", app, found
            )
            continue
        documents[document.key] = document
    gone: list[str] = list(changes.removed)
    # A key that is removed and stored again is written anew, even if it did not change
    removed = set(changes.removed)
    if changes.groups:
        stored = _stored(db, app, workspace_id, list(dict.fromkeys(changes.groups)))
        for key, (_document_id, content) in stored.items():
            new = documents.get(key)
            if new is None:
                gone.append(key)
            elif (
                key not in removed and _content(_row(app, workspace_id, new), new.scopes) == content
            ):
                del documents[key]  # unchanged: stays as it is
    # Documents of the same key in another workspace or group go as well: a key names one thing
    gone.extend(documents)
    for start in range(0, len(gone), BATCH):
        db.execute(
            delete(SearchDocument).where(
                SearchDocument.app == app, SearchDocument.key.in_(gone[start : start + BATCH])
            )
        )
        if step is not None:
            step()
    _insert(db, app, workspace_id, list(documents.values()), step)


def _stored(
    db: DbSession, app: str, workspace_id: uuid.UUID, groups: Sequence[str]
) -> dict[str, tuple[int, tuple]]:
    """The documents of the groups in the index: their IDs and their content, by their keys."""
    table = SearchDocument.__table__
    columns = [table.c.id, table.c.key, *(table.c[name] for name in _CONTENT)]
    rows: dict[str, Any] = {}
    for start in range(0, len(groups), BATCH):
        for row in db.execute(
            select(*columns).where(
                table.c.app == app,
                table.c.workspace_id == workspace_id,
                table.c.grp.in_(groups[start : start + BATCH]),
            )
        ).mappings():
            rows[row["key"]] = row
    ids = [row["id"] for row in rows.values()]
    scopes: dict[int, list[str]] = {}
    for start in range(0, len(ids), BATCH):
        for document_id, scope in db.execute(
            select(SearchScope.document_id, SearchScope.scope).where(
                SearchScope.document_id.in_(ids[start : start + BATCH])
            )
        ):
            scopes.setdefault(document_id, []).append(scope)
    return {key: (row["id"], _content(row, scopes.get(row["id"], ()))) for key, row in rows.items()}


def _insert(
    db: DbSession,
    app: str,
    workspace_id: uuid.UUID,
    documents: Sequence[Document],
    step: Callable[[], None] | None = None,
) -> None:
    """Insert the documents and their scopes, BATCH documents per statement (a large board gives
    thousands at once)."""
    # On the table, whose columns the rows name (the attribute `group` is the column grp)
    table = SearchDocument.__table__
    statement = insert(table).returning(table.c.id, sort_by_parameter_order=True)
    for start in range(0, len(documents), BATCH):
        batch = documents[start : start + BATCH]
        ids = db.scalars(statement, [_row(app, workspace_id, d) for d in batch]).all()
        scopes = [
            {"document_id": document_id, "scope": scope}
            for document_id, document in zip(ids, batch, strict=True)
            for scope in dict.fromkeys(document.scopes)
        ]
        if scopes:
            db.execute(insert(SearchScope), scopes)
        if step is not None:
            step()


class RebuildStopped(Exception):
    """A rebuild ended early because the application ends (`SearchIndex.close`)."""


def rebuild(
    db: DbSession,
    app: str,
    source: SearchSource,
    workspace_id: uuid.UUID | None = None,
    stop: Callable[[], bool] | None = None,
) -> int:
    """Rebuild the index of the tool `app` in one workspace, or in every workspace (None), from
    `source.documents`, and note the version of the source (only for every workspace). Commits
    after every batch. The documents of a workspace are read before anything is written: reading
    them can take seconds (large boards), and on SQLite a writing transaction holds the database
    for every other writer. `stop` is asked before every document: when it says so, the rebuild ends
    with RebuildStopped, and the version is not noted (the next start rebuilds the tool again).
    Returns the number of documents."""
    from .models import Workspace

    if workspace_id is None:
        workspaces = list(db.scalars(select(Workspace.id).order_by(Workspace.created_at)))
        db.execute(
            delete(SearchDocument).where(
                SearchDocument.app == app, SearchDocument.workspace_id.not_in(workspaces)
            )
            if workspaces
            else delete(SearchDocument).where(SearchDocument.app == app)
        )
        db.commit()
    else:
        workspaces = [workspace_id]
    count = 0
    for ws in workspaces:
        documents: dict[str, Document] = {}
        for document in source.documents(db, ws):
            if stop is not None and stop():
                db.rollback()
                raise RebuildStopped(app)
            if (found := problem(document)) is not None:
                log.warning(
                    "The search source of the tool %s gave a document that is not valid: %s",
                    app,
                    found,
                )
                continue
            documents[document.key] = document
        db.rollback()  # ends the reading, before the first write
        db.execute(
            delete(SearchDocument).where(
                SearchDocument.app == app, SearchDocument.workspace_id == ws
            )
        )
        # A key names one thing: if another workspace holds it, it moved here
        if documents:
            keys = list(documents)
            for start in range(0, len(keys), BATCH):
                db.execute(
                    delete(SearchDocument).where(
                        SearchDocument.app == app,
                        SearchDocument.key.in_(keys[start : start + BATCH]),
                    )
                )
        # A commit after every batch: a workspace with large boards does not hold the database
        _insert(db, app, ws, list(documents.values()), db.commit)
        count += len(documents)
        db.commit()
    if workspace_id is None:
        state = db.get(SearchSourceState, app)
        if state is None:
            db.add(SearchSourceState(app=app, version=source.version, built_at=utcnow()))
        else:
            state.version, state.built_at = source.version, utcnow()
        db.commit()
    return count


def outdated(db: DbSession, sources: Mapping[str, SearchSource]) -> list[str]:
    """The tools whose index was not built with the version their source has now (or not at
    all)."""
    rows = db.execute(select(SearchSourceState.app, SearchSourceState.version)).all()
    built = dict(rows)
    return [app for app, source in sources.items() if built.get(app) != source.version]


def forget_others(db: DbSession, sources: Mapping[str, SearchSource]) -> None:
    """Drop the documents and the state of tools that have no source (any more): a tool that was
    removed, or no longer searchable. Commits; writes nothing when there is nothing to drop (an
    up-to-date database stays untouched, `manypens migrate` does not wait for its lock)."""
    apps = list(sources)
    others = (
        select(SearchDocument.id).where(SearchDocument.app.not_in(apps)).limit(1),
        select(SearchSourceState.app).where(SearchSourceState.app.not_in(apps)).limit(1),
    )
    if all(db.execute(query).first() is None for query in others):
        db.rollback()  # ends the reading
        return
    db.execute(delete(SearchDocument).where(SearchDocument.app.not_in(apps)))
    db.execute(delete(SearchSourceState).where(SearchSourceState.app.not_in(apps)))
    db.commit()


def rebuild_all(
    db: DbSession,
    sources: Mapping[str, SearchSource],
    *,
    only_outdated: bool = False,
    workspace_id: uuid.UUID | None = None,
    say: Callable[[str], None] | None = None,
) -> dict[str, int]:
    """Rebuild the index of every tool with a source (only those that are outdated), in one
    workspace or every workspace. The number of documents per tool rebuilt."""
    forget_others(db, sources)
    apps = outdated(db, sources) if only_outdated else list(sources)
    counts = {}
    for app in apps:
        counts[app] = rebuild(db, app, sources[app], workspace_id)
        if say is not None:
            say(f"Search index of {app} rebuilt: {entries(counts[app])}")
    return counts


def entries(count: int) -> str:
    """The number of entries of an index, for the lines that say what a rebuild did."""
    return "1 entry" if count == 1 else f"{count} entries"


# --- Searching ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Hit:
    app: str
    kind: str
    title: str
    excerpt: str
    context: str
    ref: dict[str, Any]
    path: str

    def as_json(self) -> dict[str, Any]:
        return {
            "app": self.app,
            "kind": self.kind,
            "title": self.title,
            "excerpt": self.excerpt,
            "context": self.context,
            "ref": self.ref,
            "path": self.path,
        }


def _match(db: DbSession, query_words: Sequence[str]):
    """The condition of the full-text index for the words, the rank of a hit (lower is better),
    and what to join, for the database of the session."""
    if db.get_bind().dialect.name == "sqlite":
        fts = sa.table("core_search_index", sa.column("rowid"))
        expression = " ".join(f'"{w}"*' for w in query_words)
        condition = sa.text("core_search_index MATCH :search_match").bindparams(
            search_match=expression
        )
        rank = literal_column("bm25(core_search_index, 10.0, 1.0)")
        return condition, rank, fts
    vector = literal_column(PG_VECTOR)
    tsquery = func.to_tsquery(
        literal_column("'simple'::regconfig"), " & ".join(f"{w}:*" for w in query_words)
    )
    return vector.op("@@")(tsquery), -func.ts_rank(vector, tsquery), None


def search(
    db: DbSession,
    viewer: Viewer,
    query: str,
    sources: Mapping[str, SearchSource],
    *,
    app: str | None = None,
    kind: str | None = None,
    limit: int = LIMIT_DEFAULT,
) -> list[Hit]:
    """The documents of the workspace of the viewer that the viewer may find and whose title or
    text has every word of the query (each beginning a word there), the best first: at most `limit`
    of them, only of the tool `app` and the kind `kind` if given."""
    query_words = words(query)
    limit = max(1, min(limit, LIMIT_MAX))
    if not query_words:
        return []
    allowed = []
    for name, source in sources.items():
        if app is not None and name != app:
            continue
        scopes = source.visible(db, viewer)
        if scopes is None:
            allowed.append(SearchDocument.app == name)
            continue
        scopes = list(scopes)
        if not scopes:
            continue
        allowed.append(
            sa.and_(
                SearchDocument.app == name,
                sa.exists().where(
                    SearchScope.document_id == SearchDocument.id, SearchScope.scope.in_(scopes)
                ),
            )
        )
    if not allowed:
        return []
    condition, rank, fts = _match(db, query_words)
    statement = select(SearchDocument, rank.label("rank"))
    if fts is not None:
        statement = statement.join(fts, fts.c.rowid == SearchDocument.id)
    statement = statement.where(
        condition, SearchDocument.workspace_id == viewer.workspace_id, or_(*allowed)
    )
    if kind is not None:
        statement = statement.where(SearchDocument.kind == kind)
    statement = statement.order_by(
        literal_column("rank"), SearchDocument.updated_at.desc(), SearchDocument.id
    ).limit(limit)
    hits = []
    for document, _ in db.execute(statement):
        hits.append(
            Hit(
                app=document.app,
                kind=document.kind,
                title=document.title,
                excerpt=excerpt(document.text, query_words) if document.text else "",
                context=document.context,
                ref=dict(document.ref or {}),
                path=document.path,
            )
        )
    return hits


# --- The index of an application ------------------------------------------------------------------

_STOP = object()


def _workspace_of(event: Event) -> uuid.UUID | None:
    """The workspace an event happened in, if it names one."""
    data = event.data
    value = data.get("workspace_id")
    if value is None and isinstance(data.get("workspace"), Mapping):
        value = data["workspace"].get("id")
    try:
        return uuid.UUID(str(value)) if value is not None else None
    except ValueError:
        return None


class SearchIndex(EventSink):
    """The search index of an application (app.state.search): a receiver of every event, which
    hands the events of a tool with a source to that source in a thread of its own, and rebuilds
    the index there when asked. `receive` only puts the event into the queue of that thread, so it
    may run within the request that reported the event. The thread runs from `start` to `close`
    (the lifespan of the application)."""

    def __init__(
        self,
        sessionmaker,
        sources: Mapping[str, SearchSource],
        queue_max: int = QUEUE_MAX,
    ) -> None:
        self.sessionmaker = sessionmaker
        self.sources = dict(sources)
        self.queue_max = queue_max
        self._queue: queue.Queue = queue.Queue(maxsize=queue_max)
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        # Set by close(): the thread ends after the item it handles
        self._stopping = threading.Event()
        # Set as soon as close() begins: a rebuild ends early, and the end waits only for events.
        # One per thread, like `_stopping`: a thread that outlives its close() stays stopped.
        self._closing = threading.Event()
        # (tool, workspace) to rebuild once the queue has room: what an event that did not fit, or
        # whose handling failed, may have changed
        self._dirty: set[tuple[str, uuid.UUID | None]] = set()
        self.dropped = 0
        # Between start() and close(): only then a thread handles the queue. Before (an application
        # whose lifespan does not run, such as a test client outside a with block) and after, what
        # comes waits in the queue (or is noted for the repair when it is full).
        self._running = False

    # --- What the application calls ---------------------------------------------------------------

    def start(self) -> None:
        """Begin: rebuild the index of the tools whose source changed (or that have none yet), in
        the background."""
        with self._lock:
            self._running = True
        self._put(("check",))

    def receive(self, event: Event) -> None:
        app = event.name.split(".", 1)[0]
        if app not in self.sources:
            return
        self._put(("event", app, event), dirty=(app, _workspace_of(event)))

    def rebuild(self, app: str | None = None, workspace_id: uuid.UUID | None = None) -> None:
        """Rebuild the index of a tool (every tool with None), in a workspace (every workspace with
        None), in the background."""
        for name in self.sources if app is None else (app,):
            self._put(("rebuild", name, workspace_id), dirty=(name, workspace_id))

    def wait_idle(self, timeout: float) -> bool:
        """Wait up to `timeout` seconds until the index handled everything put into its queue so
        far. Whether it did."""
        deadline = time.monotonic() + timeout
        with self._queue.all_tasks_done:
            while self._queue.unfinished_tasks and (left := deadline - time.monotonic()) > 0:
                self._queue.all_tasks_done.wait(left)
            return not self._queue.unfinished_tasks

    def close(self, timeout: float = DRAIN_S) -> None:
        """At the end of the application: wait up to `timeout` seconds for what waits, then end the
        thread. What is left is rebuilt at the next start only if the version of a source changed:
        `manypens search rebuild` repairs the rest. An event that comes after the end starts no
        thread; it waits for the next start."""
        deadline = time.monotonic() + timeout
        with self._lock:
            self._closing.set()
        # A repair the end stopped stays noted: its workspaces miss changes
        if not self.wait_idle(timeout) or self._dirty:
            log.warning(
                "The search index did not handle every change before the end: run `manypens search "
                "rebuild` if hits are missing"
            )
        with self._lock:
            self._running = False
            thread, self._thread = self._thread, None
            stop_queue, self._queue = self._queue, queue.Queue(maxsize=self.queue_max)
            self._stopping.set()
        if thread is not None:
            # The thread ends after the item it handles; the time left of `timeout` is the most
            # the end of the application waits for it (it is a daemon thread)
            with contextlib.suppress(queue.Full):
                stop_queue.put_nowait(_STOP)
            thread.join(max(0.0, deadline - time.monotonic()))

    def search(self, db: DbSession, viewer: Viewer, query: str, **options: Any) -> list[Hit]:
        return search(db, viewer, query, self.sources, **options)

    # --- The thread -------------------------------------------------------------------------------

    def _put(self, item: tuple, dirty: tuple[str, uuid.UUID | None] | None = None) -> None:
        with self._lock:
            if self._running and self._thread is None:
                self._stopping = threading.Event()
                self._closing = threading.Event()
                self._thread = threading.Thread(
                    target=self._run,
                    args=(self._queue, self._stopping, self._closing),
                    name="search",
                    daemon=True,
                )
                self._thread.start()
            try:
                self._queue.put_nowait(item)
                return
            except queue.Full:
                self.dropped += 1
                if dirty is not None:
                    self._dirty.add(dirty)
                first = self.dropped == 1
        if first:
            log.warning(
                "The search index does not keep up with the changes (%d wait): it rebuilds what "
                "they changed afterward",
                self.queue_max,
            )

    def _run(self, items: queue.Queue, stopping: threading.Event, closing: threading.Event) -> None:
        while True:
            item = items.get()
            try:
                if item is _STOP or stopping.is_set():
                    return
                self._handle(item, closing.is_set)
                if items.empty():
                    self._repair(closing.is_set)
            except RebuildStopped as stopped:
                log.info("The rebuild of the search index of %s ended with the app", stopped)
            except Exception:
                log.exception("The search index failed on %s", item[0])
            finally:
                items.task_done()

    def _handle(self, item: tuple, stop: Callable[[], bool]) -> None:
        if item[0] == "check":
            with self.sessionmaker() as db:
                forget_others(db, self.sources)
                for app in outdated(db, self.sources):
                    started = time.monotonic()
                    count = rebuild(db, app, self.sources[app], stop=stop)
                    log.info(
                        "Search index of %s rebuilt: %s in %.1f s",
                        app,
                        entries(count),
                        time.monotonic() - started,
                    )
            return
        if item[0] == "rebuild":
            _, app, workspace_id = item
            try:
                with self.sessionmaker() as db:
                    rebuild(db, app, self.sources[app], workspace_id, stop=stop)
            except RebuildStopped:
                with self._lock:
                    self._dirty.add((app, workspace_id))
                raise
            return
        _, app, event = item
        try:
            with self.sessionmaker() as db:
                changes = self.sources[app].changed(db, event)
                if changes is not None:
                    store(db, app, changes, step=db.commit)
                    db.commit()
        except Exception:
            log.exception(
                "The search source of the tool %s failed on the event %s; the index of its "
                "workspace is rebuilt",
                app,
                event.name,
            )
            with self._lock:
                self._dirty.add((app, _workspace_of(event)))

    def _repair(self, stop: Callable[[], bool]) -> None:
        """Rebuild what events that did not fit into the queue or failed may have changed. What
        the end of the application stops stays noted (close() warns about it)."""
        with self._lock:
            dirty, self._dirty = self._dirty, set()
        waiting = sorted(dirty, key=str)
        for number, (app, workspace_id) in enumerate(waiting):
            try:
                with self.sessionmaker() as db:
                    rebuild(db, app, self.sources[app], workspace_id, stop=stop)
            except RebuildStopped:
                with self._lock:
                    self._dirty.update(waiting[number:])
                return
            except Exception:
                log.exception("The search index of the tool %s could not be rebuilt", app)


def sources_of(tools: Iterable[Any]) -> dict[str, SearchSource]:
    """The search sources of the tools, by the name of their tool."""
    return {tool.name: tool.search for tool in tools if getattr(tool, "search", None) is not None}
