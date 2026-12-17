#!/usr/bin/env python3
"""Upgrade test: an installation of ManyPens 0.3 from the package index, updated to the packages
of this checkout the ways docs/installation.md describes ("From 0.3 to 0.4").

Usage:
    uv run python scripts/upgrade_test.py [--python VERSION] [--wheels DIR] [--from VERSION]

    --python VERSION  Python of the virtual environments (default 3.12)
    --wheels DIR      a directory with the wheels of the packages; without it, they are built
                      from this checkout with `uv build --all-packages --wheel`
    --from VERSION    the version installed first, from the package index (default 0.3.0)

Up to 0.3 the package manypens held all the files; since 0.4 the suite manypens holds none and
installs manypens-core and manypens-draw, which share the package directory manypens. Each way
below starts in a fresh virtual environment with manypens==FROM from the package index and a data
directory that `manypens init` of that version created:

  pip     the commands of the guide: `pip uninstall --yes manypens`, then `pip install manypens`
  uv      `uv pip install --upgrade manypens`, which the guide says needs nothing more
  repair  `pip install --upgrade manypens`, which the guide says breaks the installation
          (checked: the command `manypens` is gone and `import manypens` fails with
          ModuleNotFoundError), then the commands of the guide that put the files back

The commands are those of the code blocks of the guide, run in bash with the virtual environment
of the test in place of the one of the guide. pip and uv take the packages of ManyPens from the
wheels (PIP_FIND_LINKS, UV_FIND_LINKS) in exactly the version of this checkout (a constraints
file), the other dependencies from the package index.

Afterwards each installation has to hold exactly the suite and its packages in the version of the
checkout, say it for `manypens --version`, import manypens.draw, and migrate the data directory
of the old version (`manypens migrate`). Exit code 0 only if every way passed, 1 if one failed,
2 for wrong usage.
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
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "docs" / "installation.md"
SECTION = "### From 0.3 to 0.4"
# The virtual environment of the guide, replaced by the one of each way
GUIDE_VENV = "~/manypens-venv"
FROM = "0.3.0"
# The packages the suite installs; the wheel of each is in --wheels
PACKAGES = ("manypens", "manypens-core", "manypens-draw")
# Variables passed on to the commands: what pip and uv need to reach the package index, the
# locale, and the temporary directory
PASSED_ON = {
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "http_proxy", "https_proxy",
    "no_proxy", "all_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "LANG",
    "TMPDIR", "UV_NATIVE_TLS", "UV_SYSTEM_CERTS", "UV_INDEX_URL", "UV_DEFAULT_INDEX",
    "PIP_INDEX_URL", "PIP_CERT",
}  # fmt: skip
TIMEOUT = 600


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


def guide_blocks() -> list[str]:
    """The code blocks (bash) of the section of the guide on the update from 0.3 to 0.4."""
    text = GUIDE.read_text(encoding="utf-8")
    start = text.index(f"\n{SECTION}\n")
    end = text.find("\n## ", start + 1)
    section = text[start : end if end >= 0 else len(text)]
    return re.findall(r"^```bash\n(.*?)^```$", section, re.MULTILINE | re.DOTALL)


def guide_block(first_line: str) -> str:
    """The block of the guide that starts with `first_line` after the activation of the virtual
    environment."""
    found = [
        block
        for block in guide_blocks()
        if block.startswith(f"source {GUIDE_VENV}/bin/activate\n")
        and block.splitlines()[1].startswith(first_line)
    ]
    if len(found) != 1:
        raise Failure(
            f"the guide ({GUIDE.name}, {SECTION}) has {len(found)} blocks after "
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
    """A fresh virtual environment with manypens==FROM from the package index and its data
    directory, in which the commands of one way of the guide run."""

    def __init__(self, name: str, tmp: Path, python: str, wheels: Path, version: str) -> None:
        self.name, self.version = name, version
        self.root = tmp / name
        self.venv, self.data = self.root / "venv", self.root / "data"
        self.root.mkdir()
        constraints = self.root / "constraints.txt"
        constraints.write_text(
            "".join(f"{package}=={version}\n" for package in PACKAGES), encoding="utf-8"
        )
        self.env = {k: v for k, v in os.environ.items() if k in PASSED_ON}
        self.env.update({
            "PATH": os.environ["PATH"],
            "HOME": str(self.root),
            "MP_DATA_DIR": str(self.data),
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "PIP_FIND_LINKS": str(wheels),
            "PIP_CONSTRAINT": str(constraints),
            "UV_FIND_LINKS": str(wheels),
            "UV_CONSTRAINT": str(constraints),
        })  # fmt: skip
        run(["uv", "venv", "--seed", "--python", python, self.venv], self.env, self.root,
            "uv venv")  # fmt: skip
        # The old version as a user installed it: with pip, from the package index alone
        old = {**self.env, "PIP_CONSTRAINT": "", "PIP_FIND_LINKS": ""}
        run([self.bin("pip"), "install", f"manypens=={FROM}"], old, self.root,
            f"pip install manypens=={FROM}")  # fmt: skip
        self.expect_version(FROM)
        run([self.bin("manypens"), "init"], self.env, self.root, f"manypens init ({FROM})")

    def bin(self, name: str) -> Path:
        return self.venv / "bin" / name

    def bash(
        self, commands: str, what: str, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        """`commands` of the guide in bash, with this virtual environment in place of the one of
        the guide."""
        script = commands.replace(GUIDE_VENV, str(self.venv))
        say("    $ " + script.strip().replace("\n", "\n    $ "))
        return run(["bash", "-e", "-o", "pipefail", "-c", script], self.env, self.root, what, check)

    def expect_version(self, version: str) -> None:
        printed = run(
            [self.bin("manypens"), "--version"], self.env, self.root, "manypens --version"
        )
        if printed.stdout.strip() != version:
            raise Failure(f"manypens --version says {printed.stdout.strip()!r}, not {version}")

    def check_updated(self) -> None:
        """The suite and its packages in the version of the checkout, Draw found, and the data
        directory of the old version migrated."""
        self.expect_version(self.version)
        listed = run(
            [self.bin("python"), "-c", "import importlib.metadata as m; [print(d.metadata['Name'], "
             "d.version) for d in m.distributions() if d.metadata['Name'].startswith('manypens')]"],
            self.env, self.root, "the installed packages",
        ).stdout.split("\n")  # fmt: skip
        found = sorted(line.strip() for line in listed if line.strip())
        expected = sorted(f"{package} {self.version}" for package in PACKAGES)
        if found != expected:
            raise Failure(f"installed are {found}, expected {expected}")
        run([self.bin("python"), "-c", "import manypens.app, manypens.draw.boards"],
            self.env, self.root, "import manypens.draw")  # fmt: skip
        migrated = run([self.bin("manypens"), "migrate"], self.env, self.root, "manypens migrate")
        say(f"    {', '.join(found)}; manypens migrate: {migrated.stdout.strip().splitlines()[-1]}")


def way_pip(way: Way) -> None:
    way.bash(guide_block("pip uninstall --yes manypens"), "uninstall, then install")
    way.check_updated()


def way_uv(way: Way) -> None:
    # The guide names the command in the text; the block of the guide activates the environment
    way.bash(f"source {GUIDE_VENV}/bin/activate\nuv pip install --upgrade manypens\n", "uv pip")
    way.check_updated()


def way_repair(way: Way) -> None:
    way.bash(f"source {GUIDE_VENV}/bin/activate\npip install --upgrade manypens\n", "pip --upgrade")
    gone = not way.bin("manypens").exists()
    broken = run([way.bin("python"), "-c", "import manypens"], way.env, way.root, "import",
                 check=False)  # fmt: skip
    if not gone or broken.returncode == 0 or "No module named 'manypens'" not in broken.stderr:
        raise Failure(
            "pip install --upgrade from 0.3 no longer breaks the installation as the guide says "
            f"(command manypens gone: {gone}; import manypens ended with {broken.returncode}: "
            f"{broken.stderr.strip()}): correct the guide"
        )
    say("    manypens: command gone, ModuleNotFoundError, as the guide says")
    way.bash(guide_block('version="$(python -c'), "the repair of the guide")
    way.check_updated()


WAYS = {"pip": way_pip, "uv": way_uv, "repair": way_repair}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="upgrade_test.py", description=__doc__.split("\n\n")[0])
    parser.add_argument("--python", default="3.12", metavar="VERSION")
    parser.add_argument("--wheels", type=Path, metavar="DIR")
    args = parser.parse_args(argv)
    if args.wheels is not None and not args.wheels.is_dir():
        print(f"upgrade_test.py: --wheels: no directory {args.wheels}", file=sys.stderr)
        return 2
    version = project_version()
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
        for name, way in WAYS.items():
            say(f"\n==> {name}: manypens {FROM} from the package index, updated to {version}")
            try:
                way(Way(name, tmp, args.python, wheels, version))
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
    say(f"\nUpgrade test passed: {FROM} to {version} with {', '.join(WAYS)}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
