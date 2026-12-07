"""Files and directories only their owner can read.

What ManyPens creates in the data directory (the directory itself, manypens.toml, the SQLite database with its
write-ahead log, the directory of the images and the images) holds the password hashes, the hashes of sessions and
access keys, and the content of every board. It is created for the owner only (directories 0700, files 0600),
whatever the umask of the process says. What exists already is never changed: a directory or file the operator
created keeps its mode, and `open_to_others` names it so that the commands can warn.

Windows has no such modes: nothing is set and nothing is reported there.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

POSIX = os.name == "posix"


def make_dir(path: Path) -> None:
    """Creates the directory and its missing parents, each for its owner only. One that exists stays as it is."""
    missing = []
    for directory in (path, *path.parents):
        if directory.exists():
            break
        missing.append(directory)
    for directory in reversed(missing):
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            if not directory.is_dir():
                raise
            continue  # created by someone else in the meantime
        if POSIX:
            directory.chmod(0o700)  # mkdir applies the umask, which may take the owner's own bits away
    if not path.is_dir():
        raise NotADirectoryError(str(path))


def make_file(path: Path) -> bool:
    """Creates an empty file for its owner only, unless the file exists; returns whether it created it."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    try:
        if POSIX:
            os.fchmod(fd, 0o600)
    finally:
        os.close(fd)
    return True


def write_file(path: Path, content: bytes) -> None:
    """Writes a new file for its owner only."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        if POSIX:
            os.fchmod(fd, 0o600)
        f.write(content)


def open_to_others(paths: list[Path]) -> list[str]:
    """One warning for each of the paths that exists and that the group or others can read, write, or enter, with
    the command that closes it."""
    if not POSIX:
        return []
    warnings = []
    for path in paths:
        try:
            mode = stat.S_IMODE(path.stat().st_mode)
        except OSError:
            continue
        if mode & 0o077:
            kind, wanted = ("directory", "700") if path.is_dir() else ("file", "600")
            warnings.append(
                f"The {kind} {path} can be accessed by other users of this machine (mode {mode:04o}). It holds "
                f"password hashes and the content of the boards, or leads to them. Close it: chmod {wanted} {path}")
    return warnings
