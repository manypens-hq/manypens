"""The images of a board are kept by the browser but checked again on every use.

GET /api/boards/{id}/images/{imageId} answers with `Cache-Control: private, no-cache` and the
image ID (the SHA-256 of the content) as its entity tag. A request whose If-None-Match names that
tag (also weak, in a list, or `*`) gets 304 without the content, but only after the permissions
are checked: whoever has lost access to the board (removed from the workspace, read link revoked)
gets the refusal, with a matching If-None-Match too. The same for the built-in image store, which
sends the file (with the time of the file), and for another store, whose content comes from
`load`.
"""

from __future__ import annotations

import io
import os
from collections.abc import Iterator
from dataclasses import dataclass
from email.utils import formatdate
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image as PilImage
from sqlalchemy.orm import Session as DbSession

from manypens.core import security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.images import ImageStore
from manypens.core.models import Account
from manypens.main import create_app

PASSWORD = "a-long-password"
OWNER, MEMBER = "ada@example.test", "bob@example.test"
OTHER_TAG = '"' + "0" * 64 + '"'


class MemoryImages(ImageStore):
    """An image store that is not the built-in one: no files, the content comes from `load`."""

    def __init__(self) -> None:
        self.kept: dict[str, bytes] = {}

    def save(self, name: str, content: bytes) -> None:
        self.kept.setdefault(name, content)

    def load(self, name: str) -> bytes | None:
        return self.kept.get(name)


@dataclass
class Board:
    owner: TestClient
    member: TestClient
    guest: TestClient
    workspace: str
    board: str
    member_id: str
    image: str
    content: bytes

    @property
    def path(self) -> str:
        return f"/api/boards/{self.board}/images/{self.image}"


def png() -> bytes:
    out = io.BytesIO()
    PilImage.new("RGB", (8, 8), (30, 120, 200)).save(out, "PNG")
    return out.getvalue()


def signed_in(client: TestClient, email: str) -> TestClient:
    token = client.get("/api/session").json()["csrfToken"]
    body = {"email": email, "password": PASSWORD}
    r = client.post("/api/auth/login", json=body, headers={"X-CSRF-Token": token})
    assert r.status_code == 200, r.text
    client.headers["X-CSRF-Token"] = r.json()["csrfToken"]
    return client


@pytest.fixture(params=["files", "another store"])
def board(request: pytest.FixtureRequest, clean_db: str, tmp_path: Path) -> Iterator[Board]:
    engine = make_engine(clean_db)
    try:
        with DbSession(engine) as db, db.begin():
            hashed = security.hash_password(PASSWORD)
            db.add(Account(email=OWNER, name="Ada", password_hash=hashed, is_admin=True))
            db.add(Account(email=MEMBER, name="Bob", password_hash=hashed))
    finally:
        engine.dispose()
    settings = Settings(
        database_url=clean_db,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        data_dir=tmp_path / "data",
        smtp_host="",
    )
    app = create_app(settings, announce_setup_key=False)
    if request.param == "another store":
        app.state.images = MemoryImages()
    with TestClient(app) as owner, TestClient(app) as member, TestClient(app) as guest:
        signed_in(owner, OWNER)
        signed_in(member, MEMBER)
        ws = owner.post("/api/workspaces", json={"name": "Team"}).json()["id"]
        r = owner.post(f"/api/workspaces/{ws}/members", json={"email": MEMBER, "role": "viewer"})
        assert r.status_code == 201, r.text
        member_id = next(m["accountId"] for m in r.json()["members"] if m["email"] == MEMBER)
        board_id = owner.post(f"/api/workspaces/{ws}/boards", json={"name": "Plan"}).json()["id"]
        content = png()
        files = {"file": ("dot.png", content, "image/png")}
        r = owner.post(f"/api/boards/{board_id}/images", files=files)
        assert r.status_code == 201, r.text
        image = r.json()["imageId"]
        if request.param == "files":
            assert (tmp_path / "data" / "images" / f"{image}.png").is_file()
        else:
            assert list(app.state.images.kept) == [f"{image}.png"]
        stored = owner.get(f"/api/boards/{board_id}/images/{image}").content
        yield Board(owner, member, guest, ws, board_id, member_id, image, stored)


def test_an_image_is_checked_again_on_every_use_with_its_id_as_the_entity_tag(
    board: Board,
) -> None:
    r = board.member.get(board.path)
    assert r.status_code == 200
    assert r.headers["cache-control"] == "private, no-cache"
    assert r.headers["etag"] == f'"{board.image}"'  # not one of the file (time and size)
    assert r.headers["content-type"] == "image/png"
    assert r.headers["x-content-type-options"] == "nosniff"
    # Pages of other origins cannot embed it
    assert r.headers["cross-origin-resource-policy"] == "same-origin"
    assert r.content == board.content


def test_the_built_in_store_sends_the_file_and_another_store_the_content_of_load(
    board: Board, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The built-in store keeps the image in a file, which is sent as it is: with the time of the
    file as Last-Modified, and without reading the image through `load`. Another store has no
    file; its content comes from `load`, and the answer has no time."""
    store = board.member.app.state.images
    file = store.file(f"{board.image}.png")
    if isinstance(store, MemoryImages):
        assert file is None
    else:
        assert file is not None

        def load(name: str) -> bytes | None:
            raise AssertionError(f"the image {name} was read with load instead of sent as a file")

        monkeypatch.setattr(store, "load", load)
    r = board.member.get(board.path)
    assert r.status_code == 200
    assert r.content == board.content
    assert r.headers["etag"] == f'"{board.image}"'
    if file is None:
        assert "last-modified" not in r.headers
    else:
        assert r.headers["last-modified"] == formatdate(file.stat().st_mtime, usegmt=True)


@pytest.mark.parametrize(
    "tags",
    [
        '"{id}"',
        'W/"{id}"',
        '"{other}", W/"{id}"',
        '  "{other}" ,"{id}"  ',
        "*",
    ],
    ids=["strong", "weak", "list with a weak tag", "list with spaces", "any"],
)
def test_a_matching_if_none_match_gets_304_without_content(board: Board, tags: str) -> None:
    header = tags.format(id=board.image, other=OTHER_TAG.strip('"'))
    r = board.member.get(board.path, headers={"If-None-Match": header})
    assert r.status_code == 304
    assert r.content == b""
    assert "content-length" not in r.headers or r.headers["content-length"] == "0"
    assert r.headers["etag"] == f'"{board.image}"'
    assert r.headers["cache-control"] == "private, no-cache"
    assert r.headers["cross-origin-resource-policy"] == "same-origin"


def test_if_none_match_in_several_field_lines_is_one_list(board: Board) -> None:
    headers = [("If-None-Match", OTHER_TAG), ("If-None-Match", f'W/"{board.image}"')]
    r = board.member.get(board.path, headers=headers)
    assert r.status_code == 304


@pytest.mark.parametrize(
    "tags",
    [OTHER_TAG, f"W/{OTHER_TAG}", '"{id}-gzip"', "{id}", '""'],
    ids=["another tag", "another weak tag", "a longer tag", "without quotes", "empty tag"],
)
def test_another_if_none_match_gets_the_image(board: Board, tags: str) -> None:
    r = board.member.get(board.path, headers={"If-None-Match": tags.format(id=board.image)})
    assert r.status_code == 200
    assert r.content == board.content
    assert r.headers["etag"] == f'"{board.image}"'


def test_an_unknown_image_is_not_found_also_with_any_tag(board: Board) -> None:
    path = f"/api/boards/{board.board}/images/{'1' * 64}"
    for header in ("*", f'"{"1" * 64}"'):
        r = board.member.get(path, headers={"If-None-Match": header})
        assert (r.status_code, r.json()["detail"]["code"]) == (404, "not_found")


def test_a_removed_member_gets_no_304(board: Board) -> None:
    tag = {"If-None-Match": f'"{board.image}"'}
    assert board.member.get(board.path, headers=tag).status_code == 304
    r = board.owner.delete(f"/api/workspaces/{board.workspace}/members/{board.member_id}")
    assert r.status_code == 200, r.text
    for headers in (tag, {"If-None-Match": "*"}, {}):
        r = board.member.get(board.path, headers=headers)
        assert (r.status_code, r.json()["detail"]["code"]) == (404, "not_found")
        assert "etag" not in r.headers
    assert board.owner.get(board.path, headers=tag).status_code == 304


def test_a_guest_gets_no_304_after_the_read_link_is_revoked(board: Board) -> None:
    link = board.owner.post(f"/api/boards/{board.board}/read-links").json()
    token = board.guest.get("/api/session").json()["csrfToken"]
    r = board.guest.post(
        "/api/read-links/open", json={"token": link["token"]}, headers={"X-CSRF-Token": token}
    )
    assert r.status_code == 200, r.text
    tag = {"If-None-Match": f'"{board.image}"'}
    first = board.guest.get(board.path)
    assert (first.status_code, first.content) == (200, board.content)
    assert board.guest.get(board.path, headers=tag).status_code == 304
    r = board.owner.delete(f"/api/boards/{board.board}/read-links/{link['id']}")
    assert r.status_code == 200, r.text
    for headers in (tag, {"If-None-Match": "*"}, {}):
        r = board.guest.get(board.path, headers=headers)
        assert (r.status_code, r.json()["detail"]["code"]) == (401, "not_authenticated")
        assert "etag" not in r.headers
