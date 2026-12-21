"""Files and directories only their owner can read.

What ManyPens creates in the data directory (the directory itself, manypens.toml, the SQLite
database with its write-ahead log, the directory of the images and the images) holds the password
hashes, the hashes of sessions and access keys, and the content of every board. It is created for
the owner only (directories 0700, files 0600), whatever the umask of the process says. What exists
already is never changed: a directory or file the operator created keeps its mode, and
`open_to_others` names it so that the commands can warn.

Windows has no such modes: nothing is set and nothing is reported there.
"""

from __future__ import annotations

import os
import shlex
import stat
from pathlib import Path

POSIX = os.name == "posix"


def binary() -> int:
    """The flag that opens a file without translating line ends: os.O_BINARY on Windows, which opens
    a descriptor in text mode without it, and nothing elsewhere."""
    return getattr(os, "O_BINARY", 0)


def make_dir(path: Path) -> None:
    """Creates the directory and its missing parents, each for its owner only. One that exists stays
    as it is."""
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
            directory.chmod(
                0o700
            )  # mkdir applies the umask, which may take the owner's own bits away
    if not path.is_dir():
        raise NotADirectoryError(str(path))


def make_file(path: Path) -> bool:
    """Creates an empty file for its owner only, unless the file exists; returns whether it created
    it."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | binary(), 0o600)
    except FileExistsError:
        return False
    try:
        if POSIX:
            os.fchmod(fd, 0o600)
    finally:
        os.close(fd)
    return True


def write_file(path: Path, content: bytes) -> None:
    """Writes a new file for its owner only, byte for byte."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | binary(), 0o600)
    with os.fdopen(fd, "wb") as f:
        if POSIX:
            os.fchmod(fd, 0o600)
        f.write(content)


# What a path of the data directory holds, for the warning about it: the configuration holds other
# secrets than the database, the images, and the directories that lead to them
HOLDS_DATA = "It holds password hashes and the content of the boards, or leads to them."
HOLDS_SECRETS = (
    "It holds the secret of the installation and may hold passwords (of the database, of the mail "
    "server)."
)


def open_to_others(paths: list[Path], holds: dict[Path, str] | None = None) -> list[str]:
    """One warning for each of the paths that exists and that the group or others can read, write,
    or enter, with the command that closes it, with the path quoted for the shell so that it can be
    copied as it is. `holds` says what a path holds, for those that do not hold HOLDS_DATA."""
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
            close = f"chmod {wanted} {shlex.quote(str(path))}"
            warnings.append(
                f"The {kind} {path} can be accessed by other users of this machine (mode "
                f"{mode:04o}). {(holds or {}).get(path, HOLDS_DATA)} Close it: {close}"
            )
    return warnings


def out_of_reach(paths: list[Path]) -> list[tuple[Path, int, int]]:
    """Each of the paths that exists and that this process cannot read and write (a directory: nor
    enter), with the user it belongs to and its mode: mostly a file left behind by another user,
    such as a database created by root in a data directory that was handed to the user of the
    service without `chown -R`. A path inside a directory this process cannot enter cannot be looked
    at; the directory is named instead, if it is among the paths."""
    if not POSIX:
        return []
    found = []
    for path in paths:
        try:
            info = path.stat()
        except OSError:
            continue
        wanted = os.R_OK | os.W_OK | (os.X_OK if stat.S_ISDIR(info.st_mode) else 0)
        if not os.access(path, wanted):
            found.append((path, info.st_uid, stat.S_IMODE(info.st_mode)))
    return found
