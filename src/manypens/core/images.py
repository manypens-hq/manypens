"""Where uploaded images are kept: the image store of the application (app.state.images).

A tool stores the content of an image under a name and reads it back by that name. A name is made of
letters, digits, dots, underscores, and hyphens (ManyPens Draw uses the SHA-256 of the content and
the extension of its type, `<sha256>.png`), so equal names mean equal content and storing a name
again changes nothing. Images are never changed in place.

The built-in store (`files`) keeps every image as a file in the directory `images` of the data
directory (`<data_dir>/images/<name>`). Another store comes from an entry point `images.<name>` and
is chosen with the setting `images` (manypens.core.providers).
"""

from __future__ import annotations

import os
import re
import uuid
from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING

from . import private

if TYPE_CHECKING:
    from .config import Settings

NAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,199}")
FOLDER = "images"  # in the data directory


def checked_name(name: str) -> str:
    """The name, if it can name an image; raises ValueError otherwise (no path, no leading dot)."""
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError(f"{name!r} cannot be the name of an image")
    return name


class ImageStore(ABC):
    """Keeps the content of images by name. The methods run in a thread of the thread pool."""

    @abstractmethod
    def save(self, name: str, content: bytes) -> None:
        """Keep `content` under `name`. A name that is there already keeps its content."""

    @abstractmethod
    def load(self, name: str) -> bytes | None:
        """The content of the image `name`, None if there is none."""

    def file(self, name: str) -> Path | None:
        """A file on this machine that holds the image, if the store keeps it in one (the server
        then sends the file as it is); None otherwise, and the content comes from `load`."""
        return None


class FileImages(ImageStore):
    """The built-in store: a file per image in `<data_dir>/images`."""

    def __init__(self, settings: Settings) -> None:
        self.folder = Path(settings.data_dir) / FOLDER

    def _path(self, name: str) -> Path:
        return self.folder / checked_name(name)

    def save(self, name: str, content: bytes) -> None:
        path = self._path(name)
        if path.exists():
            return
        private.make_dir(path.parent)  # for the owner only, like the files in it
        # Written under a name of its own first, so that a reader never sees half a file.
        tmp = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
        private.write_file(tmp, content)
        os.replace(tmp, path)

    def load(self, name: str) -> bytes | None:
        path = self._path(name)
        return path.read_bytes() if path.is_file() else None

    def file(self, name: str) -> Path | None:
        path = self._path(name)
        return path if path.is_file() else None
