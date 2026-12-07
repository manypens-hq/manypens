"""A board moves from one installation to another through a file in the format manypens-board/v1.

Two installations that share nothing: each has its own data directory and its own secret from
`manypens init`, its own database, and its own process of `manypens serve`. A board is drawn in the
first one over the realtime channel, the way the editor stores elements (every element type, a
group, bound arrows, labels, and an image), and exported. The first installation is stopped; the
file alone is imported into the second one as a new board. The board there has the same content:
every element with every field, the groups, the bindings, the order, and the image, byte for byte,
also as the second installation serves and stores it.

The source and the target are each an installation on SQLite in its data directory, or one on the
database of the test run (MP_TEST_DATABASE): on PostgreSQL the board moves from SQLite to PostgreSQL
and the other way around."""

from __future__ import annotations

import base64
import copy
import json
import re
import secrets
import subprocess
import tomllib
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

import jsonschema
import pytest
from board_tools import login, read_elements, write_elements
from conftest import (
    ADMIN_PASSWORD,
    MANYPENS_COMMAND,
    SQLITE,
    _db_url,
    _free_port,
    api_client,
    cli_environment,
    create_named_database,
    drop_named_database,
    start_serve,
    stop_serve,
)
from leftovers import database_name

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "schema" / "manypens-board-v1.json").read_text(encoding="utf-8"))
EXAMPLE = json.loads(
    (ROOT / "schema" / "examples" / "example-board.json").read_text(encoding="utf-8")
)
# The example has neither a turned nor a half transparent element; with one, a lost angle or a lost
# opacity shows in the comparison
_TURNED = next(el for el in EXAMPLE["elements"] if el["type"] == "text")
_TURNED["angle"], _TURNED["style"]["opacity"] = 0.5236, 0.5
FORMAT = "manypens-board/v1"
TYPES = {"rectangle", "ellipse", "diamond", "line", "arrow", "freehand", "text", "image"}
BINDINGS = ("startBinding", "endBinding")
ADMIN = "admin@example.test"
# From the data directory with SQLite to the database of the test run, and back where that is
# another one
DIRECTIONS = (
    [("sqlite", "sqlite")] if SQLITE else [("sqlite", "postgresql"), ("postgresql", "sqlite")]
)


@dataclass
class Installation:
    url: str
    data_dir: Path
    secret_key: str
    database: str  # sqlite or postgresql
    workspace_id: str
    stop: object


@contextmanager
def installation(tmp_path: Path, name: str, database: str) -> Iterator[Installation]:
    """`manypens init` and `manypens serve` in a data directory of its own, with the first admin
    account and a workspace. `database`: sqlite (the file in the data directory) or postgresql (an
    empty database of its own)."""
    data = tmp_path / name / "data"
    env = cli_environment(tmp_path / name / "home")
    env["MP_SMTP_HOST"] = ""  # no mail server: nothing here sends mail
    postgres = None
    if database == "postgresql":
        postgres = database_name("test", secrets.token_hex(4))
        create_named_database(postgres)
        env["MP_DATABASE_URL"] = _db_url(postgres)
    proc = None
    try:
        init = subprocess.run(
            [str(MANYPENS_COMMAND), "init", "--data-dir", str(data)],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert init.returncode == 0, init.stdout + init.stderr
        assert f"Database: {database}" in init.stdout, init.stdout
        port = _free_port()
        log = tmp_path / name / "serve.log"
        proc, url = start_serve(["--data-dir", str(data), "--port", str(port)], env, log, port)
        text = log.read_text()
        assert proc.poll() is None, text[-3000:]
        key = re.search(r"Setup key \(one-time, for the first admin account\): (\S+)", text)
        assert key, text[-3000:]
        with closing(api_client(url)) as admin:
            admin.post(
                "/api/setup",
                json={
                    "setupKey": key.group(1),
                    "email": ADMIN,
                    "name": f"Admin of {name}",
                    "password": ADMIN_PASSWORD,
                },
            ).raise_for_status()
            created = admin.post("/api/workspaces", json={"name": f"Team of {name}"})
            created.raise_for_status()
        config = tomllib.loads((data / "manypens.toml").read_text(encoding="utf-8"))

        def stop() -> None:
            stop_serve(proc)

        yield Installation(url, data, config["secret_key"], database, created.json()["id"], stop)
    finally:
        if proc is not None:
            stop_serve(proc)
        if postgres is not None:
            drop_named_database(postgres)


def moved(element: dict, ids: dict[str, str]) -> dict:
    """The element as it has to be in the target: with the new ids, its own and those of its
    bindings. The ids of its groups are compared apart (same_groups)."""
    out = copy.deepcopy(element)
    out["id"] = ids[out["id"]]
    for key in BINDINGS:
        if isinstance(out.get(key), dict):
            out[key]["elementId"] = ids[out[key]["elementId"]]
    del out["groupIds"]
    return out


def without_groups(element: dict) -> dict:
    return {k: v for k, v in element.items() if k != "groupIds"}


def same_groups(source: list[dict], target: list[dict]) -> None:
    """The same elements are grouped together: every group of the source is exactly one group of the
    target."""
    groups: dict[str, str] = {}
    for a, b in zip(source, target, strict=True):
        assert len(a["groupIds"]) == len(b["groupIds"]), (a, b)
        for old, new in zip(a["groupIds"], b["groupIds"], strict=True):
            assert groups.setdefault(old, new) == new, (a, b)
    assert len(set(groups.values())) == len(groups)
    assert groups, "the board has a group"


def same_board(source: dict, target: dict, ids: dict[str, str]) -> None:
    """The content of `target` is the one of `source`: the elements in the same order with every
    field (ids mapped by `ids`), the groups, and the images byte for byte."""
    assert target["format"] == source["format"] == FORMAT
    assert target["name"] == source["name"]
    assert sorted(ids) == sorted(el["id"] for el in source["elements"])
    assert len(set(ids.values())) == len(ids)
    assert not set(ids) & set(ids.values())
    assert [without_groups(el) for el in target["elements"]] == [
        moved(el, ids) for el in source["elements"]
    ]
    same_groups(source["elements"], target["elements"])
    assert target["images"] == source["images"]


def export(client, board_id: str) -> tuple[bytes, dict]:
    r = client.get(f"/api/boards/{board_id}/export")
    assert r.status_code == 200, r.text
    assert r.headers["X-Manypens-Skipped"] == "0"
    doc = r.json()
    jsonschema.Draft202012Validator(SCHEMA).validate(doc)
    return r.content, doc


def draw_the_example(source: Installation) -> str:
    """A board in `source` with the elements and the image of the example board, written over the
    realtime channel like the editor writes them (not through the import)."""
    client = login(source.url, ADMIN, ADMIN_PASSWORD)
    try:
        csrf = {"X-CSRF-Token": client.get("/api/session").json()["csrfToken"]}
        r = client.post(
            f"/api/workspaces/{source.workspace_id}/boards",
            json={"name": "Application flow"},
            headers=csrf,
        )
        assert r.status_code == 201, r.text
        board_id = r.json()["id"]
        write_elements(client, board_id, EXAMPLE["elements"], EXAMPLE["images"])
        assert len(read_elements(client, board_id)) == len(EXAMPLE["elements"])
    finally:
        client.close()
    return board_id


def check_the_export_of_the_source(doc: dict) -> None:
    """The exported file holds what was drawn: every element of the example with every field (the
    image under the id of its stored content), every element type, a group, bound arrows, labels,
    and one embedded image."""
    drawn = {el["id"]: el for el in EXAMPLE["elements"]}
    exported = {el["id"]: el for el in doc["elements"]}
    assert exported.keys() == drawn.keys()
    for key, el in drawn.items():
        ignore = {"imageId"} if el["type"] == "image" else set()
        assert {k: v for k, v in exported[key].items() if k not in ignore} == {
            k: v for k, v in el.items() if k not in ignore
        }
    assert {el["type"] for el in doc["elements"]} == TYPES
    assert any(el["groupIds"] for el in doc["elements"])
    assert any(el.get(key) for el in doc["elements"] for key in BINDINGS)
    assert any(el.get("label") for el in doc["elements"])
    (image,) = [el for el in doc["elements"] if el["type"] == "image"]
    assert list(doc["images"]) == [image["imageId"]]
    assert base64.b64decode(doc["images"][image["imageId"]]["data"])


@pytest.mark.parametrize(("source_database", "target_database"), DIRECTIONS)
def test_a_board_moves_to_another_installation_through_its_file(
    tmp_path, source_database, target_database
):
    with installation(tmp_path, "source", source_database) as source:
        board_id = draw_the_example(source)
        with closing(api_client(source.url)) as client:
            client.post(
                "/api/auth/login", json={"email": ADMIN, "password": ADMIN_PASSWORD}
            ).raise_for_status()
            file, exported = export(client, board_id)
        check_the_export_of_the_source(exported)
        ((image_id, embedded),) = exported["images"].items()
        stored = [p for p in (source.data_dir / "images").iterdir() if p.is_file()]
        assert [p.stem for p in stored] == [image_id]
        image = stored[0].read_bytes()
        assert base64.b64decode(embedded["data"]) == image
        source.stop()  # the file is all that reaches the target
        source_secret, source_data = source.secret_key, source.data_dir

    with installation(tmp_path, "target", target_database) as target:
        assert target.secret_key != source_secret
        assert target.data_dir != source_data
        assert not (target.data_dir / "images").exists() or not list(
            (target.data_dir / "images").iterdir()
        )
        with closing(api_client(target.url)) as client:
            client.post(
                "/api/auth/login", json={"email": ADMIN, "password": ADMIN_PASSWORD}
            ).raise_for_status()
            r = client.post(
                f"/api/workspaces/{target.workspace_id}/boards/import",
                content=file,
                headers={"Content-Type": "application/json"},
            )
            assert r.status_code == 201, r.text
            new = r.json()
            assert new["name"] == "Application flow"
            assert new["id"] != board_id
            assert new["imported"] == len(exported["elements"])
            _, arrived = export(client, new["id"])
            same_board(exported, arrived, new["ids"])
            # The image as the target serves it and as it stores it
            served = client.get(f"/api/boards/{new['id']}/images/{image_id}")
            assert served.status_code == 200
            assert served.content == image
            assert served.headers["content-type"] == embedded["mimeType"]
            # The board as a participant of the target reads it over the realtime channel
            live = read_elements(client, new["id"])
            assert sorted(live) == sorted(new["ids"].values())
        kept = [p for p in (target.data_dir / "images").iterdir() if p.is_file()]
        assert [p.stem for p in kept] == [image_id]
        assert kept[0].read_bytes() == image
