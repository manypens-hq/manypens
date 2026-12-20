"""Image upload with validation: only PNG, JPEG, and WebP up to 10 MB (the quota draw.image_bytes of
the quota policy of the application, manypens.core.quotas), type detected from the content,
re-encoded without metadata.

The imageId is the SHA-256 of the re-encoded content; the content is kept in the image store of the
application (manypens.core.images) under the name `<imageId>.<extension>`. An image is served only
from a board it was uploaded to and that the account may view.
"""

import asyncio
import base64
import hashlib
import io
import re
import threading
import uuid
import warnings
import weakref

from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, Response
from PIL import Image as PilImage
from PIL import ImageOps
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from manypens.core import bodylimit, events
from manypens.core.auth import CurrentSession, Db, error, require_csrf
from manypens.core.db import insert_ignore
from manypens.core.demo import guest_limit
from manypens.core.images import ImageStore
from manypens.core.models import ACTOR_ACCOUNT
from manypens.core.permissions import Action
from manypens.core.quotas import Limit, exceeded
from manypens.core.workspaces import Me

from .boards import board_for
from .events import IMAGE_UPLOADED
from .limits import limits
from .models import BoardImage, Image
from .readlinks import board_for_viewing

router = APIRouter(prefix="/api")

MAX_BYTES = 10_000_000  # 10 MB, decimal; the built-in value of the quota draw.image_bytes
# Room in the body of an upload beyond the image itself: the boundaries and headers of the multipart
# form (a few hundred bytes from a browser)
FORM_BYTES = 64 * 1024
QUOTA = "draw.image_bytes"
# The ID of an image: SHA-256 of its content, hexadecimal ($defs.imageId of
# schema/manypens-board-v1.json). Any other ID in a path names no image; it is answered like an
# unknown one without a query (PostgreSQL cannot compare a text with NUL).
IMAGE_ID = re.compile(r"[0-9a-f]{64}")
MAX_PIXELS = 40_000_000  # guard against decompression bombs (for example 8000 x 5000)
QUALITIES = (
    90,
    85,
    80,
    75,
    70,
)  # JPEG and WebP when re-encoding: the first one that fits the limit
FORMATS = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "WEBP": "image/webp",
    "MPO": "image/jpeg",
}  # MPO: JPEG with additional frames (cameras, phones); the first frame is stored
EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}


class ImageTooLarge(Exception):
    """Valid image that stays larger than the format allows even after cleaning."""


class ImageInvalid(Exception):
    pass


# Re-encode at most two images at a time (upload and import, in the thread pool): a decoded
# 40-megapixel image takes more than 100 MB, and without a limit a dozen concurrent uploads could
# exhaust the memory. Uploads wait in the event loop first (reencode_limited), the JSON import waits
# in the thread pool.
_REENCODE_SLOTS = threading.BoundedSemaphore(2)


def reencode(data: bytes) -> tuple[bytes, str, int, int]:
    with _REENCODE_SLOTS:
        return _reencode(data)


UPLOAD_SLOTS = 2
_UPLOAD_SLOTS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = (
    weakref.WeakKeyDictionary()
)


async def reencode_limited(data: bytes) -> tuple[bytes, str, int, int]:
    """Upload: wait for a slot in the event loop first, then re-encode in the thread pool. Waiting
    uploads then hold no thread of the shared thread pool, which also runs all synchronous routes
    and the realtime channel (otherwise 40 concurrent uploads would hold all 40 threads)."""
    loop = asyncio.get_running_loop()  # separate slots per event loop (in production exactly one)
    slots = _UPLOAD_SLOTS.get(loop)
    if slots is None:
        slots = _UPLOAD_SLOTS[loop] = asyncio.Semaphore(UPLOAD_SLOTS)
    async with slots:
        return await run_in_threadpool(reencode, data)


def _reencode(data: bytes) -> tuple[bytes, str, int, int]:
    """Checks the content and re-encodes it. Result: bytes, MIME type, width, height. Metadata (EXIF
    with location data, text chunks, ICC profiles) is dropped; an EXIF rotation is applied to the
    pixels first."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", PilImage.DecompressionBombWarning)
            with PilImage.open(io.BytesIO(data)) as probe:
                if probe.format not in FORMATS:
                    raise ImageInvalid
                if probe.width * probe.height > MAX_PIXELS:
                    raise ImageInvalid
                if (
                    max(probe.width, probe.height) > limits().image_side
                ):  # could not be exported otherwise (schema)
                    raise ImageInvalid
                probe.verify()
            with PilImage.open(io.BytesIO(data)) as img:
                fmt = img.format
                img.seek(0)
                img.load()
                img = ImageOps.exif_transpose(img)
    except ImageInvalid:
        raise
    except Exception as exc:  # corrupt, truncated, not an image, bomb
        raise ImageInvalid from exc

    # Keep only the pixels: clear info so that neither EXIF nor an ICC profile nor text chunks are
    # written
    transparency = img.info.get("transparency")
    img.info = {}
    # Re-encode; if the result is larger than allowed (for example a photo that was saved with
    # quality 75), try again with decreasing quality. PNG is lossless: one more attempt with
    # stronger compression.
    if fmt in ("JPEG", "MPO"):
        if img.mode not in ("L", "RGB"):
            img = img.convert("RGB")
        attempts = [lambda o, q=q: img.save(o, "JPEG", quality=q) for q in QUALITIES]
    elif fmt == "PNG":
        if img.mode not in ("1", "L", "LA", "P", "RGB", "RGBA"):
            img = img.convert("RGBA")
        extra = {"transparency": transparency} if transparency is not None else {}
        attempts = [
            lambda o: img.save(o, "PNG", **extra),
            lambda o: img.save(o, "PNG", optimize=True, **extra),
        ]
    else:
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGBA")
        attempts = [lambda o, q=q: img.save(o, "WEBP", quality=q) for q in QUALITIES]
    for attempt in attempts:
        out = io.BytesIO()
        attempt(out)
        content = out.getvalue()
        if len(base64.b64encode(content)) <= limits().image_base64_length:
            break
    else:
        raise ImageTooLarge
    return content, FORMATS[fmt], img.width, img.height  # MPO is re-encoded as JPEG


def file_name(image_id: str, mime: str) -> str:
    """The name of an image in the image store (manypens.core.images): `<imageId>.<extension>`,
    which is also the name of its file in `<data_dir>/images` with the built-in store."""
    return f"{image_id}.{EXTENSIONS[mime]}"


def board_image_files(
    sessionmaker, image_store: ImageStore, board_id: uuid.UUID, wanted: set[str]
) -> dict:
    """The images of the board for a PNG: per imageId its file (from the built-in store) or its
    content (from another image store, manypens.core.images) and its type; an image the store does
    not have, or one that does not belong to the board, is left out. Runs in a thread."""
    if not wanted:
        return {}
    with sessionmaker() as db:
        rows = db.scalars(
            select(Image)
            .join(BoardImage, BoardImage.image_id == Image.id)
            .where(BoardImage.board_id == board_id, Image.id.in_(wanted))
        ).all()
    found = {}
    for i in rows:
        name = file_name(i.id, i.mime_type)
        source = image_store.file(name) or image_store.load(name)
        if source is not None:
            found[i.id] = (source, i.mime_type)
    return found


def store(request: Request) -> ImageStore:
    return request.app.state.images


def keep_row(db: DbSession, image_id: str, mime: str, width: int, height: int, size: int) -> None:
    """The row of an image, inserted or the one there already, held until the commit (INSERT ... ON
    CONFLICT DO UPDATE locks it on PostgreSQL; SQLite has one writer at a time). Whoever stores an
    image calls this before it saves the file: the removal of images that no board shows
    (manypens.draw.unused) passes over a row that is held, and one it holds itself is removed with
    its file before this goes on and inserts it anew. So a file saved for a board is never removed
    with a row it was saved for."""
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert  # type: ignore[assignment]
    statement = insert(Image).values(
        id=image_id, mime_type=mime, width=width, height=height, size=size
    )
    db.execute(
        statement.on_conflict_do_update(
            index_elements=[Image.id], set_={"size": statement.excluded.size}
        )
    )


def add_to_board(
    db: DbSession, board_id: uuid.UUID, image_id: str, mime: str, width: int, height: int, size: int
) -> None:
    """The row of an image (keep_row) and its link to the board, in the transaction of `db`: what
    every way of storing an image for a board does before its file is saved."""
    keep_row(db, image_id, mime, width, height, size)
    insert_ignore(db, BoardImage, board_id=board_id, image_id=image_id)


@router.post("/boards/{board_id}/images", status_code=201, dependencies=[Depends(require_csrf)])
async def upload_image(board_id: uuid.UUID, request: Request, db: Db, me: Me) -> dict:
    """The image is the part `file` of a multipart form. The body is read only after the check of
    the role, and at most the quota draw.image_bytes plus FORM_BYTES of it
    (manypens.core.bodylimit): a client that may not upload has nothing read or written to a
    temporary file."""

    # Every database access runs in the thread pool: storing waits for the write lock (see
    # manypens.core.db), and in the event loop that would stop the realtime channel of every board
    # meanwhile.
    def check() -> tuple[uuid.UUID, Limit]:
        board, _ = board_for(db, me, board_id, Action.EDIT_CONTENT)
        limit = guest_limit(
            me,
            request.app.state.quotas.limit(
                QUOTA, MAX_BYTES, workspace_id=board.workspace_id, account_id=me.id
            ),
        )
        # Return the database connection before waiting and re-encoding: otherwise 15 waiting
        # uploads would hold all connections of the pool and every other request would stall
        # (measured: 8-37 s from about 20 concurrent uploads on).
        db.commit()
        return board.workspace_id, limit

    workspace_id, limit = await run_in_threadpool(check)
    too_large = exceeded(413, {"code": "image_too_large"}, limit)
    bodylimit.allow(request, limit.value + FORM_BYTES, too_large)
    form = await request.form()
    try:
        file = form.get("file")
        if not isinstance(file, UploadFile):
            raise RequestValidationError(
                [{"type": "missing", "loc": ("body", "file"), "msg": "Field required"}]
            )
        data = await file.read(limit.value + 1)
    finally:
        await form.close()
    if len(data) > limit.value:
        raise too_large
    try:
        # in the thread pool: re-encoding large images takes seconds and would otherwise block the
        # event loop and with it the realtime channel of all boards
        content, mime, width, height = await reencode_limited(data)
    except ImageTooLarge:
        raise error(413, "image_too_large_cleaned") from None
    except ImageInvalid:
        raise error(422, "image_invalid") from None

    def keep() -> str:
        board_for(
            db, me, board_id, Action.EDIT_CONTENT
        )  # again: the permissions may have changed in the meantime
        image_id = hashlib.sha256(content).hexdigest()
        add_to_board(db, board_id, image_id, mime, width, height, len(content))
        store(request).save(file_name(image_id, mime), content)
        db.commit()
        request.app.state.events.emitter("draw").emit(
            IMAGE_UPLOADED,
            actor=events.actor(ACTOR_ACCOUNT, me.id, me.name),
            workspace_id=str(workspace_id),
            board_id=str(board_id),
            image={
                "id": image_id,
                "mime_type": mime,
                "size": len(content),
                "width": width,
                "height": height,
            },
        )
        return image_id

    image_id = await run_in_threadpool(keep)
    return {"imageId": image_id, "mimeType": mime, "width": width, "height": height}


def _on_board(db: Db, board_id: uuid.UUID, image_id: str) -> bool:
    """Whether the board holds the image; an ID that is not one of an image (IMAGE_ID) holds
    none."""
    return (
        IMAGE_ID.fullmatch(image_id) is not None
        and db.get(BoardImage, (board_id, image_id)) is not None
    )


class ImageCopy(BaseModel):
    sourceBoardId: uuid.UUID


@router.post("/boards/{board_id}/images/{image_id}/copy", dependencies=[Depends(require_csrf)])
def copy_image(board_id: uuid.UUID, image_id: str, body: ImageCopy, db: Db, me: Me) -> dict:
    """Make an image from a visible board available in the target board too (pasting into another
    board). Requires the right to edit the target and the right to view the source board that holds
    the image; the content stays the same."""
    board_for(db, me, board_id, Action.EDIT_CONTENT)
    board_for(db, me, body.sourceBoardId, Action.VIEW)
    if not _on_board(db, body.sourceBoardId, image_id):
        raise error(404, "not_found")
    image = db.get(Image, image_id)
    insert_ignore(db, BoardImage, board_id=board_id, image_id=image_id)
    db.commit()
    return {
        "imageId": image.id,
        "mimeType": image.mime_type,
        "width": image.width,
        "height": image.height,
    }


# An entity tag in If-None-Match (RFC 9110, 8.8.3): optionally weak (W/), then the opaque tag in
# double quotes
ENTITY_TAG = re.compile(r'(?:W/)?"([^"]*)"')


def _not_modified(if_none_match: list[str], image_id: str) -> bool:
    """Whether If-None-Match (its field lines, which together make one list) names the image (RFC
    9110, 13.1.2): `*`, or one of its entity tags compared weakly, that is with or without W/. The
    entity tag of an image is its ID, the SHA-256 of its content, so it changes with the content."""
    if any(line.strip() == "*" for line in if_none_match):
        return True
    return any(image_id in ENTITY_TAG.findall(line) for line in if_none_match)


@router.get("/boards/{board_id}/images/{image_id}")
def get_image(
    board_id: uuid.UUID, image_id: str, request: Request, db: Db, sess: CurrentSession
) -> Response:
    """The content of an image of the board, for members and guests with a read link.

    The browser keeps the image but asks again on every use (no-cache), with the entity tag (the
    image ID) in If-None-Match; the answer is then 304 without the content. The permissions are
    checked first, every time: whoever has lost access to the board (removed from the workspace,
    read link revoked) gets the refusal, not a 304, and the image no longer appears for them in a
    page loaded afterward."""
    board_for_viewing(request, db, sess, board_id)  # member or guest with a read link
    if not _on_board(db, board_id, image_id):
        raise error(404, "not_found")
    image = db.get(Image, image_id)
    headers = {
        "Cache-Control": "private, no-cache",
        "ETag": f'"{image.id}"',
        "X-Content-Type-Options": "nosniff",
    }
    if _not_modified(request.headers.getlist("if-none-match"), image.id):
        return Response(status_code=304, headers=headers)
    name = file_name(image.id, image.mime_type)
    path = store(request).file(name)
    if (
        path is not None
    ):  # the built-in store: the file as it is, with the entity tag above instead of one of its own
        return FileResponse(path, media_type=image.mime_type, headers=headers)
    content = store(request).load(name)
    if content is None:
        raise error(404, "not_found")
    return Response(content, media_type=image.mime_type, headers=headers)
