"""The packages: manypens-core carries the platform with the built shell of the web interface and the migrations,
manypens-draw the whiteboard with its bundle, the schema, the fonts, and its migrations, manypens-projects Projects
with its bundle, the texts of its start prompt, and its migrations, and the suite manypens holds no files and installs
them all. The installed wheels run without Node.js and without the checkout.

Every package is built from its directory (packages/<name>): the wheel from the checkout (the build hook builds the
part of the web interface of the package with npm) and from the source distribution (which carries the built part and
the copies, so that no Node.js is needed). The installed wheels run in a fresh virtual environment whose PATH has
neither node nor npm, from a working directory outside the checkout: they migrate the database with
manypens.core.migrate, start, serve the interface and its assets, import a board (schema), and render text to PNG
(fonts). Every file they use has to come from the virtual environment.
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
from test_package_description import (
    BUILD,
    DESCRIPTIONS,
    MAIN,
    PAGES,
    RAW_FILES,
    description_problems,
    file_of,
    targets,
)

ROOT = Path(__file__).resolve().parents[2]
VERSION = tomllib.loads((ROOT / "packages" / "core" / "pyproject.toml").read_text(encoding="utf-8"))["project"][
    "version"
]
# The packages: name -> directory in the repository, and the part of the web interface its build hook builds
DIRECTORIES = {
    "manypens-core": "packages/core",
    "manypens-draw": "packages/draw",
    "manypens-projects": "packages/projects",
    "manypens": "packages/suite",
}
PARTS = {"manypens-core": "core", "manypens-draw": "draw", "manypens-projects": "projects"}
SECRET_KEY = "k" * 10 + "Random-1234567890-abcdefghijklmnop"
EXAMPLE = json.loads((ROOT / "schema" / "examples" / "example-board.json").read_text(encoding="utf-8"))
CORE_SOURCE = ROOT / "packages" / "core" / "src" / "manypens"
DRAW_SOURCE = ROOT / "packages" / "draw" / "src" / "manypens" / "draw"
PROJECTS_SOURCE = ROOT / "packages" / "projects" / "src" / "manypens" / "projects"
HEAD = ScriptDirectory(str(CORE_SOURCE / "core" / "migrations")).get_current_head()
ASSET = re.compile(r'(?:src|href)="/(assets/[^"]+)"')
NOTICES = "THIRD_PARTY_NOTICES.md"


def top(name: str) -> str:
    """The name of the package in its file names with the version: manypens_core-0.4.0."""
    return f"{name.replace('-', '_')}-{VERSION}"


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
def packages(tmp_path_factory) -> dict:
    """For every package: the source distribution, the wheel built from the checkout, and the wheel built from the
    source distribution without Node.js in PATH; all with a temporary directory (TMPDIR) of their own. The logs of the
    builds from the checkout, by package and kind."""
    out, tmp = tmp_path_factory.mktemp("dist"), tmp_path_factory.mktemp("tmp")
    from_sdist = tmp_path_factory.mktemp("from-sdist")
    path = without_node(os.environ["PATH"])
    assert shutil.which("node", path=path) is None and shutil.which("npm", path=path) is None
    built: dict = {"tmp": tmp, "logs": {}}
    for name, directory in DIRECTORIES.items():
        for kind in ("--sdist", "--wheel"):
            r = run([uv(), "build", kind, "--python", sys.executable, "--out-dir", str(out), str(ROOT / directory)],
                    cwd=ROOT, env=build_env(TMPDIR=str(tmp)))
            assert r.returncode == 0, r.stderr[-3000:]
            built["logs"][name, kind] = r.stdout + r.stderr
        (sdist,) = out.glob(f"{top(name)}.tar.gz")
        (wheel,) = out.glob(f"{top(name)}-*.whl")
        r = run([uv(), "build", "--wheel", "--python", sys.executable, "--out-dir", str(from_sdist), str(sdist)],
                cwd=from_sdist, env=build_env(PATH=path, TMPDIR=str(tmp)))
        assert r.returncode == 0, r.stderr[-3000:]
        (wheel_from_sdist,) = from_sdist.glob(f"{top(name)}-*.whl")
        built[name] = {"sdist": sdist, "wheel": wheel, "wheel_from_sdist": wheel_from_sdist}
    return built


def wheel_files(wheel: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(wheel) as archive:
        return {n: archive.read(n) for n in archive.namelist() if not n.endswith("/")}


def sdist_files(sdist: Path) -> dict[str, bytes]:
    """The files of a source distribution, by their path in it (without the directory name-version/)."""
    prefix = sdist.name.removesuffix(".tar.gz") + "/"
    with tarfile.open(sdist) as archive:
        return {m.name.removeprefix(prefix): archive.extractfile(m).read() for m in archive.getmembers() if m.isfile()}


def test_the_wheels_carry_the_web_interface_schema_fonts_and_migrations(packages):
    core, draw = wheel_files(packages["manypens-core"]["wheel"]), wheel_files(packages["manypens-draw"]["wheel"])
    projects = wheel_files(packages["manypens-projects"]["wheel"])
    files = core | draw | projects  # installed together, as the suite installs them
    assert not set(core) & set(draw) and not set(core) & set(projects) and not set(draw) & set(projects)
    names = set(files)
    index = core["manypens/static/index.html"].decode()
    assert "<title>ManyPens</title>" in index
    assets = ASSET.findall(index)
    assert any(a.endswith(".js") for a in assets) and any(a.endswith(".css") for a in assets), assets
    for asset in assets:
        assert f"manypens/static/{asset}" in core, asset
    for public in (ROOT / "web" / "public").iterdir():  # copied by the build as they are
        assert core[f"manypens/static/{public.name}"] == public.read_bytes(), public.name
    # The bundle of Draw (its entry and style sheet, and the files they load), next to its Python package
    for bundled in ("draw.js", "draw.css"):
        assert f"manypens/draw/static/{bundled}" in draw, bundled
    entry = draw["manypens/draw/static/draw.js"].decode()
    for asset in re.findall(r'new URL\(`(assets/[^`]+)`', entry):
        assert f"manypens/draw/static/{asset}" in draw, asset
    # The bundle of Projects and the texts of its start prompt, which the Python package reads
    for bundled in ("projects.js", "projects.css", "start-prompt.json"):
        assert f"manypens/projects/static/{bundled}" in projects, bundled
    texts = json.loads(projects["manypens/projects/static/start-prompt.json"])
    assert {"de", "en"} <= set(texts), sorted(texts)
    # The handwriting font once in the web interface: in the build of the shell, which Draw takes it from
    kalam = (ROOT / "assets" / "fonts" / "Kalam-Regular.ttf").read_bytes()
    built_kalam = [n for n in names if n.startswith(("manypens/static/", "manypens/draw/static/",
                                                     "manypens/projects/static/"))
                   and files[n] == kalam]
    assert len(built_kalam) == 1 and built_kalam[0].startswith("manypens/static/assets/"), built_kalam

    assert (draw["manypens/draw/schema/manypens-board-v1.json"]
            == (ROOT / "schema" / "manypens-board-v1.json").read_bytes())
    fonts = ROOT / "assets" / "fonts"
    for font in [*fonts.glob("*"), *(fonts / "fallback").glob("*")]:
        if font.is_file():
            relative = font.relative_to(fonts).as_posix()
            assert draw[f"manypens/draw/fonts/{relative}"] == font.read_bytes(), relative
    assert "manypens/draw/fonts/OFL.txt" in draw and "manypens/draw/fonts/fallback/OFL.txt" in draw

    migrations = CORE_SOURCE / "core" / "migrations"
    for source in ("env.py", "script.py.mako", *(f"versions/{p.name}" for p in (migrations / "versions").glob("*.py"))):
        assert f"manypens/core/migrations/{source}" in core, source
    draw_migrations = list((DRAW_SOURCE / "migrations").glob("*.py"))
    assert draw_migrations
    for source in draw_migrations:
        assert f"manypens/draw/migrations/{source.name}" in draw, source.name
    projects_migrations = list((PROJECTS_SOURCE / "migrations").glob("*.py"))
    assert projects_migrations
    for source in projects_migrations:
        assert f"manypens/projects/migrations/{source.name}" in projects, source.name
    assert "manypens/py.typed" in core
    assert "manypens/core/migrate.py" in core and "manypens/core/resources.py" in core
    # The package manypens is shared: its __init__.py, which extends its path over every package that adds to it, is
    # part of manypens-core alone; manypens-draw adds manypens/draw and nothing else, manypens-projects
    # manypens/projects
    assert "manypens/__init__.py" in core
    assert all(n.startswith(("manypens/draw/", f"{top('manypens-draw')}.dist-info/")) for n in draw), sorted(draw)
    assert all(n.startswith(("manypens/projects/", f"{top('manypens-projects')}.dist-info/")) for n in projects), (
        sorted(projects))
    assert not [n for n in core if n.startswith(("manypens/draw/", "manypens/projects/"))]

    for name, wheel in (("manypens-core", core), ("manypens-draw", draw), ("manypens-projects", projects)):
        info = f"{top(name)}.dist-info"
        metadata = email.parser.Parser().parsestr(wheel[f"{info}/METADATA"].decode())
        assert metadata["Name"] == name and metadata["Version"] == VERSION
        assert metadata["License-Expression"] == "AGPL-3.0-or-later"
        # The license and the notices for the third-party parts the wheel carries: the browser packages in its part
        # of the bundled web interface and the fonts (scripts/dependencies.py writes THIRD_PARTY_NOTICES.md of each
        # package)
        assert metadata.get_all("License-File") == ["LICENSE", NOTICES, "TRADEMARKS.md"]
        assert wheel[f"{info}/licenses/LICENSE"] == (ROOT / "LICENSE").read_bytes()
        # The notice on the name, the logo, and the icons: the wheel of manypens-core carries them in the web
        # interface (the public files above)
        assert wheel[f"{info}/licenses/TRADEMARKS.md"] == (ROOT / "TRADEMARKS.md").read_bytes()
        assert wheel[f"{info}/licenses/{NOTICES}"] == (ROOT / DIRECTORIES[name] / NOTICES).read_bytes()
    assert any(name.startswith("manypens/static/logo-") for name in core)
    notices = {name: (ROOT / DIRECTORIES[name] / NOTICES).read_text(encoding="utf-8") for name in PARTS}
    lock = json.loads((ROOT / "web" / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    bundled = {path.rsplit("node_modules/", 1)[-1]: entry["version"] for path, entry in lock.items()
               if path and not entry.get("dev") and not entry.get("devOptional")}
    assert {"react", "yjs", "roughjs", "perfect-freehand"} <= set(bundled)
    for package, version in bundled.items():  # in the notices of every package whose part bundles it
        assert any(f"\n### {package} {version}\n" in text for text in notices.values()), package
    assert "\n### react " in notices["manypens-core"] and "\n### react " not in notices["manypens-draw"]
    # The client of the realtime channel is in the bundle of Draw alone; roughjs is in both, the shell draws sketches
    assert "\n### y-websocket " in notices["manypens-draw"] and "\n### y-websocket " not in notices["manypens-core"]
    assert all("\n### roughjs " in notices[name] for name in ("manypens-core", "manypens-draw"))
    # The bundle of Projects takes React and the rest from the shell: it brings no browser package of its own
    assert not [package for package in bundled if f"\n### {package} " in notices["manypens-projects"]]
    # The fonts travel with their license texts, which the notices repeat
    for text in ("OFL.txt", "OFL-SchibstedGrotesk.txt", "OFL-GeistMono.txt", "fallback/OFL.txt"):
        license_text = draw[f"manypens/draw/fonts/{text}"].decode()
        assert "SIL OPEN FONT LICENSE Version 1.1" in license_text, text
        assert license_text.strip().splitlines()[0] in notices["manypens-draw"], text
    assert "Kalam" in notices["manypens-core"]  # the fonts of the shell

    # Nothing else: the package and its metadata, no sources of the web interface, no development files.
    for name, wheel in (("manypens-core", core), ("manypens-draw", draw), ("manypens-projects", projects)):
        info = f"{top(name)}.dist-info"
        assert all(n.startswith(("manypens/", f"{info}/")) for n in wheel), sorted(wheel)[:20]
    unwanted = re.compile(r"(^|/)(tests|scripts|web|node_modules|\.dev|__pycache__)/|\.(ts|tsx|map|pyc)$")
    assert not [n for n in names if unwanted.search(n)]
    assert not [n for n in names if n.startswith("manypens/") and not n.startswith(
        ("manypens/static/", "manypens/draw/static/", "manypens/draw/schema/", "manypens/draw/fonts/",
         "manypens/core/migrations/", "manypens/draw/migrations/", "manypens/projects/static/",
         "manypens/projects/migrations/"))
        and not re.fullmatch(r"manypens/((core|draw|projects)/)?[a-z_]+\.(py|json|typed)", n)]


def test_the_wheel_of_the_suite_holds_its_metadata_and_requires_the_packages_in_its_version(packages):
    files = wheel_files(packages["manypens"]["wheel"])
    info = f"{top('manypens')}.dist-info"
    assert set(files) == {
        f"{info}/{n}" for n in ("METADATA", "WHEEL", "RECORD", "entry_points.txt", "licenses/LICENSE")
    }
    assert files[f"{info}/licenses/LICENSE"] == (ROOT / "LICENSE").read_bytes()
    # The command of manypens-core, so that pipx and `uv tool` find it in the package they install
    core_info = f"{top('manypens-core')}.dist-info/entry_points.txt"
    core_scripts = wheel_files(packages["manypens-core"]["wheel"])[core_info].decode().split("\n\n")[0]
    assert files[f"{info}/entry_points.txt"].decode().strip() == core_scripts.strip()
    assert core_scripts.strip() == "[console_scripts]\nmanypens = manypens.cli:main"
    metadata = email.parser.Parser().parsestr(files[f"{info}/METADATA"].decode())
    assert (metadata["Name"], metadata["Version"]) == ("manypens", VERSION)
    assert metadata.get_all("Requires-Dist") == [
        f"manypens-core=={VERSION}",
        f"manypens-draw=={VERSION}",
        f"manypens-projects=={VERSION}",
        f"manypens-core[postgres]=={VERSION}; extra == 'postgres'",
    ]
    assert metadata.get_all("Provides-Extra") == ["postgres"]
    for tool in ("manypens-draw", "manypens-projects"):
        metadata = email.parser.Parser().parsestr(
            wheel_files(packages[tool]["wheel"])[f"{top(tool)}.dist-info/METADATA"].decode())
        assert f"manypens-core=={VERSION}" in metadata.get_all("Requires-Dist"), tool
    core = email.parser.Parser().parsestr(
        wheel_files(packages["manypens-core"]["wheel"])[f"{top('manypens-core')}.dist-info/METADATA"].decode())
    assert not [r for r in core.get_all("Requires-Dist") if r.startswith("manypens")]
    assert "psycopg[binary]>=3.2; extra == 'postgres'" in core.get_all("Requires-Dist")


# What the source distribution of each package holds at its top: its directory, and what the build adds (PKG-INFO, the
# .gitignore of the repository, which hatchling always packs, and for the suite its description from the top of the
# repository as README.md). The complete source of a version is its tag. The entries are pinned here, so that a new
# one is a decision to look at.
SDIST_TOP_LEVEL = {
    "manypens-core": {".gitignore", "LICENSE", "PKG-INFO", "README.md", NOTICES, "TRADEMARKS.md", "hatch_build.py",
                      "pyproject.toml", "src"},
    "manypens-draw": {".gitignore", "LICENSE", "PKG-INFO", "README.md", NOTICES, "TRADEMARKS.md", "hatch_build.py",
                      "pyproject.toml", "src"},
    "manypens-projects": {".gitignore", "LICENSE", "PKG-INFO", "README.md", NOTICES, "TRADEMARKS.md",
                          "hatch_build.py", "pyproject.toml", "src"},
    "manypens": {".gitignore", "LICENSE", "PKG-INFO", "README.md", "hatch_build.py", "pyproject.toml"},
}


def carried(directory: str) -> tuple[dict[str, str], dict[str, str]]:
    """What the build hook of a package puts into it: the built parts (place -> a file every build writes) and the
    copies (place -> file or directory of the repository), places relative to the package manypens."""
    project = tomllib.loads((ROOT / directory / "pyproject.toml").read_text(encoding="utf-8"))
    hook = project["tool"]["hatch"]["build"]["hooks"]["custom"]
    return hook.get("built", {}), hook.get("copies", {})


def test_the_sdist_selects_no_files_and_excludes_only_what_the_build_hook_puts_there():
    for name, directory in DIRECTORIES.items():
        project = tomllib.loads((ROOT / directory / "pyproject.toml").read_text(encoding="utf-8"))
        targets_ = project["tool"]["hatch"]["build"]["targets"]
        built, copies = carried(directory)
        if name == "manypens":
            assert "sdist" not in targets_ and (built, copies) == ({}, {})
            assert targets_["wheel"] == {"bypass-selection": True}  # a wheel without a package
            continue
        sdist = targets_["sdist"]
        assert set(sdist) == {"exclude"}, "no include or only-include: every file of the directory goes in"
        # A directory the hook fills, or the directory of a single file it copies
        places = {*built, *(p if (ROOT / s).is_dir() else p.rsplit("/", 1)[0] for p, s in copies.items())}
        assert sorted(sdist["exclude"]) == sorted(f"/src/manypens/{place}" for place in places), name
        assert targets_["wheel"]["exclude"] == sdist["exclude"], name


@pytest.mark.parametrize("name", list(DIRECTORIES))
def test_the_sdist_holds_the_files_of_its_directory_the_built_part_and_the_copies(packages, name):
    directory = DIRECTORIES[name]
    files = sdist_files(packages[name]["sdist"])
    names = set(files)
    # What the build packs: the files Git tracks in the directory and the ones it would add (untracked, not ignored)
    listed = run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", directory], cwd=ROOT).stdout
    own = {path.removeprefix(directory + "/") for path in listed.split("\0") if path and (ROOT / path).is_file()}
    built, copies = carried(directory)
    added = {n for n in names if n.startswith(tuple(f"src/manypens/{place}" for place in (*built, *copies)))}
    extra = {"PKG-INFO", ".gitignore"} | ({"README.md"} if name == "manypens" else set())
    assert names - added - extra == own
    assert {n.split("/")[0] for n in names} == SDIST_TOP_LEVEL[name]
    assert files[".gitignore"] == (ROOT / ".gitignore").read_bytes()
    for place, marker in built.items():
        assert f"src/manypens/{place}/{marker}" in names, place
    for place, source in copies.items():
        origin = ROOT / source
        sources = [origin] if origin.is_file() else [p for p in origin.rglob("*") if p.is_file()]
        for path in sources:
            relative = path.relative_to(origin).as_posix() if origin.is_dir() else ""
            member = f"src/manypens/{place}" + (f"/{relative}" if relative else "")
            assert files[member] == path.read_bytes(), member
    if name == "manypens":
        assert files["README.md"] == (ROOT / "README.md").read_bytes()
    else:
        for file in (NOTICES, "TRADEMARKS.md", "LICENSE"):
            assert files[file] == (ROOT / directory / file).read_bytes(), file
        info = email.parser.Parser().parsestr(files["PKG-INFO"].decode())
        assert info.get_all("License-File") == ["LICENSE", NOTICES, "TRADEMARKS.md"]
    if name == "manypens-core":
        html = files["src/manypens/static/index.html"].decode()
        for asset in ASSET.findall(html):
            assert f"src/manypens/static/{asset}" in names, asset
    if name == "manypens-draw":
        for bundled in ("draw.js", "draw.css"):
            assert f"src/manypens/draw/static/{bundled}" in names, bundled
    if name == "manypens-projects":
        for bundled in ("projects.js", "projects.css", "start-prompt.json"):
            assert f"src/manypens/projects/static/{bundled}" in names, bundled
    unwanted = re.compile(r"(^|/)(node_modules|\.dev|\.venv|\.git|dist|__pycache__|web|tests)/"
                          r"|\.(map|pyc|tsbuildinfo)$")
    assert not [n for n in names if unwanted.search(n)]


@pytest.mark.parametrize("name", list(DIRECTORIES))
def test_a_wheel_from_the_sdist_needs_no_node_and_has_the_same_content(packages, name):
    # The fixture built it with a PATH without node and npm.
    built, from_sdist = wheel_files(packages[name]["wheel"]), wheel_files(packages[name]["wheel_from_sdist"])
    assert from_sdist.keys() == built.keys()
    for file in built:
        if not file.endswith(("/RECORD", "/WHEEL")):
            assert from_sdist[file] == built[file], file


def metadata_of(packages, name: str, kind: str):
    """The metadata of a built package: METADATA of a wheel, PKG-INFO of the source distribution."""
    return email.parser.Parser().parsestr(raw_metadata(packages, name, kind).decode("utf-8"))


def raw_metadata(packages, name: str, kind: str) -> bytes:
    if kind == "sdist":
        return sdist_files(packages[name]["sdist"])["PKG-INFO"]
    return wheel_files(packages[name][kind])[f"{top(name)}.dist-info/METADATA"]


KINDS = [(name, kind) for name in DIRECTORIES for kind in ("wheel", "sdist", "wheel_from_sdist")]


@pytest.mark.parametrize(("name", "kind"), KINDS)
def test_the_description_of_every_package_is_its_readme_with_absolute_links(packages, name, kind):
    """What the package index shows: the README of the package, with every link and image that is relative in the
    repository as an absolute address into it (hatch_build.py). The source distribution still carries the README as
    it is, and a wheel built from it gets the same description."""
    metadata = metadata_of(packages, name, kind)
    description = metadata.get_payload()
    assert description_problems(metadata["Description-Content-Type"], description) == []
    _, readme_path = DESCRIPTIONS[name]
    readme = (ROOT / readme_path).read_text(encoding="utf-8")
    assert description.strip() == BUILD.absolute_links(readme, readme_path).strip()
    if name == "manypens":  # for the MCP Registry, which looks for it in the description of the package manypens
        assert "\n<!-- mcp-name: io.github.manypens-hq/manypens -->\n" in description + "\n"
    into_repository = [t for t in targets(description) if t.startswith((PAGES, RAW_FILES))]
    assert into_repository
    for target in into_repository:
        assert file_of(target).is_file(), target
    # The description names the tag of the version, never the main branch, whose files change after the release
    assert PAGES.endswith(f"/blob/v{VERSION}/") and RAW_FILES.endswith(f"/manypens/v{VERSION}/")
    assert "/blob/main/" not in description and "/manypens/main/" not in description
    urls = dict(u.split(", ", 1) for u in metadata.get_all("Project-URL"))
    assert urls == {"Repository": "https://github.com/manypens-hq/manypens",
                    "Documentation": f"{MAIN}docs/index.md", "Changelog": f"{MAIN}CHANGELOG.md",
                    "Issues": "https://github.com/manypens-hq/manypens/issues"}
    if kind == "sdist":
        assert sdist_files(packages[name]["sdist"])["README.md"].decode("utf-8") == readme


# The build backend is one version (build-system.requires in the pyproject.toml of every package), so that every build
# writes the same metadata: here, in the continuous integration, and where a user builds the source distribution.
# hatchling writes Metadata-Version 2.5 from 1.32 on, which not every check and upload tool in use reads.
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


@pytest.mark.parametrize("name", list(DIRECTORIES))
def test_every_package_is_built_by_the_pinned_backend_with_the_expected_metadata_version(packages, name):
    with (ROOT / DIRECTORIES[name] / "pyproject.toml").open("rb") as f:
        requires = tomllib.load(f)["build-system"]["requires"]
    generators = {}
    for kind in ("wheel", "wheel_from_sdist"):
        wheel = wheel_files(packages[name][kind])
        described = email.parser.Parser().parsestr(wheel[f"{top(name)}.dist-info/WHEEL"].decode())
        generators[kind] = described["Generator"]
    versions = {kind: metadata_of(packages, name, kind)["Metadata-Version"]
                for kind in ("wheel", "sdist", "wheel_from_sdist")}
    assert backend_problems(requires, generators, versions) == []
    assert len(generators) == 2 and len(versions) == 3
    # A looser requirement, another backend, and other metadata would be found
    assert backend_problems(["hatchling>=1.27"], generators, versions) == ["build-system.requires: ['hatchling>=1.27']"]
    assert backend_problems([BACKEND, "wheel"], generators, versions) != []
    assert backend_problems(requires, generators | {"wheel": "hatchling 1.33.0"}, versions) == [
        "wheel: built by hatchling 1.33.0"]
    assert backend_problems(requires, generators, versions | {"sdist": "2.5"}) == ["sdist: Metadata-Version 2.5"]


@pytest.mark.parametrize(("name", "kind"), KINDS)
def test_the_metadata_of_every_package_are_valid(packages, name, kind):
    """Without a network: the metadata as the library reads them that the check of the upload tool builds on
    (packaging, in the version of the development environment). It refuses a metadata version it does not know,
    and a field that the metadata version does not have."""
    raw = raw_metadata(packages, name, kind)
    metadata = Metadata.from_email(raw, validate=True)
    assert (metadata.name, str(metadata.version), metadata.metadata_version) == (name, VERSION, METADATA_VERSION)
    assert str(metadata.license_expression) == "AGPL-3.0-or-later"
    expected = ["LICENSE"] if name == "manypens" else ["LICENSE", NOTICES, "TRADEMARKS.md"]
    assert sorted(metadata.license_files) == expected
    with pytest.raises(ExceptionGroup):  # a version nobody defined yet
        Metadata.from_email(raw.replace(b"Metadata-Version: 2.4\n", b"Metadata-Version: 2.9\n", 1), validate=True)
    with pytest.raises(ExceptionGroup):  # the license fields came with 2.4
        Metadata.from_email(raw.replace(b"Metadata-Version: 2.4\n", b"Metadata-Version: 2.3\n", 1), validate=True)


def test_the_packages_pass_the_check_of_the_package_workflow(packages):
    """The check that the workflow Packages runs before it keeps the files that are uploaded, with the tool in the
    version pinned there (uv installs it for this run, as it installs the build backend for the builds above): the
    names, the metadata, and whether the index can render the description."""
    (tool,) = set(re.findall(r"uvx (twine==[\d.]+) check --strict ", PACKAGES.read_text(encoding="utf-8")))
    files = [str(packages[name][kind]) for name in DIRECTORIES for kind in ("wheel", "sdist", "wheel_from_sdist")]
    r = run([uv(), "tool", "run", tool, "check", "--strict", *files], cwd=packages["tmp"], env=build_env(NO_COLOR="1"))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    assert r.stdout.count("PASSED") == 3 * len(DIRECTORIES), r.stdout


def test_the_builds_leave_no_temporary_directory(packages):
    tmp = packages["tmp"]
    for name in DIRECTORIES:
        for kind in ("--sdist", "--wheel"):  # the part of the package was built in the temporary directory
            log = packages["logs"][name, kind]
            if name in PARTS:
                message = f"Web interface: npm run build of the part {PARTS[name]} into {tmp}{os.sep}manypens-web-"
                assert message in log, (name, kind)
            else:
                assert "Web interface" not in log, (name, kind)  # the suite builds nothing
    assert not list(tmp.glob("manypens-web-*"))


# The interfaces on window for the browser tests and the load test (web/draw/board/testHooks.ts): only the test build
# of the interface (npm run build:test, scripts/dev.sh) has them, never the build in a package.
TEST_HOOKS = sorted(set(re.findall(r"__manypens\w+", (ROOT / "web" / "draw" / "board" / "testHooks.ts").read_text())))


def hooks_in(files: dict[str, bytes]) -> dict[str, list[str]]:
    """The interfaces for the tests in each built file that has one (file -> names)."""
    found = {name: [h for h in TEST_HOOKS if h.encode() in content] for name, content in files.items()}
    return {name: hooks for name, hooks in found.items() if hooks}


def test_no_package_carries_the_interfaces_for_the_tests(packages):
    assert TEST_HOOKS == ["__manypensElements", "__manypensMeasure", "__manypensProbe", "__manypensTab"]
    parts = ("manypens/static/", "manypens/draw/static/", "manypens/projects/static/")
    for name in PARTS:
        for wheel in ("wheel", "wheel_from_sdist"):
            files = wheel_files(packages[name][wheel])
            built = {n: c for n, c in files.items() if n.startswith(parts)}
            assert built, (name, wheel)
            assert hooks_in(built) == {}, (name, wheel)
        files = sdist_files(packages[name]["sdist"])
        built = {n: c for n, c in files.items() if n.startswith(tuple(f"src/{part}" for part in parts))}
        assert built, name
        assert hooks_in(built) == {}, name
    assert "manypens/draw/static/draw.js" in wheel_files(packages["manypens-draw"]["wheel"])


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


def test_a_part_of_the_build_writes_only_its_own_directory(tmp_path):
    """The build of a package builds its part alone (--part): the shell for manypens-core, Draw for manypens-draw,
    Projects for manypens-projects."""
    for part, place in (("core", "static"), ("draw", "draw/static"), ("projects", "projects/static")):
        out = tmp_path / part
        r = run(["node", "scripts/build.mjs", "--part", part, "--outDir", str(out), "--sourcemap", "false"],
                cwd=ROOT / "web")
        assert r.returncode == 0, r.stderr[-3000:]
        written = {p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()}
        assert written and all(name.startswith(f"{place}/") for name in written), (part, sorted(written)[:5])
    r = run(["node", "scripts/build.mjs", "--part", "board", "--outDir", str(tmp_path / "x")], cwd=ROOT / "web")
    assert r.returncode == 2
    assert "build.mjs: no part board; the parts are core, draw, projects" in r.stderr


def fake_tools(directory: Path, *names: str) -> Path:
    """Stand-ins for node and npm that note their arguments in calls.txt and fail."""
    directory.mkdir()
    for name in names:
        tool = directory / name
        tool.write_text(f'#!/bin/sh\necho "{name} $*" >> "{directory / "calls.txt"}"\nexit 3\n')
        tool.chmod(0o755)
    return directory


def build_from_checkout(tmp_path: Path, path: str) -> subprocess.CompletedProcess:
    """A wheel of manypens-core from the checkout, with `path` as PATH."""
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    r = run([uv(), "build", "--wheel", "--python", sys.executable, "--out-dir", str(tmp_path / "out"),
             str(ROOT / "packages" / "core")], cwd=ROOT, env=build_env(PATH=path, TMPDIR=str(tmp)))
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
    assert "npm run build -- --part core --outDir" in calls, calls  # failed after the temporary directory was made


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


def test_the_installed_wheels_run_without_node_and_without_the_checkout(packages, database, tmp_path):
    venv, work, data = tmp_path / "venv", tmp_path / "work", tmp_path / "data"
    work.mkdir()
    r = run([sys.executable, "-m", "venv", "--without-pip", str(venv)])
    assert r.returncode == 0, r.stderr
    python = venv / "bin" / "python"
    # The versions of the lock file, so that the test does not depend on the newest releases.
    constraints = tmp_path / "constraints.txt"
    r = run([uv(), "export", "--locked", "--no-dev", "--no-emit-workspace", "--no-hashes", "--extra", "postgres",
             "--output-file", str(constraints)], cwd=ROOT, env=build_env())
    assert r.returncode == 0, r.stderr[-2000:]
    # The suite with the wheels of its packages, as the package index would give them to it
    suite = str(packages["manypens"]["wheel"]) + ("" if database is None else "[postgres]")
    wheels = [str(packages[name]["wheel"]) for name in ("manypens-core", "manypens-draw", "manypens-projects")]
    r = run([uv(), "pip", "install", "--python", str(python), "--constraint", str(constraints), suite, *wheels],
            cwd=work, env=build_env(PATH=str(venv / "bin")))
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
    assert used["chains"] == ["core", "draw", "projects"], used
    assert used["revisions"] and all(Path(r).resolve().is_relative_to(package) for r in used["revisions"]), used
    for tool in ("draw", "projects"):
        assert any(Path(r).resolve().is_relative_to(package / tool / "migrations") for r in used["revisions"]), used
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
    assert health.json() == {"status": "ok", "database": "ok", "version": VERSION}, health.text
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
    # The bundles of Draw and Projects, each from its package in the virtual environment
    tools = httpx.get(f"{url}/api/tools", timeout=10).json()["tools"]
    assert [tool["name"] for tool in tools] == ["draw", "projects"], tools
    for tool in tools:
        name = tool["name"]
        assert tool["entry"] == f"/assets/tools/{name}/{name}.js", tool
        for address in (tool["entry"], *tool["css"]):
            r = httpx.get(f"{url}{address}", timeout=10)
            assert r.status_code == 200, address
            assert r.content == (site / name / "static" / address.removeprefix(f"/assets/tools/{name}/")).read_bytes()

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
