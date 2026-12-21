"""The MCP tools of Draw for boards and images, and its drawing guide:

- draw_create_board, draw_rename_board, draw_copy_board, draw_upload_image follow the rules of the
  web interface: the role of the key (an editor key changes, a viewer key does not), the workspace
  of the key (a board of another one is not found), the key itself (a revoked one is refused), the
  name rules (spaces removed, 1 to 100 characters), and the quotas of the quota policy (an image
  like an upload, a copy like an import of the board as a file);
- a copy holds every element and image, and is independent of its original: changes to one do not
  reach the other, and its images stay when the original is deleted;
- an uploaded image is checked by its content, gets an imageId that draw_create_elements takes, and
  draw_render_png shows it;
- every call is in the action log with its actor, MCP tool, target, and result, and reports its
  events (draw.board.created, draw.board.renamed, draw.image.uploaded) with the key as the actor;
- the annotations say what the tools do; the prompt draw_guide is listed and served, and the
  instructions of the server carry the short guide;
- agents read the guide with the tool draw_get_guide (the text of the prompt, for every key, in the
  action log, no quota), and the instructions and draw_create_elements point to it.

The instance runs with a quota policy of its own (small images and imports, with messages of
their own) and a receiver that writes every event to a file.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import os
import re
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import ADMIN_PASSWORD, Instance, _instance, api_client, invitation_token
from mcp_client import Agent, image_of, text_of
from PIL import Image
from pycrdt import Doc, Map
from sqlalchemy.orm import Session as DbSession
from tool_site import STANDIN, distribution, recorded

from manypens.core.db import make_engine
from manypens.draw import guide
from manypens.draw.agent_edits import measure_text
from manypens.draw.boardio import FORMAT
from manypens.draw.limits import schema
from manypens.draw.models import Board, BoardUpdate

IMAGE_BYTES = 3000
# Images of a workspace with room for large requests (BOARD_TEST_ROOMY): their requests may have
# more than 4 MiB
ROOMY_IMAGE_BYTES = 6_000_000
IMAGE_MESSAGE = "Images in this test are at most 3 kB."
DOCUMENT_BYTES = 4000
DOCUMENT_MESSAGE = "Boards in this test are at most 4 kB as a file."
IMPORT_BYTES = 9000
IMPORT_MESSAGE = "Boards in this test are at most 9 kB as a file with their images."
POLICY = f"""
import json, os, threading
from pathlib import Path
from manypens.extensions import Limit, QuotaPolicy

LIMITS = {{
    "draw.image_bytes": Limit({IMAGE_BYTES}, {IMAGE_MESSAGE!r}),
    "draw.import_document_bytes": Limit({DOCUMENT_BYTES}, {DOCUMENT_MESSAGE!r}),
    "draw.import_bytes": Limit({IMPORT_BYTES}, {IMPORT_MESSAGE!r}),
}}
ROOMY = Limit({ROOMY_IMAGE_BYTES})
LOCK = threading.Lock()


class Small(QuotaPolicy):
    def __init__(self, settings):
        self.file = Path(os.environ["BOARD_TEST_QUOTAS"])
        self.broken = Path(os.environ["BOARD_TEST_BROKEN"])
        self.roomy = Path(os.environ["BOARD_TEST_ROOMY"])

    def limit(self, quota):
        with LOCK, self.file.open("a", encoding="utf-8") as out:
            out.write(json.dumps([quota.name, quota.workspace_id, quota.account_id]) + "\\n")
        broken = self.broken.read_text().split()
        if quota.name == "draw.image_bytes" and quota.workspace_id in broken:
            raise RuntimeError("The test policy fails for this workspace")
        roomy = self.roomy.read_text().split()
        if quota.name == "draw.image_bytes" and quota.workspace_id in roomy:
            return ROOMY
        return LIMITS.get(quota.name, Limit(quota.limit))
"""
NEW_TOOLS = {
    "draw_create_board": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    "draw_rename_board": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
    "draw_copy_board": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    "draw_upload_image": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
}


@dataclass
class Site:
    instance: Instance
    admin: httpx.Client
    events: Path
    quotas: Path
    broken: Path
    roomy: Path

    @property
    def url(self) -> str:
        return self.instance.url

    def events_of(self, name: str, at_least: int = 0, **match: str) -> list[dict]:
        """The data of the events `name` whose fields have the given values (IDs as text), once
        at least `at_least` of them are written."""

        def matching(events: list[dict]) -> list[dict]:
            return [
                e["data"]
                for e in events
                if e["name"] == name and all(_field(e["data"], k) == v for k, v in match.items())
            ]

        return matching(recorded(self.events, lambda events: len(matching(events)) >= at_least))


def _field(data: dict, path: str) -> Any:
    for part in path.split("."):
        data = data.get(part) if isinstance(data, dict) else None
    return data


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    tmp = tmp_path_factory.mktemp("boards")
    entry_points = {"quota.small": "boardquota:Small", "events.recorder": "standin.sinks:Recorder"}
    packages = distribution(
        tmp / "site", "manypens-boardtests", entry_points, [STANDIN], {"boardquota": POLICY}
    )
    events, quotas = tmp / "events.jsonl", tmp / "quotas.jsonl"
    broken, roomy = tmp / "broken.txt", tmp / "roomy.txt"
    for path in (events, quotas, broken, roomy):
        path.touch()
    env = {
        "PYTHONPATH": os.pathsep.join(
            p for p in (str(packages), os.environ.get("PYTHONPATH")) if p
        ),
        "MP_DATA_DIR": str(tmp / "data"),
        "MP_SMTP_HOST": "",
        "MP_QUOTA": "small",
        "MP_EVENTS": "recorder",
        # One administrator does everything of the module: more than the default limit of requests
        "MP_API_RATE_LIMIT": "100000",
        "STANDIN_EVENTS": str(events),
        "BOARD_TEST_QUOTAS": str(quotas),
        # Workspaces for which the policy fails on draw.image_bytes, one ID per line
        "BOARD_TEST_BROKEN": str(broken),
        # Workspaces with images of ROOMY_IMAGE_BYTES, one ID per line
        "BOARD_TEST_ROOMY": str(roomy),
    }
    for instance in _instance(tmp, env):
        admin = api_client(instance.url)
        setup = {
            "setupKey": instance.setup_key,
            "email": "admin@example.test",
            "name": "Ada Admin",
            "password": ADMIN_PASSWORD,
        }
        admin.post("/api/setup", json=setup).raise_for_status()
        yield Site(instance, admin, events, quotas, broken, roomy)
        admin.close()


@dataclass
class Team:
    """A workspace of the administrator with a board, an editor key, a viewer key, and a second
    workspace with a board of its own."""

    ws: str
    board: str
    other_ws: str
    other_board: str
    editor: Agent
    viewer: Agent
    editor_key: dict
    site: Site

    def board_named(self, name: str) -> str:
        r = self.site.admin.post(f"/api/workspaces/{self.ws}/boards", json={"name": name})
        r.raise_for_status()
        return r.json()["id"]

    def log(self) -> list[dict]:
        r = self.site.admin.get(f"/api/workspaces/{self.ws}/agent-log")
        r.raise_for_status()
        return r.json()["actions"]

    def boards(self, ws: str | None = None) -> dict[str, str]:
        r = self.site.admin.get(f"/api/workspaces/{ws or self.ws}")
        r.raise_for_status()
        return {b["id"]: b["name"] for b in r.json()["boards"]}


def key(site: Site, ws: str, role: str) -> dict:
    body = {"name": f"{role.title()} agent", "role": role, "expiresInDays": 1}
    r = site.admin.post(f"/api/workspaces/{ws}/keys", json=body)
    r.raise_for_status()
    return r.json()


@pytest.fixture
def team(site: Site) -> Team:
    admin = site.admin
    ws = admin.post("/api/workspaces", json={"name": f"Team {uuid.uuid4().hex[:6]}"}).json()["id"]
    other = admin.post("/api/workspaces", json={"name": "Other team"}).json()["id"]
    board = admin.post(f"/api/workspaces/{ws}/boards", json={"name": "Plan"}).json()["id"]
    other_board = admin.post(f"/api/workspaces/{other}/boards", json={"name": "Secret"}).json()
    editor = key(site, ws, "editor")
    viewer = key(site, ws, "viewer")
    return Team(
        ws,
        board,
        other,
        other_board["id"],
        Agent(site.url, editor["key"]),
        Agent(site.url, viewer["key"]),
        editor,
        site,
    )


def ok(result: Any) -> dict:
    assert not result.is_error, text_of(result)
    return result.structured_content


def refused(result: Any, *parts: str) -> str:
    assert result.is_error
    text = text_of(result)
    for part in parts:
        assert part in text, text
    return text


def png(size: int, color: tuple[int, int, int] = (255, 0, 0), noise: bool = False) -> bytes:
    if noise:
        image = Image.frombytes("RGB", (size, size), os.urandom(size * size * 3))
    else:
        image = Image.new("RGB", (size, size), color)
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def jpeg(size: int) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (size, size), (0, 0, 255)).save(out, "JPEG")
    return out.getvalue()


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def center(png_bytes: bytes | None) -> tuple[int, ...]:
    assert png_bytes is not None
    with Image.open(io.BytesIO(png_bytes)) as image:
        rgb = image.convert("RGB")
        return rgb.getpixel((rgb.width // 2, rgb.height // 2))


def revoked_call(team: Team, tool: str, args: dict) -> int:
    """The status of a call of `tool` with the editor key of the team (after it was revoked)."""
    headers = {
        "Accept": "application/json, text/event-stream",
        "Authorization": f"Bearer {team.editor_key['key']}",
    }
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": tool, "arguments": args},
    }
    return httpx.post(f"{team.site.url}/mcp", json=body, headers=headers, timeout=30).status_code


def entry(team: Team, action: str) -> dict:
    """The newest entry of the action log for the MCP tool `action`."""
    return next(a for a in team.log() if a["action"] == action)


# --- Listing: tools, annotations, prompt, instructions -------------------------------------------


def test_the_new_tools_and_the_guide_are_listed(team: Team) -> None:
    tools = {t.name: t for t in team.editor.tool_list()}
    assert set(NEW_TOOLS) <= set(tools)
    for name, hints in NEW_TOOLS.items():
        annotations = tools[name].annotations.model_dump(by_alias=True, exclude_none=True)
        assert annotations == hints, name
    assert "draw_delete_board" not in tools  # boards are not deleted over MCP
    prompts = {p.name: p for p in team.viewer.prompts()}
    assert set(prompts) == {"draw_guide"}
    assert prompts["draw_guide"].description == guide.DESCRIPTION
    messages = team.viewer.prompt("draw_guide").messages
    assert [m.content.text for m in messages] == [guide.GUIDE]
    assert guide.SHORT in (team.viewer.instructions() or "")


def test_the_tool_draw_get_guide_gives_the_text_of_the_prompt_to_every_key(
    team: Team, site: Site
) -> None:
    """Agents call tools, not prompts: the guide is a read-only tool as well, with the very text
    of the prompt draw_guide (one source), for a viewer key as for an editor key. Every call is in
    the action log like the call of another reading tool (no target), and asks no quota."""
    tools = {t.name: t for t in team.viewer.tool_list()}
    # first in the list after those of the platform (agent_*): the tool to call first
    assert next(t for t in tools if t.startswith("draw_")) == "draw_get_guide"
    listed = tools["draw_get_guide"]
    assert listed.description == guide.TOOL_DESCRIPTION
    assert set(listed.input_schema.get("properties", {})) == {"agent_token"}  # added to every tool
    assert listed.annotations.model_dump(by_alias=True, exclude_none=True) == {
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
    }
    prompt = [m.content.text for m in team.viewer.prompt("draw_guide").messages]
    asked_before = len(site.quotas.read_text(encoding="utf-8").splitlines())
    for agent, key_id in (
        (team.viewer, None),
        (team.editor, team.editor_key["id"]),
    ):
        result = agent.call("draw_get_guide")
        assert not result.is_error, text_of(result)
        assert [c.type for c in result.content] == ["text"]
        assert [text_of(result)] == prompt == [guide.guide()]
        assert result.structured_content is None
        logged = entry(team, "draw_get_guide")
        assert (logged["actorKind"], logged["tool"], logged["result"]) == ("key", "draw", "ok")
        assert (logged["targetId"], logged["targetName"], logged["message"]) == (None,) * 3
        if key_id is not None:
            assert logged["actorId"] == key_id
    assert [a["action"] for a in team.log()][:2] == ["draw_get_guide"] * 2
    called = site.events_of("core.mcp.called", 2, action="draw_get_guide", workspace_id=team.ws)
    assert [(c["result"], c["target"]) for c in called] == [("ok", None)] * 2
    assert len(site.quotas.read_text(encoding="utf-8").splitlines()) == asked_before
    # A revoked key reads no guide either
    r = team.site.admin.delete(f"/api/workspaces/{team.ws}/keys/{team.editor_key['id']}")
    r.raise_for_status()
    assert revoked_call(team, "draw_get_guide", {}) == 401


def test_the_instructions_and_draw_create_elements_point_to_the_tool_of_the_guide(
    team: Team,
) -> None:
    """An agent learns about the guide where it looks before it draws: the instructions of the
    server and the description of draw_create_elements name the tool draw_get_guide (an agent
    cannot call the prompt, so no text for agents names it)."""
    instructions = team.viewer.instructions() or ""
    assert "draw_get_guide gives the whole guide with an example; read it before you draw" in (
        instructions
    )
    assert "draw_render_png, draw_get_guide) but not change" in instructions
    tools = {t.name: t for t in team.editor.tool_list()}
    create = tools["draw_create_elements"]
    assert "read the drawing guide with draw_get_guide" in create.description
    elements = create.input_schema["properties"]["elements"]["description"]
    assert "see draw_get_guide)" in elements
    texts = [instructions] + [
        text for t in tools.values() for text in (t.description, json.dumps(t.input_schema))
    ]
    assert not [t for t in texts if re.search(r"\bdraw_guide\b", t)]


def json_objects(text: str) -> list[tuple[int, int, Any]]:
    """Every outermost JSON object in the text, with where it starts and ends."""
    found, depth, start = [], 0, 0
    for i, char in enumerate(text):
        if char == "{":
            start = i if depth == 0 else start
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                found.append((start, i + 1, json.loads(text[start : i + 1])))
    return found


def schema_branches(node: dict) -> Iterator[dict]:
    """The node of the board schema and the nodes it refers to or combines (allOf, oneOf, anyOf)."""
    if "$ref" in node:
        node = schema()["$defs"][node["$ref"].rsplit("/", 1)[1]]
    yield node
    for part in ("allOf", "oneOf", "anyOf"):
        for branch in node.get(part, []):
            yield from schema_branches(branch)


def unknown_fields(value: Any, nodes: list[dict], path: str = "") -> list[str]:
    """The field paths of `value` that the schema nodes do not have at their place."""
    branches = [b for n in nodes for b in schema_branches(n)]
    if isinstance(value, dict):
        unknown = []
        for name, inner in value.items():
            fields = [b["properties"][name] for b in branches if name in b.get("properties", {})]
            if fields:
                unknown += unknown_fields(inner, fields, f"{path}.{name}")
            else:
                unknown.append(f"{path}.{name}".lstrip("."))
        return unknown
    if isinstance(value, list):
        items = [b["items"] for b in branches if isinstance(b.get("items"), dict)]
        return [
            u for i, inner in enumerate(value) for u in unknown_fields(inner, items, f"{path}[{i}]")
        ]
    return []


def guide_fields(snippet: dict) -> list[str]:
    """Unknown fields of a JSON object of the guide: the arguments of draw_create_elements (with
    "elements") against the whole board, anything else against one element."""
    node = schema() if "elements" in snippet else {"$ref": "#/$defs/element"}
    return unknown_fields(snippet, [node])


def short_guide_paths() -> list[str]:
    """The field names and paths the short guide lists in parentheses, such as style.fill."""
    items = (
        item
        for group in re.findall(r"\(([^)]*)\)", guide.SHORT)
        for item in re.split(r",\s*|\s+and\s+", group)
    )
    return [item for item in items if re.fullmatch(r"[A-Za-z]+(?:\.[A-Za-z]+)*", item)]


def nested(path: str) -> dict:
    """The object a field path names, such as {"style": {"fill": None}} for style.fill."""
    value: Any = None
    for part in reversed(path.split(".")):
        value = {part: value}
    return value


def test_the_guide_uses_the_fields_of_the_format_at_their_place() -> None:
    objects = json_objects(guide.GUIDE)
    assert len(objects) >= 5
    for _, _, snippet in objects:
        assert guide_fields(snippet) == [], snippet
    # Every field the guide names in quotes is inside one of these objects, so none goes unchecked
    for field in re.finditer(r'"[A-Za-z]+":', guide.GUIDE):
        assert any(start < field.start() < end for start, end, _ in objects), field.group()
    # The field names and paths the short guide lists in parentheses are fields of an element at
    # their place: a style property only as style.<name>
    paths = short_guide_paths()
    assert {"style.fill", "style.strokeColor", "startBinding", "endBinding"} <= set(paths), paths
    for path in paths:
        assert guide_fields(nested(path)) == [], path
    # The check finds a fill or a stroke color outside the style, and a misspelled field
    fill = {"color": "#a5d8ff", "pattern": "solid"}
    assert guide_fields({"type": "rectangle", "fill": fill}) == ["fill"]
    assert guide_fields({"strokeColor": "#1e1e1e"}) == ["strokeColor"]
    assert guide_fields({"style": {"fill": {"colour": "#a5d8ff"}}}) == ["style.fill.colour"]
    assert guide_fields({"elements": [{"style": {"stroke": "#000000"}}]}) == [
        "elements[0].style.stroke"
    ]


def test_the_short_guide_does_not_forbid_the_bends_the_guide_teaches() -> None:
    # The guide leads an arrow around a corner with the points of its bends in addition to both
    # bindings
    bends = [
        s
        for _, _, s in json_objects(guide.GUIDE)
        if s.get("type") == "arrow" and len(s.get("points", [])) > 2
    ]
    assert bends, "the guide shows no arrow with bends"
    # Every part of the short guide that speaks of points allows them for bends and forbids them
    # only for a straight arrow, if at all; an agent that reads only the short guide draws by it
    clauses = [c for c in re.split(r"[;.]\s*", guide.SHORT) if re.search(r"\bpoints?\b", c)]
    assert clauses, "the short guide does not say how to lead an arrow around a corner"
    for clause in clauses:
        assert re.search(r"\b(bends?|corners?)\b", clause), clause
        negation = re.search(r"\b(no|without|never|not)\b", clause)
        assert not negation or "straight" in clause, clause


def test_the_example_of_the_guide_draws_as_it_says(team: Team) -> None:
    tools = {t.name: t for t in team.editor.tool_list()}
    named = set(re.findall(r"\bdraw_[a-z_]+", guide.GUIDE + guide.SHORT))
    assert named <= set(tools) | {guide.NAME}, named - set(tools)
    assert {"element_ids", "area"} <= set(tools["draw_render_png"].input_schema["properties"])
    example = next(s for _, _, s in json_objects(guide.GUIDE) if "elements" in s)
    board = team.board_named("Guide example")
    result = team.editor.call("draw_create_elements", {"board_id": board, **example})
    assert not result.is_error, text_of(result)
    stored = ok(team.editor.call("draw_read_board", {"board_id": board}))["board"]["elements"]
    step, decision, arrow = (
        next(e for e in stored if e["type"] == t) for t in ("rectangle", "diamond", "arrow")
    )
    assert step["style"]["fill"] == {"color": "#a5d8ff", "pattern": "solid"}
    assert step["label"]["text"] == "Order received"
    assert decision["label"]["text"] == "Paid?"
    assert arrow["startBinding"] == {"elementId": step["id"], "anchor": [1, 0.5]}
    assert arrow["endBinding"] == {"elementId": decision["id"], "anchor": [0, 0.5]}
    assert arrow["label"]["text"] == "check"
    # Bound at the middle of the right side of the step and of the left side of the decision
    start = (arrow["x"] + arrow["points"][0][0], arrow["y"] + arrow["points"][0][1])
    end = (arrow["x"] + arrow["points"][-1][0], arrow["y"] + arrow["points"][-1][1])
    assert 180 <= start[0] < 190
    assert start[1] == pytest.approx(40)
    assert 290 < end[0] <= 300
    assert end[1] == pytest.approx(40)


def test_the_bent_arrow_of_the_guide_keeps_its_bend(team: Team) -> None:
    """The guide leads an arrow around a corner with the points of its bends in addition to both
    bindings: the bound ends move onto the shapes, the bend stays where it is, also when a shape
    moves. The points of the example are relative to x, y of the arrow, as the guide says: the
    first one is [0, 0]."""
    bent = next(
        s for _, _, s in json_objects(guide.GUIDE) if s.get("type") == "arrow" and "points" in s
    )
    assert "points of its bends in addition to both bindings, relative to its x, y" in guide.GUIDE
    assert len(bent["points"]) == 3
    assert bent["points"][0] == [0, 0]
    x, y = bent["x"], bent["y"]
    corner = [x + bent["points"][1][0], y + bent["points"][1][1]]
    last = [x + bent["points"][2][0], y + bent["points"][2][1]]
    # A shape above the first point, and one to the right of the last point
    above = {"id": "a", "type": "rectangle", "x": x - 80, "y": y - 80, "width": 160, "height": 80}
    right = {
        "id": "b",
        "type": "rectangle",
        "x": last[0],
        "y": last[1] - 40,
        "width": 180,
        "height": 80,
    }
    arrow = {
        **bent,
        "startBinding": {"elementId": "a", "anchor": [0.5, 1]},
        "endBinding": {"elementId": "b", "anchor": [0, 0.5]},
    }
    board = team.board_named("Bent arrow")
    created = team.editor.call(
        "draw_create_elements", {"board_id": board, "elements": [above, right, arrow]}
    )
    assert not created.is_error, text_of(created)

    def stored() -> tuple[dict, list[list[float]]]:
        elements = ok(team.editor.call("draw_read_board", {"board_id": board}))["board"]["elements"]
        found = next(e for e in elements if e["type"] == "arrow")
        return found, [[found["x"] + px, found["y"] + py] for px, py in found["points"]]

    found, points = stored()
    assert len(points) == 3
    assert points[0] == pytest.approx([x, y + 4])  # on the bottom of the shape above, 4 units off
    assert points[1] == pytest.approx(corner)
    assert points[2] == pytest.approx([last[0] - 4, last[1]])  # on the left side of the other
    shape = found["endBinding"]["elementId"]
    moved = team.editor.call(
        "draw_update_elements",
        {"board_id": board, "elements": [{"id": shape, "y": right["y"] + 40}]},
    )
    assert not moved.is_error, text_of(moved)
    _, points = stored()
    assert points[1] == pytest.approx(corner)  # the bend stays
    assert points[2] == pytest.approx([last[0] - 4, last[1] + 40])  # the end follows the shape


@pytest.mark.parametrize(
    "label", ["Paid?", "Payment ok?", "Is the order complete?", "Retry\nlater?"]
)
def test_a_diamond_of_the_size_in_the_guide_holds_its_label(label: str) -> None:
    """The rule of the guide for a diamond (0.8 x font size per character plus 40 wide, 120 high
    for one line and 60 more per further line) leaves the measured label inside the diamond: a
    box of w x h fits a diamond of W x H around the same center if w / W + h / H <= 1. The rule
    is not much larger than needed either: the label takes more than half of that room."""
    rule = "about 0.8 x font size per character plus 40 wide and 120 high for one line, 60 more"
    assert rule in guide.GUIDE
    lines = label.split("\n")
    width = 0.8 * 20 * max(len(line) for line in lines) + 40
    height = 120 + 60 * (len(lines) - 1)
    text = measure_text(label, 20)
    assert 0.55 < text["width"] / width + text["height"] / height <= 1
    # The decision of the example has this size
    example = next(s for _, _, s in json_objects(guide.GUIDE) if "elements" in s)
    decision = next(e for e in example["elements"] if e["type"] == "diamond")
    assert (decision["width"], decision["height"]) == (0.8 * 20 * len(decision["label"]) + 40, 120)


# --- draw_create_board ----------------------------------------------------------------------------


def test_an_editor_key_creates_a_board(team: Team, site: Site) -> None:
    result = ok(team.editor.call("draw_create_board", {"name": "  Roadmap 2027  "}))
    board = result["id"]
    assert result == {"id": board, "name": "Roadmap 2027", "url": f"{site.url}/draw/b/{board}"}
    assert team.boards()[board] == "Roadmap 2027"
    listed = ok(team.editor.call("draw_list_boards"))["boards"]
    assert board in {b["id"] for b in listed}
    assert ok(team.editor.call("draw_read_board", {"board_id": board}))["board"]["elements"] == []
    # A second board of the same name is a board of its own
    again = ok(team.editor.call("draw_create_board", {"name": "Roadmap 2027"}))["id"]
    assert again != board
    logged = entry(team, "draw_create_board")
    assert logged["targetId"] == again
    assert logged["targetName"] == "Roadmap 2027"
    assert logged["actorKind"] == "key"
    assert logged["actorId"] == team.editor_key["id"]
    assert logged["tool"] == "draw"
    assert logged["result"] == "ok"
    created = site.events_of("draw.board.created", 1, **{"board.id": board})
    assert created == [
        {
            "actor": {"kind": "key", "id": team.editor_key["id"], "name": "Editor agent"},
            "workspace_id": team.ws,
            "board": {"id": board, "name": "Roadmap 2027"},
        }
    ]
    called = site.events_of(
        "core.mcp.called", 1, **{"target.id": board, "action": "draw_create_board"}
    )
    assert [c["result"] for c in called] == ["ok"]


@pytest.mark.parametrize(
    ("name", "valid"),
    [("", False), ("   ", False), ("x" * 101, False), (" " + "x" * 100 + " ", True)],
    ids=["empty", "spaces", "101 characters", "100 characters with spaces"],
)
def test_the_name_of_a_new_board_follows_the_rules_of_the_web_interface(
    team: Team, name: str, valid: bool
) -> None:
    before = team.boards()
    result = team.editor.call("draw_create_board", {"name": name})
    web = team.site.admin.post(f"/api/workspaces/{team.ws}/boards", json={"name": name})
    assert web.status_code == (201 if valid else 422)
    if valid:
        assert ok(result)["name"] == name.strip()
        return
    refused(result, "1 to 100 characters", "Nothing changed")
    assert team.boards() == before
    logged = entry(team, "draw_create_board")
    assert logged["result"] == "invalid"
    assert logged["targetId"] is None


CONTROL_NAMES = {
    "NUL": "Plan\x00B",
    "tab": "Plan\tB",
    "line break": "Plan\nB",
    "carriage return": "Plan\rB",
    "DEL": "Plan\x7fB",
    "C1 control": "Plan\x85B",
}


@pytest.mark.parametrize("name", CONTROL_NAMES.values(), ids=CONTROL_NAMES.keys())
def test_a_name_with_a_control_character_is_refused_everywhere(team: Team, name: str) -> None:
    """On PostgreSQL a NUL in a name was an internal error; every control character is refused,
    in the web interface (422 with its code) and over MCP (an error that says why)."""
    admin = team.site.admin
    boards, before = f"/api/workspaces/{team.ws}/boards", team.boards()
    refusals = [
        admin.post(boards, json={"name": name}),
        admin.patch(f"/api/boards/{team.board}", json={"name": name}),
        admin.post("/api/workspaces", json={"name": name}),
        admin.post(f"{boards}/import", json={"format": FORMAT, "name": name, "elements": []}),
    ]
    for r in refusals:
        assert (r.status_code, r.json()) == (422, {"detail": {"code": "name_control_characters"}})
    why = "without control characters"
    for tool, args in [
        ("draw_create_board", {"name": name}),
        ("draw_rename_board", {"board_id": team.board, "name": name}),
        ("draw_copy_board", {"board_id": team.board, "name": name}),
    ]:
        refused(team.editor.call(tool, args), why, "Nothing changed")
        logged = entry(team, tool)
        assert logged["result"] == "invalid"
        assert why in logged["message"]
    assert team.boards() == before
    # Around the name, white space and line breaks are removed as before
    assert (
        ok(team.editor.call("draw_create_board", {"name": "\n Plan B\t\r\n"}))["name"] == "Plan B"
    )


def test_a_name_with_an_unpaired_surrogate_is_refused(team: Team) -> None:
    """JSON can carry half of a surrogate pair (\\ud800), which no database stores as text: the
    check of the request refuses it before the name rule (REST), and MCP answers with an error."""
    body = b'{"name": "Plan \\ud800"}'
    headers = {"Content-Type": "application/json"}
    for r in [
        team.site.admin.post(f"/api/workspaces/{team.ws}/boards", content=body, headers=headers),
        team.site.admin.patch(f"/api/boards/{team.board}", content=body, headers=headers),
    ]:
        assert (r.status_code, r.json()["detail"]["code"]) == (422, "validation_error")
    assert team.boards()[team.board] == "Plan"
    call = (
        b'{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": '
        b'"draw_create_board", "arguments": {"name": "Plan \\ud800"}}}'
    )
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {team.editor_key['key']}",
    }
    r = httpx.post(f"{team.site.url}/mcp", content=call, headers=headers, timeout=30)
    assert r.status_code == 400
    assert r.json()["error"]["code"] == -32700  # parse error of the MCP SDK
    # An imported file is read with the JSON parser of Python, which keeps the half pair: the name
    # rule refuses it
    doc = b'{"format": "manypens-board/v1", "name": "Plan \\ud800", "elements": []}'
    before = team.boards()
    json_type = {"Content-Type": "application/json"}
    r = team.site.admin.post(
        f"/api/workspaces/{team.ws}/boards/import", content=doc, headers=json_type
    )
    assert (r.status_code, r.json()) == (422, {"detail": {"code": "name_control_characters"}})
    assert team.boards() == before


# Characters that are no control characters (category Cc) but that a name must not hold either:
# they break its line or reorder the text around it
DIRECTION_NAMES = {
    "line separator": "Plan\N{LINE SEPARATOR}B",
    "paragraph separator": "Plan\N{PARAGRAPH SEPARATOR}B",
    "left-to-right embedding": "Plan \N{LEFT-TO-RIGHT EMBEDDING}B",
    "right-to-left embedding": "Plan \N{RIGHT-TO-LEFT EMBEDDING}B",
    "pop directional formatting": "Plan B\N{POP DIRECTIONAL FORMATTING}",
    "left-to-right override": "Plan \N{LEFT-TO-RIGHT OVERRIDE}B",
    "right-to-left override": "Plan \N{RIGHT-TO-LEFT OVERRIDE}fdp.exe",
    "left-to-right isolate": "Plan \N{LEFT-TO-RIGHT ISOLATE}B",
    "right-to-left isolate": "Plan \N{RIGHT-TO-LEFT ISOLATE}B",
    "first strong isolate": "Plan \N{FIRST STRONG ISOLATE}B",
    "pop directional isolate": "Plan B\N{POP DIRECTIONAL ISOLATE}",
}
# Invisible characters that belong to the writing of names: they stay allowed
SHALOM = (
    "\N{HEBREW LETTER SHIN}\N{HEBREW LETTER LAMED}\N{HEBREW LETTER VAV}\N{HEBREW LETTER FINAL MEM}"
)
SALAM = "\N{ARABIC LETTER SEEN}\N{ARABIC LETTER LAM}\N{ARABIC LETTER ALEF}\N{ARABIC LETTER MEEM}"
SCOTLAND = (
    "\N{WAVING BLACK FLAG}\N{TAG LATIN SMALL LETTER G}\N{TAG LATIN SMALL LETTER B}"
    "\N{TAG LATIN SMALL LETTER S}\N{TAG LATIN SMALL LETTER C}\N{TAG LATIN SMALL LETTER T}"
    "\N{CANCEL TAG}"
)
ALLOWED_NAMES = {
    "emoji with zero width joiners": "Team \N{WOMAN}\N{ZERO WIDTH JOINER}\N{PERSONAL COMPUTER}",
    "zero width non-joiner": "Plan\N{ZERO WIDTH NON-JOINER}B",
    "right-to-left mark in Hebrew": f"{SHALOM}\N{RIGHT-TO-LEFT MARK} 2",
    "Arabic letter mark in Arabic": f"{SALAM}\N{ARABIC LETTER MARK} 2",
    "left-to-right mark": f"Plan\N{LEFT-TO-RIGHT MARK} {SHALOM}",
    "variation selector": "Plan \N{HEAVY BLACK HEART}\N{VARIATION SELECTOR-16}",
    "flag of Scotland": f"Plan {SCOTLAND}",
    "soft hyphen": "Collabo\N{SOFT HYPHEN}ration",
    "zero width space": "Plan\N{ZERO WIDTH SPACE}B",
    "word joiner": "Plan\N{WORD JOINER}B",
    "zero width no-break space": "Plan\N{ZERO WIDTH NO-BREAK SPACE}B",
}


@pytest.mark.parametrize("name", DIRECTION_NAMES.values(), ids=DIRECTION_NAMES.keys())
def test_a_name_with_a_separator_or_a_control_of_the_direction_is_refused(
    team: Team, name: str
) -> None:
    """A line or paragraph separator, or a control that embeds, overrides, or isolates a direction
    of the text, is refused like a control character: in the web interface with
    name_control_characters, over MCP with an error that says why."""
    admin = team.site.admin
    boards, before = f"/api/workspaces/{team.ws}/boards", team.boards()
    refusals = [
        admin.post(boards, json={"name": name}),
        admin.patch(f"/api/boards/{team.board}", json={"name": name}),
        admin.post("/api/workspaces", json={"name": name}),
    ]
    for r in refusals:
        assert (r.status_code, r.json()) == (422, {"detail": {"code": "name_control_characters"}})
    for tool, args in [
        ("draw_create_board", {"name": name}),
        ("draw_rename_board", {"board_id": team.board, "name": name}),
        ("draw_copy_board", {"board_id": team.board, "name": name}),
    ]:
        refused(team.editor.call(tool, args), "direction of the text", "Nothing changed")
        assert entry(team, tool)["result"] == "invalid"
    assert team.boards() == before


@pytest.mark.parametrize("name", ALLOWED_NAMES.values(), ids=ALLOWED_NAMES.keys())
def test_invisible_characters_of_scripts_and_emoji_stay_allowed_in_names(
    team: Team, name: str
) -> None:
    admin = team.site.admin
    r = admin.post("/api/workspaces", json={"name": name})
    assert r.status_code == 201, r.text
    assert r.json()["name"] == name
    r = admin.post(f"/api/workspaces/{team.ws}/boards", json={"name": name})
    assert r.status_code == 201, r.text
    created = r.json()["id"]
    r = admin.patch(f"/api/boards/{team.board}", json={"name": name})
    assert (r.status_code, r.json()["name"]) == (200, name)
    assert ok(team.editor.call("draw_create_board", {"name": name}))["name"] == name
    args = {"board_id": created, "name": name + " 2"}
    assert ok(team.editor.call("draw_rename_board", args))["name"] == name + " 2"
    copy = ok(team.editor.call("draw_copy_board", {"board_id": team.board, "name": name}))
    assert team.boards()[copy["id"]] == name


def test_a_name_stored_before_the_rule_keeps_working(team: Team) -> None:
    """A board whose name was stored before separators and controls of the direction were refused:
    it can be read, copied, exported, and imported (the file's name loses those characters), and
    saving its name unchanged is no error; a new name follows the rule."""
    admin = team.site.admin
    stored = "Plan\N{LINE SEPARATOR}\N{RIGHT-TO-LEFT OVERRIDE}B\N{POP DIRECTIONAL FORMATTING}"
    board = team.board_named("Plan B")
    engine = make_engine(team.site.instance.database_url)
    try:
        with DbSession(engine) as db, db.begin():
            db.get(Board, uuid.UUID(board)).name = stored
    finally:
        engine.dispose()
    assert team.boards()[board] == stored
    assert ok(team.viewer.call("draw_read_board", {"board_id": board}))["board"]["name"] == stored
    copy = ok(team.editor.call("draw_copy_board", {"board_id": board, "name": "Copy"}))
    assert copy["source"]["name"] == stored
    # Saving the name as it is changes nothing and is no error, in the web interface and over MCP
    r = admin.patch(f"/api/boards/{board}", json={"name": f" {stored} "})
    assert (r.status_code, r.json()["name"]) == (200, stored)
    again = ok(team.editor.call("draw_rename_board", {"board_id": board, "name": stored}))
    assert (again["name"], again["changed"]) == (stored, False)
    # The exported file holds the name as stored; imported, the board gets it without them
    exported = admin.get(f"/api/boards/{board}/export")
    assert exported.status_code == 200, exported.text
    assert exported.json()["name"] == stored
    r = admin.post(
        f"/api/workspaces/{team.ws}/boards/import",
        content=exported.content,
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["name"] == "Plan B"
    assert team.boards()[r.json()["id"]] == "Plan B"
    # Another name follows the rule
    r = admin.patch(f"/api/boards/{board}", json={"name": stored + "!"})
    assert (r.status_code, r.json()) == (422, {"detail": {"code": "name_control_characters"}})
    refused(
        team.editor.call("draw_rename_board", {"board_id": board, "name": stored + "!"}),
        "direction of the text",
    )
    assert team.boards()[board] == stored


def test_an_element_with_a_color_in_upper_case_stays_on_the_board(team: Team) -> None:
    """A color in upper case, stored by a client other than the editor, is read in lower case:
    the element is part of the board, not left out as invalid; what is no color at all gets the
    default."""
    board = team.board_named("Colors")
    el = {
        "id": "00000000-0000-4000-8000-0000000000c1",
        "type": "rectangle",
        "x": 0,
        "y": 0,
        "width": 120,
        "height": 60,
        "angle": 0,
        "z": 1,
        "groupIds": [],
        "seed": 7,
    }
    style = {
        "strokeColor": "#0B7285",
        "fill": {"color": "#ZZZZZZ", "pattern": "solid"},
        "strokeWidth": 2,
        "strokeStyle": "solid",
        "opacity": 1,
    }
    doc = Doc()
    doc["elements"] = elements = Map()
    elements[el["id"]] = Map({**el, "style": Map(style)})
    engine = make_engine(team.site.instance.database_url)
    try:
        with DbSession(engine) as db, db.begin():
            db.add(BoardUpdate(board_id=uuid.UUID(board), data=doc.get_update()))
    finally:
        engine.dispose()
    read = ok(team.viewer.call("draw_read_board", {"board_id": board}))["board"]
    (stored,) = read["elements"]
    assert stored["id"] == el["id"]
    assert stored["style"]["strokeColor"] == "#0b7285"
    assert stored["style"]["fill"] == {"color": None, "pattern": "solid"}


def test_a_call_with_wrong_arguments_is_logged_with_the_message_alone(team: Team) -> None:
    """Arguments that do not fit the schema of the tool: the agent gets a message that names each
    field and what its value must be, without the text and the links of the argument check of the
    MCP SDK (Pydantic), and the action log keeps the same message."""
    result = team.editor.call("draw_create_board", {"name": 5})
    assert result.is_error
    message = (
        "Invalid arguments for draw_create_board, nothing changed: name must be a string "
        "(got a number)."
    )
    assert text_of(result) == message
    logged = entry(team, "draw_create_board")
    assert (logged["result"], logged["message"]) == ("invalid", message)
    assert "http" not in logged["message"]
    assert "further information" not in logged["message"].lower()
    two = team.editor.call("draw_rename_board", {"board_id": 7, "name": ["x"]})
    assert two.is_error
    message = (
        "Invalid arguments for draw_rename_board, nothing changed: board_id must be a string "
        "(got a number); name must be a string (got a list of 1 item)."
    )
    assert text_of(two) == message
    logged = entry(team, "draw_rename_board")
    assert (logged["result"], logged["message"]) == ("invalid", message)
    assert "http" not in logged["message"]


def test_a_nul_in_a_call_is_recorded_without_it(team: Team) -> None:
    """A NUL in the name of an unknown MCP tool, or in an argument in the place of an ID: the call
    is answered and recorded, with U+FFFD for the NUL in the name (PostgreSQL stores no NUL in
    text; the call failed with an error that showed the SQL statement to the agent); a message
    names no value that is not an ID."""
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "draw_x\x00", "arguments": {}},
    }
    headers = {
        "Accept": "application/json, text/event-stream",
        "Authorization": f"Bearer {team.editor_key['key']}",
    }
    r = httpx.post(f"{team.site.url}/mcp", json=body, headers=headers, timeout=30)
    assert r.status_code == 200
    assert "SQL" not in r.text
    assert "draw_x" in r.text
    assert entry(team, "draw_x\ufffd")["result"] == "not_found"
    read = team.editor.call("draw_read_board", {"board_id": "abc\x00"})
    refused(read, "not found")
    logged = entry(team, "draw_read_board")
    assert (logged["result"], logged["message"]) == ("not_found", "Board (not an ID) not found")


def test_a_viewer_key_and_a_revoked_key_create_no_board(team: Team) -> None:
    before = team.boards()
    refused(team.viewer.call("draw_create_board", {"name": "Nope"}), "viewer role")
    assert entry(team, "draw_create_board")["result"] == "denied"
    r = team.site.admin.delete(f"/api/workspaces/{team.ws}/keys/{team.editor_key['id']}")
    r.raise_for_status()
    assert revoked_call(team, "draw_create_board", {"name": "Nope"}) == 401
    assert team.boards() == before


# --- draw_rename_board ----------------------------------------------------------------------------


def test_an_editor_key_renames_a_board_once(team: Team, site: Site) -> None:
    created = site.admin.get(f"/api/boards/{team.board}").json()["updatedAt"]
    result = ok(team.editor.call("draw_rename_board", {"board_id": team.board, "name": " Plan B "}))
    url = f"{site.url}/draw/b/{team.board}"
    assert result == {"id": team.board, "name": "Plan B", "changed": True, "url": url}
    assert team.boards()[team.board] == "Plan B"
    # A new name is a change of the board: its time of the last change moves on, as in the web
    # interface (draw_list_boards shows it)
    stamp = site.admin.get(f"/api/boards/{team.board}").json()["updatedAt"]
    assert stamp > created
    listed = ok(team.editor.call("draw_list_boards"))["boards"]
    assert {
        "id": team.board,
        "name": "Plan B",
        "updatedAt": stamp,
        "folder": None,
        "url": url,
    } in listed
    # Idempotent: the same name again changes nothing, not even the time of the last change
    again = team.editor.call("draw_rename_board", {"board_id": team.board, "name": "Plan B"})
    assert ok(again) == {"id": team.board, "name": "Plan B", "changed": False, "url": url}
    assert "nothing changed" in text_of(again)
    assert site.admin.get(f"/api/boards/{team.board}").json()["updatedAt"] == stamp
    renamed = site.events_of("draw.board.renamed", 1, **{"board.id": team.board})
    assert renamed == [
        {
            "actor": {"kind": "key", "id": team.editor_key["id"], "name": "Editor agent"},
            "workspace_id": team.ws,
            "board": {"id": team.board, "name": "Plan B"},
            "name_before": "Plan",
        }
    ]
    logged = [a for a in team.log() if a["action"] == "draw_rename_board"]
    assert [(a["targetId"], a["targetName"], a["result"]) for a in logged] == [
        (team.board, "Plan B", "ok"),
        (team.board, "Plan B", "ok"),
    ]
    # The web interface reports the same event
    r = site.admin.patch(f"/api/boards/{team.board}", json={"name": "Plan C"})
    r.raise_for_status()
    by_account = site.events_of("draw.board.renamed", 2, **{"board.id": team.board})[-1]
    assert by_account["actor"]["kind"] == "account"
    assert (by_account["board"]["name"], by_account["name_before"]) == ("Plan C", "Plan B")


def test_the_action_log_keeps_the_name_a_board_had_at_each_call(team: Team) -> None:
    """The log shows the current name of a board while it exists; what it stored for each call
    (the name after the call) shows once the board is deleted."""
    board = ok(team.editor.call("draw_create_board", {"name": "Alpha"}))["id"]
    ok(team.editor.call("draw_rename_board", {"board_id": board, "name": "Beta"}))
    ok(team.editor.call("draw_rename_board", {"board_id": board, "name": "Gamma"}))
    named = [(a["action"], a["targetName"]) for a in team.log() if a["targetId"] == board]
    assert named == [("draw_rename_board", "Gamma")] * 2 + [("draw_create_board", "Gamma")]
    team.site.admin.delete(f"/api/boards/{board}").raise_for_status()
    stored = [(a["action"], a["targetName"]) for a in team.log() if a["targetId"] == board]
    assert stored == [
        ("draw_rename_board", "Gamma"),
        ("draw_rename_board", "Beta"),
        ("draw_create_board", "Alpha"),
    ]


def test_a_board_is_renamed_only_with_the_right_and_the_rules(team: Team) -> None:
    cases = [
        (team.viewer, team.board, "Viewer", "viewer role", "denied"),
        (team.editor, team.other_board, "Elsewhere", "not found", "not_found"),
        (team.editor, str(uuid.uuid4()), "Unknown", "not found", "not_found"),
        (team.editor, team.board, "x" * 101, "1 to 100 characters", "invalid"),
        (team.editor, team.board, "  ", "1 to 100 characters", "invalid"),
    ]
    for agent, board, name, message, result in cases:
        refused(agent.call("draw_rename_board", {"board_id": board, "name": name}), message)
        assert entry(team, "draw_rename_board")["result"] == result, name
    assert team.boards()[team.board] == "Plan"
    assert team.boards(team.other_ws)[team.other_board] == "Secret"
    assert not team.site.events_of("draw.board.renamed", **{"board.id": team.board})


# --- draw_upload_image ----------------------------------------------------------------------------


def test_an_uploaded_image_is_shown_by_an_image_element(team: Team, site: Site) -> None:
    red = png(40)
    args = {"board_id": team.board, "data": b64(red), "mime_type": "image/png"}
    result = ok(team.editor.call("draw_upload_image", args))
    image_id = result["imageId"]
    assert result["mimeType"] == "image/png"
    assert (result["width"], result["height"]) == (40, 40)
    stored = site.admin.get(f"/api/boards/{team.board}/images/{image_id}")
    assert stored.status_code == 200
    assert hashlib.sha256(stored.content).hexdigest() == image_id
    assert result["size"] == len(stored.content)
    # The same image again: the same imageId (idempotent)
    again = {"board_id": team.board, "data": "data:image/png;base64," + b64(red)}
    assert ok(team.editor.call("draw_upload_image", again))["imageId"] == image_id
    element = {"type": "image", "imageId": image_id, "x": 0, "y": 0, "width": 200, "height": 200}
    created = ok(
        team.editor.call("draw_create_elements", {"board_id": team.board, "elements": [element]})
    )
    shown = team.editor.call(
        "draw_render_png", {"board_id": team.board, "element_ids": created["ids"]}
    )
    assert center(image_of(shown))[:3] == (255, 0, 0)
    read = ok(team.viewer.call("draw_read_board", {"board_id": team.board}))
    assert read["images"][image_id]["elementIds"] == created["ids"]
    logged = entry(team, "draw_upload_image")
    assert (logged["targetId"], logged["itemIds"], logged["result"]) == (
        team.board,
        [image_id],
        "ok",
    )
    uploaded = site.events_of("draw.image.uploaded", 2, board_id=team.board)
    assert len(uploaded) == 2
    assert uploaded[0]["actor"] == {
        "kind": "key",
        "id": team.editor_key["id"],
        "name": "Editor agent",
    }
    assert uploaded[0]["image"] == {
        "id": image_id,
        "mime_type": "image/png",
        "size": result["size"],
        "width": 40,
        "height": 40,
    }
    asked = [json.loads(line) for line in site.quotas.read_text().splitlines()]
    assert ["draw.image_bytes", team.ws, None] in asked


def test_an_uploaded_image_is_stored_without_its_metadata(team: Team, site: Site) -> None:
    exif = Image.Exif()
    exif[0x010F] = "Maker of the camera"  # Make
    exif[0x0110] = "Model of the camera"  # Model
    exif.get_ifd(0x8825).update({1: "N", 2: (52.0, 31.0, 7.0)})  # GPS: latitude
    out = io.BytesIO()
    Image.new("RGB", (16, 16), (0, 0, 255)).save(out, "JPEG", exif=exif.tobytes())
    photo = out.getvalue()
    assert b"Model of the camera" in photo
    with Image.open(io.BytesIO(photo)) as sent:
        assert sent.getexif().get_ifd(0x8825)
    result = ok(team.editor.call("draw_upload_image", {"board_id": team.board, "data": b64(photo)}))
    assert result["mimeType"] == "image/jpeg"
    stored = site.admin.get(f"/api/boards/{team.board}/images/{result['imageId']}").content
    assert b"Maker of the camera" not in stored
    assert b"Model of the camera" not in stored
    with Image.open(io.BytesIO(stored)) as image:
        assert dict(image.getexif()) == {}
        assert "exif" not in image.info
        assert image.size == (16, 16)


def large_upload(team: Team, size: int, chunked: bool) -> httpx.Response:
    """A call of draw_upload_image of `size` bytes with the editor key, with its size declared or
    sent in blocks of 64 KiB without it."""
    call = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "draw_upload_image", "arguments": {"board_id": team.board, "data": ""}},
    }
    frame = len(json.dumps(call))
    call["params"]["arguments"]["data"] = "A" * (size - frame)
    body = json.dumps(call).encode()
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {team.editor_key['key']}",
    }
    content = (body[i : i + 65536] for i in range(0, len(body), 65536)) if chunked else body
    return httpx.post(f"{team.site.url}/mcp", content=content, headers=headers, timeout=60)


def image_quota_asked(site: Site, ws: str) -> int:
    """How often the policy was asked for the image quota of the workspace."""
    lines = site.quotas.read_text(encoding="utf-8").splitlines()
    return sum(1 for line in lines if json.loads(line)[:2] == ["draw.image_bytes", ws])


def test_the_policy_is_asked_once_for_a_large_request_and_not_for_small_ones(
    team: Team, site: Site
) -> None:
    """The endpoint asks for the limit of the key only for a request above 4 MiB, and once, also
    when the request comes in many blocks; small requests (listing, calls) ask nothing."""
    before = image_quota_asked(site, team.ws)
    assert "draw_upload_image" in team.editor.tools()
    ok(team.editor.call("draw_list_boards"))
    assert image_quota_asked(site, team.ws) == before
    # 5 MB in 77 blocks: above the limit of the key (images of 3 kB: 4 MiB for a request)
    answer = large_upload(team, 5_000_000, chunked=True)
    assert answer.status_code == 413, answer.text[:300]
    assert answer.json()["error"]["data"] == {"maxRequestBytes": 4 * 1024 * 1024}
    assert image_quota_asked(site, team.ws) == before + 1

    site.roomy.write_text(team.ws, encoding="utf-8")
    try:
        encoded = 4 * math.ceil(ROOMY_IMAGE_BYTES / 3)
        limit = encoded + encoded // 4 + 64 * 1024
        # 6 MB in 92 blocks, within the limit of the key: the request reaches the tool, which asks
        # once more for the quota of the upload itself
        before = image_quota_asked(site, team.ws)
        answer = large_upload(team, 6_000_000, chunked=True)
        assert answer.status_code == 200, answer.text[:300]
        assert answer.json()["result"]["isError"]  # the data is no image
        assert image_quota_asked(site, team.ws) == before + 2
        # One byte above the limit of the key, in blocks and with its size declared: one question
        for chunked in (True, False):
            before = image_quota_asked(site, team.ws)
            answer = large_upload(team, limit + 1, chunked=chunked)
            assert answer.status_code == 413, answer.text[:300]
            assert answer.json()["error"]["data"] == {"maxRequestBytes": limit}
            assert image_quota_asked(site, team.ws) == before + 1
    finally:
        site.roomy.write_text("", encoding="utf-8")


def test_a_failing_policy_keeps_the_limit_of_every_request(team: Team, site: Site) -> None:
    """If the policy fails while the endpoint asks for the limit of a key, the request keeps the
    limit of every request (4 MiB) and gets its clear answer, not an internal error; the failure
    is in the log of the instance, and the tool itself answers with its internal error."""
    site.broken.write_text(team.ws, encoding="utf-8")
    try:
        for chunked in (False, True):
            answer = large_upload(team, 5_000_000, chunked=chunked)
            assert answer.status_code == 413, answer.text[:300]
            assert answer.json()["error"]["data"] == {"maxRequestBytes": 4 * 1024 * 1024}
        log = site.instance.log.read_text(errors="replace")
        assert "The MCP tools of draw did not give the size of a request" in log
        ok(team.editor.call("draw_list_boards"))  # small requests do not ask the policy
        image = {"board_id": team.board, "data": b64(png(8))}
        upload = team.editor.call("draw_upload_image", image)
        assert refused(upload, "Internal error").startswith("Internal error")
    finally:
        site.broken.write_text("", encoding="utf-8")


def test_an_image_from_another_board_is_not_shown_without_an_upload(team: Team) -> None:
    other = team.board_named("Other")
    image_id = ok(team.editor.call("draw_upload_image", {"board_id": other, "data": b64(png(8))}))[
        "imageId"
    ]
    element = {"type": "image", "imageId": image_id, "x": 0, "y": 0, "width": 8, "height": 8}
    result = team.editor.call(
        "draw_create_elements", {"board_id": team.board, "elements": [element]}
    )
    refused(result, "imageId")


@pytest.mark.parametrize(
    ("data", "mime_type", "message"),
    [
        (b"This is no image at all, only text.", "image/png", "not a PNG, JPEG, or WebP image"),
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 64, None, "not a PNG, JPEG, or WebP image"),
        (b"GIF89a" + b"\x00" * 64, "image/png", "not a PNG, JPEG, or WebP image"),
        ("jpeg", "image/png", "an image of the type image/jpeg, not image/png"),
        ("noise", None, IMAGE_MESSAGE),
        ("not base64!", None, "not valid base64"),
        (
            "data:text/plain;base64,aGVsbG8=",
            None,
            "type of the image is not allowed (got a string of 10 characters)",
        ),
        ("data:image/png,raw", None, "data: URL without base64"),
    ],
    ids=[
        "text named png",
        "broken png",
        "gif named png",
        "jpeg named png",
        "above the quota",
        "no base64",
        "data URL of text",
        "data URL without base64",
    ],
)
def test_an_image_is_checked_by_its_content(
    team: Team, data: bytes | str, mime_type: str | None, message: str
) -> None:
    if data == "jpeg":
        text = b64(jpeg(16))
    elif data == "noise":
        noisy = png(40, noise=True)
        assert len(noisy) > IMAGE_BYTES
        text = b64(noisy)
    elif isinstance(data, bytes):
        text = b64(data)
    else:
        text = data
    args: dict[str, Any] = {"board_id": team.board, "data": text}
    if mime_type:
        args["mime_type"] = mime_type
    refused(team.editor.call("draw_upload_image", args), message)
    assert entry(team, "draw_upload_image")["result"] == "invalid"
    read = ok(team.editor.call("draw_read_board", {"board_id": team.board}))
    assert read["images"] == {}
    assert not team.site.events_of("draw.image.uploaded", board_id=team.board)


# A value given in the wrong place may be a secret (the type of a data: URL has only these
# characters)
SECRET_VALUE = "Quokka7-a-value-that-must-not-be-quoted"
SECRET_TYPE = "image/quokka-a-type-that-must-not-be-quoted"


@pytest.mark.parametrize(
    ("tool", "args", "message", "secret"),
    [
        (
            "draw_create_elements",
            {
                "elements": [
                    {"type": "rectangle", "x": SECRET_VALUE, "y": 0, "width": 9, "height": 9}
                ]
            },
            "$.elements[0].x: must be a number (got a string of 39 characters)",
            SECRET_VALUE,
        ),
        (
            "draw_create_elements",
            {"elements": [{"type": "line", "x": 0, "y": 0, "points": [[0, 0], [SECRET_VALUE, 1]]}]},
            "$.elements[0].points[1]: expected [x, y]",
            SECRET_VALUE,
        ),
        (
            "draw_create_elements",
            {
                "elements": [
                    {"type": "rectangle", "x": 0, "y": 0, "width": 9, "height": 9, SECRET_VALUE: 1}
                ]
            },
            "$.elements[0]: unknown field (the fields are ",
            SECRET_VALUE,
        ),
        (
            "draw_update_elements",
            {"elements": [{"id": SECRET_VALUE, "x": 1}]},
            "$.elements[0].id: unknown element (no element with this id in the board)",
            SECRET_VALUE,
        ),
        (
            "draw_delete_elements",
            {"ids": [SECRET_VALUE]},
            "$.ids[0]: unknown element (no element with this id in the board)",
            SECRET_VALUE,
        ),
        (
            "draw_render_png",
            {"element_ids": [SECRET_VALUE]},
            "element_ids[0]: unknown element (no element with this id in the board)",
            SECRET_VALUE,
        ),
        (
            "draw_upload_image",
            {"data": f"data:{SECRET_TYPE};base64," + b64(png(8))},
            "The type of the image is not allowed (got a string of 43 characters)",
            SECRET_TYPE,
        ),
        (
            "draw_upload_image",
            {"data": f"data:{SECRET_TYPE};base64," + b64(png(8)), "mime_type": "image/png"},
            "mime_type and the type of the data: URL differ",
            SECRET_TYPE,
        ),
    ],
    ids=[
        "type of a field",
        "point",
        "unknown field",
        "unknown element to update",
        "unknown element to delete",
        "unknown element to render",
        "type of a data URL",
        "type of a data URL and mime_type",
    ],
)
def test_a_refused_call_does_not_repeat_its_values(
    team: Team, tool: str, args: dict, message: str, secret: str
) -> None:
    """The checks of the tools after the check of their arguments name the place and the rule,
    in the answer and in the action log, which the owners of the workspace read: never a value
    of the call."""
    if tool == "draw_render_png":  # a board with an element, so that the IDs are looked up
        elements = [{"type": "rectangle", "x": 0, "y": 0, "width": 9, "height": 9}]
        ok(team.editor.call("draw_create_elements", {"board_id": team.board, "elements": elements}))
    text = refused(team.editor.call(tool, {"board_id": team.board, **args}), message)
    logged = entry(team, tool)
    assert logged["result"] == "invalid"
    assert message in logged["message"]
    for quoted in (text, json.dumps(logged)):
        assert secret not in quoted, quoted
        assert secret[:12] not in quoted, quoted


def test_an_image_needs_the_right_to_edit_the_board(team: Team) -> None:
    args = {"board_id": team.board, "data": b64(png(8))}
    refused(team.viewer.call("draw_upload_image", args), "viewer role")
    assert entry(team, "draw_upload_image")["result"] == "denied"
    elsewhere = {"board_id": team.other_board, "data": b64(png(8))}
    refused(team.editor.call("draw_upload_image", elsewhere), "not found")
    assert entry(team, "draw_upload_image")["result"] == "not_found"
    r = team.site.admin.delete(f"/api/workspaces/{team.ws}/keys/{team.editor_key['id']}")
    r.raise_for_status()
    assert revoked_call(team, "draw_upload_image", args) == 401
    assert not team.site.events_of("draw.image.uploaded", board_id=team.board)
    assert not team.site.events_of("draw.image.uploaded", board_id=team.other_board)


# --- draw_copy_board ------------------------------------------------------------------------------


def draw_source(team: Team) -> tuple[str, list[dict]]:
    """Two labeled shapes in a group, an arrow bound to both, a text, and an image element."""
    image_id = ok(
        team.editor.call("draw_upload_image", {"board_id": team.board, "data": b64(png(8))})
    )["imageId"]
    group = str(uuid.uuid4())
    elements = [
        {
            "id": "a",
            "type": "rectangle",
            "x": 0,
            "y": 0,
            "width": 160,
            "height": 80,
            "label": "Start",
            "groupIds": [group],
        },
        {
            "id": "b",
            "type": "ellipse",
            "x": 300,
            "y": 0,
            "width": 160,
            "height": 80,
            "label": "End",
            "groupIds": [group],
        },
        {
            "type": "arrow",
            "startBinding": {"elementId": "a"},
            "endBinding": {"elementId": "b"},
            "label": "go",
        },
        {"type": "text", "x": 0, "y": 200, "text": "Note"},
        {"type": "image", "imageId": image_id, "x": 600, "y": 0, "width": 80, "height": 80},
    ]
    ok(team.editor.call("draw_create_elements", {"board_id": team.board, "elements": elements}))
    board = ok(team.editor.call("draw_read_board", {"board_id": team.board}))["board"]
    return image_id, board["elements"]


def shape_of(elements: list[dict]) -> list[dict]:
    """The elements without their ids: bindings and groups as the index of what they name."""
    order = {e["id"]: i for i, e in enumerate(elements)}
    groups: dict[str, int] = {}
    out = []
    for e in elements:
        copy = {k: v for k, v in e.items() if k != "id"}
        copy["groupIds"] = [groups.setdefault(g, len(groups)) for g in e["groupIds"]]
        for end in ("startBinding", "endBinding"):
            if isinstance(e.get(end), dict):
                copy[end] = {**e[end], "elementId": order[e[end]["elementId"]]}
        out.append(copy)
    return out


def test_a_copy_holds_every_element_and_image_and_is_independent(team: Team, site: Site) -> None:
    image_id, original = draw_source(team)
    result = ok(
        team.editor.call("draw_copy_board", {"board_id": team.board, "name": " Plan copy "})
    )
    copy = result["id"]
    assert result == {
        "id": copy,
        "name": "Plan copy",
        "source": {"id": team.board, "name": "Plan"},
        "elements": 5,
        "images": 1,
        "skipped": 0,
        "url": f"{site.url}/draw/b/{copy}",
    }
    assert team.boards()[copy] == "Plan copy"
    copied = ok(team.editor.call("draw_read_board", {"board_id": copy}))
    elements = copied["board"]["elements"]
    assert shape_of(elements) == shape_of(original)
    assert not {e["id"] for e in elements} & {e["id"] for e in original}  # new ids
    assert set(copied["images"]) == {image_id}
    image_element = next(e["id"] for e in elements if e["type"] == "image")
    shown = team.editor.call("draw_render_png", {"board_id": copy, "element_ids": [image_element]})
    assert center(image_of(shown))[:3] == (255, 0, 0)

    # Independent: a change to the copy does not reach the original, and the other way round
    first = elements[0]["id"]
    change = {"board_id": copy, "elements": [{"id": first, "label": "Copied"}]}
    ok(team.editor.call("draw_update_elements", change))
    ok(
        team.editor.call(
            "draw_delete_elements", {"board_id": team.board, "ids": [original[3]["id"]]}
        )
    )
    after = ok(team.editor.call("draw_read_board", {"board_id": team.board}))["board"]["elements"]
    assert [e["label"]["text"] for e in after if e["type"] == "rectangle"] == ["Start"]
    assert len(after) == 4
    copied_after = ok(team.editor.call("draw_read_board", {"board_id": copy}))["board"]["elements"]
    assert len(copied_after) == 5
    assert copied_after[0]["label"]["text"] == "Copied"

    # The images stay with the copy when the original is deleted
    site.admin.delete(f"/api/boards/{team.board}").raise_for_status()
    stored = site.admin.get(f"/api/boards/{copy}/images/{image_id}")
    assert stored.status_code == 200
    assert hashlib.sha256(stored.content).hexdigest() == image_id
    shown = team.editor.call("draw_render_png", {"board_id": copy, "element_ids": [image_element]})
    assert center(image_of(shown))[:3] == (255, 0, 0)

    logged = entry(team, "draw_copy_board")
    assert (logged["targetId"], logged["itemIds"], logged["result"]) == (team.board, [copy], "ok")
    created = site.events_of("draw.board.created", 1, **{"board.id": copy})
    assert created == [
        {
            "actor": {"kind": "key", "id": team.editor_key["id"], "name": "Editor agent"},
            "workspace_id": team.ws,
            "board": {"id": copy, "name": "Plan copy"},
            "copied_from": team.board,
        }
    ]


def test_an_empty_board_is_copied(team: Team) -> None:
    result = ok(team.editor.call("draw_copy_board", {"board_id": team.board, "name": "Empty"}))
    assert (result["elements"], result["images"], result["skipped"]) == (0, 0, 0)
    copied = ok(team.editor.call("draw_read_board", {"board_id": result["id"]}))
    assert copied["board"]["elements"] == []
    # The copy takes elements like any board
    rect = {"type": "rectangle", "x": 0, "y": 0, "width": 40, "height": 40}
    ok(team.editor.call("draw_create_elements", {"board_id": result["id"], "elements": [rect]}))


def test_a_board_is_copied_only_with_the_right_and_the_rules(team: Team) -> None:
    before = team.boards()
    cases = [
        (team.viewer, team.board, "Viewer copy", "viewer role", "denied"),
        (team.editor, team.other_board, "Stolen", "not found", "not_found"),
        (team.editor, team.board, "x" * 101, "1 to 100 characters", "invalid"),
        (team.editor, team.board, "", "1 to 100 characters", "invalid"),
    ]
    for agent, board, name, message, result in cases:
        refused(agent.call("draw_copy_board", {"board_id": board, "name": name}), message)
        assert entry(team, "draw_copy_board")["result"] == result, name
    assert team.boards() == before
    assert len(team.boards(team.other_ws)) == 1
    r = team.site.admin.delete(f"/api/workspaces/{team.ws}/keys/{team.editor_key['id']}")
    r.raise_for_status()
    assert revoked_call(team, "draw_copy_board", {"board_id": team.board, "name": "Revoked"}) == 401
    assert team.boards() == before


def test_a_copy_counts_like_an_import_of_the_board(team: Team, site: Site) -> None:
    # The board as a file without images above draw.import_document_bytes
    many = [
        {
            "type": "rectangle",
            "x": i * 200,
            "y": 0,
            "width": 160,
            "height": 80,
            "label": f"Step {i}",
        }
        for i in range(12)
    ]
    ok(team.editor.call("draw_create_elements", {"board_id": team.board, "elements": many}))
    before = team.boards()
    big = team.editor.call("draw_copy_board", {"board_id": team.board, "name": "Too big"})
    assert refused(big, DOCUMENT_MESSAGE) == DOCUMENT_MESSAGE
    assert entry(team, "draw_copy_board")["result"] == "invalid"
    assert team.boards() == before

    # Small without its images, above draw.import_bytes with them
    pictures = team.board_named("Pictures")
    for n in range(3):
        noisy = png(26, noise=True)
        assert len(noisy) < IMAGE_BYTES
        upload = {"board_id": pictures, "data": b64(noisy)}
        image_id = ok(team.editor.call("draw_upload_image", upload))["imageId"]
        element = {
            "type": "image",
            "imageId": image_id,
            "x": n * 40,
            "y": 0,
            "width": 26,
            "height": 26,
        }
        ok(team.editor.call("draw_create_elements", {"board_id": pictures, "elements": [element]}))
    before = team.boards()
    heavy = team.editor.call("draw_copy_board", {"board_id": pictures, "name": "Too heavy"})
    assert refused(heavy, IMPORT_MESSAGE) == IMPORT_MESSAGE
    assert team.boards() == before
    asked = [json.loads(line) for line in site.quotas.read_text().splitlines()]
    assert ["draw.import_document_bytes", team.ws, None] in asked
    assert ["draw.import_bytes", team.ws, None] in asked
    assert not site.events_of("draw.board.created", **{"board.name": "Too big"})
    assert not site.events_of("draw.board.created", **{"board.name": "Too heavy"})


# --- The copy in the web interface -------------------------------------------------------------


def member(site: Site, ws: str, name: str, role: str | None) -> httpx.Client:
    """A new account, signed in, with `role` in the workspace (None: no member)."""
    email = f"{name.lower()}-{uuid.uuid4().hex[:6]}@example.test"
    link = site.admin.post("/api/admin/invitations", json={"email": email}).json()["link"]
    token = invitation_token(link)
    guest = api_client(site.url)
    guest.post(
        "/api/auth/register", json={"token": token, "name": name, "password": ADMIN_PASSWORD}
    )
    guest.close()
    if role is not None:
        added = site.admin.post(
            f"/api/workspaces/{ws}/members", json={"email": email, "role": role}
        )
        added.raise_for_status()
    person = api_client(site.url)
    person.post(
        "/api/auth/login", json={"email": email, "password": ADMIN_PASSWORD}
    ).raise_for_status()
    return person


def test_the_web_interface_copies_a_board_like_the_tool(team: Team, site: Site) -> None:
    image_id, original = draw_source(team)
    editor = member(site, team.ws, "Edda", "editor")
    r = editor.post(f"/api/boards/{team.board}/copy", json={"name": " Plan copy "})
    assert r.status_code == 201, r.text
    answer = r.json()
    copy = answer["id"]
    assert (answer["name"], answer["workspaceId"]) == ("Plan copy", team.ws)
    assert (answer["elements"], answer["images"], answer["skipped"]) == (5, 1, 0)
    assert team.boards()[copy] == "Plan copy"
    # The state of the board as it is open now: the same shapes under new ids, the same image
    copied = ok(team.editor.call("draw_read_board", {"board_id": copy}))
    elements = copied["board"]["elements"]
    assert shape_of(elements) == shape_of(original)
    assert not {e["id"] for e in elements} & {e["id"] for e in original}
    assert set(copied["images"]) == {image_id}
    stored = editor.get(f"/api/boards/{copy}/images/{image_id}")
    assert stored.status_code == 200
    assert hashlib.sha256(stored.content).hexdigest() == image_id
    created = site.events_of("draw.board.created", 1, **{"board.id": copy})
    me = editor.get("/api/session").json()["account"]
    assert created == [
        {
            "actor": {"kind": "account", "id": me["id"], "name": "Edda"},
            "workspace_id": team.ws,
            "board": {"id": copy, "name": "Plan copy"},
            "copied_from": team.board,
        }
    ]
    editor.close()


def test_the_web_interface_copies_only_with_the_right_and_the_rules(team: Team, site: Site) -> None:
    before = team.boards()
    viewer = member(site, team.ws, "Vic", "viewer")
    stranger = member(site, team.ws, "Stan", None)
    cases = [
        (viewer, team.board, "Viewer copy", 403, "forbidden"),
        (stranger, team.board, "Stolen", 404, "not_found"),
        (site.admin, team.other_board, "x" * 101, 422, "name_invalid"),
        (site.admin, team.board, "   ", 422, "name_invalid"),
    ]
    for client, board, name, status, code in cases:
        r = client.post(f"/api/boards/{board}/copy", json={"name": name})
        assert (r.status_code, r.json()["detail"]["code"]) == (status, code), name
    # Without the CSRF token of the session, also for a member who may copy
    session = httpx.Client(base_url=site.url, cookies=site.admin.cookies, timeout=10)
    r = session.post(f"/api/boards/{team.board}/copy", json={"name": "No token"})
    assert (r.status_code, r.json()["detail"]["code"]) == (403, "csrf_invalid")
    session.close()
    assert team.boards() == before
    assert len(team.boards(team.other_ws)) == 1
    viewer.close()
    stranger.close()


def test_the_web_interface_copies_like_an_import_of_the_board(team: Team, site: Site) -> None:
    many = [
        {
            "type": "rectangle",
            "x": i * 200,
            "y": 0,
            "width": 160,
            "height": 80,
            "label": f"Step {i}",
        }
        for i in range(12)
    ]
    ok(team.editor.call("draw_create_elements", {"board_id": team.board, "elements": many}))
    before = team.boards()
    r = site.admin.post(f"/api/boards/{team.board}/copy", json={"name": "Too big"})
    assert r.status_code == 422
    assert r.json()["detail"] == {
        "code": "copy_document_too_large",
        "limit": DOCUMENT_BYTES,
        "message": DOCUMENT_MESSAGE,
    }
    assert team.boards() == before
    me = site.admin.get("/api/session").json()["account"]["id"]
    asked = [json.loads(line) for line in site.quotas.read_text().splitlines()]
    assert ["draw.import_document_bytes", team.ws, me] in asked
    assert not site.events_of("draw.board.created", **{"board.name": "Too big"})
