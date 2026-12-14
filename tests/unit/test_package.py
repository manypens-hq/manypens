"""The package: the wheel carries the built web interface, the schema, the fonts, and the migrations, and an
installed wheel runs without Node.js and without the checkout.

The wheel is built from the checkout (the build hook builds the web interface with npm) and from the source
distribution (which carries the built interface, so that no Node.js is needed). The installed wheel runs in a fresh
virtual environment whose PATH has neither node nor npm, from a working directory outside the checkout: it migrates
the database with manypens.core.migrate, starts, serves the interface and its assets, imports a board (schema), and
renders text to PNG (fonts). Every file it uses has to come from the virtual environment.
"""

import email.parser
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import time
import tomllib
import zipfile
from pathlib import Path

import httpx
import pytest
from alembic.script import ScriptDirectory
from packaging.metadata import Metadata
from PIL import Image

from conftest import (
    ADMIN_PASSWORD,
    SQLITE,
    _db_url,
    _free_port,
    api_client,
    create_named_database,
    drop_named_database,
)
from leftovers import database_name, register_instance, unregister_instance
from manypens.core.db import make_engine
from mcp_client import Agent, image_of, text_of
from test_package_description import BUILD, MAIN, PAGES, RAW_FILES, description_problems, file_of, targets

ROOT = Path(__file__).resolve().parents[2]
NAME = "manypens-0.2.0"
SECRET_KEY = "k" * 10 + "Random-1234567890-abcdefghijklmnop"
EXAMPLE = json.loads((ROOT / "schema" / "examples" / "example-board.json").read_text(encoding="utf-8"))
HEAD = ScriptDirectory(str(ROOT / "src" / "manypens" / "core" / "migrations")).get_current_head()
ASSET = re.compile(r'(?:src|href)="/(assets/[^"]+)"')


def without_node(path: str) -> str:
    """PATH without the directories that hold node or npm."""
    kept = [d for d in path.split(os.pathsep) if d and not any(shutil.which(t, path=d) for t in ("node", "npm"))]
    return os.pathsep.join(kept)


def run(args: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=540, **kwargs)


def uv() -> str:
    found = shutil.which("uv")
    assert found, "uv is needed to build and install the package"
    return found


def build_env(**extra: str) -> dict:
    # Outside `uv run`, so that the build does not see the development environment.
    return {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT")} | extra


@pytest.fixture(scope="module")
def packages(tmp_path_factory) -> dict[str, Path]:
    """The source distribution, the wheel built from the checkout, and the wheel built from the source distribution
    without Node.js in PATH; all three with a temporary directory (TMPDIR) of their own."""
    out, tmp = tmp_path_factory.mktemp("dist"), tmp_path_factory.mktemp("tmp")
    logs = {}
    for kind in ("--sdist", "--wheel"):
        r = run([uv(), "build", kind, "--python", sys.executable, "--out-dir", str(out), str(ROOT)], cwd=ROOT,
                env=build_env(TMPDIR=str(tmp)))
        assert r.returncode == 0, r.stderr[-3000:]
        logs[kind] = r.stdout + r.stderr
    (sdist,) = out.glob(f"{NAME}.tar.gz")
    (wheel,) = out.glob(f"{NAME}-*.whl")
    from_sdist = tmp_path_factory.mktemp("from-sdist")
    path = without_node(os.environ["PATH"])
    assert shutil.which("node", path=path) is None and shutil.which("npm", path=path) is None
    r = run([uv(), "build", "--wheel", "--python", sys.executable, "--out-dir", str(from_sdist), str(sdist)],
            cwd=from_sdist, env=build_env(PATH=path, TMPDIR=str(tmp)))
    assert r.returncode == 0, r.stderr[-3000:]
    (wheel_from_sdist,) = from_sdist.glob(f"{NAME}-*.whl")
    return {"sdist": sdist, "wheel": wheel, "wheel_from_sdist": wheel_from_sdist, "tmp": tmp, "logs": logs}


def wheel_files(wheel: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(wheel) as archive:
        return {n: archive.read(n) for n in archive.namelist() if not n.endswith("/")}


def test_the_wheel_carries_the_web_interface_schema_fonts_and_migrations(packages):
    files = wheel_files(packages["wheel"])
    names = set(files)
    index = files["manypens/static/index.html"].decode()
    assert "<title>ManyPens</title>" in index
    assets = ASSET.findall(index)
    assert any(a.endswith(".js") for a in assets) and any(a.endswith(".css") for a in assets), assets
    for asset in assets:
        assert f"manypens/static/{asset}" in names, asset
    for public in (ROOT / "web" / "public").iterdir():  # copied by the build as they are
        assert files[f"manypens/static/{public.name}"] == public.read_bytes(), public.name
    # The bundle of Draw (its entry and style sheet, and the files they load), next to its Python package
    for bundled in ("draw.js", "draw.css"):
        assert f"manypens/draw/static/{bundled}" in names, bundled
    entry = files["manypens/draw/static/draw.js"].decode()
    for asset in re.findall(r'new URL\(`(assets/[^`]+)`', entry):
        assert f"manypens/draw/static/{asset}" in names, asset
    # The handwriting font once in the web interface: in the build of the shell, which Draw takes it from
    kalam = (ROOT / "assets" / "fonts" / "Kalam-Regular.ttf").read_bytes()
    built_kalam = [n for n in names if n.startswith(("manypens/static/", "manypens/draw/static/"))
                   and files[n] == kalam]
    assert len(built_kalam) == 1 and built_kalam[0].startswith("manypens/static/assets/"), built_kalam

    assert (files["manypens/draw/schema/manypens-board-v1.json"]
            == (ROOT / "schema" / "manypens-board-v1.json").read_bytes())
    fonts = ROOT / "assets" / "fonts"
    for font in [*fonts.glob("*"), *(fonts / "fallback").glob("*")]:
        if font.is_file():
            relative = font.relative_to(fonts).as_posix()
            assert files[f"manypens/draw/fonts/{relative}"] == font.read_bytes(), relative
    assert "manypens/draw/fonts/OFL.txt" in names and "manypens/draw/fonts/fallback/OFL.txt" in names

    migrations = ROOT / "src" / "manypens" / "core" / "migrations"
    for source in ("env.py", "script.py.mako", *(f"versions/{p.name}" for p in (migrations / "versions").glob("*.py"))):
        assert f"manypens/core/migrations/{source}" in names, source
    draw_migrations = list((ROOT / "src" / "manypens" / "draw" / "migrations").glob("*.py"))
    assert draw_migrations
    for source in draw_migrations:
        assert f"manypens/draw/migrations/{source.name}" in names, source.name
    assert "manypens/py.typed" in names
    assert "manypens/core/migrate.py" in names and "manypens/core/resources.py" in names

    info = f"{NAME}.dist-info"
    metadata = email.parser.Parser().parsestr(files[f"{info}/METADATA"].decode())
    assert metadata["Name"] == "manypens" and metadata["Version"] == "0.2.0"
    assert metadata["License-Expression"] == "AGPL-3.0-or-later"
    # The license and the notices for the third-party parts the wheel carries: the browser packages in the
    # bundled web interface and the fonts (scripts/dependencies.py writes THIRD_PARTY_NOTICES.md)
    assert metadata.get_all("License-File") == ["LICENSE", "THIRD_PARTY_NOTICES.md", "TRADEMARKS.md"]
    assert files[f"{info}/licenses/LICENSE"] == (ROOT / "LICENSE").read_bytes()
    # The notice on the name, the logo, and the icons: the wheel carries them in the web interface (the public
    # files above)
    assert files[f"{info}/licenses/TRADEMARKS.md"] == (ROOT / "TRADEMARKS.md").read_bytes()
    assert any(name.startswith("manypens/static/logo-") for name in names)
    notices = files[f"{info}/licenses/THIRD_PARTY_NOTICES.md"]
    assert notices == (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes()
    lock = json.loads((ROOT / "web" / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    bundled = {path.rsplit("node_modules/", 1)[-1]: entry["version"] for path, entry in lock.items()
               if path and not entry.get("dev") and not entry.get("devOptional")}
    assert {"react", "yjs", "roughjs", "perfect-freehand"} <= set(bundled)
    for package, version in bundled.items():
        assert f"\n### {package} {version}\n" in notices.decode(), package
    # The fonts travel with their license texts, which the notices repeat
    for text in ("OFL.txt", "OFL-SchibstedGrotesk.txt", "OFL-GeistMono.txt", "fallback/OFL.txt"):
        license_text = files[f"manypens/draw/fonts/{text}"].decode()
        assert "SIL OPEN FONT LICENSE Version 1.1" in license_text, text
        assert license_text.strip().splitlines()[0] in notices.decode(), text

    # Nothing else: the package and its metadata, no sources of the web interface, no development files.
    assert all(n.startswith(("manypens/", f"{info}/")) for n in names), sorted(names)[:20]
    unwanted = re.compile(r"(^|/)(tests|scripts|web|node_modules|\.dev|__pycache__)/|\.(ts|tsx|map|pyc)$")
    assert not [n for n in names if unwanted.search(n)]
    assert not [n for n in names if n.startswith("manypens/") and not n.startswith(
        ("manypens/static/", "manypens/draw/static/", "manypens/draw/schema/", "manypens/draw/fonts/",
         "manypens/core/migrations/", "manypens/draw/migrations/"))
        and not re.fullmatch(r"manypens/((core|draw)/)?[a-z_]+\.(py|json|typed)", n)]


def test_the_sdist_carries_the_web_sources_and_the_built_interface(packages):
    with tarfile.open(packages["sdist"]) as archive:
        names = {m.name.removeprefix(f"{NAME}/") for m in archive.getmembers() if m.isfile()}
    tracked = run(["git", "ls-files", "web", "schema", "assets", "src"], cwd=ROOT).stdout.split()
    assert "web/package-lock.json" in tracked and any(t.startswith("web/src/") for t in tracked)
    missing = [t for t in tracked if (ROOT / t).is_file() and t not in names]
    assert not missing, missing
    assert {"pyproject.toml", "hatch_build.py", "LICENSE", "PKG-INFO"} <= names
    # The notices for third-party parts and the license texts of the fonts
    assert {"THIRD_PARTY_NOTICES.md", "assets/fonts/OFL.txt", "assets/fonts/OFL-SchibstedGrotesk.txt",
            "assets/fonts/OFL-GeistMono.txt", "assets/fonts/fallback/OFL.txt"} <= names
    with tarfile.open(packages["sdist"]) as archive:
        notices = archive.extractfile(f"{NAME}/THIRD_PARTY_NOTICES.md").read()
        trademarks = archive.extractfile(f"{NAME}/TRADEMARKS.md").read()
        info = email.parser.Parser().parsestr(archive.extractfile(f"{NAME}/PKG-INFO").read().decode())
    assert notices == (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes()
    assert trademarks == (ROOT / "TRADEMARKS.md").read_bytes()
    assert info.get_all("License-File") == ["LICENSE", "THIRD_PARTY_NOTICES.md", "TRADEMARKS.md"]
    index = next(n for n in names if n == "src/manypens/static/index.html")
    with tarfile.open(packages["sdist"]) as archive:
        html = archive.extractfile(f"{NAME}/{index}").read().decode()
    for asset in ASSET.findall(html):
        assert f"src/manypens/static/{asset}" in names, asset
    for bundled in ("draw.js", "draw.css"):
        assert f"src/manypens/draw/static/{bundled}" in names, bundled
    unwanted = re.compile(r"(^|/)(node_modules|\.dev|\.venv|\.git|dist|__pycache__)/|\.(map|pyc|tsbuildinfo)$")
    assert not [n for n in names if unwanted.search(n)]


# The source distribution is the complete source of the version: every file of the repository that Git tracks (also
# the workflows, the tests, the scripts, and uv.lock, so that the tests and the checks run from it), PKG-INFO, and the
# built web interface. The top-level entries are pinned here, so that a new one is a decision to look at.
SDIST_TOP_LEVEL = {
    ".dockerignore", ".editorconfig", ".github", ".gitignore", "CHANGELOG.md", "CLA.md", "CONTRIBUTING.md",
    "Dockerfile", "LICENSE", "PKG-INFO", "README.md", "ROADMAP.md", "SECURITY.md", "THIRD_PARTY_NOTICES.md",
    "TRADEMARKS.md", "alembic.ini", "assets", "brand", "docker", "docs", "hatch_build.py", "pyproject.toml",
    "ruff-baseline.toml", "schema", "scripts", "src", "tests", "uv.lock", "web",
}
BUILT = ("src/manypens/static/", "src/manypens/draw/static/")


def test_the_sdist_selects_no_files_and_excludes_only_the_development_build():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    sdist = project["tool"]["hatch"]["build"]["targets"]["sdist"]
    assert set(sdist) == {"exclude", "hooks"}, "no include or only-include: every tracked file goes in"
    assert sdist["exclude"] == ["/" + path.rstrip("/") for path in BUILT]


def test_the_sdist_holds_every_tracked_file_and_the_built_interface(packages):
    with tarfile.open(packages["sdist"]) as archive:
        names = {m.name.removeprefix(f"{NAME}/") for m in archive.getmembers() if m.isfile()}
    # What the build packs: the files Git tracks and the ones it would add (untracked, not ignored)
    listed = run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT).stdout
    files = {path for path in listed.split("\0") if path and (ROOT / path).is_file()}
    assert names - {"PKG-INFO"} - {n for n in names if n.startswith(BUILT)} == files - {
        f for f in files if f.startswith(BUILT)}
    assert {n for n in names if n.startswith(BUILT)}, "the built web interface"
    assert {name.split("/")[0] for name in names} == SDIST_TOP_LEVEL
    # Also what only the repository needs: the workflows, the tests, the scripts, the lock file
    assert {".github/workflows/ci.yml", "uv.lock", "scripts/test.sh", "tests/conftest.py", "CLA.md"} <= names


def test_a_wheel_from_the_sdist_needs_no_node_and_has_the_same_content(packages):
    # The fixture built it with a PATH without node and npm.
    assert wheel_files(packages["wheel_from_sdist"]).keys() == wheel_files(packages["wheel"]).keys()
    built, from_sdist = wheel_files(packages["wheel"]), wheel_files(packages["wheel_from_sdist"])
    for name in built:
        if name.startswith(("manypens/static/", "manypens/draw/static/", "manypens/draw/schema/",
                            "manypens/draw/fonts/")):
            assert from_sdist[name] == built[name], name


def metadata_of(packages, kind: str):
    """The metadata of a built package: METADATA of a wheel, PKG-INFO of the source distribution."""
    if kind == "sdist":
        with tarfile.open(packages["sdist"]) as archive:
            raw = archive.extractfile(f"{NAME}/PKG-INFO").read()
    else:
        raw = wheel_files(packages[kind])[f"{NAME}.dist-info/METADATA"]
    return email.parser.Parser().parsestr(raw.decode("utf-8"))


@pytest.mark.parametrize("kind", ["wheel", "sdist", "wheel_from_sdist"])
def test_the_description_of_every_package_is_the_readme_with_absolute_links(packages, kind):
    """What the package index shows: README.md, with every link and image that is relative in the repository as an
    absolute address into it (hatch_build.py). The source distribution still carries README.md as it is, and a
    wheel built from it gets the same description."""
    metadata = metadata_of(packages, kind)
    description = metadata.get_payload()
    assert description_problems(metadata["Description-Content-Type"], description) == []
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert description.strip() == BUILD.absolute_links(readme).strip()
    assert "\n<!-- mcp-name: io.github.manypens-hq/manypens -->\n" in description + "\n"  # for the MCP Registry
    into_repository = [t for t in targets(description) if t.startswith((PAGES, RAW_FILES))]
    assert any(t.startswith(RAW_FILES) and t.endswith(".png") for t in into_repository)
    assert f"{PAGES}docs/index.md" in into_repository
    for target in into_repository:
        assert file_of(target).is_file(), target
    # The description names the tag of the version, never the main branch, whose files change after the release
    assert PAGES.endswith("/blob/v0.2.0/") and RAW_FILES.endswith("/manypens/v0.2.0/")
    assert "/blob/main/" not in description and "/manypens/main/" not in description
    urls = dict(u.split(", ", 1) for u in metadata.get_all("Project-URL"))
    assert urls == {"Repository": "https://github.com/manypens-hq/manypens",
                    "Documentation": f"{MAIN}docs/index.md", "Changelog": f"{MAIN}CHANGELOG.md",
                    "Issues": "https://github.com/manypens-hq/manypens/issues"}
    if kind == "sdist":
        with tarfile.open(packages["sdist"]) as archive:
            assert archive.extractfile(f"{NAME}/README.md").read().decode("utf-8") == readme


# The build backend is one version (build-system.requires in pyproject.toml), so that every build writes the same
# metadata: here, in the continuous integration, and where a user builds the source distribution. hatchling writes
# Metadata-Version 2.5 from 1.32 on, which not every check and upload tool in use reads.
BACKEND = "hatchling==1.31.0"
METADATA_VERSION = "2.4"
PACKAGES = ROOT / ".github" / "workflows" / "packages.yml"


def backend_problems(requires: list[str], generators: dict[str, str], versions: dict[str, str]) -> list[str]:
    """What does not fit the pinned build backend: the requirement of the build, the backend that wrote each wheel
    (Generator in its file WHEEL), and the metadata version of each package."""
    found = [] if requires == [BACKEND] else [f"build-system.requires: {requires}"]
    found += [f"{kind}: built by {generator}" for kind, generator in generators.items()
              if generator != BACKEND.replace("==", " ")]
    found += [f"{kind}: Metadata-Version {version}" for kind, version in versions.items()
              if version != METADATA_VERSION]
    return found


def test_every_package_is_built_by_the_pinned_backend_with_the_expected_metadata_version(packages):
    with (ROOT / "pyproject.toml").open("rb") as f:
        requires = tomllib.load(f)["build-system"]["requires"]
    generators = {}
    for kind in ("wheel", "wheel_from_sdist"):
        described = email.parser.Parser().parsestr(wheel_files(packages[kind])[f"{NAME}.dist-info/WHEEL"].decode())
        generators[kind] = described["Generator"]
    versions = {kind: metadata_of(packages, kind)["Metadata-Version"]
                for kind in ("wheel", "sdist", "wheel_from_sdist")}
    assert backend_problems(requires, generators, versions) == []
    assert len(generators) == 2 and len(versions) == 3
    # A looser requirement, another backend, and other metadata would be found
    assert backend_problems(["hatchling>=1.27"], generators, versions) == ["build-system.requires: ['hatchling>=1.27']"]
    assert backend_problems([BACKEND, "wheel"], generators, versions) != []
    assert backend_problems(requires, generators | {"wheel": "hatchling 1.33.0"}, versions) == [
        "wheel: built by hatchling 1.33.0"]
    assert backend_problems(requires, generators, versions | {"sdist": "2.5"}) == ["sdist: Metadata-Version 2.5"]


def raw_metadata(packages, kind: str) -> bytes:
    if kind == "sdist":
        with tarfile.open(packages["sdist"]) as archive:
            return archive.extractfile(f"{NAME}/PKG-INFO").read()
    return wheel_files(packages[kind])[f"{NAME}.dist-info/METADATA"]


@pytest.mark.parametrize("kind", ["wheel", "sdist", "wheel_from_sdist"])
def test_the_metadata_of_every_package_are_valid(packages, kind):
    """Without a network: the metadata as the library reads them that the check of the upload tool builds on
    (packaging, in the version of the development environment). It refuses a metadata version it does not know,
    and a field that the metadata version does not have."""
    raw = raw_metadata(packages, kind)
    metadata = Metadata.from_email(raw, validate=True)
    assert (metadata.name, str(metadata.version), metadata.metadata_version) == ("manypens", "0.2.0", METADATA_VERSION)
    assert str(metadata.license_expression) == "AGPL-3.0-or-later"
    assert sorted(metadata.license_files) == ["LICENSE", "THIRD_PARTY_NOTICES.md", "TRADEMARKS.md"]
    with pytest.raises(ExceptionGroup):  # a version nobody defined yet
        Metadata.from_email(raw.replace(b"Metadata-Version: 2.4\n", b"Metadata-Version: 2.9\n", 1), validate=True)
    with pytest.raises(ExceptionGroup):  # the license fields came with 2.4
        Metadata.from_email(raw.replace(b"Metadata-Version: 2.4\n", b"Metadata-Version: 2.3\n", 1), validate=True)


def test_the_packages_pass_the_check_of_the_package_workflow(packages):
    """The check that the workflow Packages runs before it keeps the files that are uploaded, with the tool in the
    version pinned there (uv installs it for this run, as it installs the build backend for the builds above): the
    names, the metadata, and whether the index can render the description."""
    (tool,) = set(re.findall(r"uvx (twine==[\d.]+) check --strict ", PACKAGES.read_text(encoding="utf-8")))
    r = run([uv(), "tool", "run", tool, "check", "--strict", str(packages["wheel"]), str(packages["sdist"]),
             str(packages["wheel_from_sdist"])], cwd=packages["tmp"], env=build_env(NO_COLOR="1"))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    assert r.stdout.count("PASSED") == 3, r.stdout


def test_the_builds_leave_no_temporary_directory(packages):
    tmp = packages["tmp"]
    for kind in ("--sdist", "--wheel"):  # the web interface was built in the temporary directory of the build
        assert f"Web interface: npm run build into {tmp}{os.sep}manypens-web-" in packages["logs"][kind], kind
    assert not list(tmp.glob("manypens-web-*"))


# The interfaces on window for the browser tests and the load test (web/draw/board/testHooks.ts): only the test build
# of the interface (npm run build:test, scripts/dev.sh) has them, never the build in a package.
TEST_HOOKS = sorted(set(re.findall(r"__manypens\w+", (ROOT / "web" / "draw" / "board" / "testHooks.ts").read_text())))


def hooks_in(files: dict[str, bytes]) -> dict[str, list[str]]:
    """The interfaces for the tests in each built file that has one (file -> names)."""
    found = {name: [h for h in TEST_HOOKS if h.encode() in content] for name, content in files.items()}
    return {name: hooks for name, hooks in found.items() if hooks}


def test_no_package_carries_the_interfaces_for_the_tests(packages):
    assert TEST_HOOKS == ["__manypensElements", "__manypensMeasure", "__manypensProbe"]
    for wheel in ("wheel", "wheel_from_sdist"):
        files = wheel_files(packages[wheel])
        built = {n: c for n, c in files.items() if n.startswith(("manypens/static/", "manypens/draw/static/"))}
        assert "manypens/draw/static/draw.js" in built
        assert hooks_in(built) == {}, wheel
    parts = (f"{NAME}/src/manypens/static/", f"{NAME}/src/manypens/draw/static/")
    with tarfile.open(packages["sdist"]) as archive:
        built = {m.name: archive.extractfile(m).read() for m in archive.getmembers()
                 if m.isfile() and m.name.startswith(parts)}
    assert f"{NAME}/src/manypens/draw/static/draw.js" in built
    assert hooks_in(built) == {}


def test_the_test_build_has_the_interfaces_for_the_tests_and_otherwise_the_same_files(tmp_path):
    """npm run build:test (scripts/dev.sh) against npm run build: only the bundle of Draw differs, by the interfaces."""
    builds = {}
    for mode in ("test", "production"):
        out = tmp_path / mode
        r = run(["node", "scripts/build.mjs", "--outDir", str(out), "--sourcemap", "false", "--mode", mode],
                cwd=ROOT / "web")
        assert r.returncode == 0, r.stderr[-3000:]
        builds[mode] = {p.relative_to(out).as_posix(): p.read_bytes() for p in out.rglob("*") if p.is_file()}
    assert hooks_in(builds["test"]) == {"draw/static/draw.js": TEST_HOOKS}
    assert hooks_in(builds["production"]) == {}
    assert builds["test"].keys() == builds["production"].keys()
    assert [n for n in builds["test"] if builds["test"][n] != builds["production"][n]] == ["draw/static/draw.js"]


def fake_tools(directory: Path, *names: str) -> Path:
    """Stand-ins for node and npm that note their arguments in calls.txt and fail."""
    directory.mkdir()
    for name in names:
        tool = directory / name
        tool.write_text(f'#!/bin/sh\necho "{name} $*" >> "{directory / "calls.txt"}"\nexit 3\n')
        tool.chmod(0o755)
    return directory


def build_from_checkout(tmp_path: Path, path: str) -> subprocess.CompletedProcess:
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    r = run([uv(), "build", "--wheel", "--python", sys.executable, "--out-dir", str(tmp_path / "out"), str(ROOT)],
            cwd=ROOT, env=build_env(PATH=path, TMPDIR=str(tmp)))
    assert not list((tmp_path / "out").glob("*.whl"))
    assert not list(tmp.glob("manypens-web-*"))
    return r


@pytest.mark.parametrize(("present", "missing"), [((), "node and npm are"), (("node",), "npm is"),
                                                  (("npm",), "node is")])
def test_without_node_or_npm_a_wheel_from_the_checkout_is_not_built(tmp_path, present, missing):
    fake = fake_tools(tmp_path / "bin", *present)
    path = os.pathsep.join([str(fake), without_node(os.environ["PATH"])])
    for tool in ("node", "npm"):
        assert (shutil.which(tool, path=path) is None) == (tool not in present)
    r = build_from_checkout(tmp_path, path)
    assert r.returncode != 0
    message = ("Building ManyPens from a checkout needs Node.js and npm to build the web interface (web/), "
               f"but {missing} not in PATH. Install Node.js (with npm) and build again, or build the wheel "
               "from the source distribution, which contains the built web interface.")
    assert message in r.stdout + r.stderr, r.stderr[-3000:]
    assert not (fake / "calls.txt").exists()  # nothing was started


def test_a_failing_build_of_the_web_interface_leaves_no_temporary_directory(tmp_path):
    assert (ROOT / "web" / "node_modules" / ".package-lock.json").is_file(), "needs the installed web packages"
    fake = fake_tools(tmp_path / "bin", "node", "npm")
    r = build_from_checkout(tmp_path, os.pathsep.join([str(fake), without_node(os.environ["PATH"])]))
    assert r.returncode != 0
    calls = (fake / "calls.txt").read_text()
    assert "npm run build -- --outDir" in calls, calls  # failed after the temporary directory was made


# --- The installed wheel ----------------------------------------------------------------------------------------

# Started like `python -m uvicorn manypens.main:app`; before that it writes down which files the application uses.
LAUNCHER = """
import json, sys
import uvicorn
import manypens, manypens.draw.agent_edits, manypens.draw.limits, manypens.draw.render
from manypens import main
from manypens.draw import resources
from manypens.core.config import get_settings
manypens.draw.limits.schema()
used = {"package": manypens.__file__, "web": str(get_settings().web_dist), "schema": str(resources.schema_file()),
        "fonts": str(manypens.draw.agent_edits.FONTS_DIR), "font files": manypens.draw.render.FONT_FILES,
        "sys.path": [p for p in sys.path if p],
        "modules": sorted({m.__file__ for m in list(sys.modules.values()) if getattr(m, "__file__", None)})}
with open(sys.argv[1], "w") as f:
    json.dump(used, f)
uvicorn.run(main.app, host="127.0.0.1", port=int(sys.argv[2]))
"""

# manypens.core.migrate.upgrade(), and the migrations it used: the script directory of its configuration, env.py, the
# revisions of every chain, and every module loaded by then.
MIGRATE = """
import json, sys
from alembic.script import ScriptDirectory
import manypens
from manypens.core.migrate import alembic_config, chains, upgrade
upgrade()
scripts = ScriptDirectory.from_config(alembic_config())
every = [ScriptDirectory.from_config(alembic_config(chain=c)) for c in chains()]
used = {"package": manypens.__file__, "directory": scripts.dir, "env.py": scripts.env_py_location,
        "chains": [c.name for c in chains()],
        "revisions": [r.path for s in every for r in s.walk_revisions()],
        "modules": sorted({m.__file__ for m in list(sys.modules.values()) if getattr(m, "__file__", None)})}
with open(sys.argv[1], "w") as f:
    json.dump(used, f)
"""


@pytest.fixture
def database(tmp_path):
    """MP_DATABASE_URL of the installed application: none on SQLite (the default database in the data directory),
    an empty database on PostgreSQL."""
    if SQLITE:
        yield None
        return
    name = database_name("test", secrets.token_hex(4))
    create_named_database(name)
    try:
        yield _db_url(name)
    finally:
        drop_named_database(name)


def test_the_installed_wheel_runs_without_node_and_without_the_checkout(packages, database, tmp_path):
    venv, work, data = tmp_path / "venv", tmp_path / "work", tmp_path / "data"
    work.mkdir()
    r = run([sys.executable, "-m", "venv", "--without-pip", str(venv)])
    assert r.returncode == 0, r.stderr
    python = venv / "bin" / "python"
    # The versions of the lock file, so that the test does not depend on the newest releases.
    constraints = tmp_path / "constraints.txt"
    r = run([uv(), "export", "--locked", "--no-dev", "--no-emit-project", "--no-hashes", "--extra", "postgres",
             "--output-file", str(constraints)], cwd=ROOT, env=build_env())
    assert r.returncode == 0, r.stderr[-2000:]
    wheel = str(packages["wheel"]) + ("" if database is None else "[postgres]")
    r = run([uv(), "pip", "install", "--python", str(python), "--constraint", str(constraints), wheel], cwd=work,
            env=build_env(PATH=str(venv / "bin")))
    assert r.returncode == 0, r.stderr[-3000:]

    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    env = {"PATH": str(venv / "bin"), "HOME": str(tmp_path), "LANG": "C.UTF-8", "MP_SECRET_KEY": SECRET_KEY,
           "MP_DATA_DIR": str(data), "MP_BASE_URL": url}
    if database is not None:
        env["MP_DATABASE_URL"] = database
    r = run([str(python), "-c", "import shutil; print(shutil.which('node'), shutil.which('npm'))"], cwd=work, env=env)
    assert r.stdout.split() == ["None", "None"], r.stdout + r.stderr

    migrated = tmp_path / "migrations.json"
    r = run([str(python), "-c", MIGRATE, str(migrated)], cwd=work, env=env)
    assert r.returncode == 0, r.stderr[-3000:]
    assert not (work / "alembic.ini").exists()
    used = json.loads(migrated.read_text())
    package = Path(used["package"]).resolve().parent
    assert package.is_relative_to(venv.resolve()), used
    assert Path(used["directory"]).resolve() == package / "core" / "migrations", used
    assert Path(used["env.py"]).resolve() == package / "core" / "migrations" / "env.py", used
    assert used["chains"] == ["core", "draw"], used
    assert used["revisions"] and all(Path(r).resolve().is_relative_to(package) for r in used["revisions"]), used
    assert any(Path(r).resolve().is_relative_to(package / "draw" / "migrations") for r in used["revisions"]), used
    assert not [m for m in used["modules"] if Path(m).resolve().is_relative_to(ROOT)], used["modules"]
    if database is None:
        with sqlite3.connect(data / "manypens.sqlite3") as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchall() == [(HEAD,)]
    else:
        engine = make_engine(database)
        try:
            with engine.connect() as conn:
                assert conn.exec_driver_sql("SELECT version_num FROM alembic_version").fetchall() == [(HEAD,)]
        finally:
            engine.dispose()

    used_file, log = tmp_path / "used.json", tmp_path / "app.log"
    with log.open("w") as out:
        proc = subprocess.Popen([str(python), "-c", LAUNCHER, str(used_file), str(port)], cwd=work, env=env,
                                stdout=out, stderr=subprocess.STDOUT)
    register_instance(proc.pid)
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and proc.poll() is None:
            if f"Uvicorn running on {url}" in log.read_text(errors="replace"):
                break
            time.sleep(0.1)
        assert proc.poll() is None, log.read_text()[-3000:]
        check_the_running_application(url, venv, used_file, log)
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        unregister_instance(proc.pid)
    assert "Traceback" not in log.read_text(), log.read_text()[-3000:]


def check_the_running_application(url: str, venv: Path, used_file: Path, log: Path) -> None:
    # Every file of the application comes from the virtual environment, none from the checkout.
    used = json.loads(used_file.read_text())
    site = Path(used["package"]).resolve().parent
    assert site.is_relative_to(venv.resolve()), used
    for key in ("web", "schema", "fonts"):
        assert Path(used[key]).resolve().is_relative_to(site), (key, used[key])
    assert used["font files"] and all(Path(f).resolve().is_relative_to(site) for f in used["font files"]), used
    assert not [p for p in used["sys.path"] if Path(p).resolve().is_relative_to(ROOT)], used["sys.path"]
    assert not [m for m in used["modules"] if Path(m).resolve().is_relative_to(ROOT)], used["modules"]

    health = httpx.get(f"{url}/api/health", timeout=10)
    assert health.json() == {"status": "ok", "database": "ok", "version": "0.2.0"}, health.text
    page = httpx.get(f"{url}/", timeout=10)
    assert page.status_code == 200 and "<title>ManyPens</title>" in page.text
    assert page.content == (site / "static" / "index.html").read_bytes()
    assets = ASSET.findall(page.text)
    assert assets
    for asset in assets:
        r = httpx.get(f"{url}/{asset}", timeout=10)
        assert r.status_code == 200, asset
        assert r.content == (site / "static" / asset).read_bytes(), asset
    # Files only the copy in the virtual environment has: the server serves from there, not from a build with the
    # same file names elsewhere (the development build in the checkout).
    marker = secrets.token_hex(8)
    for name in (f"marker-{marker}.txt", f"assets/marker-{marker}.js"):
        (site / "static" / name).write_text(marker)
        r = httpx.get(f"{url}/{name}", timeout=10)
        assert (r.status_code, r.text) == (200, marker), name
    assert httpx.get(f"{url}/boards/some-board", timeout=10).content == page.content  # a page of the web client
    # The bundle of Draw, from its package in the virtual environment
    (draw,) = httpx.get(f"{url}/api/tools", timeout=10).json()["tools"]
    assert draw["name"] == "draw" and draw["entry"] == "/assets/tools/draw/draw.js", draw
    for address in (draw["entry"], *draw["css"]):
        r = httpx.get(f"{url}{address}", timeout=10)
        assert r.status_code == 200, address
        assert r.content == (site / "draw" / "static" / address.removeprefix("/assets/tools/draw/")).read_bytes()

    setup_key = re.search(r"Setup key[^:]*: (\S+)", log.read_text()).group(1)
    client = api_client(url)
    try:
        client.post("/api/setup", json={"setupKey": setup_key, "email": "admin@example.test", "name": "Ada Admin",
                                        "password": ADMIN_PASSWORD}).raise_for_status()
        ws = client.post("/api/workspaces", json={"name": "Installed"}).json()["id"]
        # Import, checked against the schema: the example passes, an element without x does not.
        broken = json.loads(json.dumps(EXAMPLE))
        del broken["elements"][2]["x"]
        r = client.post(f"/api/workspaces/{ws}/boards/import", json=broken)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "import_invalid", r.text
        r = client.post(f"/api/workspaces/{ws}/boards/import", json=EXAMPLE)
        assert r.status_code == 201, r.text
        board = r.json()["id"]
        key = client.post(f"/api/workspaces/{ws}/keys", json={"name": "Agent", "role": "editor",
                                                                "expiresInDays": 30}).json()["key"]
    finally:
        client.close()

    # Text measured and rendered with the fonts of the package.
    agent = Agent(url, key)
    res = agent.call("draw_create_elements", {"board_id": board, "elements": [
        {"type": "text", "x": 5000, "y": 5000, "text": "Installed without Node"}]})
    assert not res.is_error, text_of(res)
    (detail,) = res.structured_content["elements"]
    assert detail["width"] > 100, detail
    res = agent.call("draw_render_png", {"board_id": board, "element_ids": [detail["id"]]})
    assert not res.is_error, text_of(res)
    png = image_of(res)
    assert png is not None
    with Image.open(io.BytesIO(png)) as image:
        dark = sum(image.convert("L").histogram()[:128])  # pixels of the text
    assert dark > 200, dark
