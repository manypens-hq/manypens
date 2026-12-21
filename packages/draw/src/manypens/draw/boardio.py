"""Import and export in the board format manypens-board/v3 and its earlier versions v2 and v1.

v2 adds the text color of labels (label.color) to v1, v3 the tabs of a board (tabs, and the tab of
each element). An export is a v1 file as long as the board has one tab and no label has a color of
its own, so that older versions of ManyPens can import it; a board with one tab and a label color is
a v2 file, a board with several tabs a v3 file. An import reads all three, each against the schema
of its version. A file with one tab goes into one tab of the board (into a new board: its only tab);
the tabs of a file with several become tabs of their own: of a new board with the order and names
of the file, of an existing board after its tabs.

Export: elements from the Yjs document of the board, cleaned the way the editor reads them, each one
validated against the schema; images are embedded. Import: the whole file is validated against the
schema, plus unique ids, every imageId present in `images`, and every image passed through the image
validation. Only then is anything written, in one transaction: new ids, groups and bindings
rewritten, images with a new imageId (SHA-256 of the re-encoded content). An error names the
position as a JSON path; the board then stays unchanged.

Large imports: at most IMPORT_SLOTS imports run at a time in the process (a further one is refused
at once with 503, code import_busy; guests of the demo workspace have IMPORT_SLOTS of their own,
GUEST_SLOTS), and the slot is taken before the body is read, so that the
bodies in memory are limited as well. The body is refused at the limit of the quota
draw.import_bytes: at once if Content-Length announces more, otherwise as soon as more arrives; the
same while it arrives for the document without the data of its embedded images (the quota
draw.import_document_bytes); a body that stalls is ended after BODY_IDLE_S (BODY_TOTAL_S in all).
Once parsed, the number of elements is compared with the board. Parsing, the check (exactly once per
import), the images, and building the new elements in a copy of the board run in the thread pool,
the elements reach the room in parts (Hub.add). The export reads and checks a copy of the board in a
worker process of the MCP tools (manypens.draw.mcp_jobs), at most EXPORT_SLOTS at a time
(export_busy): the event loop stays free for the realtime channel of every board.
"""

import asyncio
import base64
import binascii
import contextlib
import hashlib
import json
import logging
import math
import re
import threading
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import cache
from typing import Any

import jsonschema
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pycrdt import Doc, Map
from sqlalchemy import insert, select
from sqlalchemy.orm import Session as DbSession
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from manypens.core import bodylimit, security
from manypens.core.auth import CurrentSession, Db, error, require_csrf
from manypens.core.config import Settings
from manypens.core.demo import guest_limit
from manypens.core.models import Account, utcnow
from manypens.core.permissions import Action, Forbidden, NotFound, check_workspace
from manypens.core.quotas import Limit, exceeded
from manypens.core.workspaces import NAME_MAX, Me, checked_name, workspace_role

from . import folders, images, mcp_jobs, tabs
from .boards import (
    TooManyBoards,
    board_created,
    board_for,
    board_json,
    boards_limit,
    check_board,
    check_room,
    make_room,
    too_many_boards,
)
from .limits import (
    finite_number,
    limits,
    non_finite,
    schema,
    schema_v1,
    schema_v2,
    style_values,
    violations,
)
from .models import Board, BoardImage, Image
from .readlinks import board_for_viewing

log = logging.getLogger("manypens")

router = APIRouter(prefix="/api")

FORMAT = "manypens-board/v3"
FORMAT_V2 = "manypens-board/v2"
FORMAT_V1 = "manypens-board/v1"
# The defaults of the settings import_max_bytes (the whole file, its embedded images included) and
# import_document_max_bytes (the file without the data of its images), the built-in values of the
# quotas
MAX_IMPORT_BYTES = Settings.model_fields["import_max_bytes"].default
MAX_DOCUMENT_BYTES = Settings.model_fields["import_document_max_bytes"].default
IMPORT_QUOTA = "draw.import_bytes"
DOCUMENT_QUOTA = "draw.import_document_bytes"
STYLE_KEYS = ("strokeColor", "fill", "strokeWidth", "strokeStyle", "opacity")
DEFAULT_STYLE = {
    "strokeColor": "#1e1e1e",
    "fill": {"color": None, "pattern": "hachure"},
    "strokeWidth": 2,
    "strokeStyle": "solid",
    "opacity": 1,
}
TWO_PI = 2 * math.pi


@cache
def validator() -> jsonschema.Draft202012Validator:
    return jsonschema.Draft202012Validator(schema())


@cache
def validator_v2() -> jsonschema.Draft202012Validator:
    return jsonschema.Draft202012Validator(schema_v2())


@cache
def validator_v1() -> jsonschema.Draft202012Validator:
    return jsonschema.Draft202012Validator(schema_v1())


def file_format(elements: list[dict]) -> str:
    """The version a file of these elements is written in: v3 if they name their tabs (a board with
    several tabs, see document), otherwise v1 unless a label has a text color of its own."""
    if any("tab" in el for el in elements):
        return FORMAT
    colored = any(isinstance(el.get("label"), dict) and "color" in el["label"] for el in elements)
    return FORMAT_V2 if colored else FORMAT_V1


def document(name: str, board_tabs: list[tabs.Tab], elements: list[dict]) -> dict:
    """The file of a board with these tabs and elements (clean_board: each element names its tab).
    A board with one tab is written without tabs, as v1 or v2; one with several as v3 with the list
    of its tabs."""
    if len(board_tabs) == 1:
        plain = [{k: v for k, v in el.items() if k != "tab"} for el in elements]
        return {"format": file_format(plain), "name": name, "elements": plain}
    return {
        "format": FORMAT,
        "name": name,
        "tabs": [t.json() for t in board_tabs],
        "elements": elements,
    }


def on_tab(elements: list[dict], tab_id: str) -> list[dict]:
    """The elements of clean_board on the tab `tab_id`, without the field tab: the content of one
    tab, as the file of a board with only this tab would hold it."""
    return [{k: v for k, v in el.items() if k != "tab"} for el in elements if el["tab"] == tab_id]


@cache
def element_validator() -> jsonschema.Draft202012Validator:
    """The schema of one element, as written; its errors name the rules of the format (see
    element_valid for the plain yes or no)."""
    s = schema()
    return jsonschema.Draft202012Validator({"$defs": s["$defs"], "$ref": "#/$defs/element"})


def _inlined(node: Any, defs: dict, within: tuple[str, ...] = ()) -> Any:
    """`node` with every reference to a definition replaced by the definition itself; a definition
    that refers to itself (directly or through others) keeps its reference there."""
    if isinstance(node, list):
        return [_inlined(item, defs, within) for item in node]
    if not isinstance(node, dict):
        return node
    ref = node.get("$ref")
    if isinstance(ref, str) and len(node) == 1 and ref.startswith("#/$defs/"):
        name = ref.removeprefix("#/$defs/")
        if name in defs and name not in within:
            return _inlined(defs[name], defs, (*within, name))
    return {key: _inlined(value, defs, within) for key, value in node.items()}


@cache
def _element_check() -> jsonschema.Draft202012Validator:
    """The same rules as element_validator with the references written out in place. Looking up a
    reference is the larger part of checking a plain element; without it an element is checked in
    about half the time."""
    defs = schema()["$defs"]
    return jsonschema.Draft202012Validator({"$defs": defs, **_inlined(defs["element"], defs)})


@dataclass(frozen=True)
class _PointRule:
    """What the schema asks of the points of one type of element: their number, the values of a
    point, and the range of a coordinate and of the pressure."""

    fewest: int
    most: int
    values: int
    coordinate: tuple[float, float]
    pressure: tuple[float, float]


@cache
def _point_rules() -> dict[str, _PointRule]:
    defs = schema()["$defs"]
    coordinate = (defs["coordinate"]["minimum"], defs["coordinate"]["maximum"])
    rules = {}
    for kind in ("line", "arrow", "freehand"):
        points = defs[kind]["properties"]["points"]
        point = defs[points["items"]["$ref"].removeprefix("#/$defs/")]
        values = len(point["prefixItems"])
        pressure = point["prefixItems"][2] if values > 2 else {"minimum": 0, "maximum": 0}
        rules[kind] = _PointRule(
            points["minItems"],
            points["maxItems"],
            values,
            coordinate,
            (pressure["minimum"], pressure["maximum"]),
        )
    return rules


_NUMBER = (int, float)  # what the schema counts as a number (bool is not one)


def _valid_points(el: dict) -> bool:
    """Whether the points of a line, an arrow, or a freehand stroke follow the schema, checked
    directly. False also where it cannot tell (any other element, a value of an unusual type); then
    the schema decides."""
    kind = el.get("type")
    rule = (
        _point_rules().get(kind) if isinstance(kind, str) else None
    )  # a stored type may be any value
    points = el.get("points")
    if rule is None or not isinstance(points, list) or not rule.fewest <= len(points) <= rule.most:
        return False
    low, high = rule.coordinate
    least, most = rule.pressure
    for point in points:
        if type(point) is not list or len(point) != rule.values:
            return False
        x, y = point[0], point[1]
        if (
            type(x) not in _NUMBER
            or type(y) not in _NUMBER
            or not (low <= x <= high and low <= y <= high)
        ):
            return False
        if rule.values > 2 and (type(point[2]) not in _NUMBER or not least <= point[2] <= most):
            return False
    return True


def element_valid(el: dict) -> bool:
    """Whether `el` follows the schema of an element; the same answer as element_validator, in a
    fraction of the time for long lists of points. Points that follow the schema (checked directly,
    a few microseconds each) are passed to the schema with only the first two of them, so that the
    schema still checks the rest of the element and the points its type may have. Checked one by one
    through the schema, a freehand stroke with 20,000 points takes seconds."""
    if _valid_points(el) and len(el["points"]) > 2:
        el = {**el, "points": el["points"][:2]}
    return _element_check().is_valid(el)


# --- Errors with a position -----------------------------------------------------------------------


MAX_DEPTH = (
    16  # deepest position in the format: $.elements[i].points[j][k] (level 5); more is never valid
)


def json_path(parts) -> str:
    """JSON path for the message. Keys with characters other than letters, digits, _ and - are put
    in brackets so that the position stays unambiguous (for example an unexpected image key)."""
    out = "$"
    for p in parts:
        if isinstance(p, int):
            out += f"[{p}]"
        elif re.fullmatch(r"[A-Za-z0-9_-]+", str(p)):
            out += f".{p}"
        else:
            out += f"[{json.dumps(str(p), ensure_ascii=False)}]"
    return out


def too_deep(value, limit: int = MAX_DEPTH) -> list | None:
    """Path to the first position that is nested deeper than limit (without recursion, so that a
    deeply nested file cannot exhaust the stack)."""
    stack = [(value, [])]
    while stack:
        v, path = stack.pop()
        if len(path) > limit:
            return path
        if isinstance(v, dict):
            stack.extend((c, [*path, k]) for k, c in v.items())
        elif isinstance(v, list):
            stack.extend((c, [*path, i]) for i, c in enumerate(v))
    return None


def import_error(path: str, kind: str, field: str = "", limit: int | None = None) -> HTTPException:
    """422 with the position and the kind of the error; the web client translates `kind` (the
    messages of the schema validator are not passed on)."""
    detail = {"code": "import_invalid", "path": path, "kind": kind, "field": field}
    if limit is not None:
        detail["limit"] = limit
    return HTTPException(status_code=422, detail=detail)


def _limit_of(el: dict, path: tuple) -> int | None:
    """Maximum for a limit on a count or a length (for the message)."""
    lim = limits()
    match path:
        case ("groupIds",):
            return lim.group_depth
        case ("points",):
            return lim.points.get(el.get("type"))
        case ("text",):
            return lim.text_length
        case ("label", "text"):
            return lim.label_length
    return None


def deepest_error(error: jsonschema.ValidationError) -> jsonschema.ValidationError:
    """For oneOf/anyOf (element types) take the error of the matching branch, not "matches no
    type"."""
    while error.context:
        same_type = [
            e
            for e in error.context
            if not (e.validator in ("const", "enum") and list(e.relative_path) == ["type"])
        ]
        error = max(same_type or error.context, key=lambda e: len(e.absolute_path))
    return error


def schema_error(error: jsonschema.ValidationError) -> HTTPException:
    error = deepest_error(error)
    parts = list(error.absolute_path)
    field = ""
    if error.validator == "required":
        kind = "missing_field"
        field = error.message.split("'")[1] if "'" in error.message else ""
        parts = [*parts, field] if field else parts
    elif error.validator in ("additionalProperties", "unevaluatedProperties"):
        kind = "unknown_field"
        extra = re.findall(r"'([^']*)'", error.message)
        field = extra[0] if extra else ""
        parts = [*parts, field] if field else parts
    elif parts == ["format"]:
        kind = "format_version"
    elif error.validator == "type":
        kind = "wrong_type"
    else:
        kind = "invalid_value"
    return import_error(json_path(parts), kind, field)


# --- Export ---------------------------------------------------------------------------------------


def _color(value) -> str | None:
    """A color of the format, in lower case (#ABCDEF is the color #abcdef); None for anything
    else."""
    if not isinstance(value, str):
        return None
    color = value.lower()
    return color if style_values().color.fullmatch(color) else None


def _style(raw) -> dict:
    """Like cleanStyle in the editor: every value the schema allows is kept, any other falls back to
    the default."""
    allowed = style_values()
    v = raw if isinstance(raw, dict) else {}
    fill = v.get("fill") if isinstance(v.get("fill"), dict) else {}
    default = DEFAULT_STYLE

    def one_of(value, values: tuple, fallback):
        return value if value in values else fallback

    opacity = v.get("opacity")
    return {
        "strokeColor": _color(v.get("strokeColor")) or default["strokeColor"],
        "fill": {
            "color": _color(fill.get("color")),
            "pattern": one_of(
                fill.get("pattern"), allowed.fill_patterns, default["fill"]["pattern"]
            ),
        },
        "strokeWidth": one_of(v.get("strokeWidth"), allowed.stroke_widths, default["strokeWidth"]),
        "strokeStyle": one_of(v.get("strokeStyle"), allowed.stroke_styles, default["strokeStyle"]),
        "opacity": opacity
        if finite_number(opacity) and limits().opacity.ok(opacity)
        else default["opacity"],
    }


def _int_if_whole(v):
    return int(v) if isinstance(v, float) and v.is_integer() else v


# The fields an exported element starts with; the others follow in the order of their names
LEADING_FIELDS = ("id", "type")


def _in_order(value: Any) -> Any:
    """`value` with the keys of every object in it in the order of their names. The board keeps the
    fields of an element in no fixed order (it may differ after a restart), and an export of an
    unchanged board stays the same."""
    if isinstance(value, dict):
        return {key: _in_order(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [_in_order(item) for item in value]
    return value


def clean_element(raw: dict, element_id: str) -> dict:
    """An element as the export writes it: with its ID, the complete style, whole numbers as
    integers, and its fields in a fixed order (id and type first, then the others by name). Whether
    it is valid is checked afterwards."""
    el = _cleaned(raw, element_id)
    ordered = _in_order(el)
    return {**{key: ordered[key] for key in LEADING_FIELDS if key in ordered}, **ordered}


def _cleaned(raw: dict, element_id: str) -> dict:
    el = {k: v for k, v in raw.items() if k != "style"}
    el["id"] = element_id
    el["style"] = _style(raw.get("style"))
    el.setdefault("groupIds", [])
    angle = el.get("angle", 0)
    el["angle"] = angle % TWO_PI if finite_number(angle) else 0
    for key in ("seed", "z", "fontSize"):
        if key in el:
            el[key] = _int_if_whole(el[key])
    if isinstance(el.get("label"), dict) and "fontSize" in el["label"]:
        el["label"] = {**el["label"], "fontSize": _int_if_whole(el["label"]["fontSize"])}
    return el


def export_elements(doc: Doc) -> tuple[list[dict], int]:
    """Valid elements of the document sorted by layer, and the number of skipped ones. Whatever
    violates the schema (stored before the limits existed, or written by another client) is left out
    of the export; the web client reports the number."""
    return clean_raw(raw_elements(doc))


def raw_elements(doc: Doc) -> dict:
    """The elements of the document as Python values, unchecked (fast; they are checked outside the
    event loop)."""
    return doc.get("elements", type=Map).to_py() if "elements" in doc else {}


def clean_board(raw_tab_map: dict, raw_map: dict) -> tuple[list[tabs.Tab], list[dict], int]:
    """The tabs of a board and its valid elements, each with the tab it is on in its field tab (an
    element of a tab that does not exist is on the first tab, manypens.draw.tabs), from the raw
    values of tabs.raw_tabs and raw_elements; and the number of elements left out."""
    board_tabs = tabs.from_raw(raw_tab_map)
    ids = {t.id for t in board_tabs}
    first = board_tabs[0].id
    placed = {
        eid: {**raw, "tab": tabs.tab_of(raw, ids, first)} if isinstance(raw, dict) else raw
        for eid, raw in raw_map.items()
    }
    elements, skipped = clean_raw(placed)
    return board_tabs, elements, skipped


def clean_raw(raw_map: dict) -> tuple[list[dict], int]:
    """Like export_elements, from the raw values of raw_elements."""
    out = []
    skipped = 0
    for element_id, raw in raw_map.items():
        if not isinstance(raw, dict):
            skipped += 1
            continue
        el = clean_element(raw, element_id)
        # violations() also refuses non-finite numbers, which the schema validator would accept as
        # numbers
        if not violations(el) and element_valid(el):
            out.append(el)
        else:
            skipped += 1
            log.info("Export: invalid element skipped")
    ids = {el["id"] for el in out}
    for el in out:  # bindings to elements that do not exist (anymore) are null
        for key in ("startBinding", "endBinding"):
            if isinstance(el.get(key), dict) and el[key].get("elementId") not in ids:
                el[key] = None
    return sorted(out, key=lambda el: (el["z"], el["id"])), skipped


def export_document(
    request: Request, db: Db, board: Board, board_tabs: list[tabs.Tab], elements: list[dict]
) -> tuple[dict, int]:
    """The file (document) and the number of image elements left out because their image is missing
    or too large."""
    wanted = {el["imageId"] for el in elements if el["type"] == "image"}
    embedded = {}
    if wanted:
        rows = db.scalars(
            select(Image)
            .join(BoardImage, BoardImage.image_id == Image.id)
            .where(BoardImage.board_id == board.id, Image.id.in_(wanted))
        ).all()
        lim = limits()
        for image in rows:
            if max(image.width, image.height) > lim.image_side:
                continue
            content = images.store(request).load(images.file_name(image.id, image.mime_type))
            if content is not None:
                data = base64.b64encode(content).decode("ascii")
                if len(data) > lim.image_base64_length:
                    continue
                embedded[image.id] = {
                    "mimeType": image.mime_type,
                    "width": image.width,
                    "height": image.height,
                    "data": data,
                }
    # Nobody can see an image element without an image in the board; without an embedded image the
    # file would be invalid
    kept = [el for el in elements if el["type"] != "image" or el["imageId"] in embedded]
    doc = document(board.name, board_tabs, kept)
    if embedded:
        doc["images"] = embedded
    return doc, len(elements) - len(kept)


SKIPPED_HEADER = "X-Manypens-Skipped"
# The name of a board imported from a file whose name is made only of controls of the text direction
# (see import_new_board)
IMPORTED_NAME = "Imported board"


@router.get("/boards/{board_id}/export")
async def export_board(
    board_id: uuid.UUID, request: Request, db: Db, sess: CurrentSession
) -> JSONResponse:
    """The file; if elements are left out, their number is in the X-Manypens-Skipped header (the web
    client reports it). Everyone who can view the board may export it, including guests with a read
    link."""
    # In the event loop only the state of the board is taken (Hub.snapshot: of a board nobody has
    # open, the stored updates as they are, without loading it). Building the document from it and
    # reading and checking every element happen in a worker process (manypens.draw.mcp_jobs): pycrdt
    # holds the GIL while it applies the state (about 0.7 s for 50,000 elements, in one call), which
    # would stop the event loop from any thread of this process. The database, the image files, and
    # the JSON in the thread pool. At most EXPORT_SLOTS exports at a time (503, export_busy).
    board = await run_in_threadpool(board_for_viewing, request, db, sess, board_id)
    if not EXPORTS.take():
        raise export_busy()

    async def build() -> JSONResponse:
        state = await request.app.state.hub.snapshot(board_id)
        try:
            board_tabs, elements, skipped = await mcp_jobs.run(mcp_jobs.export_job, state)
        except mcp_jobs.TimedOut:
            raise HTTPException(status_code=503, detail={"code": "export_timeout"}) from None

        def respond() -> JSONResponse:
            doc, missing_images = export_document(request, db, board, board_tabs, elements)
            return JSONResponse(doc, headers={SKIPPED_HEADER: str(skipped + missing_images)})

        return await run_in_threadpool(respond)

    return await _to_the_end(EXPORTS, build())


# --- Import ---------------------------------------------------------------------------------------


def import_limits(request: Request, workspace_id: uuid.UUID, me: Account) -> tuple[Limit, Limit]:
    """The quotas draw.import_bytes and draw.import_document_bytes for the workspace and the
    account, the settings import_max_bytes and import_document_max_bytes built in (thread pool); for
    a guest of the demo workspace at most the size of its uploads (manypens.core.demo)."""
    settings = request.app.state.settings
    quotas = request.app.state.quotas
    return (
        guest_limit(
            me,
            quotas.limit(
                IMPORT_QUOTA, settings.import_max_bytes, workspace_id=workspace_id, account_id=me.id
            ),
        ),
        guest_limit(
            me,
            quotas.limit(
                DOCUMENT_QUOTA,
                settings.import_document_max_bytes,
                workspace_id=workspace_id,
                account_id=me.id,
            ),
        ),
    )


# Imports at a time in the process. Peak memory of one import (resident, measured): about 0.3 GB for
# 92 MB of embedded images, 1 to 1.5 GB for 50,000 elements (21 MB, the board included); the largest
# document part (import_document_max_bytes) is the worst case. One at a time keeps it the worst case
# of the process.
IMPORT_SLOTS = 1
BUSY_RETRY_AFTER_S = 10


class Slots:
    """Imports or exports running in the process, at most size() at a time. `take` does not wait:
    without a free slot the request is refused, so that waiting requests hold neither memory nor a
    thread."""

    def __init__(self, size: Callable[[], int]) -> None:
        self._lock = threading.Lock()  # the test client runs every app in a thread of its own
        self.size = size
        self.busy = 0

    def take(self) -> bool:
        with self._lock:
            if self.busy >= self.size():
                return False
            self.busy += 1
            return True

    def give_back(self) -> None:
        with self._lock:
            self.busy -= 1


SLOTS = Slots(lambda: IMPORT_SLOTS)
# The imports of guests of the demo workspace take slots of their own (as many as the others): a
# visitor without an account who keeps a slot busy holds up only other guests, not the imports of
# the members of the instance. A guest's body is at most demo.GUEST_UPLOAD_MAX, so these add little
# to the peak memory of the process.
GUEST_SLOTS = Slots(lambda: IMPORT_SLOTS)
# Exports at a time in the process. Everyone who may view a board may export it, guests with a read
# link included; an export takes a worker process of the MCP tools while it checks the board (shared
# with the reads of agents), then a thread of the shared thread pool (40, for every synchronous
# route and the realtime channel) while it builds the file, and about 0.4 GB for 50,000 elements.
# Two keep that to 0.8 GB; an ordinary board is exported in well under a second, so two at a time
# are rarely both taken.
EXPORT_SLOTS = 2
EXPORTS = Slots(lambda: EXPORT_SLOTS)


async def _to_the_end(slots: Slots, work: Awaitable, commitment: "Commitment | None" = None) -> Any:
    """Await `work` (a slot of `slots` already taken) as a task of its own: it runs to its end even
    if the request is cancelled (its threads cannot be stopped anyway), and the slot is given back
    only then, also after an error.

    The work of an import has a `commitment`. If its request is cancelled before the import is being
    stored, the import is given up (Commitment.abandon): the request ends cancelled (503 when the
    server stops), and the import stores nothing. If it is being stored already, the request waits
    for that and answers with its result."""
    task = asyncio.ensure_future(work)
    _working.add(task)

    def done(t: asyncio.Task) -> None:
        _working.discard(t)
        slots.give_back()
        if not t.cancelled():
            # retrieved: a cancelled request does not leave "exception was never retrieved"
            t.exception()

    task.add_done_callback(done)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        if commitment is None or commitment.abandon():
            raise
    stored = asyncio.ensure_future(commitment.stored.wait())
    try:
        await asyncio.wait({task, stored}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        stored.cancel()
    if task.done():
        return task.result()  # its result, or the error that kept it from being stored
    return commitment.answer()


class Abandoned(Exception):
    """The request of an import ended before the import was being stored: it stores nothing."""


class Commitment:
    """Whether an import may still be stored once its request has ended.

    When the server stops, it cancels the requests that still run after the time it gives them
    (manypens.cli), and such a request answers 503 (manypens.core.shutdown). The work of an import
    runs on in the thread pool. If it were stored after that 503, a client that tries again would
    get every element twice. So the work and the request decide under one lock which of them comes
    first: the transaction that stores the import calls `enter` after its last check and the files
    of its images, right before its commit, and fails with Abandoned if the request has given the
    import up; the cancelled request calls `abandon`, which gives the import up unless it is being
    stored. Then the request waits for the commit (`stored`) and answers with the result of the
    import (`answer`). Only the commit lies between `enter` and that answer, so it comes within the
    time the server gives cancelled requests to answer (manypens.core.shutdown.ANSWER_CANCELLED_S)
    unless the database takes longer to commit; then the connection ends without an answer."""

    def __init__(self, answer: Callable[[dict[str, str]], dict]) -> None:
        self._lock = threading.Lock()
        self._state = "open"  # then "storing" or "abandoned"
        self._loop = asyncio.get_running_loop()
        self._answer = answer
        self.ids: dict[str, str] = {}  # the new ids of the elements, once they are known
        self.stored = asyncio.Event()

    def enter(self) -> None:
        """Thread pool, in the transaction that stores the import, right before its commit."""
        with self._lock:
            if self._state == "abandoned":
                raise Abandoned
            self._state = "storing"

    def committed(self) -> None:
        """Thread pool, right after the commit."""
        with contextlib.suppress(RuntimeError):  # the event loop has ended: nobody waits any more
            self._loop.call_soon_threadsafe(self.stored.set)

    def abandon(self) -> bool:
        """The request ended: give the import up, unless it is being stored. Whether it was given
        up."""
        with self._lock:
            if self._state == "open":
                self._state = "abandoned"
                return True
            return False

    def answer(self) -> dict:
        return self._answer(self.ids)


def export_busy() -> HTTPException:
    return HTTPException(
        status_code=503,
        detail={"code": "export_busy"},
        headers={"Retry-After": str(BUSY_RETRY_AFTER_S)},
    )


def import_busy() -> HTTPException:
    return HTTPException(
        status_code=503,
        detail={"code": "import_busy"},
        headers={"Retry-After": str(BUSY_RETRY_AFTER_S)},
    )


# Reading the body: a pause of more than BODY_IDLE_S between two blocks, or more than BODY_TOTAL_S
# for the whole body, ends the import (400, import_timeout) and frees the slot. A client that sends
# its file does not pause for 30 s; 300 s take 100 MB at 2.7 Mbit/s. Behind a proxy that buffers the
# body (the nginx example) both are never reached.
BODY_IDLE_S = 30.0
BODY_TOTAL_S = 300.0


def import_timeout() -> HTTPException:
    """400, not 408: Chromium sends a request again by itself when it gets 408 on a connection it
    has used before (it takes 408 for a server that closed an idle connection), so one import would
    take the slot up to three times."""
    return HTTPException(
        status_code=400, detail={"code": "import_timeout"}, headers={"Connection": "close"}
    )


async def _read_body(request: Request, limit: Limit, document: Limit) -> bytearray:
    """The body, at most limit.value bytes and at most document.value bytes outside the data of
    embedded images: refused at once if Content-Length announces more than the whole file may have,
    otherwise as soon as more arrives (also without Content-Length, chunked); within BODY_IDLE_S per
    block and BODY_TOTAL_S in all. Nothing is parsed before the whole body is in and within both
    limits."""
    bodylimit.allow(request, None)  # counted here, with the answers of the import
    too_large = exceeded(422, import_error("$", "too_large", limit=limit.value).detail, limit)
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit.value:
        raise too_large
    body = bytearray()
    counter = DocumentCounter()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + BODY_TOTAL_S
    stream = request.stream().__aiter__()
    while True:
        try:
            async with asyncio.timeout(min(BODY_IDLE_S, max(0.0, deadline - loop.time()))):
                chunk = await anext(stream)
        except StopAsyncIteration:
            return body
        except TimeoutError:
            raise import_timeout() from None
        if len(body) + len(chunk) > limit.value:
            raise too_large
        body += chunk
        if counter.feed(body) > document.value:
            raise exceeded(
                422, import_error("$", "document_too_large", limit=document.value).detail, document
            )


class DocumentCounter:
    """Counts the bytes of a body outside the data of its embedded images while it arrives, without
    parsing it.

    Image data is a JSON string of base64 text after a key named data: "data": "<base64>". Inside a
    JSON string every quote is escaped, so the key is found only where it is a key (one in an
    element is refused by the schema anyway); the string counts as image data if it holds base64
    text only and ends with its quote, as far as it has arrived. Base64 text needs no more memory
    than its size, so nothing that costs memory is left out. The body is scanned once (a key cut off
    at the end of a block is looked at again with the next one)."""

    KEY = re.compile(rb'"data"\s*:\s*"')
    # Base64 text ends at the first other character; "\/" is a slash as well (JSON may escape it),
    # any other escape ends it. A backslash at the very end of what has arrived waits for the next
    # block.
    NOT_BASE64 = re.compile(rb"[^A-Za-z0-9+/=\\]|\\(?!/)")
    # bytes at the end of a block in which a key may be cut off (more blanks than that: counted as
    # document)
    TAIL = 64

    def __init__(self) -> None:
        self.pos = 0  # scanned up to here
        self.image = 0  # bytes of image data so far (the open string included)
        self.open_at: int | None = (
            None  # start of the string being read, while it may be image data
        )

    def feed(self, body: bytes | bytearray) -> int:
        """The bytes of `body` (all that has arrived so far) outside the data of embedded images."""
        while True:
            if self.open_at is not None:
                end = self.NOT_BASE64.search(body, self.pos)
                if end is None:
                    self.image += len(body) - self.pos
                    self.pos = len(body)
                    break
                self.image += end.start() - self.pos
                if end.start() == len(body) - 1 and body[-1] == ord(
                    "\\"
                ):  # "\/" or not: the next block says
                    self.pos = end.start()
                    break
                if body[end.start()] != ord('"'):  # not base64 text alone: it counts as document
                    self.image -= end.start() - self.open_at
                self.pos, self.open_at = end.start(), None
                continue
            key = self.KEY.search(body, self.pos)
            if key is None:
                self.pos = max(self.pos, len(body) - self.TAIL)
                break
            self.pos = self.open_at = key.end()
        return len(body) - self.image


def document_bytes(body: bytes | bytearray) -> int:
    """Size of a whole body without the data of its embedded images."""
    return DocumentCounter().feed(body)


# The document part without the image data decides the memory and the time of an import: in memory
# about 40 to 50 times its size for elements and points, 3 times for image data. 50,000 elements of
# an ordinary board take about 21 MB.


def parse_document(body: bytearray) -> dict:
    """The JSON of the file (thread pool). The body is emptied once it is decoded: the bytes and the
    text are never in memory at the same time as the parsed document."""

    def no_constant(name: str):
        raise ValueError(name)  # NaN and Infinity are not JSON (RFC 8259) and not a valid number

    try:
        text = body.decode(
            json.detect_encoding(body), "surrogatepass"
        )  # what json.loads does with bytes
        body.clear()
        doc = json.loads(text, parse_constant=no_constant)
    except (ValueError, UnicodeDecodeError):
        raise import_error("$", "not_json") from None
    except RecursionError:  # nested deeper than the parser can follow
        raise import_error("$", "too_deep", limit=MAX_DEPTH) from None
    return doc


async def parse_and_check(
    request: Request, body: bytearray, board_id: uuid.UUID | None
) -> tuple[dict, list]:
    """Parse and check the file, the one check of an import, both in the thread pool. In between, as
    soon as the number of elements is known: does it still fit into the board (board_id; None: a new
    board)?"""
    doc = await run_in_threadpool(parse_document, body)
    elements = doc.get("elements") if isinstance(doc, dict) else None
    if board_id is not None and isinstance(elements, list):
        await _fits(request, board_id, len(elements))
    return doc, await run_in_threadpool(check_document, doc)


async def _fits(request: Request, board_id: uuid.UUID, added: int) -> None:
    if await request.app.state.hub.read(board_id, _count) + added > limits().elements:
        raise import_error("$.elements", "too_many_elements", limit=limits().elements)


async def _in_slot(
    request: Request,
    limits_: tuple[Limit, Limit],
    work: Callable[[bytearray], Awaitable[dict]],
    commitment: Commitment,
    me: Account,
    status: int = 200,
) -> JSONResponse:
    """Run an import in a slot: read the body, then `work(body)`. The work runs as a task of its own
    to its end even if the request is cancelled (its threads cannot be stopped anyway), and the slot
    stays taken until then; it is stored only if the request has not ended before (`commitment`, see
    _to_the_end). The answer is rendered in the thread pool: it names every new id (50,000 at
    most). A guest (`me`) takes a slot of GUEST_SLOTS."""
    slots = GUEST_SLOTS if me.guest else SLOTS
    if not slots.take():
        raise import_busy()
    try:
        body = await _read_body(request, *limits_)
    except (
        ClientDisconnect
    ):  # gone before the file was complete: nobody reads the answer, no traceback in the log
        slots.give_back()
        raise import_error("$", "not_json") from None
    except BaseException:
        slots.give_back()
        raise
    return await run_in_threadpool(
        JSONResponse, await _to_the_end(slots, work(body), commitment), status_code=status
    )


_working: set[asyncio.Task] = (
    set()
)  # references, so that running imports and exports are not garbage collected


def check_document(doc) -> list[tuple[str, bytes]]:
    """Checks everything before anything is written. Result: embedded images as (old imageId,
    bytes)."""
    # The depth first: all further checks work recursively
    if (deep := too_deep(doc)) is not None:
        raise import_error(json_path(deep[: MAX_DEPTH + 1]), "too_deep", limit=MAX_DEPTH)
    # 1e999 is valid JSON and becomes infinity; where the schema has no limit (z) it would pass
    # otherwise
    if (bad := non_finite(doc)) is not None:
        raise import_error(json_path(bad), "invalid_value")
    # Limits before the schema validator: for the element types (oneOf) it does not always name the
    # right position
    elements = doc.get("elements") if isinstance(doc, dict) else None
    if isinstance(elements, list) and len(elements) > limits().elements:
        raise import_error("$.elements", "too_many_elements", limit=limits().elements)
    for i, el in enumerate(elements if isinstance(elements, list) else []):
        for path, kind in violations(el) if isinstance(el, dict) else []:
            parts = ["elements", i, *path]
            if kind in ("not_finite", "out_of_range"):
                raise import_error(json_path(parts), "invalid_value")
            raise import_error(json_path(parts), kind, limit=_limit_of(el, path))
    # An embedded image above the maximum size: report the size instead of "invalid value"
    embedded_raw = doc.get("images") if isinstance(doc, dict) else None
    for key, img in embedded_raw.items() if isinstance(embedded_raw, dict) else []:
        data = img.get("data") if isinstance(img, dict) else None
        # Exact decoded length: 3 bytes per 4 characters, minus the padding characters "="
        too_big = isinstance(data, str) and (
            len(data) > limits().image_base64_length
            or len(data) // 4 * 3 - len(data[-2:]) + len(data[-2:].rstrip("=")) > images.MAX_BYTES
        )
        if too_big:
            raise import_error(json_path(["images", key, "data"]), "image_too_large")
    # A file of an earlier version is checked against its own schema: a label color in v1, or tabs
    # in v1 and v2, are unknown fields there, as in the versions of ManyPens that wrote them
    version = doc.get("format") if isinstance(doc, dict) else None
    check = {FORMAT_V1: validator_v1(), FORMAT_V2: validator_v2()}.get(version, validator())
    errors = sorted(check.iter_errors(doc), key=lambda e: list(map(str, e.absolute_path)))
    # An image key that is not an imageId: the message names the key (otherwise only "$.images")
    if errors and isinstance(embedded_raw, dict):
        for key in embedded_raw:
            if not re.search(schema()["$defs"]["imageId"]["pattern"], key):
                raise import_error(json_path(["images", key]), "invalid_value")
    if errors:
        # If one part fails (for example a missing required field), all fields count as
        # "unevaluated"; the actual error is then the other one.
        primary = [
            e
            for e in errors
            if e.validator != "unevaluatedProperties"
            and not any(c.validator == "unevaluatedProperties" for c in (e.context or []))
        ] or errors
        top = jsonschema.exceptions.best_match(primary)
        raise schema_error(top)
    seen = set()
    for i, el in enumerate(doc["elements"]):
        if el["id"] in seen:
            raise import_error(json_path(["elements", i, "id"]), "duplicate_id")
        seen.add(el["id"])
    tab_ids = set()
    for i, tab in enumerate(doc.get("tabs", ())):
        if tab["id"] in tab_ids:
            raise import_error(json_path(["tabs", i, "id"]), "duplicate_id")
        # The schema counts characters; a name of white space alone is no name (manypens.draw.tabs)
        if not tabs.valid_name(tab["name"]):
            raise import_error(json_path(["tabs", i, "name"]), "invalid_value")
        tab_ids.add(tab["id"])
    for i, el in enumerate(doc["elements"]):
        if "tab" in el and el["tab"] not in tab_ids:
            raise import_error(json_path(["elements", i, "tab"]), "tab_missing")
    embedded = doc.get("images", {})
    for i, el in enumerate(doc["elements"]):
        if el["type"] == "image" and el["imageId"] not in embedded:
            raise import_error(json_path(["elements", i, "imageId"]), "image_missing")
    out = []
    for image_id, img in embedded.items():
        try:
            data = base64.b64decode(img["data"], validate=True)
        except (binascii.Error, ValueError):
            raise import_error(json_path(["images", image_id, "data"]), "image_invalid") from None
        if len(data) > images.MAX_BYTES:
            raise import_error(json_path(["images", image_id, "data"]), "image_too_large")
        out.append((image_id, data))
    return out


@dataclass
class EncodedImage:
    """An embedded image of a file, checked and re-encoded, not stored yet."""

    old_id: str
    new_id: str  # SHA-256 of the content: the same image has the same id
    content: bytes
    mime: str
    width: int
    height: int


def encode_images(embedded: list[tuple[str, bytes]]) -> list[EncodedImage]:
    """Thread pool: every embedded image checked and re-encoded (see images.py); nothing is
    stored."""
    encoded = []
    for old_id, data in embedded:
        try:
            content, mime, width, height = images.reencode(data)
        except images.ImageTooLarge:
            raise import_error(json_path(["images", old_id]), "image_too_large_cleaned") from None
        except images.ImageInvalid:
            raise import_error(json_path(["images", old_id]), "image_invalid") from None
        encoded.append(
            EncodedImage(old_id, hashlib.sha256(content).hexdigest(), content, mime, width, height)
        )
    return encoded


def store_images(
    request: Request, db: DbSession, board_id: uuid.UUID, encoded: list[EncodedImage]
) -> Callable[[], None]:
    """The images of an import onto the board, in the transaction of `db` (the one of the elements,
    manypens.draw. realtime.Hub.add): their rows now, held until the commit (images.add_to_board; in
    the order of their ids, so that two imports of the same images never wait for each other in
    turn); the result writes their files into the image store (each under a name of its own and then
    renamed), which Hub.add calls after the last check, right before the commit. The rows become
    visible only with the commit, so a stored row never lacks its file, and an import refused at the
    last check writes no file."""
    for image in sorted(encoded, key=lambda image: image.new_id):
        images.add_to_board(
            db, board_id, image.new_id, image.mime, image.width, image.height, len(image.content)
        )

    def files() -> None:
        for image in encoded:
            images.store(request).save(images.file_name(image.new_id, image.mime), image.content)

    return files


def remap(
    elements: list[dict], image_ids: dict[str, str], z_above: float | None
) -> tuple[list[dict], dict[str, str]]:
    """New ids for elements and groups; bindings to elements imported along are rewritten, others
    become null. z_above None: the z values of the file (empty board, round trip). Otherwise the
    elements are placed above in their order (z_above + 1, + 2, …), so that no offset from large z
    values of the file can become infinite."""
    order = sorted(range(len(elements)), key=lambda i: (elements[i]["z"], elements[i]["id"]))
    rank = {i: r for r, i in enumerate(order)}
    ids = {el["id"]: str(uuid.uuid4()) for el in elements}
    groups: dict[str, str] = {}
    out = []
    for i, el in enumerate(elements):
        new = json.loads(json.dumps(el))  # deep copy
        new["id"] = ids[el["id"]]
        new["groupIds"] = [groups.setdefault(g, str(uuid.uuid4())) for g in el["groupIds"]]
        z = el["z"] if z_above is None else z_above + 1 + rank[i]
        new["z"] = (
            float(z) if isinstance(z, int) and abs(z) > 2**53 else z
        )  # Yjs does not store large integers
        for key in ("startBinding", "endBinding"):
            b = new.get(key)
            if isinstance(b, dict):
                new[key] = (
                    {**b, "elementId": ids[b["elementId"]]} if b["elementId"] in ids else None
                )
        if new["type"] == "image":
            new["imageId"] = image_ids[el["imageId"]]
        out.append(new)
    return out, ids


def write_elements(doc: Doc, elements: list[dict]) -> None:
    """Stored the way the editor does it: one Y.Map per element, style as a Y.Map of its own, the
    rest as JSON values."""
    if "elements" not in doc:
        doc["elements"] = Map()
    target = doc.get("elements", type=Map)
    for el in elements:
        fields = {k: v for k, v in el.items() if k not in ("id", "style")}
        fields["id"] = el["id"]
        fields["style"] = Map({k: el["style"][k] for k in STYLE_KEYS})
        target[el["id"]] = Map(fields)


def write_tabs(doc: Doc, board_tabs: list[tabs.Tab]) -> None:
    """The tabs as entries of the root tabs, the way the editor stores them, in their order."""
    if tabs.ROOT not in doc:
        doc[tabs.ROOT] = Map()
    target = doc.get(tabs.ROOT, type=Map)
    for i, tab in enumerate(board_tabs):
        target[tab.id] = Map({"name": tab.name, "order": i})


PART_ELEMENTS = (
    500  # elements per part of an import (Hub.add): every part is applied in the event loop
)
PART_POINTS = 50_000  # points per part at most, an element with many points makes a part of its own


def parts(elements: list[dict]) -> list[list[dict]]:
    """The elements in parts of at most PART_ELEMENTS elements and PART_POINTS points (at least one
    element)."""
    out: list[list[dict]] = []
    current: list[dict] = []
    points = 0
    for el in elements:
        n = len(el.get("points", ()))
        if current and (len(current) >= PART_ELEMENTS or points + n > PART_POINTS):
            out.append(current)
            current, points = [], 0
        current.append(el)
        points += n
    if current:
        out.append(current)
    return out


def _max_z(doc: Doc) -> float | None:
    """Highest z on the board, read from the stored values without checking each element against the
    schema (that took minutes on a large board). An element the export would leave out counts as
    well; the import then only goes higher."""
    if "elements" not in doc:
        return None
    zs = []
    for raw in doc.get("elements", type=Map).values():
        z = raw.get("z") if isinstance(raw, (Map, dict)) else None
        if finite_number(z):
            zs.append(z)
    return max(zs) if zs else None


def _count(doc: Doc) -> int:
    return len(doc.get("elements", type=Map)) if "elements" in doc else 0


# How often an import of a file with several tabs places them again when the tabs of the board
# changed while it worked on its copy (TabsChanged); the last attempt writes as it is
TAB_ATTEMPTS = 3


class TabsChanged(Exception):
    """The tabs of the board (or, for a board that was empty, its elements) changed between the copy
    an import placed the tabs of its file in and the moment it writes them."""


def may_still_import(
    request: Request,
    me: Account,
    workspace_id: uuid.UUID | None = None,
    board_id: uuid.UUID | None = None,
    db: DbSession | None = None,
) -> None:
    """Thread pool, right before an import writes (its images, its elements, a new board): whoever
    imports may still edit the board (or create one in the workspace). The check at the start of the
    import lies before the upload of the file (up to BODY_TOTAL_S), its parsing and its check,
    seconds to minutes for a large file; a role lowered to viewer, a membership ended, or an account
    disabled meanwhile ends the import with 403 forbidden before anything is written. In a session
    of its own (the one of the request may still see the data of its first query), or in `db`: the
    last check runs in the transaction that writes the import, right before its commit
    (manypens.draw.realtime.Hub.add). There it holds the rows it reads (the account, the board, the
    membership) until the commit: on PostgreSQL a change of them committed after the check would
    otherwise go unseen by an import that is stored after it; it now waits for the commit of the
    import (SELECT ... FOR SHARE)."""
    if db is not None:
        _may_still_import(db, me, workspace_id, board_id, lock=True)
        return
    with request.app.state.sessionmaker() as own:
        _may_still_import(own, me, workspace_id, board_id)


def _may_still_import(
    db: DbSession,
    me: Account,
    workspace_id: uuid.UUID | None,
    board_id: uuid.UUID | None,
    lock: bool = False,
) -> None:
    account = select(Account.disabled).where(Account.id == me.id)
    try:
        if db.scalar(account.with_for_update(read=True) if lock else account) is not False:
            raise Forbidden  # disabled or deleted
        if board_id is not None:
            check_board(db, me.id, board_id, Action.EDIT_CONTENT, lock)
        else:
            assert workspace_id is not None
            check_workspace(db, me.id, workspace_id, Action.EDIT_CONTENT, lock)
    except (Forbidden, NotFound):
        raise error(403, "forbidden") from None


@dataclass
class NewBoard:
    """The board of an import as a new board. It is created in the transaction that stores the
    elements of the import (import_into), so that an import that fails or is given up leaves no
    board behind, and one that is stored has its board."""

    board: Board  # every value set, in no session
    limit: Limit  # the quota draw.boards

    def create(self, db: DbSession) -> None:
        """In the transaction of the import: within the quota (make_room, under the lock of the
        workspace), then the row of the board."""
        try:
            make_room(db, self.board.workspace_id, self.limit)
        except TooManyBoards as exc:
            raise too_many_boards(exc.limit) from None
        board = self.board
        # The folder the import was started in, if it still exists; otherwise no folder
        board.folder_id = folders.still_held(db, board.workspace_id, board.folder_id)
        db.execute(
            insert(Board).values(
                id=board.id,
                workspace_id=board.workspace_id,
                name=board.name,
                folder_id=board.folder_id,
                created_by=board.created_by,
                created_at=board.created_at,
                updated_at=board.updated_at,
            )
        )


async def import_into(
    request: Request,
    board_id: uuid.UUID,
    doc: dict,
    embedded: list[tuple[str, bytes]],
    me: Account,
    commitment: Commitment,
    new: NewBoard | None = None,
    tab_id: str | None = None,
) -> dict[str, str]:
    """The checked file (parse_and_check) into the board, or as the new board `new`, if `me` may
    still edit it (or create one in its workspace) (may_still_import: before the work, and again in
    the transaction that writes it, right before its commit). Its images, and the new board, are
    stored only then, with its elements (Hub.add): an import that ends before (its permission gone,
    an error, a stop of the server, its request given up, see Commitment) leaves neither a board nor
    an image row; a file of its image saved by then is removed later (manypens.draw.unused).

    A file with one tab goes into the tab `tab_id` of the board (None: its first tab; 404
    tab_not_found for a tab the board does not have); the tabs of a file with several are added
    (placed_tabs), or become the tabs of a new or empty board. If the tabs of the board change while
    the import works on its copy, it places them again (TabsChanged, at most TAB_ATTEMPTS times)."""
    elements = doc["elements"]
    file_tabs = doc.get("tabs") or []
    target = {"workspace_id": new.board.workspace_id} if new is not None else {"board_id": board_id}
    if new is None:
        await _fits(request, board_id, len(elements))

    def encode() -> list[EncodedImage]:
        may_still_import(request, me, **target)
        return encode_images(embedded)

    encoded = await run_in_threadpool(encode)  # re-encoding, see images.py
    image_ids = {image.old_id: image.new_id for image in encoded}

    language = me.language
    fresh = [False]  # set by prepare: the board takes the tabs of the file as its own
    seen: list[dict] = [{}]  # set by prepare: the tabs of the board in its copy
    last_attempt = [False]

    def too_many(count: int) -> None:
        if (
            count + len(elements) > limits().elements
        ):  # the board could not be exported anymore otherwise
            raise import_error("$.elements", "too_many_elements", limit=limits().elements)

    def prepare(copy: Doc) -> tuple[dict[str, str], list[Callable[[Doc], None]]]:
        """In a copy of the board (thread pool): into an empty board with the z values of the file
        (round trip), otherwise above everything present; the tabs of the file first (if it has
        several), then the new elements in parts."""
        too_many(_count(copy))
        # A new board, or one with nothing on it yet, takes the tabs of the file as its own
        seen[0] = tabs.raw_tabs(copy)
        fresh[0] = new is not None or (_count(copy) == 0 and not seen[0])
        # The first tab of a board without tabs of its own, if it gets its entry now, is named in
        # the language of whoever imports
        board_tabs = tabs.localized(tabs.of(copy), language)
        added, placed = placed_tabs(board_tabs, file_tabs, tab_id, fresh[0])
        new_elements, ids = remap(elements, image_ids, _max_z(copy))
        first = file_tabs[0]["id"] if file_tabs else None
        on: dict[str, str] = {}
        for el in new_elements:
            target = placed[el.pop("tab", first)] if placed else None
            on[el["id"]] = target
            if target is not None and target != tabs.MAIN:
                el["tab"] = target
        # An arrow binds only to a shape on its own tab: a binding to another tab becomes null, like
        # a binding to an element that is not in the file
        for el in new_elements:
            for end in ("startBinding", "endBinding"):
                bound = el.get(end)
                if isinstance(bound, dict) and on.get(bound.get("elementId")) != on[el["id"]]:
                    el[end] = None
        commitment.ids = ids
        writes = [lambda d, part=part: write_elements(d, part) for part in parts(new_elements)]
        if added:
            writes.insert(0, lambda d: add_tabs(d, added))
        return ids, writes

    def admit(shadow: Doc) -> None:
        """The board as it is now, right before the parts are applied: still room for the elements
        and the tabs of the file."""
        too_many(_count(shadow))
        # The tabs of the file were placed in the board as the copy had it. A tab created, renamed,
        # or deleted since (by the editor or a tool), or, for a board that was empty, an element
        # drawn on it, would meet the tabs of the file: two writes of the entry of the first tab
        # (one name lost) or the first tab of the file taken for the first tab of a board that has
        # tabs of its own by now. The import places them again, from the board as it is now.
        if (
            len(file_tabs) > 1
            and new is None
            and not last_attempt[0]
            and (tabs.raw_tabs(shadow) != seen[0] or (fresh[0] and _count(shadow) > 0))
        ):
            raise TabsChanged
        # A new or empty board takes the tabs of the file in place of its own implicit first tab
        present = 0 if fresh[0] else len(tabs.of(shadow))
        if len(file_tabs) > 1 and present + len(file_tabs) > tabs.max_tabs():
            raise import_error("$.tabs", "too_many_tabs", limit=tabs.max_tabs())

    def allowed(db: DbSession) -> None:
        may_still_import(request, me, db=db, **target)

    def store(db: DbSession) -> Callable[[], None]:
        if new is not None:
            new.create(db)
        files = store_images(request, db, board_id, encoded)

        def files_then_commit() -> None:
            files()
            # The last step before the commit: a request given up until now stores nothing (its
            # files, if any, have no row and are removed later, manypens.draw.unused)
            commitment.enter()

        return files_then_commit

    ids: dict[str, str] = {}
    for attempt in range(TAB_ATTEMPTS):
        last_attempt[0] = attempt == TAB_ATTEMPTS - 1
        try:
            ids = await request.app.state.hub.add(
                board_id,
                prepare,
                admit,
                allowed,
                store,
                commitment.committed,
            )
            break
        except TabsChanged:  # nothing written yet: place the tabs of the file again
            log.info("Import into board %s: its tabs changed meanwhile, placing again", board_id)
    log.info("Import: %d elements into board %s", len(elements), board_id)
    return ids


def placed_tabs(
    board_tabs: list[tabs.Tab], file_tabs: list[dict], tab_id: str | None, new_board: bool
) -> tuple[list[tabs.Tab], dict]:
    """Where the elements of a file go, among the tabs of the board: the tabs to add, and the tab of
    the board for each tab of the file (by its ID in the file; None for a file without tabs).

    A file with at most one tab: into the tab `tab_id` of the board (None: the first one), nothing
    added. A file with several tabs into a new (or empty) board: its tabs with their names and
    order, the first as the first tab of the board (MAIN), the others with new IDs. Into a board
    with content: each tab of the file as a new tab after the tabs of the board."""
    if len(file_tabs) <= 1:
        try:
            target = tabs.find(board_tabs, tab_id).id
        except tabs.TabError:
            raise error(404, "tab_not_found") from None
        return [], {file_tabs[0]["id"] if file_tabs else None: target}
    added = 0 if new_board else len(board_tabs)
    if added + len(file_tabs) > tabs.max_tabs():
        raise import_error("$.tabs", "too_many_tabs", limit=tabs.max_tabs())
    new_tabs = []
    for i, tab in enumerate(file_tabs):
        tab_id_new = tabs.MAIN if new_board and i == 0 else str(uuid.uuid4())
        new_tabs.append(tabs.Tab(tab_id_new, tabs.trimmed(tab["name"]), added + i))
    placed = {tab["id"]: t.id for tab, t in zip(file_tabs, new_tabs, strict=True)}
    if not new_board:
        new_tabs = [*board_tabs, *new_tabs]
    return new_tabs, placed


def add_tabs(doc: Doc, all_tabs: list[tabs.Tab]) -> None:
    """Write the tabs of placed_tabs: the tabs of the board stay as they are (the implicit first tab
    gets its entry), the new ones go after them."""
    if tabs.ROOT not in doc:
        doc[tabs.ROOT] = Map()
    target = doc.get(tabs.ROOT, type=Map)
    last = max((t.order for t in tabs.from_raw(target.to_py()) if t.id in target), default=-1)
    for tab in all_tabs:
        if tab.id not in target:
            last = math.floor(last) + 1
            target[tab.id] = Map({"name": tab.name, "order": last})


def imported(ids: dict[str, str]) -> dict:
    """The answer of an import: the number of elements and their new ids."""
    return {"imported": len(ids), "ids": ids}


@router.post("/boards/{board_id}/import", dependencies=[Depends(require_csrf)])
async def import_board(
    board_id: uuid.UUID, request: Request, db: Db, me: Me, tab: str | None = None
) -> JSONResponse:
    """The elements of a file are added to the board (with new ids): a file with one tab into the
    tab `tab` (a query parameter; without it the first tab of the board), the tabs of a file with
    several as new tabs after those of the board (import_into)."""
    commitment = Commitment(imported)

    def check() -> tuple[Limit, Limit]:
        board, _ = board_for(db, me, board_id, Action.EDIT_CONTENT)
        return import_limits(request, board.workspace_id, me)

    async def work(body: bytearray) -> dict:
        doc, embedded = await parse_and_check(request, body, board_id)
        return imported(
            await import_into(request, board_id, doc, embedded, me, commitment, tab_id=tab)
        )

    return await _in_slot(request, await run_in_threadpool(check), work, commitment, me)


@router.post(
    "/workspaces/{workspace_id}/boards/import",
    status_code=201,
    dependencies=[Depends(require_csrf)],
)
async def import_new_board(
    workspace_id: uuid.UUID, request: Request, db: Db, me: Me, folder: uuid.UUID | None = None
) -> JSONResponse:
    """A file as a new board, in the folder `folder` (a query parameter) if given: 404
    folder_not_found for a folder that is not one of the workspace; a folder deleted while the file
    is read leaves the board in no folder. The name comes from the file. On an error no board is
    created. Within
    the quota draw.boards (409 too_many_boards): checked before the file is read, and again when the
    board is created, under the lock of the workspace (manypens.draw.boards.make_room), in the
    transaction that stores the elements.

    The name of the file follows the rule of names (manypens.core.workspaces.checked_name) without
    the characters that a name stored before that rule may still hold
    (security.without_name_controls), so that a file exported earlier can be imported. A name made
    only of controls of the text direction (and white space) leaves nothing; the board is then named
    IMPORTED_NAME. Every other name is checked as it is: an empty one, for example, is refused with
    422 name_invalid, and one longer than a board name may be (NAME_MAX, while the format allows
    longer names) with 422 import_invalid at $.name (too_long): it is not shortened behind the back
    of whoever imports it."""

    async def read(body: bytearray) -> tuple[dict, list, str]:
        doc, embedded = await parse_and_check(request, body, None)
        cleaned = security.without_name_controls(doc["name"])
        if (
            doc["name"].strip() and not cleaned.strip()
        ):  # nothing but controls of the text direction
            cleaned = IMPORTED_NAME
        if len(cleaned.strip()) > NAME_MAX:
            raise import_error("$.name", "too_long", limit=NAME_MAX)
        return doc, embedded, checked_name(cleaned)

    return await _new_board_from(workspace_id, request, db, me, folder, read)


async def _new_board_from(
    workspace_id: uuid.UUID,
    request: Request,
    db: DbSession,
    me: Account,
    folder: uuid.UUID | None,
    read: Callable[[bytearray], Awaitable[tuple[dict, list, str]]],
) -> JSONResponse:
    """A new board of the workspace from the body of the request, in the folder `folder` if given:
    `read` turns the body into the checked document, its embedded images, and the name of the
    board. Rights, the folder, the quota draw.boards, and the limits of an import as described at
    import_new_board."""
    boards: list[Limit] = []
    board = Board(id=uuid.uuid4(), workspace_id=workspace_id, created_by=me.id, folder_id=folder)
    commitment = Commitment(lambda ids: {**board_json(board), **imported(ids)})

    def check() -> tuple[Limit, Limit]:
        workspace_role(db, me, workspace_id, Action.EDIT_CONTENT)
        if folder is not None and not folders.exists(db, workspace_id, folder):
            raise error(404, "folder_not_found")
        boards.append(boards_limit(request.app, workspace_id, me.id))
        try:
            check_room(db, workspace_id, boards[0])
        except TooManyBoards as exc:
            raise too_many_boards(exc.limit) from None
        return import_limits(request, workspace_id, me)

    async def work(body: bytearray) -> dict:
        doc, embedded, name = await read(body)
        board.name = name
        board.created_at = board.updated_at = utcnow()
        await import_into(
            request, board.id, doc, embedded, me, commitment, NewBoard(board, boards[0])
        )
        await run_in_threadpool(board_created, request, me, board)
        return commitment.answer()

    return await _in_slot(request, await run_in_threadpool(check), work, commitment, me, status=201)


# The name of a board drawn from a Mermaid file without a name of its own
DIAGRAM_NAME = "Diagram"


@router.post(
    "/workspaces/{workspace_id}/boards/mermaid",
    status_code=201,
    dependencies=[Depends(require_csrf)],
)
async def import_mermaid_board(
    workspace_id: uuid.UUID,
    request: Request,
    db: Db,
    me: Me,
    folder: uuid.UUID | None = None,
    name: str | None = None,
) -> JSONResponse:
    """A Mermaid flowchart (the body, UTF-8 text) drawn as a new board named `name` (a query
    parameter, the name of the file without its extension; DIAGRAM_NAME without one), laid out like
    draw_create_mermaid does it (manypens.draw.diagram). Rights, the folder, the quota draw.boards,
    and the limits of the body as for import_new_board. A text that is not a flowchart or cannot be
    read: 422 mermaid_invalid with the line (0 for the whole text), the reason in English, and its
    kind with the values in it (params), from which the editor says the reason in the language of
    the person."""

    async def read(body: bytearray) -> tuple[dict, list, str]:
        try:
            text = bytes(body).decode("utf-8-sig")
        except UnicodeDecodeError:
            raise mermaid_error(0, "the file is not UTF-8 text", "not_utf8") from None
        body.clear()
        try:
            drawn = await mcp_jobs.run(mcp_jobs.mermaid_job, text)
        except mcp_jobs.TimedOut:
            raise mermaid_error(0, "laying out the diagram took too long", "too_slow") from None
        if "error" in drawn:
            error = drawn["error"]
            raise mermaid_error(error["line"], error["reason"], error["kind"], error["params"])
        elements = drawn["elements"]
        doc = {"format": file_format(elements), "name": DIAGRAM_NAME, "elements": elements}
        await run_in_threadpool(check_document, doc)
        given = security.without_name_controls(name or "").strip()
        if len(given) > NAME_MAX:
            given = given[:NAME_MAX].strip()
        return doc, [], checked_name(given or DIAGRAM_NAME)

    return await _new_board_from(workspace_id, request, db, me, folder, read)


def mermaid_error(
    line: int, reason: str, kind: str, params: dict[str, str | int] | None = None
) -> HTTPException:
    detail = {
        "code": "mermaid_invalid",
        "line": line,
        "reason": reason,
        "kind": kind,
        "params": params or {},
    }
    return HTTPException(status_code=422, detail=detail)
