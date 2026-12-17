"""The description of each package on the package index: its README with absolute links.

The suite manypens has README.md of the repository as its description, manypens-core, manypens-draw,
and manypens-projects their own (packages/<name>/README.md). The README files keep relative links
and images for the repository. The package index shows the same text without the repository around
it, so the build (hatch_build.py of each package, PackageDescriptionHook) makes every relative link
absolute. Checked here, without building a package: what `absolute_links` does to links of every
form, and that nothing relative is left of the README files of this repository, that every address
into the repository names a file that exists, and that the result is what a package index accepts
(Markdown as UTF-8 text with a content type it knows). tests/unit/test_package.py checks the same in
the metadata of the built wheels and source distributions.

The addresses name the tag of the version, not the main branch: the description of a version leads
to the files of that version. Nothing here asks the network for the tag; that every address names a
file is checked in the working tree, which is what the tag will hold.
"""

from __future__ import annotations

import importlib.util
import re
import sys
import tomllib
import types
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
TAG = "v0.4.0"  # the tag of the version of the packages (packages/*/pyproject.toml)
PAGES = f"https://github.com/manypens-hq/manypens/blob/{TAG}/"
RAW_FILES = f"https://raw.githubusercontent.com/manypens-hq/manypens/{TAG}/"
# The addresses of the project in the metadata (Project-URL) follow the main branch
MAIN = "https://github.com/manypens-hq/manypens/blob/main/"
# The content types that the package index renders (PyPA core metadata, Description-Content-Type)
CONTENT_TYPES = {"text/markdown", "text/x-rst", "text/plain"}
# Every package with its description: (directory in the repository, README in the repository)
DESCRIPTIONS = {
    "manypens": ("packages/suite", "README.md"),
    "manypens-core": ("packages/core", "packages/core/README.md"),
    "manypens-draw": ("packages/draw", "packages/draw/README.md"),
    "manypens-projects": ("packages/projects", "packages/projects/README.md"),
}


def build_script() -> Any:
    """hatch_build.py (of the suite; every package has the same) as a module. The build runs it
    with hatchling, which the development environment does not have; here the two base classes of
    its hooks are stood in for, and a hook is made with nothing but the directory of a package and
    the configuration of its hook (those of the suite by default)."""
    names = (
        "hatchling",
        "hatchling.builders",
        "hatchling.builders.hooks",
        "hatchling.builders.hooks.plugin",
        "hatchling.builders.hooks.plugin.interface",
        "hatchling.metadata",
        "hatchling.metadata.plugin",
        "hatchling.metadata.plugin.interface",
    )

    class Hook:
        def __init__(self, root: str | None = None, config: dict[str, Any] | None = None) -> None:
            location, readme = DESCRIPTIONS["manypens"]
            self.root = str(ROOT / location) if root is None else root
            self.config = {"location": location, "readme": readme} if config is None else config

    before = {name: sys.modules.get(name) for name in names}
    for name in names:
        sys.modules[name] = types.ModuleType(name)
    sys.modules[names[4]].BuildHookInterface = Hook  # type: ignore[attr-defined]
    sys.modules[names[7]].MetadataHookInterface = Hook  # type: ignore[attr-defined]
    try:
        hook = ROOT / "packages" / "suite" / "hatch_build.py"
        spec = importlib.util.spec_from_file_location("hatch_build", hook)
        assert spec is not None
        assert spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        for name, module_before in before.items():
            if module_before is None:
                del sys.modules[name]
            else:
                sys.modules[name] = module_before


BUILD = build_script()

# Every address in a Markdown text, found in another way than hatch_build.py finds them: the
# targets of links and images, of link definitions, and of the attributes src, href, srcset (its
# first address), and poster, in upper and lower case
TARGETS = re.compile(
    r"\]\(\s*<?([^)\s>]+)"
    r"|^ {0,3}\[[^\]]+\]:\s*<?(\S+?)>?\s"
    r"|\b(?:src|href|srcset|poster)\s*=\s*[\"']?([^\"'\s>,]+)",
    re.MULTILINE | re.IGNORECASE,
)
FENCED = re.compile(r"^(`{3,}|~{3,}).*?^\1[^\n]*$", re.MULTILINE | re.DOTALL)
SPAN = re.compile(r"`[^`\n]+`")


def targets(text: str) -> list[str]:
    """The addresses of all links and images of a Markdown text, outside code."""
    prose = SPAN.sub("", FENCED.sub("", text))
    return [next(t for t in found if t) for found in TARGETS.findall(prose)]


def relative(target: str) -> bool:
    return not re.match(r"(https?|mailto):", target)


def description_problems(content_type: str | None, text: str) -> list[str]:
    """What a package index would refuse or show wrongly: the checks of `twine check` that need no
    renderer (a content type it renders, a description that is there) and the links that work in
    the repository only."""
    problems = []
    kind = (content_type or "").split(";")[0].strip()
    if kind not in CONTENT_TYPES:
        problems.append(f"content type {content_type!r}")
    if kind == "text/markdown":
        parameters = dict(
            p.strip().split("=", 1) for p in (content_type or "").split(";")[1:] if "=" in p
        )
        if parameters.get("variant", "GFM") not in ("GFM", "CommonMark"):
            problems.append(f"Markdown variant {parameters['variant']!r}")
        if parameters.get("charset", "UTF-8").upper() != "UTF-8":
            problems.append(f"charset {parameters['charset']!r}")
    if not text.strip():
        problems.append("no description")
    if not text.lstrip().startswith("# "):
        problems.append("the description does not start with its title")
    problems += [f"relative link {t}" for t in targets(text) if relative(t)]
    return problems


def file_of(target: str) -> Path | None:
    """The file of the working tree that an address into the repository names."""
    for base in (PAGES, RAW_FILES, MAIN):
        if target.startswith(base):
            return ROOT / target.removeprefix(base).split("#")[0]
    return None


@pytest.mark.parametrize(
    ("markdown", "expected"),
    [
        ("[Docs](docs/index.md)", f"[Docs]({PAGES}docs/index.md)"),
        (
            "[a](docs/a.md#part) and [b](./LICENSE)",
            f"[a]({PAGES}docs/a.md#part) and [b]({PAGES}LICENSE)",
        ),
        ("[top](#quick-start)", f"[top]({PAGES}README.md#quick-start)"),
        ('[a](docs/a.md "Title")', f'[a]({PAGES}docs/a.md "Title")'),
        ("![A board](docs/images/b.png)", f"![A board]({RAW_FILES}docs/images/b.png)"),
        (
            "[![A board](docs/images/b.png)](docs/draw.md)",
            f"[![A board]({RAW_FILES}docs/images/b.png)]({PAGES}docs/draw.md)",
        ),
        (
            '<img src="docs/b.png" alt="b"> <a href="docs/a.md">a</a>',
            f'<img src="{RAW_FILES}docs/b.png" alt="b"> <a href="{PAGES}docs/a.md">a</a>',
        ),
        ("[x]: docs/a.md\n", f"[x]: {PAGES}docs/a.md\n"),
        (
            "<IMG SRC=\"docs/b.png\"> <A Href='docs/a.md'>a</A>",
            f"<IMG SRC=\"{RAW_FILES}docs/b.png\"> <A Href='{PAGES}docs/a.md'>a</A>",
        ),
        # The target on the next line, in angle brackets with spaces, a path through ../ that stays
        # in the repository
        ("[Docs](\n  docs/index.md)", f"[Docs](\n  {PAGES}docs/index.md)"),
        ('[a](\ndocs/a.md "Title")', f'[a](\n{PAGES}docs/a.md "Title")'),
        ("[a](<docs/a file.md>)", f"[a](<{PAGES}docs/a%20file.md>)"),
        ("![b](<docs/my image.png>)", f"![b](<{RAW_FILES}docs/my%20image.png>)"),
        ("[x]: <docs/a b.md>\n", f"[x]: <{PAGES}docs/a%20b.md>\n"),
        ("[x]:\n  docs/a.md\n", f"[x]:\n  {PAGES}docs/a.md\n"),
        ("[a](docs/../LICENSE)", f"[a]({PAGES}LICENSE)"),
        ('[x]:\n  docs/a.md "Title"\n', f'[x]:\n  {PAGES}docs/a.md "Title"\n'),
        # A colon at the end of a line is no definition with its target on the next line when a
        # heading, another definition, or more text follows there
        ("[x]:\n# Title\n", None),
        ("[x]:\n[y]: docs/a.md\n", f"[x]:\n[y]: {PAGES}docs/a.md\n"),
        ("[note]:\nsome words follow\n", None),
        ('[x]:\n  docs/a.md "Title" and more\n', None),
        ('[note]:\nsee "quoted" words\n', None),
        ("[x]:\n  docs/a.md (Title)\n", f"[x]:\n  {PAGES}docs/a.md (Title)\n"),
        ("[x]:\n#part\n", f"[x]:\n{PAGES}README.md#part\n"),
        ('[x]:\n  docs/a.md "a \\" b"\n', f'[x]:\n  {PAGES}docs/a.md "a \\" b"\n'),
        # Attributes without quotes, with white space around =
        ("<a href=docs/a.md>a</a>", f"<a href={PAGES}docs/a.md>a</a>"),
        ("<IMG SRC=docs/b.png ALT=b>", f"<IMG SRC={RAW_FILES}docs/b.png ALT=b>"),
        ('<img src = "docs/b.png">', f'<img src = "{RAW_FILES}docs/b.png">'),
        ("<a href='docs/a.md#part'>a</a>", f"<a href='{PAGES}docs/a.md#part'>a</a>"),
        ('<a href="">nothing</a>', None),
        # srcset and poster with absolute addresses only
        ('<img srcset="https://example.org/a.png 1x, https://example.org/b.png 2x">', None),
        ("<video poster='https://example.org/p.png'></video>", None),
        # Absolute already
        ("[a](https://example.org/a.md) <http://127.0.0.1:8100>", None),
        ("[mail](mailto:someone@example.org) [b](//example.org/b)", None),
        # Not Markdown: code
        ("```bash\necho '[a](docs/a.md)'\n```\n", None),
        ("Write `[a](docs/a.md)` for a link.", None),
        ("~~~\n![a](a.png)\n~~~", None),
        ('```html\n<img srcset="a.png 2x">\n```\n', None),
        ('Write `<video poster="p.png">`.', None),
    ],
)
def test_relative_links_become_absolute_and_nothing_else_changes(markdown, expected):
    assert BUILD.absolute_links(markdown) == (markdown if expected is None else expected)


def suite_in(top: Path) -> Path:
    """The directory of the suite in a repository at `top`, made if it is missing."""
    directory = top / DESCRIPTIONS["manypens"][0]
    directory.mkdir(parents=True, exist_ok=True)
    return directory


@pytest.mark.parametrize(
    "markdown",
    [
        '<img srcset="docs/b.png 2x">',
        "<img src=\"https://example.org/a.png\" SRCSET='docs/b.png'>",
        '<img srcset="https://example.org/a.png 1x, docs/b.png 2x">',
        "<source srcset=docs/b.png>",
        '<video poster="docs/p.png"></video>',
        '<VIDEO POSTER = "docs/p.png"></VIDEO>',
        '<img srcset="">',
    ],
)
def test_a_relative_srcset_or_poster_stops_the_build(markdown, tmp_path):
    with pytest.raises(ValueError, match="srcset and poster: give absolute addresses"):
        BUILD.absolute_links(f"# Title\n\n{markdown}\n")
    # The hook refuses such a README, so that no package is built with it
    (tmp_path / "README.md").write_text(f"# Title\n\n{markdown}\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"^README\.md: "):
        BUILD.PackageDescriptionHook(str(suite_in(tmp_path))).update({})


@pytest.mark.parametrize(
    "markdown",
    [
        "[a](../other/README.md)",
        "[a](..)",
        "[a](\n../a.md)",
        "![a](<../my image.png>)",
        "[x]: ../a.md\n",
        '<a href="../a.md">a</a>',
        "<img src=../b.png>",
        "[a](docs/../../a.md)",
    ],
)
def test_a_link_that_leaves_the_repository_stops_the_build(markdown, tmp_path):
    with pytest.raises(ValueError, match="leaves the repository"):
        BUILD.absolute_links(f"# Title\n\n{markdown}\n")
    (tmp_path / "README.md").write_text(f"# Title\n\n{markdown}\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"^README\.md: "):
        BUILD.PackageDescriptionHook(str(suite_in(tmp_path))).update({})


def test_text_around_the_links_stays_as_it_is():
    text = (
        "# Title\n\nSome *text* with [a link](docs/a.md), `code`, and\n\n"
        "```\n[b](b.md)\n```\n\nThe end.\n"
    )
    assert BUILD.absolute_links(text) == text.replace("(docs/a.md)", f"({PAGES}docs/a.md)")
    plain = "# Title\n\nNo link here, only [brackets] and (parentheses).\n"
    assert BUILD.absolute_links(plain) == plain


@pytest.mark.parametrize("package", DESCRIPTIONS)
def test_the_description_of_every_package_has_no_link_that_works_in_the_repository_only(package):
    location, name = DESCRIPTIONS[package]
    readme = (ROOT / name).read_text(encoding="utf-8")
    # The README has what the hook is for: relative links to pages (the README of the suite also a
    # relative image)
    in_repository = [t for t in targets(readme) if relative(t)]
    assert any(t.endswith(".md") for t in in_repository)
    assert description_problems("text/markdown", readme)

    metadata: dict[str, Any] = {}
    config = {"location": location, "readme": name}
    BUILD.PackageDescriptionHook(str(ROOT / location), config).update(metadata)
    described = metadata["readme"]
    assert set(described) == {"content-type", "text"}
    assert description_problems(described["content-type"], described["text"]) == []
    described["text"].encode("utf-8")

    # Every relative address became an address into the repository, in the same order, and each
    # names a file that exists; images are the files themselves, pages are shown by the repository
    after = targets(described["text"])
    assert len(after) == len(targets(readme))
    # What tests/unit/test_package.py asks of the description of the built packages, asked here of
    # the README, so that a change of a README alone shows it: the link to the documentation of
    # the installation, exactly this address
    assert f"{PAGES}docs/installation.md" in after, f"{name} links docs/installation.md"
    for before, now in zip(targets(readme), after, strict=True):
        if not relative(before):
            assert now == before
            continue
        file = file_of(now)
        assert file is not None, now
        assert file.is_file(), now
        # A relative link starts at the directory of the README; one to an anchor alone
        # ([text](#part)) leads into the README itself
        path = before.split("#")[0]
        expected = (
            ROOT / (path or name) if name == "README.md" or not path else ROOT / location / path
        )
        assert file == expected.resolve(), (before, now)
        image = file.suffix in (".png", ".svg", ".jpg")
        assert now.startswith(RAW_FILES if image else PAGES), now
    # No address follows the main branch, whose files change after the release
    assert not [t for t in after if re.search(r"/(?:blob|tree|raw)/main/|/manypens/main/", t)]
    if package == "manypens":
        # README.md of the repository: a relative image, and the link to the overview of the
        # documentation; apart from the addresses the text is the README, and an anchor alone
        # gets the name of the README
        assert any(t.startswith(RAW_FILES) and t.endswith(".png") for t in after), "no image"
        assert f"{PAGES}docs/index.md" in after, "README.md links docs/index.md, without an anchor"
        restored = described["text"].replace(f"{PAGES}README.md#", "#")
        restored = restored.replace(RAW_FILES, "").replace(PAGES, "")
        assert restored == readme


def test_a_relative_link_starts_at_the_directory_of_the_readme():
    readme = "packages/core/README.md"
    assert BUILD.absolute_links("[a](../../docs/a.md)", readme) == f"[a]({PAGES}docs/a.md)"
    assert BUILD.absolute_links("[a](LICENSE)", readme) == f"[a]({PAGES}packages/core/LICENSE)"
    assert BUILD.absolute_links("[a](/docs/a.md)", readme) == f"[a]({PAGES}docs/a.md)"
    assert BUILD.absolute_links("[a](#part)", readme) == f"[a]({PAGES}{readme}#part)"
    with pytest.raises(ValueError, match=r"^packages/core/README\.md: the link .* leaves"):
        BUILD.absolute_links("[a](../../../a.md)", readme)


# The name of the server in the MCP Registry. The registry accepts a package of the package index
# for a server only if the description of the package carries "mcp-name: " and that name, which may
# be in a comment, alone on its line or closed by white space.
MCP_NAME = "io.github.manypens-hq/manypens"
MCP_NAME_LINE = re.compile(r"^<!-- mcp-name: (\S+) -->$", re.MULTILINE)


def test_the_description_names_the_server_for_the_mcp_registry():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert MCP_NAME_LINE.findall(readme) == [MCP_NAME]
    assert len(re.findall(r"mcp-name:", readme, re.IGNORECASE)) == 1
    # The namespace is the organization of the repository on GitHub, the name that of the package
    with (ROOT / "packages" / "suite" / "pyproject.toml").open("rb") as f:
        package = tomllib.load(f)["project"]["name"]
    owner = BUILD.REPOSITORY.removeprefix("https://github.com/").split("/")[0]
    assert f"io.github.{owner}/{package}" == MCP_NAME
    # The line is in what the package index gets, unchanged
    metadata: dict[str, Any] = {}
    BUILD.PackageDescriptionHook().update(metadata)
    assert MCP_NAME_LINE.findall(metadata["readme"]["text"]) == [MCP_NAME]
    for wrong in (
        f"mcp-name: {MCP_NAME}.",
        f"<!-- mcp-name: {MCP_NAME}-->",
        f"<!-- mcp-name:{MCP_NAME} -->",
        f"Text <!-- mcp-name: {MCP_NAME} -->",
    ):
        assert MCP_NAME_LINE.findall(wrong) == [], wrong


def test_the_checks_of_the_description_find_what_is_wrong():
    assert description_problems("text/markdown", "# T\n\n[a](https://example.org)") == []
    assert description_problems("text/markdown; charset=UTF-8; variant=GFM", "# T\n") == []
    assert description_problems("text/markdown", "# T\n\n[a](docs/a.md)") == [
        "relative link docs/a.md"
    ]
    assert description_problems("text/markdown", "# T\n\n![a](a.png)") == ["relative link a.png"]
    assert description_problems("text/markdown", '# T\n\n<img src="a.png">') == [
        "relative link a.png"
    ]
    assert description_problems("text/markdown", "# T\n\n[a]: docs/a.md\n") == [
        "relative link docs/a.md"
    ]
    assert description_problems("text/markdown", "# T\n\n[a](#part)") == ["relative link #part"]
    assert description_problems("text/markdown", '# T\n\n<A HREF="docs/a.md">a</A>') == [
        "relative link docs/a.md"
    ]
    assert description_problems("text/markdown", '# T\n\n<img srcset="a.png 1x, b.png 2x">') == [
        "relative link a.png"
    ]
    assert description_problems("text/markdown", '# T\n\n<video poster="p.png">') == [
        "relative link p.png"
    ]
    assert description_problems(None, "# T\n") == ["content type None"]
    assert description_problems("text/html", "# T\n") == ["content type 'text/html'"]
    assert description_problems("text/markdown; variant=other", "# T\n") == [
        "Markdown variant 'other'"
    ]
    assert description_problems("text/markdown; charset=latin-1", "# T\n") == ["charset 'latin-1'"]
    assert "no description" in description_problems("text/markdown", " \n")
    assert description_problems("text/markdown", "Text first\n") == [
        "the description does not start with its title"
    ]


@pytest.mark.parametrize("package", DESCRIPTIONS)
def test_every_package_takes_its_description_from_the_hook_and_names_its_addresses(package):
    location, readme = DESCRIPTIONS[package]
    project = tomllib.loads((ROOT / location / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["project"]["name"] == package
    assert "readme" not in project["project"]
    assert project["project"]["dynamic"] == ["readme"]
    hooks = project["tool"]["hatch"]
    assert hooks["metadata"]["hooks"]["custom"] == {"location": location, "readme": readme}
    assert hooks["build"]["hooks"]["custom"]["location"] == location
    assert hooks["build"]["hooks"]["custom"]["readme"] == readme
    # One version of the build backend, and no further build dependency (what the backend wrote
    # is checked in tests/unit/test_package.py)
    assert project["build-system"]["requires"] == ["hatchling==1.31.0"]
    urls = project["project"]["urls"]
    assert urls == {
        "Repository": "https://github.com/manypens-hq/manypens",
        "Documentation": f"{MAIN}docs/index.md",
        "Changelog": f"{MAIN}CHANGELOG.md",
        "Issues": "https://github.com/manypens-hq/manypens/issues",
    }
    for name in ("Documentation", "Changelog"):
        file = file_of(urls[name])
        assert file is not None, urls[name]
        assert file.is_file(), urls[name]
    # The addresses of the description name the tag of the version that is built
    assert f"v{project['project']['version']}" == BUILD.TAG == TAG
    assert BUILD.PAGES == PAGES
    assert BUILD.RAW_FILES == RAW_FILES
    assert urls["Repository"] == BUILD.REPOSITORY


# --- What every package takes from the repository -------------------------------------------------


@pytest.mark.parametrize("package", DESCRIPTIONS)
def test_every_package_carries_copies_of_the_license_files_of_the_repository(package):
    """A package is built from its directory, so its license files have to be in it: LICENSE and
    TRADEMARKS.md are copies of the files at the top of the repository, byte for byte. A change of
    one of them is a change of every copy (also of a change of Markdown alone, which starts the
    checks of the documentation, these among them). THIRD_PARTY_NOTICES.md is written for each
    package (scripts/dependencies.py)."""
    location, _ = DESCRIPTIONS[package]
    project = tomllib.loads((ROOT / location / "pyproject.toml").read_text(encoding="utf-8"))
    files = project["project"]["license-files"]
    assert "LICENSE" in files
    for file in files:
        if file != "THIRD_PARTY_NOTICES.md":
            assert (ROOT / location / file).read_bytes() == (ROOT / file).read_bytes(), file


def test_every_package_has_the_same_build_hook():
    """hatch_build.py is in the directory of every package, because a package is built from there
    (and from its source distribution, which holds that directory); the copies are the same, and
    the pyproject.toml of each configures it."""
    hooks = sorted((ROOT / "packages").glob("*/hatch_build.py"))
    assert [hook.parent.name for hook in hooks] == sorted(
        path.parent.name for path in (ROOT / "packages").glob("*/pyproject.toml")
    )
    assert {location.removeprefix("packages/") for location, _ in DESCRIPTIONS.values()} == {
        hook.parent.name for hook in hooks
    }
    first = hooks[0].read_bytes()
    assert [hook.parent.name for hook in hooks if hook.read_bytes() != first] == []
