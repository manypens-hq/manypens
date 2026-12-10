"""scripts/dev-env.sh and the library FriBiDi on macOS: where Homebrew has the library, the script
puts the library directory of Homebrew on the fallback search path of the dynamic loader
(DYLD_FALLBACK_LIBRARY_PATH), in front of the defaults of macOS and behind a value that is already
set, so that Pillow finds the library. Without Homebrew, without the library, and on every other
system it sets nothing, says nothing, and does not fail.

The system and Homebrew are stand-ins (the commands `uname` and `brew` in front of the PATH), so
these tests run the same on every system. The script is read from a copy in a directory of the
test, under `set -euo pipefail` as scripts/dev.sh and scripts/test.sh read it; what it creates
stays in that directory.

The script also finds the repository it belongs to from its own path, in bash and in zsh: a
developer reads it by hand in the shell of the terminal, which is zsh on macOS. Without zsh that
test is skipped, unless MP_TEST_ZSH=required: then it fails. The continuous integration sets it in
the job of the Python tests that runs this module, which installs zsh, and on macOS
(.github/workflows/ci.yml).
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# The default of the dynamic loader of macOS for older programs, as its manual names it (newer
# ones have none): the script keeps both directories at the end, so that setting the variable
# takes nothing away from such programs
MACOS_DEFAULTS = "/usr/local/lib:/usr/lib"
# Says how the shell holds the variable after the script. A child process cannot say it on macOS:
# the system removes the variable from the environment of its own commands.
SHOW = """
if [ "${DYLD_FALLBACK_LIBRARY_PATH+set}" != set ]; then
    echo "not set"
elif [[ "$(declare -p DYLD_FALLBACK_LIBRARY_PATH)" == "declare -x "* ]]; then
    echo "exported: $DYLD_FALLBACK_LIBRARY_PATH"
else
    echo "not exported: $DYLD_FALLBACK_LIBRARY_PATH"
fi
"""


def stand_in(path: Path, body: str) -> None:
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)


def library_path(
    tmp_path: Path,
    system: str,
    *,
    brew: bool = True,
    brew_fails: bool = False,
    fribidi: bool = True,
    before: str = "",
    times: int = 1,
) -> str:
    """Reads scripts/dev-env.sh `times` times in a shell where `uname -s` answers `system`, and
    returns what SHOW says. With `brew`, Homebrew is installed under tmp_path/homebrew, with the
    library if `fribidi`; its command notes every call in tmp_path/brew-calls. `before` runs in the
    shell first. The script must end without an error and without a word."""
    root = tmp_path / "repository"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "dev-env.sh", root / "scripts")
    # The secret, which the script would otherwise generate with python3: the PATH below has only
    # the commands of the system
    (root / ".dev").mkdir()
    (root / ".dev" / "secret_key").write_text("k" * 64 + "\n")
    commands = tmp_path / "bin"
    commands.mkdir()
    stand_in(commands / "uname", f'echo "{system}"')
    prefix = tmp_path / "homebrew"
    (prefix / "lib").mkdir(parents=True)
    if fribidi:
        (prefix / "lib" / "libfribidi.dylib").touch()
    if brew:
        answer = 'echo "Error: no prefix" >&2; exit 1' if brew_fails else f'echo "{prefix}"'
        note = f'echo "$*" >> "{tmp_path / "brew-calls"}"'
        stand_in(commands / "brew", f'{note}\nif [ "$1" = "--prefix" ]; then {answer}; fi')
    bash = shutil.which("bash")
    assert bash, "bash is not installed"
    script = "set -euo pipefail\n" + before + "\n" + "source scripts/dev-env.sh\n" * times + SHOW
    # Neither the real Homebrew nor a value of the calling shell reaches the script
    env = {"PATH": f"{commands}:/usr/bin:/bin", "HOME": str(tmp_path)}
    r = subprocess.run(
        [bash, "-c", script], cwd=root, env=env, capture_output=True, text=True, timeout=60
    )
    assert (r.returncode, r.stderr) == (0, ""), (r.returncode, r.stdout, r.stderr)
    return r.stdout.rstrip("\n")


def brew_calls(tmp_path: Path) -> list[str]:
    notes = tmp_path / "brew-calls"
    return notes.read_text().splitlines() if notes.exists() else []


def test_on_macos_the_library_directory_of_homebrew_comes_before_the_defaults(
    tmp_path: Path,
) -> None:
    lib = tmp_path / "homebrew" / "lib"
    assert library_path(tmp_path, "Darwin") == f"exported: {lib}:{MACOS_DEFAULTS}"
    assert brew_calls(tmp_path) == ["--prefix"]  # asked, not assumed to be in a fixed place


def test_on_macos_without_the_library_in_homebrew_nothing_is_set(tmp_path: Path) -> None:
    assert library_path(tmp_path, "Darwin", fribidi=False) == "not set"
    assert brew_calls(tmp_path) == ["--prefix"]


def test_on_macos_without_homebrew_nothing_is_set_and_nothing_fails(tmp_path: Path) -> None:
    assert library_path(tmp_path, "Darwin", brew=False) == "not set"


def test_on_macos_with_a_homebrew_that_fails_nothing_is_set_and_nothing_fails(
    tmp_path: Path,
) -> None:
    assert library_path(tmp_path, "Darwin", brew_fails=True) == "not set"
    assert brew_calls(tmp_path) == ["--prefix"]


def test_on_linux_nothing_is_set_and_homebrew_is_not_called(tmp_path: Path) -> None:
    assert library_path(tmp_path, "Linux") == "not set"
    assert brew_calls(tmp_path) == []


def test_a_value_that_is_already_set_stays_and_comes_first(tmp_path: Path) -> None:
    lib = tmp_path / "homebrew" / "lib"
    before = "DYLD_FALLBACK_LIBRARY_PATH=/opt/own/lib"
    expected = f"exported: /opt/own/lib:{lib}:{MACOS_DEFAULTS}"
    assert library_path(tmp_path, "Darwin", before=before) == expected


def test_a_value_stays_as_it_is_where_nothing_is_added(tmp_path: Path) -> None:
    before = "DYLD_FALLBACK_LIBRARY_PATH=/opt/own/lib"
    assert library_path(tmp_path, "Linux", before=before) == "not exported: /opt/own/lib"


def test_reading_the_script_twice_adds_the_directory_once(tmp_path: Path) -> None:
    lib = tmp_path / "homebrew" / "lib"
    assert library_path(tmp_path, "Darwin", times=2) == f"exported: {lib}:{MACOS_DEFAULTS}"


@pytest.mark.parametrize("shell", ["bash", "zsh"])
def test_the_script_finds_its_repository_from_its_own_path(tmp_path: Path, shell: str) -> None:
    """Read from the repository and from another directory, the script names the repository it is
    in, and creates nothing outside of it. A shell that does not say where the file is that it
    reads would take the directory above the working directory."""
    command = shutil.which(shell)
    if command is None and shell == "zsh" and os.environ.get("MP_TEST_ZSH") == "required":
        pytest.fail("MP_TEST_ZSH=required, but zsh is not installed")
    if command is None:
        pytest.skip(f"{shell} is not installed")
    root = tmp_path / "work" / "repository"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "dev-env.sh", root / "scripts")
    (root / ".dev").mkdir()
    (root / ".dev" / "secret_key").write_text("k" * 64 + "\n")
    commands = tmp_path / "bin"
    commands.mkdir()
    stand_in(commands / "uname", 'echo "Linux"')
    elsewhere = tmp_path / "work" / "elsewhere" / "deeper"
    elsewhere.mkdir(parents=True)
    # zsh without the files of the user and of the system, bash as the scripts run it
    argv = [command, "-f", "-c"] if shell == "zsh" else [command, "-c"]
    show = 'printf "%s\\n" "$ROOT" "$MP_DATA_DIR" "${_self-not set}"'
    env = {"PATH": f"{commands}:/usr/bin:/bin", "HOME": str(tmp_path), "MP_TEST_DATABASE": "sqlite"}
    for cwd, path in ((root, "scripts/dev-env.sh"), (elsewhere, f"{root}/scripts/dev-env.sh")):
        for strict in ("", "set -eu\n"):
            r = subprocess.run(
                [*argv, f'{strict}source "{path}"\n{show}'],
                cwd=cwd,
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )
            assert (r.returncode, r.stderr) == (0, ""), (r.returncode, r.stdout, r.stderr)
            found, data, helper = r.stdout.splitlines()
            assert Path(found).samefile(root), (cwd, strict, found)
            assert Path(data) == Path(found) / ".dev" / "data"
            assert helper == "not set"  # the script leaves no helper variable behind
    # Nothing was created next to the repository, above it, or where the script was read from
    assert sorted(p.name for p in (tmp_path / "work").iterdir()) == ["elsewhere", "repository"]
    assert list(elsewhere.iterdir()) == []
    assert sorted(p.name for p in tmp_path.iterdir()) == ["bin", "work"]
    assert sorted(p.name for p in (root / ".dev").iterdir()) == ["secret_key"]
