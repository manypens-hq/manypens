"""The CPUs the server counts as usable (manypens.core.security._usable_cpus), from which it takes
how many new passwords it hashes at the same time (HASH_SLOTS): the CPUs the process may run on,
fewer if a cgroup quota allows fewer (a container started with --cpus on a large machine, systemd's
CPUQuota). Here the cgroup files are written into a folder: cgroup v2 (cpu.max) and v1
(cpu.cfs_quota_us, cpu.cfs_period_us), without a quota, in the cgroup of the process or above it,
missing or broken. Whatever cannot be read counts as no quota.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from manypens.core import security


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """A machine with 16 CPUs the process may run on; returns the cgroup root and the cgroup file of
    the process (/proc/self/cgroup), both still empty."""
    monkeypatch.setattr(os, "sched_getaffinity", lambda _pid: set(range(16)), raising=False)
    root = tmp_path / "sys-fs-cgroup"
    root.mkdir()
    return root, tmp_path / "proc-self-cgroup"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_cgroup_v2_quota_of_a_container(machine: tuple[Path, Path]) -> None:
    root, own = machine
    write(own, "0::/\n")
    write(root / "cpu.max", "200000 100000\n")  # docker --cpus=2
    assert security._cgroup_cpus(root, own) == 2
    assert security._usable_cpus(root, own) == 2


def test_cgroup_v2_without_quota(machine: tuple[Path, Path]) -> None:
    root, own = machine
    write(own, "0::/\n")
    write(root / "cpu.max", "max 100000\n")
    assert security._cgroup_cpus(root, own) is None
    assert security._usable_cpus(root, own) == 16


def test_cgroup_v2_quota_of_a_service_and_of_the_slice_above_it(machine: tuple[Path, Path]) -> None:
    root, own = machine
    write(own, "0::/system.slice/manypens.service\n")
    write(root / "cpu.max", "max 100000\n")
    write(root / "system.slice/cpu.max", "300000 100000\n")
    write(root / "system.slice/manypens.service/cpu.max", "max 100000\n")
    assert security._usable_cpus(root, own) == 3
    write(root / "system.slice/manypens.service/cpu.max", "150000 100000\n")  # CPUQuota=150%
    assert security._cgroup_cpus(root, own) == 1.5
    assert security._usable_cpus(root, own) == 1  # whole CPUs


def test_cgroup_v1_quota(machine: tuple[Path, Path]) -> None:
    root, own = machine
    write(own, "4:memory:/\n3:cpu,cpuacct:/\n0::/\n")
    write(root / "cpu,cpuacct/cpu.cfs_quota_us", "400000\n")
    write(root / "cpu,cpuacct/cpu.cfs_period_us", "100000\n")
    assert security._cgroup_cpus(root, own) == 4
    assert security._usable_cpus(root, own) == 4


def test_cgroup_v1_without_quota_and_a_separate_cpu_folder(machine: tuple[Path, Path]) -> None:
    root, own = machine
    write(own, "2:cpuacct:/\n1:cpu:/user.slice\n")
    write(root / "cpu/cpu.cfs_quota_us", "-1\n")
    write(root / "cpu/cpu.cfs_period_us", "100000\n")
    write(root / "cpu/user.slice/cpu.cfs_quota_us", "-1\n")
    write(root / "cpu/user.slice/cpu.cfs_period_us", "100000\n")
    assert security._cgroup_cpus(root, own) is None
    assert security._usable_cpus(root, own) == 16
    write(root / "cpu/user.slice/cpu.cfs_quota_us", "50000\n")  # half a CPU
    assert security._cgroup_cpus(root, own) == 0.5
    assert security._usable_cpus(root, own) == 1  # at least one


def test_the_affinity_wins_when_it_allows_fewer_cpus(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, own = machine
    monkeypatch.setattr(os, "sched_getaffinity", lambda _pid: {0, 1}, raising=False)
    write(own, "0::/\n")
    write(root / "cpu.max", "800000 100000\n")
    assert security._usable_cpus(root, own) == 2


def test_missing_files_count_as_no_quota(machine: tuple[Path, Path]) -> None:
    root, own = machine  # neither the cgroup file of the process nor any cgroup file
    assert security._cgroup_cpus(root, own) is None
    assert security._usable_cpus(root, own) == 16
    assert security._cgroup_cpus(root / "not-there", own) is None


@pytest.mark.parametrize(
    "files",
    [
        {"cpu.max": ""},
        {"cpu.max": "max"},
        {"cpu.max": "two hundred 100000"},
        {"cpu.max": "200000 0"},
        {"cpu.max": "0 100000"},
        {"cpu.max": "200000 100000 3"},
        {"cpu.max": "\xff\xfe"},
        {"cpu.cfs_quota_us": "200000"},  # no period
        {"cpu.cfs_quota_us": "abc", "cpu.cfs_period_us": "100000"},
        {"cpu.cfs_quota_us": "200000", "cpu.cfs_period_us": "0"},
        {"cpu.cfs_quota_us": "-1", "cpu.cfs_period_us": "100000"},
    ],
    ids=repr,
)
def test_broken_quota_files_count_as_no_quota(machine: tuple[Path, Path], files: dict) -> None:
    root, own = machine
    write(own, "0::/\n")
    for name, text in files.items():
        (root / name).write_bytes(text.encode("latin-1"))
    assert security._cgroup_cpus(root, own) is None
    assert security._usable_cpus(root, own) == 16


def test_unreadable_files_count_as_no_quota(machine: tuple[Path, Path]) -> None:
    root, own = machine
    own.mkdir()  # a folder where the file should be: reading it fails, also as root
    (root / "cpu.max").mkdir()
    assert security._cgroup_cpus(root, own) is None
    assert security._usable_cpus(root, own) == 16


def test_a_broken_cgroup_file_of_the_process_still_finds_the_quota_of_a_container(
    machine: tuple[Path, Path],
) -> None:
    root, own = machine
    write(own, "garbage\n\n::\n0::\n")
    write(root / "cpu.max", "100000 100000\n")
    assert security._usable_cpus(root, own) == 1


def test_the_server_counts_its_cpus_with_the_quota() -> None:
    """HASH_SLOTS comes from _usable_cpus with the real files of this machine."""
    assert max(1, security._usable_cpus() // security._hasher.parallelism) == security.HASH_SLOTS
    try:
        affinity = len(os.sched_getaffinity(0))
    except AttributeError:
        affinity = os.cpu_count() or 1
    quota = security._cgroup_cpus()
    assert security._usable_cpus() == max(1, min(affinity, int(quota) if quota else affinity))


def test_without_a_cgroup_file_of_the_process_the_quota_of_a_container_counts(
    machine: tuple[Path, Path],
) -> None:
    """/proc/self/cgroup missing or without one usable line: the root of each mount is read all the
    same (in a container with its own cgroup namespace, its quota is there)."""
    root, own = machine
    write(root / "cpu.max", "200000 100000\n")
    assert security._usable_cpus(root, own) == 2
    write(own, "garbage\nno colons at all\n")
    assert security._usable_cpus(root, own) == 2
    write(root / "cpu.max", "max 100000\n")
    write(root / "cpu,cpuacct/cpu.cfs_quota_us", "300000\n")
    write(root / "cpu,cpuacct/cpu.cfs_period_us", "100000\n")
    assert security._usable_cpus(root, own) == 3


def test_hybrid_v1_and_v2_with_the_quota_in_the_unified_hierarchy(
    machine: tuple[Path, Path],
) -> None:
    """Hybrid: v1 hierarchies and v2 below unified/. The quota of the v2 cgroup counts."""
    root, own = machine
    write(own, "4:memory:/user.slice\n2:cpuacct:/\n1:cpu:/\n0::/user.slice/session.scope\n")
    write(root / "cpu/cpu.cfs_quota_us", "-1\n")
    write(root / "cpu/cpu.cfs_period_us", "100000\n")
    write(root / "unified/user.slice/session.scope/cpu.max", "max 100000\n")
    assert security._usable_cpus(root, own) == 16
    write(root / "unified/user.slice/cpu.max", "200000 100000\n")
    assert security._cgroup_cpus(root, own) == 2
    assert security._usable_cpus(root, own) == 2


@pytest.mark.parametrize(("quota", "period", "cpus"), [(150000, 50000, 3), (100000, 250000, 1)])
def test_a_v1_quota_is_divided_by_its_own_period(
    machine: tuple[Path, Path], quota: int, period: int, cpus: int
) -> None:
    root, own = machine
    write(own, "3:cpu,cpuacct:/\n")
    write(root / "cpu,cpuacct/cpu.cfs_quota_us", f"{quota}\n")
    write(root / "cpu,cpuacct/cpu.cfs_period_us", f"{period}\n")
    assert security._cgroup_cpus(root, own) == quota / period
    assert security._usable_cpus(root, own) == cpus


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_only_the_cgroup_of_the_process_in_the_hierarchy_of_the_cpu_controller_counts(
    machine: tuple[Path, Path], version: str
) -> None:
    """The process is in /a for the cpu controller and in /b for memory: the quota of another cgroup
    /b of the cpu controller does not limit it."""
    root, own = machine
    if version == "v1":
        write(own, "4:memory:/b\n3:cpu,cpuacct:/a\n")
        folder = root / "cpu,cpuacct"
        write(folder / "b/cpu.cfs_quota_us", "50000\n")  # another cgroup: half a CPU
        write(folder / "b/cpu.cfs_period_us", "100000\n")
    else:
        write(own, "4:memory:/b\n0::/a\n")
        folder = root
        write(folder / "b/cpu.max", "50000 100000\n")
    assert security._cgroup_cpus(root, own) is None
    assert security._usable_cpus(root, own) == 16
    if version == "v1":
        write(folder / "a/cpu.cfs_quota_us", "200000\n")
        write(folder / "a/cpu.cfs_period_us", "100000\n")
    else:
        write(folder / "a/cpu.max", "200000 100000\n")
    assert security._usable_cpus(root, own) == 2


def test_hybrid_each_hierarchy_reads_its_own_path(machine: tuple[Path, Path]) -> None:
    """Hybrid with different cgroups of the process in the cpu hierarchy (v1, /a) and in the
    unified one (v2, /b): each is read with its own path, never with the path of the other."""
    root, own = machine
    write(own, "4:memory:/m\n1:cpu:/a\n0::/b\n")
    # Foreign cgroups: the path of v2 in the cpu hierarchy, the path of v1 in the unified one
    write(root / "cpu/b/cpu.cfs_quota_us", "50000\n")
    write(root / "cpu/b/cpu.cfs_period_us", "100000\n")
    write(root / "unified/a/cpu.max", "50000 100000\n")
    assert security._cgroup_cpus(root, own) is None
    assert security._usable_cpus(root, own) == 16
    # The own cgroups: both quotas count, the smaller one wins
    write(root / "cpu/a/cpu.cfs_quota_us", "300000\n")
    write(root / "cpu/a/cpu.cfs_period_us", "100000\n")
    write(root / "unified/b/cpu.max", "200000 100000\n")
    assert security._cgroup_cpus(root, own) == 2
    assert security._usable_cpus(root, own) == 2
