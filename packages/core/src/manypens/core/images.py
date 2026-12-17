"""Where uploaded images are kept: the image store of the application (app.state.images).

A tool stores the content of an image under a name and reads it back by that name. A name is made of
letters, digits, dots, underscores, and hyphens (ManyPens Draw uses the SHA-256 of the content and
the extension of its type, `<sha256>.png`), so equal names mean equal content and storing a name
again changes nothing. Images are never changed in place.

The built-in store (`files`) keeps every image as a file in the directory `images` of the data
directory (`<data_dir>/images/<name>`). Another store comes from an entry point `images.<name>` and
is chosen with the setting `images` (manypens.core.providers).

A tool removes the images it no longer uses with `remove`. A name may be saved again while it is
removed (by another upload of the same content), so `remove` keeps an image saved at or after the
time it is given; `save` counts as saving also when the name is there already. The built-in store
also lists the images it keeps (`saved_before`) and removes what a save that never ended left
behind (`remove_unfinished`); another store may leave these to its own means.
"""

from __future__ import annotations

import contextlib
import os
import re
import threading
import uuid
from abc import ABC, abstractmethod
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from . import private

if TYPE_CHECKING:
    from .config import Settings

NAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,199}")
FOLDER = "images"  # in the data directory
UNFINISHED = ".tmp"  # the end of the name a file is written under before it is renamed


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

    def remove(self, name: str, unless_saved_since: datetime | None = None) -> bool:
        """Remove the image `name`, unless it was saved (or saved again) at or after
        `unless_saved_since`; whether it was removed. A store that cannot remove keeps it (the
        default)."""
        return False

    def saved_before(self, time: datetime) -> list[str]:
        """The names of the images last saved before `time`, as far as the store can list them
        (the default: none)."""
        return []

    def remove_unfinished(self, before: datetime) -> int:
        """Remove what saves that never ended (the process ended while it wrote) left behind
        before `before`; the number removed (the default: none)."""
        return 0


# Saving a name and removing it take turns: a save that finds its name keeps it by giving it a new
# time, and a removal looks at that time right before it removes. Both are short (the content is
# written outside the lock). One lock for every store of the process: the data directory has a
# single application process (manypens.core.db).
_TURNS = threading.Lock()


class FileImages(ImageStore):
    """The built-in store: a file per image in `<data_dir>/images`."""

    def __init__(self, settings: Settings) -> None:
        self.folder = Path(settings.data_dir) / FOLDER

    def _path(self, name: str) -> Path:
        return self.folder / checked_name(name)

    def save(self, name: str, content: bytes) -> None:
        path = self._path(name)
        with _TURNS:
            if path.exists():
                os.utime(path)  # saved again: a removal that looks at it now keeps it
                return
        private.make_dir(path.parent)  # for the owner only, like the files in it
        # Written under a name of its own first, so that a reader never sees half a file.
        tmp = path.with_suffix(f".{uuid.uuid4().hex}{UNFINISHED}")
        try:
            private.write_file(tmp, content)
            with _TURNS:
                os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise

    def remove(self, name: str, unless_saved_since: datetime | None = None) -> bool:
        path = self._path(name)
        with _TURNS:
            try:
                if unless_saved_since is not None and _saved_at(path) >= unless_saved_since:
                    return False
                path.unlink()
            except FileNotFoundError:
                return False
            return True

    def saved_before(self, time: datetime) -> list[str]:
        return [
            entry.name
            for entry in self._entries(before=time)
            if not entry.name.endswith(UNFINISHED) and NAME.fullmatch(entry.name)
        ]

    def remove_unfinished(self, before: datetime) -> int:
        removed = 0
        for entry in self._entries(before=before):
            if entry.name.endswith(UNFINISHED):
                with contextlib.suppress(FileNotFoundError):
                    entry.unlink()
                    removed += 1
        return removed

    def _entries(self, before: datetime) -> list[Path]:
        """The files in the folder last written before `before` (none while there is no folder;
        a file removed meanwhile is left out)."""
        entries = []
        with contextlib.suppress(FileNotFoundError):
            for entry in self.folder.iterdir():
                with contextlib.suppress(FileNotFoundError):
                    if entry.is_file() and _saved_at(entry) < before:
                        entries.append(entry)
        return entries

    def load(self, name: str) -> bytes | None:
        path = self._path(name)
        return path.read_bytes() if path.is_file() else None

    def file(self, name: str) -> Path | None:
        path = self._path(name)
        return path if path.is_file() else None


def _saved_at(path: Path) -> datetime:
    """When the file was last written (or saved again, FileImages.save); FileNotFoundError if it is
    gone."""
    return datetime.fromtimestamp(path.stat().st_mtime, UTC)
