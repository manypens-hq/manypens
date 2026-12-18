"""scripts/check_package.py unpacks the built packages and checks what is in them.

The packages here are written by hand, small and without a build or a network: a repository with
one commit and two packages, as this repository has them (packages/<name>/ with its
pyproject.toml): manypens-app, which carries both parts of the built web interface and copies of
files from outside its directory, and the suite manypens, which holds no files and requires it.
A wheel and a source distribution hold what a build of that commit would put into them. Each test
changes one thing and expects the finding that names it; the last tests tie the script to this
repository (the build configuration it reads, the workflow and the installation test that run
it).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shlex
import subprocess
import tarfile
import tomllib
import zipfile
from collections.abc import Iterator
from pathlib import Path

import build_version
import check_clean
import check_package
import pytest
from test_package_description import BUILD

ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.2.3"
APP = "packages/app"
TOP = f"manypens_app-{VERSION}"
WHEEL = f"{TOP}-py3-none-any.whl"
SDIST = f"{TOP}.tar.gz"
INFO = f"{TOP}.dist-info"
# What the source distribution and the wheel leave out of the directory of the package: what the
# build hook puts there, the built parts of the web interface and the copies
EXCLUDED = (
    '"/src/manypens/static", "/src/manypens/draw/static", "/src/manypens/schema", '
    '"/src/manypens/fonts"'
)
PYPROJECT = f"""\
[project]
name = "manypens-app"
version = "{VERSION}"
license-files = ["LICENSE"]

[project.scripts]
manypens = "manypens.app:app"

[tool.hatch.build.hooks.custom]
location = "packages/app"
built = {{ "static" = "index.html", "draw/static" = "draw.js" }}
copies = {{ "schema/board.json" = "schema/board.json", "fonts" = "assets/fonts" }}

[tool.hatch.build.targets.wheel]
packages = ["src/manypens"]
exclude = [{EXCLUDED}]

[tool.hatch.build.targets.sdist]
exclude = [{EXCLUDED}]
"""
SUITE_PYPROJECT = f"""\
[project]
name = "manypens"
version = "{VERSION}"
license-files = ["LICENSE"]
dependencies = ["manypens-app=={VERSION}"]

[project.optional-dependencies]
fast = ["manypens-app[fast]=={VERSION}"]

[tool.hatch.build.hooks.custom]
location = "packages/suite"
readme = "ABOUT.md"

[tool.hatch.build.targets.wheel]
bypass-selection = true
"""
# The parts of the built web interface in the small repository: both are carried by manypens-app
PARTS = (
    check_package.Part("manypens-app", f"{APP}/src/manypens/static", ("index.html",), "web/public"),
    check_package.Part(
        "manypens-app", f"{APP}/src/manypens/draw/static", ("draw.js", "draw.css"), None
    ),
)
# The files of the commit
TRACKED = {
    f"{APP}/pyproject.toml": PYPROJECT,
    f"{APP}/LICENSE": "The license.\n",
    f"{APP}/.env.example": "# MP_SECRET_KEY=\n",
    f"{APP}/src/manypens/__init__.py": '"""The package."""\n',
    f"{APP}/src/manypens/app.py": "def app() -> None:\n    return None\n",
    "packages/suite/pyproject.toml": SUITE_PYPROJECT,
    "packages/suite/LICENSE": "The license.\n",
    "ABOUT.md": "# ManyPens\n\nA whiteboard.\n",
    ".gitignore": (
        "packages/*/src/manypens/static/\npackages/*/src/manypens/draw/static/\n.env\ndist/\n"
        "build/\n"
    ),
    "schema/board.json": '{"type": "object"}\n',
    "assets/fonts/OFL.txt": "The license of the fonts.\n",
    "assets/fonts/Mini.ttf": "The data of a font.\n",
    "web/public/favicon.svg": "<svg/>\n",
    "web/public/theme.js": "document.documentElement.dataset.theme = 'light';\n",
    "tests/test_app.py": "def test_app() -> None:\n    assert True\n",
    "scripts/tool.sh": "#!/bin/sh\nexit 0\n",
}
# The copies the build hook puts into the package, by their path in the source distribution
COPIES = {
    "src/manypens/schema/board.json": TRACKED["schema/board.json"],
    "src/manypens/fonts/OFL.txt": TRACKED["assets/fonts/OFL.txt"],
    "src/manypens/fonts/Mini.ttf": TRACKED["assets/fonts/Mini.ttf"],
}
# What the build of the web interface writes: the files with fixed names, files with hashed names
# (the entry names the script, the script the font, which is a copy of a file of the commit), and
# copies of the public files
INDEX = '<title>ManyPens</title>\n<script src="/assets/index-AbCd1234.js"></script>\n'
# The manifests the build writes (build.manifest of Vite): every file with a hashed name, and for a
# copied file its source, relative to web/
MANIFEST = {
    "../assets/fonts/Mini.ttf": {
        "file": "assets/Mini-EfGh5678.ttf",
        "src": "../assets/fonts/Mini.ttf",
    },
    "index.html": {
        "file": "assets/index-AbCd1234.js",
        "src": "index.html",
        "isEntry": True,
        "assets": ["assets/Mini-EfGh5678.ttf"],
    },
}
DRAW_MANIFEST = {
    "draw/index.tsx": {
        "file": "draw.js",
        "src": "draw/index.tsx",
        "isEntry": True,
        "css": ["draw.css"],
        "imports": ["_board.js"],
    },
    "_board.js": {"file": "chunks/board-IjKl9012.js", "name": "board"},
}
BUILT = {
    "src/manypens/static/.vite/manifest.json": json.dumps(MANIFEST, indent=2),
    "src/manypens/draw/static/.vite/manifest.json": json.dumps(DRAW_MANIFEST, indent=2),
    "src/manypens/static/index.html": INDEX,
    "src/manypens/static/assets/index-AbCd1234.js": 'const font = "Mini-EfGh5678.ttf";\n',
    "src/manypens/static/assets/Mini-EfGh5678.ttf": TRACKED["assets/fonts/Mini.ttf"],
    "src/manypens/static/favicon.svg": TRACKED["web/public/favicon.svg"],
    "src/manypens/static/theme.js": TRACKED["web/public/theme.js"],
    "src/manypens/draw/static/draw.js": 'import "./chunks/board-IjKl9012.js";\n',
    "src/manypens/draw/static/draw.css": ".board {}\n",
    "src/manypens/draw/static/chunks/board-IjKl9012.js": "export const board = 1;\n",
}
# A line of the German translation that the web interface bundles: the hygiene check reports it
# anywhere else
GERMAN = next(
    line
    for line in (ROOT / "web" / "src" / "locales" / "de.ts")
    .read_text(encoding="utf-8")
    .splitlines()
    if check_clean.scan_text("page.txt", line)
)
RULES = """
import re


def extension(api):
    return api.Extension(
        name="example",
        rules=[api.Rule.from_pattern("code-name", re.compile("bluebird"), {api.SCOPE_CONTENT})],
    )
"""


def metadata(
    version: str = VERSION,
    metadata_version: str = "2.4",
    name: str = "manypens-app",
    requires: tuple[str, ...] = (),
) -> str:
    required = "".join(f"Requires-Dist: {requirement}\n" for requirement in requires)
    return (
        f"Metadata-Version: {metadata_version}\nName: {name}\nVersion: {version}\n"
        f"License-File: LICENSE\n{required}\n# ManyPens\n"
    )


def wheel_files(version: str = VERSION, **kwargs: str) -> dict[str, str]:
    """What a wheel of the commit holds."""
    info = f"manypens_app-{version}.dist-info"
    return {
        "manypens/__init__.py": TRACKED[f"{APP}/src/manypens/__init__.py"],
        "manypens/app.py": TRACKED[f"{APP}/src/manypens/app.py"],
        **{path.removeprefix("src/"): content for path, content in (BUILT | COPIES).items()},
        f"{info}/METADATA": metadata(version, **kwargs),
        f"{info}/WHEEL": "Wheel-Version: 1.0\n",
        f"{info}/RECORD": "manypens/__init__.py,sha256=abc,1\n",
        f"{info}/entry_points.txt": "[console_scripts]\nmanypens = manypens.app:app\n",
        f"{info}/licenses/LICENSE": TRACKED[f"{APP}/LICENSE"],
    }


def sdist_files(version: str = VERSION, **kwargs: str) -> dict[str, str]:
    """What a source distribution of the commit holds: the files of the directory of the package
    and the .gitignore of the repository (which hatchling always packs), the built parts and the
    copies."""
    own = {path[len(APP) + 1 :]: c for path, c in TRACKED.items() if path.startswith(APP + "/")}
    return (
        own
        | {".gitignore": TRACKED[".gitignore"]}
        | BUILT
        | COPIES
        | {"PKG-INFO": metadata(version, **kwargs)}
    )


SUITE_REQUIRES = (f"manypens-app=={VERSION}", f"manypens-app[fast]=={VERSION}; extra == 'fast'")


def suite_files(version: str = VERSION) -> tuple[dict[str, str], dict[str, str]]:
    """What the wheel and the source distribution of the suite hold: its metadata and its license,
    and in the source distribution the description from outside its directory as README.md."""
    info = f"manypens-{version}.dist-info"
    requires = tuple(r.replace(VERSION, version) for r in SUITE_REQUIRES)
    data = metadata(version, name="manypens", requires=requires)
    wheel = {
        f"{info}/METADATA": data,
        f"{info}/WHEEL": "Wheel-Version: 1.0\n",
        f"{info}/RECORD": f"{info}/METADATA,sha256=abc,1\n",
        f"{info}/licenses/LICENSE": TRACKED["packages/suite/LICENSE"],
    }
    sdist = {
        "pyproject.toml": SUITE_PYPROJECT,
        "LICENSE": TRACKED["packages/suite/LICENSE"],
        "README.md": TRACKED["ABOUT.md"],
        ".gitignore": TRACKED[".gitignore"],
        "PKG-INFO": data,
    }
    return wheel, sdist


def write_wheel(directory: Path, files: dict[str, str | bytes], name: str = WHEEL) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(directory / name, "w") as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return directory / name


def write_sdist(directory: Path, files: dict[str, str | bytes], name: str = SDIST) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    top = name.removesuffix(".tar.gz")
    with tarfile.open(directory / name, "w:gz") as archive:
        for path, content in files.items():
            data = content.encode() if isinstance(content, str) else content
            member = tarfile.TarInfo(f"{top}/{path}")
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    return directory / name


@pytest.fixture(autouse=True)
def built_in_rules_only(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The rule sets of the hygiene check are those of the test, whatever the run has configured."""
    monkeypatch.delenv(check_clean.RULES_ENV, raising=False)
    yield
    check_clean.use_extension(None)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repository with one commit that holds TRACKED, and an ignored and an untracked file in
    its work tree that no package may hold. Its parts of the web interface are PARTS."""
    monkeypatch.setattr(check_package, "PARTS", PARTS)
    root = tmp_path / "repo"
    for path, content in TRACKED.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(content, encoding="utf-8")
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "Ada Example",
        "GIT_AUTHOR_EMAIL": "ada@example.com",
        "GIT_COMMITTER_NAME": "Ada Example",
        "GIT_COMMITTER_EMAIL": "ada@example.com",
    }
    for args in (
        ["init", "--quiet", "--initial-branch", "main"],
        ["add", "-A"],
        ["commit", "--quiet", "-m", "chore: add files"],
    ):
        subprocess.run(["git", "-C", str(root), *args], env=env, check=True, capture_output=True)
    (root / ".env").write_text("MP_SECRET_KEY=x\n", encoding="utf-8")
    (root / "notes.txt").write_text("Not for anyone else.\n", encoding="utf-8")
    return root


def configuration_only(directory: Path) -> Path:
    """A directory with the pyproject.toml of the packages, and nothing else."""
    for path in (f"{APP}/pyproject.toml", "packages/suite/pyproject.toml"):
        (directory / path).parent.mkdir(parents=True, exist_ok=True)
        (directory / path).write_text(TRACKED[path], encoding="utf-8")
    return directory


def run(repo: Path, *args: str | Path) -> int:
    return check_package.main(["--root", str(repo), *map(str, args)])


def dist(tmp_path: Path, wheel: dict[str, str | bytes], sdist: dict[str, str | bytes]) -> Path:
    write_wheel(tmp_path / "dist", wheel)
    write_sdist(tmp_path / "dist", sdist)
    return tmp_path / "dist"


# --- Clean packages ------------------------------------------------------------------------------


def test_clean_packages_pass_and_are_named_with_their_sha256(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = dist(tmp_path, wheel_files(), sdist_files())
    assert run(repo, directory) == 0
    out = capsys.readouterr().out
    for name in (WHEEL, SDIST):
        digest = hashlib.sha256((directory / name).read_bytes()).hexdigest()
        assert f"{digest}  {name}  (" in out
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert f"check_package: compared with the commit {head} of {repo}\n" in out
    assert "check_package: rule sets of the hygiene check: built-in\n" in out
    assert out.endswith("check_package: 2 package(s) clean\n")
    # Each file on its own, and both named one by one
    assert run(repo, directory / WHEEL) == 0
    assert run(repo, directory / SDIST, directory / WHEEL) == 0
    assert "2 package(s) clean" in capsys.readouterr().out


def test_nothing_is_left_behind_and_nothing_is_written_next_to_the_packages(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = dist(tmp_path, wheel_files(), sdist_files())
    temporary = tmp_path / "tmp"
    temporary.mkdir()
    monkeypatch.setenv("TMPDIR", str(temporary))
    monkeypatch.setattr("tempfile.tempdir", None)
    assert run(repo, directory) == 0
    assert list(temporary.iterdir()) == []
    assert sorted(p.name for p in directory.iterdir()) == sorted([WHEEL, SDIST])
    assert os.environ.get("GIT_CEILING_DIRECTORIES") is None


# --- Several packages ----------------------------------------------------------------------------


def suite_dist(directory: Path, version: str = VERSION) -> tuple[Path, Path]:
    wheel, sdist = suite_files(version)
    return (
        write_wheel(directory, wheel, f"manypens-{version}-py3-none-any.whl"),
        write_sdist(directory, sdist, f"manypens-{version}.tar.gz"),
    )


def test_the_packages_of_the_repository_are_checked_each_against_its_own_configuration(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The suite holds no files: its wheel holds its metadata and its license, without entry
    points, and its source distribution its description from outside its directory as
    README.md."""
    directory = dist(tmp_path, wheel_files(), sdist_files())
    suite_dist(directory)
    assert run(repo, "--require-tree", directory) == 0
    assert capsys.readouterr().out.endswith("check_package: 4 package(s) clean\n")
    # A file of the other package, or a module, in the wheel of the suite
    wheel, sdist = suite_files()
    wheel["manypens/app.py"] = TRACKED[f"{APP}/src/manypens/app.py"]
    sdist["README.md"] = "# Another description\n"
    write_wheel(directory, wheel, f"manypens-{VERSION}-py3-none-any.whl")
    write_sdist(directory, sdist, f"manypens-{VERSION}.tar.gz")
    assert run(repo, "--require-tree", directory) == 1
    found = findings(capsys)
    wheel_name, sdist_name = f"manypens-{VERSION}-py3-none-any.whl", f"manypens-{VERSION}.tar.gz"
    assert (
        f"{wheel_name}: manypens/app.py: outside the package () and manypens-{VERSION}.dist-info"
        in found
    )
    assert any(
        line.startswith(f"{sdist_name}: README.md: differs from ABOUT.md of the commit ")
        for line in found
    ), found


def test_a_package_of_manypens_requires_the_others_in_exactly_its_version(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wheel, _ = suite_files()
    info = f"manypens-{VERSION}.dist-info"
    for requirement in ("manypens-app>=1.2.3", "manypens-app==1.2.2", "manypens_app[fast]"):
        data = metadata(name="manypens", requires=(requirement,))
        write_wheel(
            tmp_path, wheel | {f"{info}/METADATA": data}, f"manypens-{VERSION}-py3-none-any.whl"
        )
        assert run(repo, "--no-tree", tmp_path / f"manypens-{VERSION}-py3-none-any.whl") == 1
        assert findings(capsys) == [
            f"manypens-{VERSION}-py3-none-any.whl: {info}/METADATA: Requires-Dist: {requirement}: "
            f"a package of ManyPens requires the others in exactly its own version (=={VERSION})"
        ]
    # Other requirements may name a range
    data = metadata(name="manypens", requires=("fastapi>=0.1", *SUITE_REQUIRES))
    write_wheel(
        tmp_path, wheel | {f"{info}/METADATA": data}, f"manypens-{VERSION}-py3-none-any.whl"
    )
    assert run(repo, "--no-tree", tmp_path / f"manypens-{VERSION}-py3-none-any.whl") == 0


def test_a_package_that_is_not_one_of_the_repository_is_found(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = write_sdist(
        tmp_path, sdist_files(name="manypens-other"), f"manypens_other-{VERSION}.tar.gz"
    )
    assert run(repo, "--no-tree", other) == 1
    assert findings(capsys) == [
        f"manypens_other-{VERSION}.tar.gz: "
        "not a package of this repository (manypens, manypens-app)"
    ]


def test_the_file_name_of_a_package_has_the_normalized_name_with_underscores(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    name = f"manypens-app-{VERSION}.tar.gz"
    files = sdist_files()
    package = tmp_path / name
    with tarfile.open(package, "w:gz") as archive:
        for path, content in files.items():
            member = tarfile.TarInfo(f"manypens-app-{VERSION}/{path}")
            member.size = len(content.encode())
            archive.addfile(member, io.BytesIO(content.encode()))
    assert run(repo, "--no-tree", package) == 2
    assert "the file name is not the name of a wheel or source distribution" in (
        capsys.readouterr().err
    )
    package = write_sdist(tmp_path / "other", files, f"Manypens_App-{VERSION}.tar.gz")
    assert run(repo, "--no-tree", package) == 1
    assert findings(capsys) == [
        f"Manypens_App-{VERSION}.tar.gz: the file is named Manypens_App, expected manypens_app "
        "(manypens-app)"
    ]


def test_the_build_version_is_put_into_the_pins_of_the_suite_as_well(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    version = "1.2.4.dev3+pr5.g0123456789ab"
    wheel, sdist = suite_files(version)
    sdist["pyproject.toml"] = SUITE_PYPROJECT.replace(VERSION, version)
    directory = tmp_path / "dist"
    write_wheel(directory, wheel, f"manypens-{version}-py3-none-any.whl")
    write_sdist(directory, sdist, f"manypens-{version}.tar.gz")
    assert run(repo, "--require-tree", "--build-version", version, directory) == 0
    capsys.readouterr()
    # Only the version line changed, not the pins: another change of the file
    sdist["pyproject.toml"] = SUITE_PYPROJECT.replace(
        f'version = "{VERSION}"', f'version = "{version}"'
    )
    write_sdist(directory, sdist, f"manypens-{version}.tar.gz")
    assert run(repo, "--require-tree", "--build-version", version, directory) == 1
    (found,) = findings(capsys)
    assert found.startswith(
        f"manypens-{version}.tar.gz: pyproject.toml: differs from packages/suite/pyproject.toml "
    )


# --- The repository ------------------------------------------------------------------------------


def findings(capsys: pytest.CaptureFixture[str]) -> list[str]:
    """The lines of the findings: everything between the lines of the packages and the result."""
    lines = capsys.readouterr().out.splitlines()
    assert lines[-1].startswith("check_package: ")
    return [
        line for line in lines[:-1] if not line.startswith("check_package: ") and "  (" not in line
    ]


def test_an_untracked_file_in_the_source_distribution_is_found(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """What a build from a work tree with an untracked file takes along."""
    directory = dist(tmp_path, wheel_files(), sdist_files() | {"notes.txt": "Not for anyone.\n"})
    assert run(repo, directory) == 1
    found = findings(capsys)
    assert len(found) == 1
    assert found[0].startswith(f"{SDIST}: notes.txt: not a file of the commit ")
    assert found[0].endswith(": untracked, ignored, or not committed")


def test_a_change_that_is_not_committed_and_a_missing_file_are_found(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    changed = sdist_files() | {"src/manypens/app.py": "def app() -> None:\n    return 1\n"}
    del changed["src/manypens/schema/board.json"]
    del changed["src/manypens/draw/static/draw.css"]
    wheel = wheel_files() | {"manypens/app.py": "def app() -> None:\n    return 1\n"}
    del wheel["manypens/fonts/OFL.txt"]
    assert run(repo, dist(tmp_path, wheel, changed)) == 1
    found = findings(capsys)
    assert [line.split(" of the commit")[0].split(": built from")[0] for line in found] == [
        f"{WHEEL}: manypens/app.py: differs from {APP}/src/manypens/app.py",
        f"{WHEEL}: manypens/fonts/OFL.txt: is missing (assets/fonts/OFL.txt",
        f"{SDIST}: src/manypens/app.py: differs from {APP}/src/manypens/app.py",
        f"{SDIST}: src/manypens/schema/board.json: is missing (schema/board.json",
        f"{SDIST}: {APP}/src/manypens/draw/static/draw.css: the built web interface is missing",
    ]


def test_an_untracked_module_in_the_wheel_is_found(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wheel = wheel_files() | {"manypens/draft.py": "VALUE = 1\n"}
    assert run(repo, write_wheel(tmp_path, wheel)) == 1
    (found,) = findings(capsys)
    assert found.startswith(f"{WHEEL}: manypens/draft.py: not a file of the commit ")


@pytest.mark.parametrize("how", ["no repository", "--no-tree"])
def test_without_a_repository_the_comparison_is_skipped_and_the_output_says_so(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], how: str
) -> None:
    """A package that was downloaded, or one built on purpose from a work tree with changes: the
    other checks run."""
    files = sdist_files("1.2.4") | {"src/manypens/draft.py": "VALUE = 1\n"}
    package = write_sdist(tmp_path, files, "manypens_app-1.2.4.tar.gz")
    if how == "--no-tree":
        assert run(repo, "--no-tree", package) == 0
        said = "check_package: not compared with the repository (--no-tree)\n"
    else:
        copy = configuration_only(tmp_path / "copy")
        assert run(copy, package) == 0
        said = f"check_package: not compared with the repository: {copy} is not a Git work tree, or"
    out = capsys.readouterr().out
    assert said in out
    assert "compared with the commit" not in out
    # The other checks still run
    files = sdist_files() | {"src/manypens/draft.py": "VALUE = 1\n", "a.sqlite3": "x"}
    assert run(repo, "--no-tree", write_sdist(tmp_path / "b", files)) == 1
    assert findings(capsys) == [f"{SDIST}: a.sqlite3: a database: never part of a package"]


def test_a_directory_inside_another_repository_is_not_taken_for_its_work_tree(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The unpacked sources of a package that lie inside some repository are not compared with
    the commit of that repository."""
    inside = configuration_only(repo / "unpacked")
    assert run(inside, write_sdist(tmp_path, sdist_files())) == 0
    assert (
        f"not compared with the repository: {inside} is not the root of a Git work tree\n"
        in capsys.readouterr().out
    )


# --- What a wheel holds --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("member", "message"),
    [
        ("manypens/tests/test_app.py", "a test: not part of a wheel"),
        ("manypens/test_app.py", "a test: not part of a wheel"),
        ("manypens/conftest.py", "a test: not part of a wheel"),
        ("manypens/scripts/run.py", "a script: not part of a wheel"),
        ("manypens/static/assets/index.js.map", "a source map: not part of a wheel"),
        ("manypens/static/main.tsx", "a source of the web interface: not part of a wheel"),
        ("manypens/pyproject.toml", "a file of the development: not part of a wheel"),
        ("tests/test_app.py", f"outside the package (manypens) and {INFO}"),
        ("scripts/tool.sh", f"outside the package (manypens) and {INFO}"),
        ("other/__init__.py", f"outside the package (manypens) and {INFO}"),
        (f"{INFO}/direct_url.json", f"not expected in {INFO}"),
    ],
)
def test_a_wheel_holds_the_package_and_its_metadata_and_nothing_else(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], member: str, message: str
) -> None:
    wheel = write_wheel(tmp_path, wheel_files() | {member: "x = 1\n"})
    assert run(repo, "--no-tree", wheel) == 1
    found = findings(capsys)
    assert f"{WHEEL}: {member}: {message}" in found
    # A file inside the built web interface is also not one of its files
    assert len(found) == (2 if member.startswith("manypens/static/") else 1)


@pytest.mark.parametrize("member", ["licenses/LICENSE", "METADATA", "RECORD", "entry_points.txt"])
def test_a_wheel_without_its_license_or_a_file_of_its_metadata_is_found(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], member: str
) -> None:
    files = wheel_files()
    del files[f"{INFO}/{member}"]
    assert run(repo, "--no-tree", write_wheel(tmp_path, files)) == 1
    assert f"{WHEEL}: {INFO}/{member}: is missing" in findings(capsys)


# --- What no package holds -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("member", "kind"),
    [
        (".env", "a file with settings of one machine"),
        (".env.local", "a file with settings of one machine"),
        ("manypens.toml", "a file with settings of one machine"),
        ("data/manypens.sqlite3", "a database"),
        ("manypens.db", "a database"),
        ("manypens.sqlite3-wal", "a database"),
        ("tls/server.pem", "a key or certificate"),
        ("server.KEY", "a key or certificate"),
        ("id_ed25519", "a key or certificate"),
        ("__pycache__/app.cpython-312.pyc", "compiled Python"),
        ("app.pyc", "compiled Python"),
        (".DS_Store", "a leftover of an editor or operating system"),
        (".vscode/settings.json", "a leftover of an editor or operating system"),
        ("app.py.swp", "a leftover of an editor or operating system"),
        ("app.py~", "a leftover of an editor or operating system"),
        ("app.py.bak", "a backup or leftover of a merge"),
        ("app.py.orig", "a backup or leftover of a merge"),
        ("node_modules/x/index.js", "a directory of a tool"),
        (".git/config", "a directory of a tool"),
    ],
)
def test_files_that_never_belong_into_a_package_are_found_in_both(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], member: str, kind: str
) -> None:
    sdist = write_sdist(tmp_path, sdist_files() | {f"src/manypens/{member}": "x"})
    wheel = write_wheel(tmp_path, wheel_files() | {f"manypens/{member}": "x"})
    assert run(repo, "--no-tree", wheel, sdist) == 1
    found = findings(capsys)
    assert f"{WHEEL}: manypens/{member}: {kind}: never part of a package" in found
    assert f"{SDIST}: src/manypens/{member}: {kind}: never part of a package" in found


def test_the_template_of_the_settings_is_not_one_of_them(repo: Path, tmp_path: Path) -> None:
    assert ".env.example" in sdist_files()
    assert run(repo, write_sdist(tmp_path, sdist_files())) == 0


def test_an_outlier_in_size_is_found(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    large = "x = 1\n" * 200
    sdist = write_sdist(tmp_path, sdist_files() | {"tests/data.py": large})
    monkeypatch.setattr(check_package, "MAX_FILE_BYTES", 1000)
    assert run(repo, "--no-tree", sdist) == 1
    assert findings(capsys) == [f"{SDIST}: tests/data.py: 1200 bytes, more than 1000"]
    monkeypatch.setattr(check_package, "MAX_FILE_BYTES", 4 * 1024 * 1024)
    monkeypatch.setattr(check_package, "MAX_PACKAGE_BYTES", 100)
    assert run(repo, "--no-tree", sdist) == 1
    assert findings(capsys) == [f"{SDIST}: {sdist.stat().st_size} bytes, more than 100"]


def test_a_link_and_a_path_that_leaves_the_archive_are_found_and_not_unpacked(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sdist = write_sdist(tmp_path, sdist_files())
    with tarfile.open(sdist, "w:gz") as archive:
        for path, content in sdist_files().items():
            member = tarfile.TarInfo(f"{TOP}/{path}")
            member.size = len(content.encode())
            archive.addfile(member, io.BytesIO(content.encode()))
        link = tarfile.TarInfo(f"{TOP}/passwd")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        archive.addfile(link)
        for name in (f"{TOP}/../outside.txt", "elsewhere/file.txt"):
            member = tarfile.TarInfo(name)
            member.size = 1
            archive.addfile(member, io.BytesIO(b"x"))
    assert run(repo, sdist) == 1
    assert findings(capsys) == [
        f"{SDIST}: {TOP}/passwd: a link, or a path that leaves the archive",
        f"{SDIST}: {TOP}/../outside.txt: a link, or a path that leaves the archive",
        f"{SDIST}: elsewhere/file.txt: outside the directory {TOP}/",
    ]
    assert not (tmp_path / "outside.txt").exists()


# --- The built web interface ---------------------------------------------------------------------


def in_both(member: str, content: str) -> tuple[dict[str, str | bytes], dict[str, str | bytes]]:
    """A wheel and a source distribution with one more file in the built web interface."""
    return (
        wheel_files() | {f"manypens/{member}": content},
        sdist_files() | {f"src/manypens/{member}": content},
    )


def test_a_file_that_git_ignores_in_the_public_directory_is_found(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The build of the web interface copies its public directory as it is. A note there that Git
    ignores (the pattern build/) is in no commit and in `git status`, and in both packages."""
    note = f"A note.\n\n{GERMAN}\n"
    (repo / "web" / "public" / "build").mkdir()
    (repo / "web" / "public" / "build" / "note.md").write_text(note, encoding="utf-8")
    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "web"], capture_output=True, text=True
    )
    assert status.stdout == ""
    directory = dist(tmp_path, *in_both("static/build/note.md", note))
    assert run(repo, "--require-tree", directory) == 1
    found = findings(capsys)
    for package, member in ((WHEEL, "manypens"), (SDIST, "src/manypens")):
        assert any(
            line.startswith(
                f"{package}: {member}/static/build/note.md: web/public/build/note.md is not a file "
                "of the commit "
            )
            for line in found
        )
        # Not one of the generated files: the rules about the language apply to it
        assert any(
            line.startswith(f"{package}: {member}/static/build/note.md:3:") and ": german-" in line
            for line in found
        )
    # Without the comparison with the commit: not a kind of file the interface holds, and German
    assert run(repo, "--no-tree", directory) == 1
    found = findings(capsys)
    for package, member in ((WHEEL, "manypens"), (SDIST, "src/manypens")):
        where = f"{package}: {member}/static/build/note.md"
        assert f"{where}: not a kind of file the built web interface holds" in found
        assert any(line.startswith(f"{where}:3:") and ": german-" in line for line in found)


@pytest.mark.parametrize(
    ("member", "with_commit", "without"),
    [
        (
            "static/tool.py",
            "web/public/tool.py is not a file of the commit",
            "not a kind of file the built web interface holds",
        ),
        ("static/extra.svg", "web/public/extra.svg is not a file of the commit", None),
        (
            "static/assets/index-AbCd1234.js.map",
            "not a kind of file the build of the web interface writes",
            "not a kind of file the build of the web interface writes",
        ),
        (
            "static/assets/other-MnOp3456.js",
            "not a file the manifest of the build names",
            "not a file the manifest of the build names",
        ),
        (
            "static/assets/notes.txt",
            "not a kind of file the build of the web interface writes",
            "not a kind of file the build of the web interface writes",
        ),
        (
            "draw/static/extra.js",
            "not a file the build of the web interface writes",
            "not a file the build of the web interface writes",
        ),
        (
            "draw/static/draw.js.map",
            "not a file the build of the web interface writes",
            "not a file the build of the web interface writes",
        ),
    ],
)
def test_the_built_web_interface_holds_only_what_its_build_writes(
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    member: str,
    with_commit: str,
    without: str | None,
) -> None:
    directory = dist(tmp_path, *in_both(member, "x\n"))
    assert run(repo, directory) == 1
    found = findings(capsys)
    for where in (f"{WHEEL}: manypens/{member}", f"{SDIST}: src/manypens/{member}"):
        assert any(line.startswith(f"{where}: {with_commit}") for line in found), found
    if without is None:
        # A kind of file the public directory holds: only the comparison with the commit finds it
        assert run(repo, "--no-tree", directory) == 0
        out = capsys.readouterr().out
        for package in (WHEEL, SDIST):
            assert (
                f"check_package: {package}: 3 file(s) of the built web interface not compared "
                "with the public files of a commit\n"
            ) in out
    else:
        assert run(repo, "--no-tree", directory) == 1
        found = findings(capsys)
        for where in (f"{WHEEL}: manypens/{member}", f"{SDIST}: src/manypens/{member}"):
            assert f"{where}: {without}" in found


def test_a_public_file_with_another_content_and_a_font_that_is_no_file_of_the_commit_are_found(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wheel = wheel_files() | {
        "manypens/static/favicon.svg": "<svg><!-- changed --></svg>\n",
        "manypens/static/assets/Mini-EfGh5678.ttf": "The data of another font.\n",
    }
    assert run(repo, write_wheel(tmp_path, wheel)) == 1
    commit = [line.split(" of the commit")[0] for line in findings(capsys)]
    assert commit == [
        f"{WHEEL}: manypens/static/assets/Mini-EfGh5678.ttf: differs from its source "
        "assets/fonts/Mini.ttf",
        f"{WHEEL}: manypens/static/favicon.svg: differs from web/public/favicon.svg",
    ]


def test_german_text_in_a_file_of_the_interface_that_is_no_bundle_is_found(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The exception for the rules about the language is for the generated files, not for the
    directories: a copy of a public file and a file nothing names are checked with all rules."""
    for member in ("static/theme.js", "static/assets/other-MnOp3456.js", "draw/static/more.css"):
        directory = dist(tmp_path / member.replace("/", "-"), *in_both(member, f"// {GERMAN}\n"))
        assert run(repo, "--no-tree", directory) == 1
        found = findings(capsys)
        for where in (f"{WHEEL}: manypens/{member}", f"{SDIST}: src/manypens/{member}"):
            assert any(line.startswith(f"{where}:1:") and ": german-" in line for line in found)
    # The same text in generated files, reached from the files with fixed names
    for member in ("static/assets/index-AbCd1234.js", "draw/static/chunks/board-IjKl9012.js"):
        content = BUILT[f"src/manypens/{member}"] + f"// {GERMAN}\n"
        directory = dist(tmp_path / member.replace("/", "+"), *in_both(member, content))
        assert run(repo, directory) == 0
        capsys.readouterr()


def test_a_missing_file_of_the_bundle_is_found(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wheel = wheel_files()
    del wheel["manypens/static/index.html"]
    assert run(repo, "--no-tree", write_wheel(tmp_path, wheel)) == 1
    assert findings(capsys) == [
        f"{WHEEL}: {APP}/src/manypens/static/index.html: the built web interface is missing",
        f"{WHEEL}: manypens/static/assets/Mini-EfGh5678.ttf: "
        "not named by any file of the built web interface",
        f"{WHEEL}: manypens/static/assets/index-AbCd1234.js: "
        "not named by any file of the built web interface",
    ]


# --- The comparison is required ------------------------------------------------------------------


def test_with_require_tree_the_comparison_has_run_or_nothing_passes(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = dist(tmp_path, wheel_files(), sdist_files())
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    compared = f"check_package: compared with the commit {head} of {repo}\n"
    assert run(repo, "--require-tree", directory) == 0
    assert compared in capsys.readouterr().out

    # No repository
    copy = configuration_only(tmp_path / "copy")
    assert run(copy, directory) == 0
    assert "not compared with the repository" in capsys.readouterr().out
    assert run(copy, "--require-tree", directory) == 2
    captured = capsys.readouterr()
    assert "check_package: error: the packages cannot be compared with a commit: " in captured.err
    assert "(--require-tree)" in captured.err
    assert "clean" not in captured.out

    # A repository Git cannot read
    broken = configuration_only(tmp_path / "broken")
    (broken / ".git").mkdir()
    (broken / ".git" / "HEAD").write_text("nothing\n", encoding="utf-8")
    assert run(broken, "--require-tree", directory) == 2
    assert "cannot be compared with a commit" in capsys.readouterr().err

    # Git is not installed
    empty = tmp_path / "bin"
    empty.mkdir()
    with monkeypatch.context() as patch:
        patch.setenv("PATH", str(empty))
        assert run(repo, "--require-tree", directory) == 2
        assert "git is not installed (--require-tree)" in capsys.readouterr().err
        assert run(repo, directory) == 0
        assert "not compared with the repository: git is not installed" in capsys.readouterr().out

    # Both at once is no choice
    with pytest.raises(SystemExit) as stopped:
        run(repo, "--require-tree", "--no-tree", directory)
    assert stopped.value.code == 2


def test_variables_that_point_git_elsewhere_change_nothing(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """As in a hook of Git, which sets GIT_DIR: the comparison is with the repository of --root,
    and the hygiene check still reads every unpacked file."""
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "rules.py").write_text(RULES, encoding="utf-8")
    other = tmp_path / "other"
    other.mkdir()
    subprocess.run(["git", "-C", str(other), "init", "--quiet"], check=True, capture_output=True)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    wheel, sdist = in_both("static/index.html", "<title>bluebird</title>\n" + INDEX)
    directory = dist(tmp_path, wheel, sdist)
    assert run(repo, "--require-tree", directory) == 0
    assert "compared with the commit" in capsys.readouterr().out
    assert run(repo, "--require-tree", "--rules", rules, directory) == 1
    assert findings(capsys) == [
        f"{WHEEL}: manypens/static/index.html:1:8: code-name: bluebird",
        f"{SDIST}: src/manypens/static/index.html:1:8: code-name: bluebird",
    ]
    assert os.environ["GIT_DIR"] == str(other / ".git")
    assert "GIT_CEILING_DIRECTORIES" not in os.environ


def test_a_hashed_file_of_another_kind_is_found_even_if_the_bundle_names_it(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = 'const font = "Mini-EfGh5678.ttf";\n//# sourceMappingURL=notes-QrSt7890.md\n'
    wheel, sdist = in_both("static/assets/notes-QrSt7890.md", "x\n")
    wheel["manypens/static/assets/index-AbCd1234.js"] = script
    sdist["src/manypens/static/assets/index-AbCd1234.js"] = script
    for how in ((), ("--no-tree",)):
        assert run(repo, *how, dist(tmp_path, wheel, sdist)) == 1
        assert [line.split(": ", 1)[1] for line in findings(capsys)] == [
            f"{prefix}manypens/static/assets/notes-QrSt7890.md: not a kind of file the build of "
            "the web interface writes"
            for prefix in ("", "src/")
        ]


def with_manifest(
    wheel: dict[str, str | bytes], sdist: dict[str, str | bytes], manifest: object
) -> tuple[dict[str, str | bytes], dict[str, str | bytes]]:
    """The packages with another manifest of the build of the shell."""
    text = manifest if isinstance(manifest, str) else json.dumps(manifest)
    return (
        wheel | {"manypens/static/.vite/manifest.json": text},
        sdist | {"src/manypens/static/.vite/manifest.json": text},
    )


def test_a_file_whose_name_is_the_end_of_a_bundled_one_is_found(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """x-AbCd1234.js is the end of index-AbCd1234.js, which index.html names: only the whole name
    counts, and only a file of the manifest is accepted."""
    member = "static/assets/x-AbCd1234.js"
    for how in ((), ("--no-tree",)):
        assert run(repo, *how, dist(tmp_path / str(len(how)), *in_both(member, "// x\n"))) == 1
        found = findings(capsys)
        for where in (f"{WHEEL}: manypens/{member}", f"{SDIST}: src/manypens/{member}"):
            assert f"{where}: not a file the manifest of the build names" in found, found
    # Listed in the manifest as well: the whole name is not named by any file of the bundle
    manifest = json.loads(json.dumps(MANIFEST))
    manifest["index.html"]["assets"].append("assets/x-AbCd1234.js")
    wheel, sdist = with_manifest(*in_both(member, "// x\n"), manifest)
    assert run(repo, dist(tmp_path / "listed", wheel, sdist)) == 1
    found = findings(capsys)
    for where in (f"{WHEEL}: manypens/{member}", f"{SDIST}: src/manypens/{member}"):
        assert f"{where}: not named by any file of the built web interface" in found, found


def test_german_text_in_a_file_that_is_not_part_of_the_bundle_is_found(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A file with a hashed name that the manifest does not list is no generated file: all rules
    apply to it, also where its name is the end of a bundled one."""
    member = "static/assets/x-AbCd1234.js"
    assert run(repo, "--no-tree", dist(tmp_path, *in_both(member, f"// {GERMAN}\n"))) == 1
    found = findings(capsys)
    for where in (f"{WHEEL}: manypens/{member}:1:", f"{SDIST}: src/manypens/{member}:1:"):
        assert any(line.startswith(where) and ": german-" in line for line in found), found


def test_a_source_map_is_never_accepted_even_if_the_manifest_and_the_bundle_name_it(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    member = "static/assets/index-QrSt7890.map"
    script = BUILT["src/manypens/static/assets/index-AbCd1234.js"] + (
        "//# sourceMappingURL=index-QrSt7890.map\n"
    )
    wheel, sdist = in_both(member, '{"version": 3}\n')
    wheel["manypens/static/assets/index-AbCd1234.js"] = script
    sdist["src/manypens/static/assets/index-AbCd1234.js"] = script
    manifest = json.loads(json.dumps(MANIFEST))
    manifest["index.html"]["assets"].append("assets/index-QrSt7890.map")
    wheel, sdist = with_manifest(wheel, sdist, manifest)
    assert run(repo, dist(tmp_path, wheel, sdist)) == 1
    assert set(findings(capsys)) == {
        f"{WHEEL}: manypens/static/.vite/manifest.json: names assets/index-QrSt7890.map, which "
        "the build of the interface never writes",
        f"{WHEEL}: manypens/{member}: not a kind of file the build of the web interface writes",
        f"{WHEEL}: manypens/{member}: a source map: not part of a wheel",
        f"{SDIST}: src/manypens/static/.vite/manifest.json: names assets/index-QrSt7890.map, "
        "which the build of the interface never writes",
        f"{SDIST}: src/manypens/{member}: not a kind of file the build of the web interface writes",
    }
    assert ".map" not in check_package.ASSET_SUFFIXES


def test_a_public_file_is_compared_with_the_file_of_its_own_path(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """favicon.svg with the content of theme.js is a file of the commit, but not that one."""
    wheel, sdist = in_both("static/favicon.svg", TRACKED["web/public/theme.js"])
    assert run(repo, dist(tmp_path, wheel, sdist)) == 1
    found = [line.split(" of the commit")[0] for line in findings(capsys)]
    assert found == [
        f"{WHEEL}: manypens/static/favicon.svg: differs from web/public/favicon.svg",
        f"{SDIST}: src/manypens/static/favicon.svg: differs from web/public/favicon.svg",
    ]


def test_a_copied_file_is_compared_with_its_source_in_the_manifest(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The font has the content of another file of the commit: not the one it was copied from."""
    wheel, sdist = in_both("static/assets/Mini-EfGh5678.ttf", TRACKED["assets/fonts/OFL.txt"])
    assert run(repo, dist(tmp_path, wheel, sdist)) == 1
    found = [line.split(" of the commit")[0] for line in findings(capsys)]
    assert found == [
        f"{prefix}: {top}/static/assets/Mini-EfGh5678.ttf: differs from its source "
        "assets/fonts/Mini.ttf"
        for prefix, top in ((WHEEL, "manypens"), (SDIST, "src/manypens"))
    ]
    # A source that is no file of the commit, and no source at all
    for source, message in (
        ("../assets/fonts/Other.ttf", "its source assets/fonts/Other.ttf is not a file"),
        (None, "the manifest of the build names no source for it"),
    ):
        manifest = json.loads(json.dumps(MANIFEST))
        if source is None:
            del manifest["../assets/fonts/Mini.ttf"]["src"]
        else:
            manifest["../assets/fonts/Mini.ttf"]["src"] = source
        directory = dist(
            tmp_path / str(source), *with_manifest(wheel_files(), sdist_files(), manifest)
        )
        assert run(repo, directory) == 1
        found = findings(capsys)
        assert len(found) == 2, found
        assert all(f"static/assets/Mini-EfGh5678.ttf: {message}" in line for line in found), found


@pytest.mark.parametrize(
    ("manifest", "message"),
    [
        (None, "the built web interface is missing"),
        ("{", "not a manifest of the build"),
        ("[]", "not a manifest of the build: an object of entries is expected"),
        ({"index.html": {"src": "index.html"}}, "the entry 'index.html' names no file"),
        ({"index.html": {"file": "assets/index-AbCd1234.js", "css": "a.css"}}, "css is not a list"),
        (
            {**MANIFEST, "gone.js": {"file": "assets/gone-ZzZz9999.js"}},
            "named by the manifest, but missing",
        ),
        (
            {**MANIFEST, "tool.py": {"file": "tool.py"}},
            "names tool.py, which the build of the interface never writes",
        ),
    ],
)
def test_a_missing_or_broken_manifest_is_found(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], manifest: object, message: str
) -> None:
    wheel, sdist = wheel_files(), sdist_files()
    if manifest is None:
        del wheel["manypens/static/.vite/manifest.json"]
        del sdist["src/manypens/static/.vite/manifest.json"]
    else:
        wheel, sdist = with_manifest(wheel, sdist, manifest)
    assert run(repo, "--no-tree", dist(tmp_path, wheel, sdist)) == 1
    found = findings(capsys)
    assert sum(message in line for line in found) == 2, found


def test_other_excluded_directories_than_the_parts_of_the_interface_are_wrong_usage(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """What the source distribution leaves out of the comparison with the commit is what the
    check of the built web interface covers, or nothing runs."""
    directory = dist(tmp_path, wheel_files(), sdist_files())
    pyproject = repo / APP / "pyproject.toml"
    for excluded in (
        EXCLUDED.replace(', "/src/manypens/fonts"', ""),
        EXCLUDED + ', "/src/manypens/data"',
    ):
        assert PYPROJECT.count(EXCLUDED) == 2
        pyproject.write_text(PYPROJECT.replace(EXCLUDED, excluded), encoding="utf-8")
        assert run(repo, "--no-tree", directory) == 2
        assert "but the build hook puts " in capsys.readouterr().err
    # The parts the hook builds are the parts of the package
    pyproject.write_text(PYPROJECT.replace(', "draw/static" = "draw.js"', ""), encoding="utf-8")
    assert run(repo, "--no-tree", directory) == 2
    assert "the parts of the built web interface of manypens-app are" in capsys.readouterr().err


def test_a_directory_with_anything_but_packages_is_wrong_usage(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = dist(tmp_path, wheel_files(), sdist_files())
    (directory / ".gitignore").write_text("*\n", encoding="utf-8")  # the build tool writes one
    assert run(repo, directory) == 0
    capsys.readouterr()
    for name in ("manypens_app-1.2.2.zip", "notes.txt", "manypens_app-1.2.3-py3.egg"):
        (directory / name).write_text("x", encoding="utf-8")
        assert run(repo, directory) == 2
        assert f"holds more than packages ({name})" in capsys.readouterr().err
        (directory / name).unlink()
    (directory / "old").mkdir()
    assert run(repo, directory) == 2
    assert "holds more than packages (old)" in capsys.readouterr().err


# --- The hygiene check over the unpacked content -------------------------------------------------


def test_a_finding_of_the_hygiene_check_in_the_unpacked_content_is_reported(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """German text in a file of the package, under the name the file has in the package."""
    page = f"A page.\n\n{GERMAN}\n"
    sdist = write_sdist(tmp_path, sdist_files() | {"docs/page.txt": page})
    wheel = write_wheel(tmp_path, wheel_files() | {"manypens/page.txt": page})
    assert run(repo, "--no-tree", sdist, wheel) == 1
    found = findings(capsys)
    assert len(found) >= 2
    assert all(": german-" in line for line in found)
    assert any(line.startswith(f"{SDIST}: docs/page.txt:3:") for line in found)
    assert any(line.startswith(f"{WHEEL}: manypens/page.txt:3:") for line in found)


def test_the_metadata_are_checked_too(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The description of the package is part of the metadata."""
    sdist = sdist_files()
    wheel = wheel_files()
    sdist["PKG-INFO"] += f"\n{GERMAN}\n"
    wheel[f"{INFO}/METADATA"] += f"\n{GERMAN}\n"
    assert run(repo, "--no-tree", dist(tmp_path, wheel, sdist)) == 1
    found = findings(capsys)
    assert any(line.startswith(f"{SDIST}: PKG-INFO:8:") for line in found)
    assert any(line.startswith(f"{WHEEL}: {INFO}/METADATA:8:") for line in found)


def test_the_built_web_interface_may_hold_the_german_translation_but_nothing_else_may(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = BUILT["src/manypens/static/assets/index-AbCd1234.js"] + f"const text = {GERMAN!r};\n"
    wheel, sdist = in_both("static/assets/index-AbCd1234.js", script)
    assert run(repo, dist(tmp_path, wheel, sdist)) == 0
    capsys.readouterr()
    # The HTML page the build writes bundles no translation: it is checked with all rules
    page = f"{INDEX}<!-- {GERMAN} -->\n"
    wheel, sdist = in_both("static/index.html", page)
    assert run(repo, dist(tmp_path / "page", wheel, sdist)) == 1
    found = findings(capsys)
    for where in (
        f"{WHEEL}: manypens/static/index.html:3:",
        f"{SDIST}: src/manypens/static/index.html:3:",
    ):
        assert any(line.startswith(where) and ": german-" in line for line in found), found
    # The same text in the package itself, next to the built interface
    wheel = wheel_files() | {"manypens/statics.py": f"TEXT = {GERMAN!r}\n"}
    assert run(repo, "--no-tree", write_wheel(tmp_path / "b", wheel)) == 1
    assert all(f"{WHEEL}: manypens/statics.py:1:" in line for line in findings(capsys))


def test_additional_rules_apply_to_the_unpacked_content_and_to_the_built_interface(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rule sets are those the hygiene check loads for the repository: named with --rules or
    in the environment. Rules that are not about the language apply to the built interface."""
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "rules.py").write_text(RULES, encoding="utf-8")
    sdist = sdist_files() | {
        "src/manypens/static/index.html": "<title>bluebird</title>\n" + INDEX,
        "docs/plan.txt": "The plan of bluebird.\n",
    }
    wheel = wheel_files() | {"manypens/static/index.html": "<title>bluebird</title>\n" + INDEX}
    directory = dist(tmp_path, wheel, sdist)
    assert run(repo, "--no-tree", directory) == 0
    capsys.readouterr()
    expected = [
        f"{WHEEL}: manypens/static/index.html:1:8: code-name: bluebird",
        f"{SDIST}: docs/plan.txt:1:13: code-name: bluebird",
        f"{SDIST}: src/manypens/static/index.html:1:8: code-name: bluebird",
    ]
    assert run(repo, "--no-tree", "--rules", rules, directory) == 1
    out = capsys.readouterr().out
    assert "check_package: rule sets of the hygiene check: built-in, example\n" in out
    assert [line for line in out.splitlines() if "code-name" in line] == expected
    monkeypatch.setenv(check_clean.RULES_ENV, str(rules))
    assert run(repo, "--no-tree", directory) == 1
    assert [
        line for line in capsys.readouterr().out.splitlines() if "code-name" in line
    ] == expected


def test_the_allow_list_applies_to_the_files_of_the_wheel_under_their_paths_in_the_repository(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An exception for packages/app/src/manypens/texts.py covers manypens/texts.py of the wheel
    of manypens-app, and no other file."""
    allow = tmp_path / "allow.toml"
    allow.write_text(
        f'[[allow]]\npath = "{APP}/src/manypens/texts.py"\nreason = "The German texts."\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(check_clean, "DEFAULT_ALLOW_FILE", allow)
    text = f"TEXT = {GERMAN!r}\n"
    wheel = wheel_files() | {"manypens/texts.py": text}
    assert run(repo, "--no-tree", write_wheel(tmp_path, wheel)) == 0
    capsys.readouterr()
    wheel = wheel_files() | {"manypens/texts.py": text, "manypens/other.py": text}
    assert run(repo, "--no-tree", write_wheel(tmp_path, wheel)) == 1
    assert all(f"{WHEEL}: manypens/other.py:1:" in line for line in findings(capsys))


# --- The version ---------------------------------------------------------------------------------


def test_a_version_in_the_metadata_that_is_not_the_one_of_the_file_name_is_found(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sdist = write_sdist(tmp_path, sdist_files() | {"PKG-INFO": metadata("1.2.4")})
    wheel = write_wheel(tmp_path, wheel_files() | {f"{INFO}/METADATA": metadata("1.2.4")})
    assert run(repo, sdist, wheel) == 1
    assert findings(capsys) == [
        f"{SDIST}: PKG-INFO: Version: 1.2.4, but the file name says {VERSION}",
        f"{WHEEL}: {INFO}/METADATA: Version: 1.2.4, but the file name says {VERSION}",
    ]


def test_another_metadata_version_another_name_and_another_version_than_pyproject_are_found(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sdist = write_sdist(tmp_path, sdist_files(metadata_version="2.5"))
    assert run(repo, sdist) == 1
    (found,) = findings(capsys)
    assert found.startswith(f"{SDIST}: PKG-INFO: Metadata-Version: 2.5, expected 2.4 ")

    assert run(repo, write_sdist(tmp_path, sdist_files(name="manypens-next"))) == 1
    assert findings(capsys) == [f"{SDIST}: PKG-INFO: Name: manypens-next, expected manypens-app"]

    newer = write_sdist(tmp_path / "newer", sdist_files("1.2.4"), "manypens_app-1.2.4.tar.gz")
    assert run(repo, newer) == 1
    assert findings(capsys) == [
        "manypens_app-1.2.4.tar.gz: version 1.2.4, but pyproject.toml says 1.2.3"
    ]


def test_packages_of_different_versions_are_found(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_wheel(tmp_path / "dist", wheel_files())
    write_sdist(tmp_path / "dist", sdist_files("1.2.4"), "manypens_app-1.2.4.tar.gz")
    assert run(repo, "--no-tree", tmp_path / "dist") == 1
    assert findings(capsys) == [
        "the packages: have different versions "
        f"({WHEEL}: {VERSION}, manypens_app-1.2.4.tar.gz: 1.2.4)"
    ]


def test_a_package_without_metadata_is_found(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = sdist_files()
    del files["PKG-INFO"]
    assert run(repo, "--no-tree", write_sdist(tmp_path, files)) == 1
    assert findings(capsys)[0].startswith(f"{SDIST}: has no metadata")


# --- A build version (scripts/build_version.py --write) ------------------------------------------

BUILD_VERSION = "1.2.4.dev3+pr5.g0123456789ab"
BUILT_PYPROJECT = PYPROJECT.replace(f'version = "{VERSION}"', f'version = "{BUILD_VERSION}"', 1)
BUILD_TOP = f"manypens_app-{BUILD_VERSION}"


def build_version_dist(tmp_path: Path, pyproject: str = BUILT_PYPROJECT) -> Path:
    """The packages of manypens-app of the commit, built with the version line of its
    pyproject.toml set to BUILD_VERSION."""
    directory = tmp_path / "dist"
    write_wheel(directory, wheel_files(BUILD_VERSION), f"{BUILD_TOP}-py3-none-any.whl")
    sdist = sdist_files(BUILD_VERSION) | {"pyproject.toml": pyproject}
    write_sdist(directory, sdist, f"{BUILD_TOP}.tar.gz")
    return directory


def test_with_the_build_version_its_one_line_in_pyproject_is_accepted(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert BUILT_PYPROJECT != PYPROJECT
    dist = build_version_dist(tmp_path)
    assert run(repo, "--require-tree", "--build-version", BUILD_VERSION, dist) == 0
    out = capsys.readouterr().out
    assert f"pyproject.toml of the packages set to {BUILD_VERSION} (--build-version)" in out
    assert out.endswith("check_package: 2 package(s) clean\n")


def test_without_the_build_version_the_changed_pyproject_and_the_version_are_found(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sdist = f"{BUILD_TOP}.tar.gz"
    assert run(repo, "--require-tree", build_version_dist(tmp_path)) == 1
    found = findings(capsys)
    assert f"{sdist}: pyproject.toml: differs from {APP}/pyproject.toml of the commit " in (
        "\n".join(found)
    )
    assert f"{sdist}: version {BUILD_VERSION}, but pyproject.toml says {VERSION}" in found


@pytest.mark.parametrize(
    ("change", "old", "new"),
    [
        ("another line too", 'license-files = ["LICENSE"]', 'license-files = ["LICENSE.txt"]'),
        ("a line more", "[project]\n", '[project]\nreadme = "ABOUT.md"\n'),
        (
            "the version line twice",
            "\n[tool.hatch.build.targets.sdist]",
            f'\nversion = "{BUILD_VERSION}"\n[tool.hatch.build.targets.sdist]',
        ),
        ("another version", BUILD_VERSION, "1.2.4.dev4+pr5.g0123456789ab"),
        ("another spelling", f'version = "{BUILD_VERSION}"', f"version = '{BUILD_VERSION}'"),
        ("a line end more", f'version = "{BUILD_VERSION}"\n', f'version = "{BUILD_VERSION}"\r\n'),
    ],
)
def test_any_other_change_of_pyproject_with_the_build_version_is_found(
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    change: str,
    old: str,
    new: str,
) -> None:
    assert BUILT_PYPROJECT.count(old) == 1, change
    dist = build_version_dist(tmp_path, BUILT_PYPROJECT.replace(old, new))
    assert run(repo, "--require-tree", "--build-version", BUILD_VERSION, dist) == 1, change
    assert [line.split(": ", 2)[1] for line in findings(capsys)] == ["pyproject.toml"], change


def test_packages_of_another_version_than_the_build_version_are_found(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = "1.2.4.dev4+pr5.g0123456789ab"
    dist = build_version_dist(tmp_path)
    assert run(repo, "--require-tree", "--build-version", other, dist) == 1
    found = findings(capsys)
    for name in (f"{BUILD_TOP}.tar.gz", f"{BUILD_TOP}-py3-none-any.whl"):
        assert f"{name}: version {BUILD_VERSION}, but the build version is {other}" in found
    # Packages of the version of pyproject.toml, from the commit as it is
    write_wheel(tmp_path / "plain", wheel_files())
    write_sdist(tmp_path / "plain", sdist_files())
    assert run(repo, "--require-tree", "--build-version", BUILD_VERSION, tmp_path / "plain") == 1
    found = findings(capsys)
    assert f"{SDIST}: version {VERSION}, but the build version is {BUILD_VERSION}" in found
    assert any(line.startswith(f"{SDIST}: pyproject.toml: differs from ") for line in found)


def test_the_build_version_needs_the_comparison_and_a_version_line_in_the_commit(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dist = build_version_dist(tmp_path)
    assert run(repo, "--no-tree", "--build-version", BUILD_VERSION, dist) == 2
    assert "--build-version needs the comparison with the commit" in capsys.readouterr().err
    pyproject = repo / APP / "pyproject.toml"
    pyproject.write_text(PYPROJECT.replace("version", "version-of"), "utf-8")
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Ada", "-c", "user.email=ada@example.com",
         "commit", "--quiet", "-am", "chore: no version line"],
        check=True, capture_output=True,
    )  # fmt: skip
    pyproject.write_text(PYPROJECT, "utf-8")
    assert run(repo, "--require-tree", "--build-version", BUILD_VERSION, dist) == 2
    assert f"--build-version: {APP}/pyproject.toml of the commit: " in capsys.readouterr().err


# The check of the files of a GitHub release before they are uploaded, as a maintainer runs it in a
# clean checkout of the tag (the development guide, "A release"; tests/test_docs_match_code.py
# holds the guide to it): $version is the version of the tag, ${files[@]} the files of the release
RELEASE_CHECK = (
    'uv run python scripts/check_package.py --require-tree --build-version "$version" "${files[@]}"'
)


def tag_and_build(repo: Path, tmp_path: Path, project: str, tag: str) -> tuple[str, Path, Path]:
    """The packages of manypens-app of a tag as the workflow builds them: the pyproject.toml of the
    packages of the commit say `project`, scripts/build_version.py --write puts the version of the
    tag into the work tree, and the packages hold that work tree. Afterwards the work tree is the
    clean checkout of the tag again. The version of the tag, and the wheel and the source
    distribution."""
    git = ["git", "-C", str(repo), "-c", "user.name=Ada", "-c", "user.email=ada@example.com"]
    if project != VERSION:
        for path in (f"{APP}/pyproject.toml", "packages/suite/pyproject.toml"):
            (repo / path).write_text(TRACKED[path].replace(VERSION, project), "utf-8")
        subprocess.run([*git, "commit", "-qam", "version"], check=True, capture_output=True)
    subprocess.run([*git, "tag", tag], check=True, capture_output=True)
    assert build_version.main(["--root", str(repo), "--write", "tag", tag]) == 0
    version = tag.removeprefix("v")
    built = (repo / APP / "pyproject.toml").read_text(encoding="utf-8")
    directory = tmp_path / "release"
    top = f"manypens_app-{version}"
    wheel = write_wheel(directory, wheel_files(version), f"{top}-py3-none-any.whl")
    sdist_content = sdist_files(version) | {"pyproject.toml": built}
    sdist = write_sdist(directory, sdist_content, f"{top}.tar.gz")
    subprocess.run([*git, "checkout", "--quiet", "packages"], check=True, capture_output=True)
    return version, wheel, sdist


def release_check(version: str, *files: Path) -> list[str]:
    """The arguments of check_package.py in RELEASE_CHECK."""
    words = shlex.split(RELEASE_CHECK)
    assert words[:4] == ["uv", "run", "python", "scripts/check_package.py"]
    arguments = []
    for word in words[4:]:
        if word == "${files[@]}":
            arguments += [str(file) for file in files]
        else:
            arguments.append(version if word == "$version" else word)
    return arguments


@pytest.mark.parametrize(
    ("project", "tag"),
    [("1.2.3", "v1.2.3rc1"), ("1.2.3rc1", "v1.2.3rc1"), ("1.2.3", "v1.2.3")],
)
def test_the_files_of_a_release_and_of_a_release_candidate_pass_the_check_before_the_upload(
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    project: str,
    tag: str,
) -> None:
    version, wheel, sdist = tag_and_build(repo, tmp_path, project, tag)
    assert run(repo, *release_check(version, wheel, sdist)) == 0
    assert capsys.readouterr().out.endswith("check_package: 2 package(s) clean\n")


def test_without_the_build_version_the_files_of_a_candidate_of_the_release_have_findings(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """At the tag vX.Y.ZrcN, the pyproject.toml of the commit say X.Y.Z; the workflow built the
    candidate with X.Y.ZrcN in it. Without the option the check reports that line and the
    version; where the tag is the version of pyproject.toml, the option changes nothing."""
    version, wheel, sdist = tag_and_build(repo, tmp_path, VERSION, "v1.2.3rc1")
    arguments = release_check(version, wheel, sdist)
    assert arguments[1:3] == ["--build-version", version]
    assert run(repo, *arguments[:1], *arguments[3:]) == 1
    found = findings(capsys)
    assert f"{sdist.name}: version {version}, but pyproject.toml says {VERSION}" in found
    assert any(line.startswith(f"{sdist.name}: pyproject.toml: differs from ") for line in found)


# --- Wrong usage ---------------------------------------------------------------------------------


def test_what_cannot_be_checked_is_exit_code_2(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cases: dict[str, Path] = {}
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / WHEEL).write_bytes(b"not an archive")
    cases["not a readable wheel"] = broken / WHEEL
    (broken / SDIST).write_bytes(b"not an archive")
    cases["not a readable source distribution"] = broken / SDIST
    cut = write_sdist(tmp_path / "cut", sdist_files())
    cut.write_bytes(cut.read_bytes()[:200])
    cases["not a readable source distribution: "] = cut
    damaged = write_wheel(tmp_path / "damaged", wheel_files())
    content = bytearray(damaged.read_bytes())
    at = content.index(b"The package.")
    content[at : at + 3] = b"XXX"
    damaged.write_bytes(bytes(content))
    cases["the archive is damaged at manypens/__init__.py"] = damaged
    empty = tmp_path / "empty"
    empty.mkdir()
    cases["no wheel (.whl) and no source distribution (.tar.gz)"] = empty
    cases["no such file or directory"] = tmp_path / "missing"
    other = tmp_path / "notes.txt"
    other.write_text("x", encoding="utf-8")
    cases["neither a wheel (.whl) nor a source distribution (.tar.gz)"] = other
    for message, path in cases.items():
        assert run(repo, path) == 2, message
        captured = capsys.readouterr()
        assert message in captured.err, message
        assert "clean" not in captured.out
    with zipfile.ZipFile(tmp_path / WHEEL, "w"):
        pass
    assert run(repo, tmp_path / WHEEL) == 2
    assert "the archive holds no file" in capsys.readouterr().err
    with pytest.raises(SystemExit) as stopped:
        check_package.main([])
    assert stopped.value.code == 2


def test_the_same_package_twice_and_a_broken_build_configuration_are_wrong_usage(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sdist = write_sdist(tmp_path / "dist", sdist_files())
    assert run(repo, tmp_path / "dist", sdist) == 2
    assert "a package is named twice" in capsys.readouterr().err
    assert run(tmp_path, sdist) == 2
    assert "no package of ManyPens (packages/*/pyproject.toml)" in capsys.readouterr().err
    broken = configuration_only(tmp_path / "broken")
    (broken / APP / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    assert run(broken, sdist) == 2
    assert "the build configuration cannot be read" in capsys.readouterr().err
    rules = tmp_path / "no-rules"
    rules.mkdir()
    assert run(repo, "--rules", rules, sdist) == 2
    assert "check_package: error: hygiene check: " in capsys.readouterr().err


# --- This repository -----------------------------------------------------------------------------


def test_the_script_reads_the_build_configuration_of_this_repository() -> None:
    configs = check_package.Config.read_all(ROOT)
    assert sorted(configs) == ["manypens", "manypens-core", "manypens-draw", "manypens-projects"]
    core, draw, suite = configs["manypens-core"], configs["manypens-draw"], configs["manypens"]
    projects = configs["manypens-projects"]
    assert (core.directory, draw.directory, projects.directory, suite.directory) == (
        "packages/core",
        "packages/draw",
        "packages/projects",
        "packages/suite",
    )
    assert core.packages == ("packages/core/src/manypens",)
    assert draw.packages == ("packages/draw/src/manypens",)
    assert projects.packages == ("packages/projects/src/manypens",)
    assert suite.packages == ()
    # The built web interface: the parts the build hook of each package adds
    parts = {part.directory: part for part in check_package.PARTS}
    assert set(parts) == {*core.built, *draw.built, *projects.built}
    for config in (core, draw, projects):
        pyproject = tomllib.loads((ROOT / config.directory / "pyproject.toml").read_text("utf-8"))
        hook = pyproject["tool"]["hatch"]["build"]["hooks"]["custom"]
        assert {f"{config.directory}/{BUILD.PACKAGE}/{part}" for part in hook["built"]} == set(
            config.built
        )
        for part, marker in hook["built"].items():
            assert marker in parts[f"{config.directory}/{BUILD.PACKAGE}/{part}"].entries
        assert {part.package for part in config.parts} == {config.name}
    assert (core.entry_points, draw.entry_points, projects.entry_points, suite.entry_points) == (
        True,
        True,
        True,
        True,
    )
    for config in (core, draw, projects):
        assert config.license_files == ("LICENSE", "THIRD_PARTY_NOTICES.md", "TRADEMARKS.md")
    assert suite.license_files == ("LICENSE",)
    assert suite.readme == "README.md"
    # in the directory of the package
    assert (core.readme, draw.readme, projects.readme) == (None, None, None)
    assert core.in_wheel("packages/core/src/manypens/cli.py") == "manypens/cli.py"
    assert core.in_wheel("packages/core/src/manypens/static/index.html") is None
    assert core.in_wheel("packages/draw/src/manypens/draw/tool.py") is None
    assert draw.in_wheel("packages/draw/src/manypens/draw/tool.py") == "manypens/draw/tool.py"
    assert draw.in_wheel("assets/fonts/OFL.txt") == "manypens/draw/fonts/OFL.txt"
    assert draw.in_wheel("tests/conftest.py") is None
    assert draw.in_source_distribution("assets/fonts/OFL.txt") == "src/manypens/draw/fonts/OFL.txt"
    assert draw.in_source_distribution("packages/draw/LICENSE") == "LICENSE"
    assert draw.in_source_distribution(".gitignore") == ".gitignore"
    assert draw.in_source_distribution("README.md") is None
    assert suite.in_source_distribution("README.md") == "README.md"
    info = "manypens_draw-0.1.0.dist-info"
    for path in (
        "packages/draw/src/manypens/draw/tool.py",
        "assets/fonts/OFL.txt",
        "schema/manypens-board-v1.json",
    ):
        target = draw.in_wheel(path)
        assert target is not None
        assert draw.in_repository(target, "wheel", info) == path
        sdist_member = draw.in_source_distribution(path)
        assert sdist_member is not None
        assert draw.in_repository(sdist_member, "sdist", info) == path
    assert draw.in_repository(f"{info}/licenses/LICENSE", "wheel", info) == "packages/draw/LICENSE"
    assert draw.in_repository(f"{info}/METADATA", "wheel", info) == f"{info}/METADATA"
    assert draw.in_repository("elsewhere/file.py", "wheel", info) is None
    assert suite.in_repository("README.md", "sdist", info) == "README.md"


def test_the_parts_of_the_built_interface_are_those_of_the_vite_configurations() -> None:
    """What the script takes for generated is what the build writes: the names of the bundle of a
    tool, no public directory for a tool, the public directory of the shell with the kinds of
    files it holds today, and the manifest that every build of a part writes, in the place where
    the script reads it."""
    web = ROOT / "web"
    tools = (web / "vite.tools.mjs").read_text(encoding="utf-8")
    assert "    publicDir: false,\n" in tools
    assert "entryFileNames: `${options.name}.js`" in tools
    assert 'chunkFileNames: "chunks/[name]-[hash].js"' in tools
    assert '`${options.name}.css` : "assets/[name]-[hash][extname]"' in tools
    shell = (web / "vite.config.mjs").read_text(encoding="utf-8")
    for setting in ("publicDir", "assetsDir", "manifest", "assetFileNames", "chunkFileNames"):
        assert setting not in shell, setting
    build = (web / "scripts" / "build.mjs").read_text(encoding="utf-8")
    assert 'core: { config: "vite.config.mjs", place: "static" },' in build
    assert 'draw: { config: "vite.draw.config.mjs", place: join("draw", "static") },' in build
    assert (
        'projects: { config: "vite.projects.config.mjs", place: join("projects", "static") },'
        in build
    )
    assert 'join(web, "..", "packages", name, "src", "manypens")' in build
    # Every part writes its manifest (Vite's default place, .vite/manifest.json in the output
    # directory), and the build runs with web/ as its root, the base of the sources it names
    assert (
        "build: { outDir: join(target, place), emptyOutDir: true, sourcemap, manifest: true }"
        in build
    )
    assert "manifest" not in tools
    assert check_package.MANIFEST == ".vite/manifest.json"
    assert check_package.VITE_ROOT == "web"
    assert (web / "index.html").is_file()
    assert "root:" not in shell
    assert 'root: fileURLToPath(new URL(".", import.meta.url)),' in tools  # web/
    assert "configFile: join(web, config),\n    root: web,\n" in build
    by_directory = {part.directory: part for part in check_package.PARTS}
    shell, tool = "packages/core/src/manypens/static", "packages/draw/src/manypens/draw/static"
    projects = "packages/projects/src/manypens/projects/static"
    assert set(by_directory) == {shell, tool, projects}
    assert (by_directory[shell].package, by_directory[tool].package) == (
        "manypens-core",
        "manypens-draw",
    )
    assert by_directory[shell].public == "web/public"
    assert by_directory[shell].entries == ("index.html",)
    assert by_directory[tool].public is None
    assert by_directory[tool].entries == ("draw.js", "draw.css")
    assert by_directory[projects].package == "manypens-projects"
    assert by_directory[projects].entries == ("projects.js", "projects.css", "start-prompt.json")
    # The texts of the start prompt are written by the build, in every language of the interface
    assert by_directory[projects].texts == ("start-prompt.json",)
    public = [path for path in (web / "public").rglob("*") if path.is_file()]
    assert len(public) >= 10
    for path in public:
        assert path.name.endswith(check_package.PUBLIC_SUFFIXES), path.name
    for name in (
        "assets/index-T1NS-wMP.js",
        "assets/Kalam-Regular-CTj8dsEg.ttf",
        "chunks/a-b_c-12345678.js",
    ):
        assert check_package.HASHED.fullmatch(name), name
    for name in (
        "assets/notes.txt",
        "index-T1NS-wMP.js",
        "assets/deep/a-12345678.js",
        "assets/a.js",
    ):
        assert not check_package.HASHED.fullmatch(name), name


def test_the_expected_metadata_version_is_the_one_the_other_checks_expect() -> None:
    workflow = (ROOT / ".github" / "workflows" / "packages.yml").read_text(encoding="utf-8")
    assert f'"Metadata-Version: {check_package.METADATA_VERSION}"' in workflow
    package_tests = (ROOT / "tests" / "unit" / "test_package.py").read_text(encoding="utf-8")
    assert f'METADATA_VERSION = "{check_package.METADATA_VERSION}"\n' in package_tests


def test_the_installation_test_checks_the_wheels_it_installs() -> None:
    """Before the virtual environment is made, exactly the wheels it installs; without the
    comparison with the commit, because the installation test also runs on a work tree with
    changes."""
    script = (ROOT / "scripts" / "install_test.py").read_text(encoding="utf-8")
    call = '[sys.executable, ROOT / "scripts" / "check_package.py", "--no-tree", *wheels]'
    assert script.count(call) == 1
    body = script[script.index("def install_test(") :]
    check = body.index("        check_wheel_content(wheels)\n")
    found = body.index("wheels = find_wheels(wheels_dir.resolve(), packages, version)")
    assert body.index("wheels_dir = build_wheels(") < found < check
    assert check < body.index('run([base, "-m", "venv", venv]')
    assert body.count('[python, "-m", "pip", "install", *wheels]') == 1
    section = (ROOT / "scripts" / "test.sh").read_text(encoding="utf-8")
    assert "scripts/install_test.py --python" in section
