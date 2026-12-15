"""Extensions for the tests, announced the way an installed package announces them: a directory for
PYTHONPATH with the metadata of a distribution (a *.dist-info directory with METADATA and
entry_points.txt) and the Python packages and modules it brings.

    site = tmp_path / "site"
    distribution(site, "manypens-notes", {"tool.notes": "notes.tool:tool"}, packages=[NOTES])
    env = {..., "PYTHONPATH": str(site)}
"""

from __future__ import annotations

import json
import shutil
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

TOOLS = Path(__file__).resolve().parent / "tools"
NOTES = TOOLS / "notes"  # the second tool of the tests
# Stand-ins for every provider (tests/providers/standin), with their entry points.
STANDIN = Path(__file__).resolve().parent / "providers" / "standin"
STANDIN_ENTRY_POINTS = {
    "auth.token": "standin.auth:TokenAuth",
    "images.vault": "standin.images:Vault",
    "quota.tight": "standin.quota:Tight",
    "events.recorder": "standin.sinks:Recorder",
    "events.broken": "standin.sinks:Broken",
    "events.slow": "standin.sinks:Slow",
}


def recorded(
    path: Path, enough: Callable[[list[dict]], bool] = lambda _: True, seconds: float = 10
) -> list[dict]:
    """The events the stand-in recorder wrote to `path`, as JSON. A server delivers events from a
    thread of its own, also after it answered the request that reported them: this waits until
    `enough` holds for the events written (at most `seconds`), then returns them."""
    deadline = time.monotonic() + seconds
    while True:
        text = path.read_text(encoding="utf-8")
        # Only whole lines: the recorder may be writing the last one
        events = [json.loads(line) for line in text[: text.rfind("\n") + 1].splitlines()]
        if enough(events) or time.monotonic() >= deadline:
            return events
        time.sleep(0.05)


def distribution(
    site: Path,
    name: str,
    entry_points: dict[str, str],
    packages: Iterable[Path] = (),
    modules: dict[str, str] | None = None,
) -> Path:
    """Writes the distribution `name` into `site`: its metadata, its entry points in the group
    manypens.extensions, copies of `packages`, and modules from source text (`modules`: name ->
    source). Returns `site`."""
    site.mkdir(parents=True, exist_ok=True)
    info = site / f"{name.replace('-', '_')}-0.1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: 0.1.0\n")
    lines = ["[manypens.extensions]", *(f"{key} = {value}" for key, value in entry_points.items())]
    (info / "entry_points.txt").write_text("\n".join(lines) + "\n")
    for package in packages:
        shutil.copytree(package, site / package.name, ignore=shutil.ignore_patterns("__pycache__"))
    for module, source in (modules or {}).items():
        (site / f"{module}.py").write_text(source)
    return site


def standin_in_process(monkeypatch: Any) -> None:
    """Makes the stand-ins loadable in this process, for an application made with create_app: the
    directory of the package `standin` on sys.path, and its entry points next to those of the
    installed packages (group manypens.extensions). `monkeypatch` undoes both after the test."""
    from importlib import metadata

    monkeypatch.syspath_prepend(str(STANDIN.parent))
    original = metadata.entry_points
    group = "manypens.extensions"
    extra = [
        metadata.EntryPoint(name=name, value=value, group=group)
        for name, value in STANDIN_ENTRY_POINTS.items()
    ]

    def entry_points(**params: Any) -> Any:
        found = original(**params)
        if params.get("group") == group:
            return metadata.EntryPoints([*found, *extra])
        return found

    monkeypatch.setattr(metadata, "entry_points", entry_points)
