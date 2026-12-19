"""Passwords (Argon2id), random values, and hashes for tokens."""

import base64
import hashlib
import hmac
import os
import secrets
import threading
import unicodedata
from pathlib import Path, PurePosixPath
from typing import Annotated

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from pydantic import Field

_hasher = PasswordHasher()  # Argon2id with the argon2-cffi defaults (RFC 9106, LOW_MEMORY profile)
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


# Where a cgroup quota of the CPU can be (Linux), below /sys/fs/cgroup: cgroup v2 at the root (or
# below unified/ next to v1), the cpu controller of v1 in a folder of its own
_CGROUP_V2_FOLDERS = ("", "unified")
_CGROUP_V1_FOLDERS = ("cpu", "cpu,cpuacct", "cpuacct,cpu")


def _cgroup_quota(folder: Path) -> float | None:
    """The CPUs the quota of one cgroup allows (v2: cpu.max "200000 100000", "max 100000" without a
    quota; v1: cpu.cfs_quota_us, -1 without a quota, by cpu.cfs_period_us), or None."""
    try:
        quota, period = (folder / "cpu.max").read_text().split()
        if quota != "max" and int(quota) > 0 and int(period) > 0:
            return int(quota) / int(period)
    except (OSError, ValueError):  # not there, not readable, or not two numbers
        pass
    try:
        quota_us = int((folder / "cpu.cfs_quota_us").read_text())
        period_us = int((folder / "cpu.cfs_period_us").read_text())
        if quota_us > 0 and period_us > 0:
            return quota_us / period_us
    except (OSError, ValueError):
        pass
    return None


def _cgroup_cpus(
    root: Path = Path("/sys/fs/cgroup"), own: Path = Path("/proc/self/cgroup")
) -> float | None:
    """The CPUs the cgroup quota allows this process (a container with --cpus, systemd's CPUQuota),
    or None without one: the smallest quota of its cgroup in the hierarchy of the cpu controller and
    of the cgroups above it, as far as they can be read. `own` has one line per hierarchy,
    "id:controllers:/path": for v1 the line with the controller cpu counts, for v2 the line
    "0::/path"; the cgroups of other controllers do not. The root of each mount is read in any case,
    also when `own` cannot be read: in a container with a cgroup namespace of its own, its cgroup is
    there."""
    v1_paths, v2_paths = {"/"}, {"/"}
    try:
        lines = own.read_text().splitlines()
    except (OSError, ValueError):
        lines = []
    for line in lines:
        if line.count(":") < 2:
            continue  # not a line of /proc/self/cgroup
        number, controllers, path = line.split(":", 2)
        if number == "0" and not controllers:
            v2_paths.add(path)
        elif "cpu" in controllers.split(","):
            v1_paths.add(path)
    quotas = []
    for folders, paths in ((_CGROUP_V2_FOLDERS, v2_paths), (_CGROUP_V1_FOLDERS, v1_paths)):
        for folder in folders:
            for path in paths:
                parts = PurePosixPath(path.strip()).parts[1:]
                for depth in range(len(parts) + 1):
                    if (quota := _cgroup_quota(root.joinpath(folder, *parts[:depth]))) is not None:
                        quotas.append(quota)
    return min(quotas, default=None)


def _usable_cpus(root: Path = Path("/sys/fs/cgroup"), own: Path = Path("/proc/self/cgroup")) -> int:
    """The CPUs this process can use: those it may run on (affinity), fewer if a cgroup quota allows
    fewer; whole CPUs, at least one."""
    try:
        cpus = len(os.sched_getaffinity(0))  # the CPUs this process may run on (Linux)
    except AttributeError:  # macOS, Windows
        cpus = os.cpu_count() or 1
    if (quota := _cgroup_cpus(root, own)) is not None:
        cpus = min(cpus, int(quota))
    return max(1, cpus)


# How many new passwords are hashed at the same time. One hash computes `parallelism` lanes (4) in
# threads of its own and keeps that many CPUs busy for about 0.1 s; several at once took every CPU,
# and every other request of the process (database writes, the realtime channel, the event loop)
# waited for a CPU meanwhile: on 2 CPUs, eight new passwords at once delayed an unrelated write by
# 0.2 to 0.5 s, on 1 CPU by 0.4 to 0.6 s. So one hash runs per `parallelism` usable CPUs (at least
# one; usable: those the process may run on, fewer under a cgroup quota, as in a container started
# with --cpus on a large machine), and further ones wait their turn: the last of them ends a little
# later than without the limit, and the rest of the process keeps CPUs. Checking a password
# (verify_password) is not limited: its response time must not depend on anything but its own work
# (see there).
HASH_SLOTS = max(1, _usable_cpus() // _hasher.parallelism)
_hash_slots = threading.BoundedSemaphore(HASH_SLOTS)

PASSWORD_MIN_LENGTH = 10
PASSWORD_MAX_LENGTH = 256


def hash_password(password: str) -> str:
    """The Argon2id hash of a new password; at most HASH_SLOTS at the same time in the process,
    further callers wait. Slow: never inside a writing transaction."""
    with _hash_slots:
        return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    """Check a password. Without a hash (no account, or an account without a password: None) no
    password is correct; the work is done anyway, against a stand-in hash, so the response time
    reveals nothing about accounts. An empty hash, which no version stores, counts as none as
    well."""
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and bool(password_hash)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def new_token() -> str:
    """256 bits of randomness, URL-safe."""
    return secrets.token_urlsafe(32)


def new_setup_key() -> str:
    """128 bits of randomness in Base32, in groups of four for typing, e.g. ABCD-EFGH-..."""
    raw = base64.b32encode(secrets.token_bytes(16)).decode().rstrip("=")
    return "-".join(raw[i : i + 4] for i in range(0, len(raw), 4))


def normalize_setup_key(key: str) -> str:
    return "".join(ch for ch in key.upper() if ch.isalnum())


def setup_key_hash(key: str) -> str:
    return sha256_hex(normalize_setup_key(key))


def constant_time_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def has_control_characters(text: str) -> bool:
    """Whether a text holds control characters (Unicode category Cc: C0 and C1, NUL, tab, line
    breaks, DEL) or unpaired surrogates (Cs). A name or an address is one line of text without them,
    and a database cannot store every one of them (PostgreSQL neither NUL nor an unpaired
    surrogate)."""
    return any(unicodedata.category(c) in ("Cc", "Cs") for c in text)


# Characters a name must not hold beyond those of has_control_characters, which other parts of a
# page would show differently from what the name says: the line and paragraph separators (U+2028,
# U+2029), which break the one line of a name, and the controls of the text direction that embed,
# override, or isolate (U+202A to U+202E, U+2066 to U+2069), which reorder the text after them, also
# outside the name, until the end of the paragraph. Marks of the text direction that only state the
# direction of one place (LRM, RLM, ALM) stay allowed, as do the joiners of emoji sequences and
# other invisible format characters (ZWJ, ZWNJ, variation selectors, tags, soft hyphen).
NAME_CONTROLS = frozenset("\u2028\u2029\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def has_name_control_characters(text: str) -> bool:
    """Whether a name (of an account, a workspace, a board, an access key) holds a character it must
    not: one of has_control_characters, or one of NAME_CONTROLS."""
    return has_control_characters(text) or not NAME_CONTROLS.isdisjoint(text)


# For without_name_controls: a separator becomes a space, a control of the text direction is dropped
_WITHOUT_NAME_CONTROLS = {ord(c): " " if c in "\u2028\u2029" else None for c in NAME_CONTROLS}


def without_name_controls(text: str) -> str:
    """The text without the characters of NAME_CONTROLS: a line or paragraph separator becomes a
    space, a control of the text direction is dropped. For a name that a file brings along (an
    exported board), so that a name stored before these characters were refused can still be
    imported."""
    return text.translate(_WITHOUT_NAME_CONTROLS)


# Length limits for API input: without a limit, login attempts with huge email addresses, for
# example, could put any number of large entries into the rate limiter and fill the memory.
Email = Annotated[str, Field(max_length=254)]
Password = Annotated[str, Field(max_length=1024)]
Token = Annotated[str, Field(max_length=512)]
Name = Annotated[str, Field(max_length=200)]
Short = Annotated[str, Field(max_length=40)]
