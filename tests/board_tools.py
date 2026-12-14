"""Read and write board content over the real realtime channel (for tests and manual checks).

Speaks the same Yjs protocol as the browser (/ws/boards/{id}) and stores elements the way the editor does. Embedded
images of a manypens-board/v1 document go through the image upload and its checks; afterwards their imageId is the
one of the re-encoded content.

  uv run python tests/board_tools.py dump --url http://127.0.0.1:8100 --email anna@... --password ... --board <id>
  uv run python tests/board_tools.py load --url ... --email ... --password ... --board <id> \
      schema/examples/reference-board.json
"""

import argparse
import base64
import json
import sys
from contextlib import contextmanager
from pathlib import Path

import httpx
from pycrdt import Doc, Map, YSyncMessageType, create_sync_message, create_update_message, handle_sync_message
from websockets.sync.client import connect

STYLE_KEYS = ("strokeColor", "fill", "strokeWidth", "strokeStyle", "opacity")


def login(url: str, email: str, password: str) -> httpx.Client:
    client = httpx.Client(base_url=url, timeout=10)
    csrf = client.get("/api/session").json()["csrfToken"]
    client.post("/api/auth/login", json={"email": email, "password": password},
                headers={"X-CSRF-Token": csrf}).raise_for_status()
    return client


def _csrf(client: httpx.Client) -> dict:
    return {"X-CSRF-Token": client.get("/api/session").json()["csrfToken"]}


@contextmanager
def channel(client: httpx.Client, board_id: str):
    """Connection with a completed sync; yields (connection, Doc). The answer with the whole board may be
    followed by updates made since it was built; a second request, answered after them, takes those in too.
    The second answer counts against the limit of answers per connection: on a board of several thousand
    elements it waits for that limit, and beyond about 6,000 the wait outlasts the timeout of 10 s."""
    base = str(client.base_url).rstrip("/")
    cookie = "; ".join(f"{k}={v}" for k, v in client.cookies.items())
    ws_url = base.replace("http", "ws", 1) + f"/ws/boards/{board_id}"
    with connect(ws_url, additional_headers={"Cookie": cookie}, origin=base, open_timeout=10) as ws:
        doc = Doc()
        first = ws.recv(timeout=10)
        ws.send(handle_sync_message(first[1:], doc))
        ws.send(create_sync_message(doc))
        while True:
            msg = ws.recv(timeout=10)
            if msg[0] == 0 and msg[1] == YSyncMessageType.SYNC_STEP2:
                handle_sync_message(msg[1:], doc)
                break
        ws.send(create_sync_message(doc))
        while True:
            msg = ws.recv(timeout=10)
            if msg[0] == 0 and msg[1] in (YSyncMessageType.SYNC_UPDATE, YSyncMessageType.SYNC_STEP2):
                handle_sync_message(msg[1:], doc)
            if msg[0] == 0 and msg[1] == YSyncMessageType.SYNC_STEP2:
                break
        yield ws, doc


def read_elements(client: httpx.Client, board_id: str) -> dict[str, dict]:
    with channel(client, board_id) as (_, doc):
        if "elements" not in doc.keys():
            return {}
        return doc.get("elements", type=Map).to_py()


def upload_images(client: httpx.Client, board_id: str, images: dict) -> dict[str, str]:
    """Uploads embedded images; returns old imageId -> new imageId."""
    mapping = {}
    for old_id, img in images.items():
        ext = img["mimeType"].split("/")[1]
        r = client.post(f"/api/boards/{board_id}/images", headers=_csrf(client),
                        files={"file": (f"image.{ext}", base64.b64decode(img["data"]), img["mimeType"])})
        r.raise_for_status()
        mapping[old_id] = r.json()["imageId"]
    return mapping


def write_elements(client: httpx.Client, board_id: str, elements: list[dict], images: dict | None = None) -> None:
    mapping = upload_images(client, board_id, images or {})
    with channel(client, board_id) as (ws, doc):
        if "elements" not in doc.keys():
            doc["elements"] = Map()
        target = doc.get("elements", type=Map)
        before = doc.get_state()
        with doc.transaction():
            for el in elements:
                fields = {k: v for k, v in el.items() if k != "style"}
                if "imageId" in fields:
                    fields["imageId"] = mapping.get(fields["imageId"], fields["imageId"])
                fields["style"] = Map({k: el["style"][k] for k in STYLE_KEYS})
                target[el["id"]] = Map(fields)
        ws.send(create_update_message(doc.get_update(before)))
        # Round trip: the answer to a new sync means the update has been processed and stored
        ws.send(create_sync_message(doc))
        while True:
            msg = ws.recv(timeout=10)
            if msg[0] == 0 and msg[1] == YSyncMessageType.SYNC_STEP2:
                break


def load_document(client: httpx.Client, board_id: str, path: Path) -> int:
    data = json.loads(path.read_text())
    write_elements(client, board_id, data["elements"], data.get("images"))
    return len(data["elements"])


def main(argv: list[str]) -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("command", choices=["dump", "load"])
    p.add_argument("file", nargs="?")
    p.add_argument("--url", required=True)
    p.add_argument("--email", required=True)
    p.add_argument("--password", required=True)
    p.add_argument("--board", required=True)
    a = p.parse_args(argv)
    client = login(a.url, a.email, a.password)
    if a.command == "dump":
        print(json.dumps(read_elements(client, a.board), ensure_ascii=False, indent=1))
    else:
        print(f"{load_document(client, a.board, Path(a.file))} elements written")


if __name__ == "__main__":
    main(sys.argv[1:])
