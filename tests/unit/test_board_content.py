"""Board content over the realtime channel and the checked image upload."""

import hashlib
import io
import uuid

import pytest
from fastapi.testclient import TestClient
from PIL import ExifTags
from PIL import Image as PilImage
from pycrdt import (
    Doc,
    Map,
    YMessageType,
    YSyncMessageType,
    create_sync_message,
    create_update_message,
    handle_sync_message,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession
from starlette.websockets import WebSocketDisconnect
from test_workspaces import add, app, one_event_loop, team  # noqa: F401  (fixtures)

from manypens.core.db import make_engine
from manypens.draw import realtime
from manypens.draw.models import BoardUpdate

ORIGIN = {"origin": "http://testserver"}


@pytest.fixture
def board(team):  # noqa: F811  (fixture from test_workspaces)
    ws, anna, ben, carla, dora = team
    r = anna.post(f"/api/workspaces/{ws}/boards", {"name": "Flow"})
    assert r.status_code == 201
    return r.json()["id"], anna, ben, carla, dora


def sync(conn, doc: Doc) -> None:
    """Sync like y-websocket: answer step 1 of the server, send our own step 1, apply step 2."""
    first = conn.receive_bytes()
    assert first[0] == YMessageType.SYNC and first[1] == YSyncMessageType.SYNC_STEP1
    reply = handle_sync_message(first[1:], doc)
    conn.send_bytes(reply)
    conn.send_bytes(create_sync_message(doc))
    step2 = conn.receive_bytes()
    assert step2[1] == YSyncMessageType.SYNC_STEP2
    handle_sync_message(step2[1:], doc)


FIRST, SECOND, ROGUE = (str(uuid.uuid5(uuid.NAMESPACE_URL, f"manypens-test/{n}"))
                        for n in ("first", "second", "rogue"))
STYLE = {"strokeColor": "#1e1e1e", "fill": {"color": None, "pattern": "hachure"}, "strokeWidth": 2,
         "strokeStyle": "solid", "opacity": 1}


def rect_fields(element_id: str, **fields) -> dict:
    """Rectangle stored the way the editor stores it (valid by the schema; the server checks every update)."""
    return {"id": element_id, "type": "rectangle", "x": 10.0, "y": 20.0, "width": 100.0, "height": 50.0,
            "angle": 0.0, "z": 1.0, "seed": 1.0, "groupIds": [], "style": Map(STYLE), **fields}


def element_update(doc: Doc, element_id: str, **fields) -> bytes:
    if "elements" not in doc.keys():
        doc["elements"] = Map()
    elements = doc.get("elements", type=Map)
    before = doc.get_state()
    with doc.transaction():
        elements[element_id] = Map(rect_fields(element_id, **fields))
    return doc.get_update(before)


def rows(engine_url: str, board_id: str) -> int:
    engine = make_engine(engine_url)
    with DbSession(engine) as db:
        n = db.scalar(select(func.count()).select_from(BoardUpdate).where(BoardUpdate.board_id == uuid.UUID(board_id)))
    engine.dispose()
    return n


def test_editor_writes_member_reads_after_reconnect(board, clean_db):
    board_id, anna, _, carla, _ = board
    # Carla connects in the event loop of Anna's connections, as in the server, where all of them share one loop
    with one_event_loop(anna, carla):
        with anna.c.websocket_connect(f"/ws/boards/{board_id}", headers=ORIGIN) as conn:
            doc = Doc()
            sync(conn, doc)
            conn.send_bytes(create_update_message(element_update(doc, FIRST, seed=7)))
            # A second tab connected at the same time (the same TestClient, so that both run in the same event loop
            # as in the server): it gets the state and afterwards every update
            with anna.c.websocket_connect(f"/ws/boards/{board_id}", headers=ORIGIN) as conn2:
                doc2 = Doc()
                sync(conn2, doc2)
                assert doc2.get("elements", type=Map)[FIRST]["seed"] == 7
                conn.send_bytes(create_update_message(element_update(doc, SECOND, x=-150000.0)))
                pushed = conn2.receive_bytes()
                assert pushed[:2] == bytes([YMessageType.SYNC, YSyncMessageType.SYNC_UPDATE])
                handle_sync_message(pushed[1:], doc2)
                assert doc2.get("elements", type=Map)[SECOND]["x"] == -150000.0
        # After the last participant left, the updates are compacted: one snapshot
        assert rows(clean_db, board_id) == 1
        # Connected again (as after a reload), also as a viewer: the content is there
        with carla.c.websocket_connect(f"/ws/boards/{board_id}", headers=ORIGIN) as conn:
            doc = Doc()
            sync(conn, doc)
            elements = doc.get("elements", type=Map)
            assert set(elements.keys()) == {FIRST, SECOND}
            assert elements[FIRST]["width"] == 100.0


def test_viewer_update_is_dropped_and_connection_closed(board, clean_db):
    board_id, _, _, carla, _ = board
    with carla.c.websocket_connect(f"/ws/boards/{board_id}", headers=ORIGIN) as conn:
        doc = Doc()
        sync(conn, doc)
        conn.send_bytes(create_update_message(element_update(doc, ROGUE)))
        with pytest.raises(WebSocketDisconnect) as exc:
            conn.receive_bytes()
        assert exc.value.code == 4403
    assert rows(clean_db, board_id) == 0


def test_channel_refuses_non_members_foreign_origin_and_anonymous(board, app):  # noqa: F811
    board_id, anna, _, _, dora = board
    with pytest.raises(WebSocketDisconnect) as exc, dora.c.websocket_connect(f"/ws/boards/{board_id}",
                                                                            headers=ORIGIN):
        pass
    assert exc.value.code == 4404
    with pytest.raises(WebSocketDisconnect) as exc, anna.c.websocket_connect(
            f"/ws/boards/{board_id}", headers={"origin": "https://attacker.example"}):
        pass
    assert exc.value.code == 4403
    with pytest.raises(WebSocketDisconnect) as exc, TestClient(app).websocket_connect(f"/ws/boards/{board_id}",
                                                                                      headers=ORIGIN):
        pass
    assert exc.value.code == 4403


def test_invalid_update_closes_connection(board, clean_db):
    """An update that cannot be processed counts as invalid: close code 4422."""
    board_id, anna, *_ = board
    with anna.c.websocket_connect(f"/ws/boards/{board_id}", headers=ORIGIN) as conn:
        sync(conn, Doc())
        conn.send_bytes(bytes([0, 2, 5, 1, 2, 3, 4, 5]))
        with pytest.raises(WebSocketDisconnect) as exc:
            conn.receive_bytes()
        assert exc.value.code == realtime.CLOSE_REJECTED == 4422
    assert rows(clean_db, board_id) == 0


# --- Images ----------------------------------------------------------------------------------------------------


def image_bytes(fmt: str, size=(40, 30), exif: bool = False) -> bytes:
    img = PilImage.new("RGB", size, (25, 113, 194))
    out = io.BytesIO()
    kwargs = {}
    if exif:
        ex = PilImage.Exif()
        ex[ExifTags.Base.ImageDescription] = "Secret place"
        ex[ExifTags.IFD.GPSInfo] = {ExifTags.GPS.GPSLatitudeRef: "N", ExifTags.GPS.GPSLatitude: (52.0, 31.0, 7.0)}
        kwargs["exif"] = ex
    img.save(out, fmt, **kwargs)
    return out.getvalue()


def upload(user, board_id: str, name: str, data: bytes, mime: str = "image/png"):
    return user.c.post(f"/api/boards/{board_id}/images", files={"file": (name, data, mime)}, headers=user.csrf())


@pytest.mark.parametrize("fmt,mime", [("PNG", "image/png"), ("JPEG", "image/jpeg"), ("WEBP", "image/webp")])
def test_upload_reencodes_without_metadata(board, fmt, mime):
    board_id, anna, _, carla, dora = board
    original = image_bytes(fmt, exif=True)
    assert b"Secret place" in original
    r = upload(anna, board_id, f"photo.{fmt.lower()}", original, mime)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["mimeType"] == mime and (body["width"], body["height"]) == (40, 30)
    got = carla.get(f"/api/boards/{board_id}/images/{body['imageId']}")
    assert got.status_code == 200 and got.headers["content-type"] == mime
    assert hashlib.sha256(got.content).hexdigest() == body["imageId"]
    assert b"Secret place" not in got.content
    with PilImage.open(io.BytesIO(got.content)) as img:
        assert img.format == fmt and not img.getexif()
    assert dora.get(f"/api/boards/{board_id}/images/{body['imageId']}").status_code == 404


def test_upload_rejects_non_images_and_viewers(board):
    board_id, anna, _, carla, _ = board
    r = upload(anna, board_id, "note.png", b"This is not an image, just text.\n")
    assert r.status_code == 422 and r.json()["detail"]["code"] == "image_invalid"
    gif = io.BytesIO()
    PilImage.new("RGB", (4, 4)).save(gif, "GIF")
    assert upload(anna, board_id, "image.png", gif.getvalue()).json()["detail"]["code"] == "image_invalid"
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    assert upload(anna, board_id, "image.svg", svg, "image/svg+xml").status_code == 422
    truncated = image_bytes("PNG")[:60]
    assert upload(anna, board_id, "broken.png", truncated).status_code == 422
    assert upload(carla, board_id, "photo.png", image_bytes("PNG")).status_code == 403
    big = b"\x89PNG\r\n\x1a\n" + b"0" * 10_000_000  # 10,000,008 bytes: more than 10 MB (decimal)
    r = upload(anna, board_id, "large.png", big)
    assert r.status_code == 413 and r.json()["detail"]["code"] == "image_too_large"


def png_of_size(total: int) -> bytes:
    """A valid PNG of exactly `total` bytes: a small image with a private ancillary chunk as filler, which a PNG
    reader skips."""
    import struct
    import zlib

    png = image_bytes("PNG")
    head, rest = png[:33], png[33:]  # signature and IHDR, then the image data and IEND
    filler = total - len(png) - 12  # 12: length, type, and CRC of the chunk
    data = b"\0" * filler
    chunk = struct.pack(">I", filler) + b"prVt" + data + struct.pack(">I", zlib.crc32(b"prVt" + data))
    out = head + chunk + rest
    assert len(out) == total
    return out


def test_upload_limit_is_exactly_ten_million_bytes(board):
    """An image of exactly 10,000,000 bytes (10 MB, decimal) is taken, one byte more is refused before it is read
    as an image."""
    board_id, anna, *_ = board
    r = upload(anna, board_id, "exact.png", png_of_size(10_000_000))
    assert r.status_code == 201, r.text
    assert r.json()["mimeType"] == "image/png" and (r.json()["width"], r.json()["height"]) == (40, 30)
    r = upload(anna, board_id, "one-more.png", png_of_size(10_000_001))
    assert r.status_code == 413 and r.json()["detail"]["code"] == "image_too_large", r.text


def test_copy_image_to_another_board_needs_view_on_source_and_edit_on_target(board):
    board_id, anna, ben, carla, dora = board
    image_id = upload(anna, board_id, "photo.png", image_bytes("PNG")).json()["imageId"]
    other = anna.post("/api/workspaces", {"name": "Team B"}).json()["id"]
    target = anna.post(f"/api/workspaces/{other}/boards", {"name": "New"}).json()["id"]
    assert anna.get(f"/api/boards/{target}/images/{image_id}").status_code == 404

    def copy(user, to, frm, img=image_id):
        return user.c.post(f"/api/boards/{to}/images/{img}/copy", json={"sourceBoardId": frm}, headers=user.csrf())

    # Dora sees neither source nor target; Carla may only view the source board and may not edit the target
    assert copy(dora, target, board_id).status_code == 404
    assert copy(carla, board_id, board_id).status_code == 403
    assert copy(anna, target, board_id, "0" * 64).status_code == 404
    r = copy(anna, target, board_id)
    assert r.status_code == 200 and r.json()["imageId"] == image_id
    got = anna.get(f"/api/boards/{target}/images/{image_id}")
    assert got.status_code == 200 and hashlib.sha256(got.content).hexdigest() == image_id
    # without the right to view the source board an image cannot be fetched into one's own board
    dora_ws = dora.post("/api/workspaces", {"name": "Dora's"}).json()["id"]
    dora_board = dora.post(f"/api/workspaces/{dora_ws}/boards", {"name": "D"}).json()["id"]
    assert copy(dora, dora_board, board_id).status_code == 404
    assert dora.get(f"/api/boards/{dora_board}/images/{image_id}").status_code == 404


def _copy(user, to, frm, img):
    return user.c.post(f"/api/boards/{to}/images/{img}/copy", json={"sourceBoardId": frm}, headers=user.csrf())


def test_copy_image_without_view_on_source_is_refused(board):
    """Whoever may not see the source board gets no image out of it, not even with the correct image ID."""
    board_id, anna, _, _, dora = board
    image_id = upload(anna, board_id, "photo.png", image_bytes("PNG")).json()["imageId"]
    dora_ws = dora.post("/api/workspaces", {"name": "Dora's"}).json()["id"]
    dora_board = dora.post(f"/api/workspaces/{dora_ws}/boards", {"name": "D"}).json()["id"]
    r = _copy(dora, dora_board, board_id, image_id)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "not_found"
    # The answer does not reveal whether the board exists: the same as for a made-up source board
    assert _copy(dora, dora_board, str(uuid.uuid4()), image_id).json() == r.json()
    # Naming one's own board as the source does not help either: the image is not stored there
    assert _copy(dora, dora_board, dora_board, image_id).status_code == 404
    assert dora.get(f"/api/boards/{dora_board}/images/{image_id}").status_code == 404


def test_copy_image_as_viewer_on_target_is_refused(board):
    """Only a viewer in the target board: no copying, even if the source board is visible."""
    board_id, anna, _, carla, _ = board
    image_id = upload(anna, board_id, "photo.png", image_bytes("PNG")).json()["imageId"]
    other = anna.post("/api/workspaces", {"name": "Team B"}).json()["id"]
    target = anna.post(f"/api/workspaces/{other}/boards", {"name": "New"}).json()["id"]
    assert anna.post(f"/api/workspaces/{other}/members", {"email": "carla@example.test", "role": "viewer"}
                     ).status_code == 201
    assert carla.get(f"/api/boards/{board_id}/images/{image_id}").status_code == 200  # source visible
    assert carla.get(f"/api/boards/{target}/images/{image_id}").status_code == 404
    r = _copy(carla, target, board_id, image_id)
    assert r.status_code == 403
    assert anna.get(f"/api/boards/{target}/images/{image_id}").status_code == 404  # nothing copied


def test_copy_image_with_guessed_id_is_refused(board):
    """A guessed image ID fetches no image: neither a made-up one nor the ID of an image in someone else's board."""
    board_id, anna, _, _, dora = board
    other = anna.post("/api/workspaces", {"name": "Team B"}).json()["id"]
    target = anna.post(f"/api/workspaces/{other}/boards", {"name": "New"}).json()["id"]
    # Dora's image is stored only in Dora's board, which Anna cannot see
    dora_ws = dora.post("/api/workspaces", {"name": "Dora's"}).json()["id"]
    dora_board = dora.post(f"/api/workspaces/{dora_ws}/boards", {"name": "D"}).json()["id"]
    foreign = upload(dora, dora_board, "private.png", image_bytes("JPEG"), "image/jpeg").json()["imageId"]
    for guess in ("0" * 64, "f" * 64, foreign, "abc", foreign.upper()):
        r = _copy(anna, target, board_id, guess)
        assert r.status_code == 404 and r.json()["detail"]["code"] == "not_found", guess
    # the real ID of someone else's image answers exactly like a made-up one and ends up nowhere
    assert _copy(anna, target, board_id, foreign).json() == _copy(anna, target, board_id, "0" * 64).json()
    for b in (target, board_id):
        assert anna.get(f"/api/boards/{b}/images/{foreign}").status_code == 404


def test_role_change_while_joining_takes_effect(board, app, monkeypatch):  # noqa: F811
    """If the role changes between the role check and joining the room (the role_changed notification does not
    reach the connection yet at that point), the server closes the connection with 4409 instead of carrying on
    with the old write permission."""
    from sqlalchemy import update
    from test_workspaces import account_id

    from manypens.core.models import Membership

    board_id, anna, ben, carla, dora = board
    ben_id = uuid.UUID(account_id(ben))
    original = realtime.Hub.join

    async def join_after_demotion(self, bid, ws):
        with app.state.sessionmaker() as db, db.begin():
            db.execute(update(Membership).where(Membership.account_id == ben_id).values(role="viewer"))
        return await original(self, bid, ws)

    monkeypatch.setattr(realtime.Hub, "join", join_after_demotion)
    with pytest.raises(WebSocketDisconnect) as exc, ben.c.websocket_connect(f"/ws/boards/{board_id}",
                                                                           headers=ORIGIN) as conn:
        for _ in range(5):  # first the state (sync), then the close
            conn.receive_bytes()
    assert exc.value.code == realtime.CLOSE_ROLE_CHANGED
