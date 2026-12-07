"""The ID of an image in a path (GET /api/boards/{id}/images/{imageId}, POST .../copy) is the
SHA-256 of its content in hexadecimal ($defs.imageId of the schema). Any other text there, a NUL
included, names no image: 404 not_found as for an unknown ID, for members and for guests with a
read link alike, on both databases (on PostgreSQL a NUL was an internal error, 500).
"""

from __future__ import annotations

import io

import httpx
from conftest import ADMIN_PASSWORD, Instance, api_client
from PIL import Image as PilImage

UNKNOWN = "0" * 64
NOT_IDS = {
    "NUL": "ab%00cd",
    "NUL in a full ID": "0" * 32 + "%00" + "0" * 31,
    "upper case": "A" * 64,
    "too short": "0" * 63,
    "C1 control": "%C2%85" + "0" * 63,
}


def png() -> bytes:
    out = io.BytesIO()
    PilImage.new("RGB", (8, 8), (200, 30, 30)).save(out, "PNG")
    return out.getvalue()


def answer(r: httpx.Response) -> tuple[int, str]:
    try:
        return r.status_code, r.json()["detail"]["code"]
    except ValueError:
        return r.status_code, r.text[:100]


def test_an_image_id_that_is_none_is_not_found(fresh_instance: Instance) -> None:
    admin = api_client(fresh_instance.url)
    guest = api_client(fresh_instance.url)
    try:
        setup = {"setupKey": fresh_instance.setup_key, "email": "admin@example.test", "name": "Ada"}
        r = admin.post("/api/setup", json={**setup, "password": ADMIN_PASSWORD})
        r.raise_for_status()
        ws = admin.post("/api/workspaces", json={"name": "Team"}).json()["id"]
        boards = f"/api/workspaces/{ws}/boards"
        source = admin.post(boards, json={"name": "Source"}).json()["id"]
        target = admin.post(boards, json={"name": "Target"}).json()["id"]
        files = {"file": ("dot.png", png(), "image/png")}
        image = admin.post(f"/api/boards/{source}/images", files=files).json()["imageId"]
        token = admin.post(f"/api/boards/{source}/read-links").json()["token"]
        guest.post("/api/read-links/open", json={"token": token}).raise_for_status()

        def copy(image_id: str) -> httpx.Response:
            path = f"/api/boards/{target}/images/{image_id}/copy"
            return admin.post(path, json={"sourceBoardId": source})

        # the image itself, for the member and the guest, and its copy into another board
        assert admin.get(f"/api/boards/{source}/images/{image}").status_code == 200
        assert guest.get(f"/api/boards/{source}/images/{image}").status_code == 200
        assert answer(admin.get(f"/api/boards/{source}/images/{UNKNOWN}")) == (404, "not_found")
        for what, image_id in NOT_IDS.items():
            path = f"/api/boards/{source}/images/{image_id}"
            assert answer(admin.get(path)) == (404, "not_found"), (what, "member")
            assert answer(guest.get(path)) == (404, "not_found"), (what, "guest")
            assert answer(copy(image_id)) == (404, "not_found"), (what, "copy")
        assert copy(image).status_code == 200
        assert admin.get(f"/api/boards/{target}/images/{image}").status_code == 200
    finally:
        guest.close()
        admin.close()
