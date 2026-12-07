"""An image store of its own: every image in the directory STANDIN_VAULT (not in the data
directory), as `<name>.bin`, without a file the server could send as it is."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from manypens.extensions import ImageStore


class Vault(ImageStore):
    def __init__(self, settings: Any) -> None:
        self.folder = Path(os.environ["STANDIN_VAULT"])
        self.folder.mkdir(parents=True, exist_ok=True)

    def save(self, name: str, content: bytes) -> None:
        path = self.folder / f"{name}.bin"
        if not path.exists():
            path.write_bytes(content)

    def load(self, name: str) -> bytes | None:
        path = self.folder / f"{name}.bin"
        return path.read_bytes() if path.is_file() else None
