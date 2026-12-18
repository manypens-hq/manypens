#!/usr/bin/env python3
"""Upgrade test: installations of ManyPens 0.3 from the package index, updated to the packages of
this checkout the ways docs/installation.md describes ("From 0.3 to 0.4", "Removing a part").

Usage:
    uv run python scripts/upgrade_test.py [--python VERSION] [--wheels DIR] [--way NAME]...

    --python VERSION  Python of the environments (default 3.12)
    --wheels DIR      a directory with the wheels of the packages; without it, they are built
                      from this checkout with `uv build --all-packages --wheel`
    --way NAME        only this way (repeatable); without it, every way

Up to 0.3 the package manypens held all the files; since 0.4 the suite manypens holds none and
installs manypens-core, manypens-draw, and manypens-projects, which share the package directory
manypens; the suite
and manypens-core both name the command `manypens`. Each way but the last starts with manypens 0.3.0
from the package index (in a virtual environment, or as a tool of uv or pipx) and a data
directory that `manypens init` of that version created:

  pip        the commands of the guide: `pip uninstall --yes manypens`, then `pip install manypens`
  uv         `uv pip install --upgrade manypens`, which the guide says needs nothing more
  repair     `pip install --upgrade manypens`, which the guide says breaks the installation
             (checked: `manypens` fails with ModuleNotFoundError), then the commands of the guide
             that put the files back
  uv-tool    `uv tool upgrade manypens`, which the guide says needs nothing more
  pipx       pipx that installs with pip (as older pipx versions do): `pipx upgrade manypens`,
             which the guide says breaks the installation (checked), then `pipx reinstall
             manypens`, which the guide gives for the update and as the repair
  pipx-uv    pipx that installs with uv: `pipx reinstall manypens`
  removed    manypens of this checkout in a fresh virtual environment, `pip uninstall manypens`,
             which the guide says removes the command (checked), then the commands of the guide
             that bring it back

The commands are those of the code blocks of the guide, run in bash with the virtual environment
of the test in place of the one of the guide, or those the text of the guide names. pip, uv, and
pipx take the packages of ManyPens from the wheels (PIP_FIND_LINKS, UV_FIND_LINKS) in exactly the
version of this checkout (a constraints file), the other dependencies from the package index;
pipx runs in a version of its own (PIPX), with uvx.

Afterwards each installation has to hold exactly the suite and its packages in the version of the
checkout (the way removed: the packages without the suite), say it for `manypens --version`,
import manypens.draw and manypens.projects, and migrate the data directory of the old version
(`manypens migrate`).
Exit code 0 only if every way passed, 1 if one failed, 2 for wrong usage.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Callable, Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "docs" / "installation.md"
SECTION = "### From 0.3 to 0.4"
REMOVED_SECTION = "### Removing a part"
# The virtual environment of the guide, replaced by the one of each way
GUIDE_VENV = "~/manypens-venv"
FROM = "0.3.0"
# The packages the suite installs; the wheel of each is in --wheels
PACKAGES = ("manypens", "manypens-core", "manypens-draw", "manypens-projects")
# The version of pipx the test runs; 1.21 is the first with the choice of the backend (--backend)
PIPX = "pipx==1.21.6"
# Variables passed on to the commands: what pip and uv need to reach the package index, the
# locale, and the temporary directory
PASSED_ON = {
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "http_proxy", "https_proxy",
    "no_proxy", "all_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "LANG",
    "TMPDIR", "UV_NATIVE_TLS", "UV_SYSTEM_CERTS", "UV_INDEX_URL", "UV_DEFAULT_INDEX",
    "PIP_INDEX_URL", "PIP_CERT", "UV_CACHE_DIR", "XDG_CACHE_HOME",
}  # fmt: skip
TIMEOUT = 600
# The platform is gone, while the files 0.3 did not have, such as those of Projects, keep the
# package manypens
MISSING_MODULE = "No module named 'manypens.cli'"


class Failure(Exception):
    """A way failed; the message says what was expected and what happened."""


def say(text: str) -> None:
    print(text, flush=True)


def project_version() -> str:
    with (ROOT / "packages" / "core" / "pyproject.toml").open("rb") as f:
        version: str = tomllib.load(f)["project"]["version"]
    return version


def wheel_name(package: str, version: str) -> str:
    return f"{re.sub(r'[-_.]+', '_', package).lower()}-{version}-py3-none-any.whl"


def guide_blocks(section: str = SECTION) -> list[str]:
    """The code blocks (bash) of a section of the guide, up to the next heading."""
    text = GUIDE.read_text(encoding="utf-8")
    start = text.index(f"\n{section}\n")
    end = re.search(r"^#{2,3} ", text[start + len(section) + 2 :], re.MULTILINE)
    part = text[start : start + len(section) + 2 + end.start() if end else len(text)]
    return re.findall(r"^```bash\n(.*?)^```$", part, re.MULTILINE | re.DOTALL)


def guide_block(first_line: str, section: str = SECTION) -> str:
    """The block of a section of the guide that starts with `first_line` after the activation of
    the virtual environment."""
    found = [
        block
        for block in guide_blocks(section)
        if block.startswith(f"source {GUIDE_VENV}/bin/activate\n")
        and block.splitlines()[1].startswith(first_line)
    ]
    if len(found) != 1:
        raise Failure(
            f"the guide ({GUIDE.name}, {section}) has {len(found)} blocks after "
            f"`source {GUIDE_VENV}/bin/activate` that go on with {first_line!r}"
        )
    return found[0]


def run(
    command: Sequence[str | Path], env: dict[str, str], cwd: Path, what: str, check: bool = True
) -> subprocess.CompletedProcess[str]:
    done = subprocess.run(
        [str(part) for part in command], env=env, cwd=cwd, capture_output=True, text=True,
        timeout=TIMEOUT, check=False,
    )  # fmt: skip
    if check and done.returncode != 0:
        raise Failure(f"{what} ended with exit code {done.returncode}:\n{done.stdout}{done.stderr}")
    return done


class Way:
    """The directory of one way: its home, its data directory, and where pip, uv, and pipx find the
    packages of the checkout. `pin` limits manypens to one version, `install` puts manypens there
    the way the way needs, and `command` and `python` are the command `manypens` and the Python of
    the environment that holds it."""

    def __init__(self, name: str, tmp: Path, python: str, wheels: Path, version: str) -> None:
        self.name, self.python_version, self.version = name, python, version
        self.root = tmp / name
        self.venv, self.data = self.root / "venv", self.root / "data"
        self.root.mkdir()
        self.env = {k: v for k, v in os.environ.items() if k in PASSED_ON}
        self.env.update({
            "PATH": os.environ["PATH"],
            "HOME": str(self.root),
            "MP_DATA_DIR": str(self.data),
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "PIP_FIND_LINKS": str(wheels),
            "UV_FIND_LINKS": str(wheels),
            "UV_TOOL_DIR": str(self.root / "uv-tools"),
            "UV_TOOL_BIN_DIR": str(self.root / "bin"),
            "PIPX_HOME": str(self.root / "pipx"),
            "PIPX_BIN_DIR": str(self.root / "bin"),
        })  # fmt: skip
        self.command = self.venv / "bin" / "manypens"
        self.python = self.venv / "bin" / "python"

    def pin(self, version: str) -> None:
        """Only this version of manypens, of the package index or of the wheels."""
        constraints = self.root / f"constraints-{version}.txt"
        constraints.write_text(
            "".join(
                f"{package}=={version}\n" for package in PACKAGES[: 1 if version == FROM else None]
            ),
            encoding="utf-8",
        )
        self.env.update({"PIP_CONSTRAINT": str(constraints), "UV_CONSTRAINT": str(constraints)})

    def venv_with(self, version: str) -> None:
        """A virtual environment with manypens in `version`, installed with pip."""
        run(["uv", "venv", "--seed", "--python", self.python_version, self.venv], self.env,
            self.root, "uv venv")  # fmt: skip
        self.pin(version)
        run([self.venv / "bin" / "pip", "install", "manypens"], self.env, self.root,
            f"pip install manypens ({version})")  # fmt: skip
        self.pin(self.version)

    def pipx(self, *args: str) -> list[str]:
        return ["uvx", "--python", self.python_version, "--from", PIPX, "pipx", *args]

    def initialized(self) -> None:
        """The data directory of the installed version, as `manypens init` creates it."""
        self.expect_version(FROM)
        run([self.command, "init"], self.env, self.root, f"manypens init ({FROM})")

    def bash(
        self, commands: str, what: str, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        """`commands` of the guide in bash, with this virtual environment in place of the one of
        the guide."""
        script = commands.replace(GUIDE_VENV, str(self.venv))
        say("    $ " + script.strip().replace("\n", "\n    $ "))
        return run(["bash", "-e", "-o", "pipefail", "-c", script], self.env, self.root, what, check)

    def shell(self, *command: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        """A command the text of the guide names."""
        say("    $ " + " ".join(command))
        return run(command, self.env, self.root, " ".join(command), check)

    def expect_version(self, version: str) -> None:
        if not self.command.exists():
            raise Failure(f"there is no command {self.command}")
        printed = run([self.command, "--version"], self.env, self.root, "manypens --version")
        if printed.stdout.strip() != version:
            raise Failure(f"manypens --version says {printed.stdout.strip()!r}, not {version}")

    def expect_broken(self, after: str) -> None:
        """What the guide says of an update of 0.3 with pip's --upgrade: the command is there, and
        fails for want of the platform (manypens.cli)."""
        broken = run([self.command, "--version"], self.env, self.root, "manypens", check=False)
        if broken.returncode == 0 or MISSING_MODULE not in broken.stderr:
            raise Failure(
                f"{after} no longer breaks the installation as the guide says (manypens "
                f"--version ended with {broken.returncode}: {broken.stdout}{broken.stderr}): "
                "correct the guide"
            )
        say("    manypens: ModuleNotFoundError, as the guide says")

    def check_updated(self, packages: Sequence[str] = PACKAGES) -> None:
        """The packages in the version of the checkout, Draw and Projects found, and the data
        directory of the old version migrated."""
        self.expect_version(self.version)
        listed = run(
            [self.python, "-c", "import importlib.metadata as m; [print(d.metadata['Name'], "
             "d.version) for d in m.distributions() if d.metadata['Name'].startswith('manypens')]"],
            self.env, self.root, "the installed packages",
        ).stdout.split("\n")  # fmt: skip
        found = sorted(line.strip() for line in listed if line.strip())
        expected = sorted(f"{package} {self.version}" for package in packages)
        if found != expected:
            raise Failure(f"installed are {found}, expected {expected}")
        imports = "import manypens.app, manypens.draw.boards, manypens.projects.tool"
        run([self.python, "-c", imports],
            self.env, self.root, "import manypens.draw and manypens.projects")  # fmt: skip
        migrated = run([self.command, "migrate"], self.env, self.root, "manypens migrate")
        say(f"    {', '.join(found)}; manypens migrate: {migrated.stdout.strip().splitlines()[-1]}")


def way_pip(way: Way) -> None:
    way.venv_with(FROM)
    way.initialized()
    way.bash(guide_block("pip uninstall --yes manypens"), "uninstall, then install")
    way.check_updated()


def way_uv(way: Way) -> None:
    way.venv_with(FROM)
    way.initialized()
    # The guide names the command in the text; the block of the guide activates the environment
    way.bash(f"source {GUIDE_VENV}/bin/activate\nuv pip install --upgrade manypens\n", "uv pip")
    way.check_updated()


def way_repair(way: Way) -> None:
    way.venv_with(FROM)
    way.initialized()
    way.bash(f"source {GUIDE_VENV}/bin/activate\npip install --upgrade manypens\n", "pip --upgrade")
    way.expect_broken("pip install --upgrade from 0.3")
    way.bash(guide_block('version="$(python -c'), "the repair of the guide")
    way.check_updated()


def way_uv_tool(way: Way) -> None:
    tool = Path(way.env["UV_TOOL_DIR"]) / "manypens"
    way.command, way.python = way.root / "bin" / "manypens", tool / "bin" / "python"
    way.pin(FROM)
    way.shell("uv", "tool", "install", "--python", way.python_version, "manypens")
    # uv keeps the constraints of the installation in its receipt and keeps to them in every
    # upgrade; a tool installed while 0.3 was the newest version has none
    receipt = tool / "uv-receipt.toml"
    kept = [
        line
        for line in receipt.read_text(encoding="utf-8").splitlines()
        if not line.startswith("constraints = ")
    ]
    receipt.write_text("\n".join(kept) + "\n", encoding="utf-8")
    if "constraints" in tomllib.loads(receipt.read_text(encoding="utf-8"))["tool"]:
        raise Failure(f"{receipt} still holds constraints: uv writes them differently now")
    way.initialized()
    way.pin(way.version)
    way.shell("uv", "tool", "upgrade", "manypens")
    way.check_updated()


def pipx_way(way: Way, backend: str) -> None:
    way.command = way.root / "bin" / "manypens"
    way.python = Path(way.env["PIPX_HOME"]) / "venvs" / "manypens" / "bin" / "python"
    way.pin(FROM)
    way.shell(*way.pipx("install", "--backend", backend, "manypens"))
    way.initialized()
    way.pin(way.version)
    if backend == "pip":
        way.shell(*way.pipx("upgrade", "manypens"))
        way.expect_broken("pipx upgrade (with pip) from 0.3")
    way.shell(*way.pipx("reinstall", "manypens"))
    way.check_updated()


def way_removed(way: Way) -> None:
    way.venv_with(way.version)
    run([way.command, "init"], way.env, way.root, "manypens init")
    way.bash(f"source {GUIDE_VENV}/bin/activate\npip uninstall --yes manypens\n", "pip uninstall")
    if way.command.exists():
        raise Failure(
            "pip uninstall manypens no longer removes the command manypens of manypens-core, as "
            "the guide says: correct the guide"
        )
    say("    manypens: gone, as the guide says")
    way.bash(guide_block('version="$(python -c', REMOVED_SECTION), "the commands of the guide")
    way.check_updated(PACKAGES[1:])


WAYS: dict[str, Callable[[Way], None]] = {
    "pip": way_pip,
    "uv": way_uv,
    "repair": way_repair,
    "uv-tool": way_uv_tool,
    "pipx": lambda way: pipx_way(way, "pip"),
    "pipx-uv": lambda way: pipx_way(way, "uv"),
    "removed": way_removed,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="upgrade_test.py", description=__doc__.split("\n\n")[0])
    parser.add_argument("--python", default="3.12", metavar="VERSION")
    parser.add_argument("--wheels", type=Path, metavar="DIR")
    parser.add_argument("--way", action="append", choices=list(WAYS), metavar="NAME")
    args = parser.parse_args(argv)
    if args.wheels is not None and not args.wheels.is_dir():
        print(f"upgrade_test.py: --wheels: no directory {args.wheels}", file=sys.stderr)
        return 2
    version = project_version()
    names = args.way or list(WAYS)
    tmp = Path(tempfile.mkdtemp(prefix="manypens-upgrade-test-")).resolve()
    failures = []
    try:
        wheels = args.wheels.resolve() if args.wheels else tmp / "dist"
        if args.wheels is None:
            say("==> Wheels of this checkout")
            run(["uv", "build", "--all-packages", "--wheel", "--out-dir", wheels],
                dict(os.environ), ROOT, "uv build --all-packages --wheel")  # fmt: skip
        missing = [p for p in PACKAGES if not (wheels / wheel_name(p, version)).is_file()]
        if missing:
            raise Failure(f"{wheels} has no wheel of {', '.join(missing)} in {version}")
        for name in names:
            what = f"manypens {FROM}, updated to" if name != "removed" else "a part removed from"
            say(f"\n==> {name}: {what} manypens {version}")
            try:
                WAYS[name](Way(name, tmp, args.python, wheels, version))
                say("    ok")
            except (Failure, subprocess.TimeoutExpired) as exc:
                failures.append(f"{name}: {exc}")
                say(f"    FAILED: {exc}")
    except Failure as exc:
        failures.append(str(exc))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if failures:
        print("\nFAILED: " + "\nFAILED: ".join(failures), file=sys.stderr, flush=True)
        return 1
    say(f"\nUpgrade test passed: {', '.join(names)}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
