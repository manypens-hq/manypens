"""Receivers of events: `recorder` writes every event as a line of JSON to the file STANDIN_EVENTS,
`broken` fails on every event (the others get it all the same), `slow` takes STANDIN_SLOW_S seconds
for every event."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from manypens.extensions import Event, EventSink

_LOCK = threading.Lock()


class Recorder(EventSink):
    def __init__(self, settings: Any) -> None:
        self.file = Path(os.environ["STANDIN_EVENTS"])

    def receive(self, event: Event) -> None:
        line = json.dumps(event.as_json(), allow_nan=False)
        with _LOCK, self.file.open("a", encoding="utf-8") as out:
            out.write(line + "\n")


class Broken(EventSink):
    def __init__(self, settings: Any) -> None:
        pass

    def receive(self, event: Event) -> None:
        raise RuntimeError(f"broken on purpose: {event.name}")


class Slow(EventSink):
    def __init__(self, settings: Any) -> None:
        self.seconds = float(os.environ["STANDIN_SLOW_S"])

    def receive(self, event: Event) -> None:
        time.sleep(self.seconds)
