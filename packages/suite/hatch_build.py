"""Build hook of a package of ManyPens: its description, and the files it takes from the repository.

Every package of the repository (packages/<name>/) has this file as a copy, the same in each
(tests/unit/test_package.py); its pyproject.toml configures it. A package is built from its
directory: from a checkout, the hook takes what the package needs from the rest of the repository
(the description, the web interface, the files of the whiteboard); a source distribution holds all
of that, so that a wheel built from it needs neither the repository nor Node.js.

    [tool.hatch.metadata.hooks.custom]
    location = "packages/core"           # the directory of the package in the repository
    readme = "packages/core/README.md"   # the description: a file of the repository

    [tool.hatch.build.hooks.custom]
    location = "packages/core"
    readme = "packages/core/README.md"
    part = "core"                        # the part of the web interface (web/scripts/build.mjs)
    built = { "static" = "index.html" }  # where the built part goes in the package manypens, and
                                         # a file that every build of it has
    # files of the repository the package carries: path in the package manypens = path in the
    # repository
    copies = { "draw/fonts" = "assets/fonts" }

Build hook: the built web interface and the copies. The wheel carries them in the package manypens,
so that an installed ManyPens needs no Node.js and no checkout. Built from a checkout, the hook
builds the part of the web interface with npm (web/ at the top of the repository) into a temporary
directory; without Node.js and npm the build stops with a message. The source distribution carries
the built part and the copies in src/manypens, and the description as README.md if it is not in
the directory of the package; a wheel built from it uses them.

The development build of the interface (scripts/dev.sh, npm run build:test: the test build, with
the interfaces for the browser tests) also goes to src/manypens of each package, where the server
finds it in a checkout. It is ignored by git and never packed as it is: a checkout always builds
afresh in production mode, so neither an outdated build nor the test build can end up in a package.
An editable install (uv sync) takes nothing: it serves the files of the checkout.

Metadata hook: the description of the package. The README is the description of the package on the
package index, where its relative links and images lead nowhere. In the repository they stay
relative; the hook puts the text into the metadata with every relative link as an absolute one into
the repository (`absolute_links`): pages as REPOSITORY/blob/TAG/..., images as files from
RAW_FILES. TAG is the tag of the version that is built ("v" and the version of the pyproject.toml
next to this file), so that the description of a version leads to the files of that version,
whatever the main branch holds later. A relative link starts at the directory of the README in the
repository, one that starts with / at the top of the repository. A target may stand on the line
after `](` or after the colon of a link definition, or in angle brackets with spaces in it
(`[a](<docs/a file.md>)`, written with %20 then). The attributes src and href are found in upper
and lower case, quoted or not. The hook changes nothing else. It refuses a README in which a link
leaves the repository, and one in which the attributes srcset (a list of addresses) or poster,
which it does not rewrite, have a relative address: the build stops with a message.
tests/test_package_description.py checks the README files and what the hook makes of them.
"""

from __future__ import annotations

import posixpath
import re
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # Windows: builds of one checkout are not kept apart
    fcntl = None  # type: ignore[assignment]

from hatchling.builders.hooks.plugin.interface import BuildHookInterface
from hatchling.metadata.plugin.interface import MetadataHookInterface

PACKAGE = "src/manypens"  # where the built parts and the copies are in the source distribution
NO_NODE = (
    "Building ManyPens from a checkout needs Node.js and npm to build the web interface (web/), "
    "but {missing} not in PATH. Install Node.js (with npm) and build again, or build the wheel "
    "from the source distribution, which contains the built web interface."
)
NO_CHECKOUT = (
    "{what} is missing: a package of ManyPens is built in its directory of the repository "
    "(packages/<name>, with the rest of the repository around it) or from its source distribution."
)

# The description of the package
README = "README.md"  # its name in the source distribution, and the description of the repository
REPOSITORY = "https://github.com/manypens-hq/manypens"
# The tag of the version that is built: pyproject.toml is next to this file, in a checkout and in
# the source distribution
with (Path(__file__).resolve().parent / "pyproject.toml").open("rb") as _project:
    TAG = f"v{tomllib.load(_project)['project']['version']}"
PAGES = f"{REPOSITORY}/blob/{TAG}/"  # a file of the repository as a page
RAW_FILES = f"https://raw.githubusercontent.com/manypens-hq/manypens/{TAG}/"  # the file itself
# Fenced code blocks and code spans: their text is not Markdown and stays as it is
_CODE = re.compile(r"^(`{3,}|~{3,})[^\n]*\n.*?^\1[^\n]*$|`+[^`\n]+`+", re.MULTILINE | re.DOTALL)
# A link destination: <target> (which may hold spaces) or a target without spaces. White space
# before it may hold a line break: the target may stand on the next line.
_TARGET = r"(<[^<>\n]*>|[^)\s<][^)\s]*)"
_IMAGE = re.compile(r"(!\[[^\]]*\]\(\s*)" + _TARGET)  # ![text](target
_LINK = re.compile(r"(\]\(\s*)" + _TARGET)  # ](target
# [name]: target, the target on the same line or the next one. On the next line it is a target only
# if nothing but an optional title ("title", 'title', or (title)) follows it; a heading (# and a
# space) or another definition ([) is none, an anchor (#part) is one.
_TITLE = r"""(?:[ \t]+(?:"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|\((?:[^()\\\n]|\\.)*\)))?[ \t]*$"""
_DEFINITION = re.compile(
    r"^( {0,3}\[[^\]]+\]:[ \t]*)"
    r"(?:(<[^<>\n]*>|\S+)|\n[ \t]*(<[^<>\n]*>|(?!#(?:[ \t]|$))[^\s\[]\S*)(?=" + _TITLE + "))",
    re.MULTILINE,
)
# src="target", href='target', or src=target without quotes, also as SRC= or HREF=, with white
# space around = as HTML allows it
_ATTRIBUTE = re.compile(
    r"""(\b(src|href)\s*=\s*)(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""", re.IGNORECASE
)
# srcset="target 2x, target 3x" and poster="target", quoted or not: refused if relative
_REFUSED = re.compile(
    r"""\b(srcset|poster)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""", re.IGNORECASE
)
_ABSOLUTE = re.compile(r"[a-zA-Z][a-zA-Z\d+.-]*:|//")  # a scheme, or //host


def absolute_target(target: str, base: str, readme: str = README) -> str:
    """`target` of a link in the description `readme` (its path in the repository) as an absolute
    address under `base`. A relative path starts at the directory of `readme`, one that starts
    with / at the top of the repository; an anchor (#part) is a part of `readme`. An address that
    is absolute already stays. A target in angle brackets (`<docs/a file.md>`) stays in them, with
    its spaces encoded as %20. Raises ValueError for a path that leaves the repository (`../`
    beyond its top): there is nothing to link to on the package index."""
    if not target.strip("<> "):
        return target  # no address at all: nothing to make absolute
    if target.startswith("<") and target.endswith(">"):
        return f"<{absolute_target(target[1:-1].strip().replace(' ', '%20'), base, readme)}>"
    if _ABSOLUTE.match(target):
        return target
    if target.startswith("#"):
        return f"{PAGES}{readme}{target}"
    path, mark, fragment = target.partition("#")
    start = "" if path.startswith("/") else posixpath.dirname(readme)
    path = posixpath.normpath(posixpath.join(start, path.lstrip("/")))
    if path == ".." or path.startswith("../"):
        raise ValueError(
            f"{readme}: the link {target} leaves the repository, so it has no address on the "
            "package index: link to an absolute address instead."
        )
    return f"{base}{path}{mark}{fragment}"


def refuse_relative_lists(text: str, readme: str = README) -> None:
    """Raise ValueError if `text` (of the description `readme`) has a srcset or poster attribute
    with a relative address. Every address of a srcset is the first word of one of its
    comma-separated candidates."""
    for found in _REFUSED.finditer(text):
        value = next((v for v in found.groups()[1:] if v is not None), "")
        addresses = [c.split()[0] for c in value.split(",") if c.strip()]
        if not addresses or any(not _ABSOLUTE.match(a) for a in addresses):
            raise ValueError(
                f"{readme}: {found[0]} has a relative address, which leads nowhere in the "
                "description on the package index. The build makes src and href absolute, but "
                "not srcset and poster: give absolute addresses there."
            )


def absolute_links(text: str, readme: str = README) -> str:
    """The Markdown `text` of the description `readme` (its path in the repository) with every
    relative link as an absolute one: an image (`![text](path)`, `src="path"`) as its file under
    RAW_FILES, everything else as its page under PAGES. Code blocks and code spans stay as they
    are. Raises ValueError for a srcset or poster attribute with a relative address
    (`refuse_relative_lists`)."""

    def absolute(target: str, base: str) -> str:
        return absolute_target(target, base, readme)

    def rewrite(part: str) -> str:
        refuse_relative_lists(part, readme)
        part = _IMAGE.sub(lambda m: m[1] + absolute(m[2], RAW_FILES), part)
        part = _LINK.sub(lambda m: m[1] + absolute(m[2], PAGES), part)
        part = _DEFINITION.sub(definition, part)
        return _ATTRIBUTE.sub(attribute, part)

    def definition(found: re.Match[str]) -> str:
        if found[2] is not None:
            return found[1] + absolute(found[2], PAGES)
        between = found[0][len(found[1]) : found.start(3) - found.start()]
        return found[1] + between + absolute(found[3], PAGES)

    def attribute(found: re.Match[str]) -> str:
        base = RAW_FILES if found[2].lower() == "src" else PAGES
        if found[3] is not None:
            return f'{found[1]}"{absolute(found[3].strip(), base)}"'
        if found[4] is not None:
            return f"{found[1]}'{absolute(found[4].strip(), base)}'"
        return found[1] + absolute(found[5], base)

    out, end = [], 0
    for code in _CODE.finditer(text):
        out += [rewrite(text[end : code.start()]), code[0]]
        end = code.end()
    out.append(rewrite(text[end:]))
    return "".join(out)


def _location(config: dict[str, Any]) -> str:
    """The directory of the package in the repository, as its configuration names it."""
    location = str(config.get("location", "")).strip("/")
    if not location or ".." in location.split("/"):
        raise ValueError(f"hatch_build.py: location names no directory of a package: {location!r}")
    return location


def _top(root: Path, location: str) -> Path:
    """The top of the repository around the package in `root`, which is `location` in it."""
    return root.joinpath(*[".."] * len(location.split("/"))).resolve()


def _is_source_distribution(root: Path) -> bool:
    return (root / "PKG-INFO").is_file()


def _description_file(root: Path, location: str, readme: str) -> tuple[Path, bool]:
    """Where the description `readme` is when the package in `root` is built, and whether it is
    outside the directory of the package (the source distribution carries it as README.md then)."""
    if readme.startswith(location + "/"):
        return root / readme[len(location) + 1 :], False
    if _is_source_distribution(root):
        return root / README, True
    return _top(root, location) / readme, True


class PackageDescriptionHook(MetadataHookInterface):
    PLUGIN_NAME = "custom"

    def update(self, metadata: dict[str, Any]) -> None:
        readme = str(self.config["readme"])
        file, _ = _description_file(Path(self.root), _location(self.config), readme)
        if not file.is_file():
            raise FileNotFoundError(NO_CHECKOUT.format(what=f"The description {readme}"))
        text = file.read_text(encoding="utf-8")
        metadata["readme"] = {"content-type": "text/markdown", "text": absolute_links(text, readme)}


class PackageFilesHook(BuildHookInterface):
    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        self._temporary: Path | None = None
        if self.target_name == "wheel" and version == "editable":
            return  # an editable install serves the files of the checkout
        root = Path(self.root)
        location = _location(self.config)
        built: dict[str, str] = dict(self.config.get("built", {}))
        copies: dict[str, str] = dict(self.config.get("copies", {}))
        target = "manypens" if self.target_name == "wheel" else PACKAGE
        include = build_data["force_include"]
        if _is_source_distribution(root):
            # Everything was put into the source distribution when it was made.
            prebuilt = root / PACKAGE
            for path in [*built, *copies]:
                if not (prebuilt / path).exists():
                    raise FileNotFoundError(NO_CHECKOUT.format(what=f"{PACKAGE}/{path}"))
                include[str(prebuilt / path)] = f"{target}/{path}"
            if built:
                self.app.display_info(f"Web interface: the prebuilt one in {PACKAGE}")
            return
        top = _top(root, location)
        if built:
            out = self._build(top / "web", str(self.config["part"]), built)
            for path in built:
                include[str(out / path)] = f"{target}/{path}"
        for path, source in copies.items():
            if not (top / source).exists():
                raise FileNotFoundError(NO_CHECKOUT.format(what=source))
            include[str(top / source)] = f"{target}/{path}"
        if self.target_name == "sdist" and "readme" in self.config:
            file, outside = _description_file(root, location, str(self.config["readme"]))
            if outside:
                include[str(file)] = README

    def finalize(self, version: str, build_data: dict[str, Any], artifact_path: str) -> None:
        if self._temporary is not None:
            shutil.rmtree(self._temporary, ignore_errors=True)
            self._temporary = None

    def _build(self, web: Path, part: str, built: dict[str, str]) -> Path:
        manifest = web / "package.json"
        if not manifest.is_file():
            raise FileNotFoundError(NO_CHECKOUT.format(what="The web interface (web/)"))
        # The packages of one checkout may be built at the same time (uv build --all-packages
        # builds them in parallel); they share web/ with its node_modules: one build at a time. The
        # lock is held on web/package.json, so that it leaves no file behind.
        with manifest.open("rb") as lock:
            if fcntl is not None:
                fcntl.flock(lock, fcntl.LOCK_EX)
            return self._build_alone(web, part, built)

    def _build_alone(self, web: Path, part: str, built: dict[str, str]) -> Path:
        node, npm = shutil.which("node"), shutil.which("npm")
        if node is None or npm is None:
            missing = [t for t, found in (("node", node), ("npm", npm)) if found is None]
            verb = "are" if len(missing) > 1 else "is"
            self.app.abort(NO_NODE.format(missing=f"{' and '.join(missing)} {verb}"))
            raise SystemExit(1)  # abort() exits already
        # As in scripts/dev.sh: install the packages of package-lock.json unless they are current.
        installed = web / "node_modules" / ".package-lock.json"
        lock = web / "package-lock.json"
        if not installed.is_file() or lock.stat().st_mtime > installed.stat().st_mtime:
            self.app.display_info("Web interface: npm ci")
            subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=web, check=True)
        self._temporary = Path(tempfile.mkdtemp(prefix="manypens-web-"))
        out = self._temporary / "manypens"  # stands for the package manypens
        self.app.display_info(f"Web interface: npm run build of the part {part} into {out}")
        # Without source maps: they would carry the sources of the interface into the package.
        options = ["--part", part, "--outDir", str(out), "--emptyOutDir", "--sourcemap", "false"]
        try:
            subprocess.run([npm, "run", "build", "--", *options], cwd=web, check=True)
            for path, marker in built.items():
                if not (out / path / marker).is_file():
                    raise RuntimeError(f"the build of the web interface wrote no {path}/{marker}")
        except BaseException:
            shutil.rmtree(self._temporary, ignore_errors=True)
            self._temporary = None
            raise
        return out
