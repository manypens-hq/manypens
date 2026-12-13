"""Build hook: puts the built web interface into the package.

The web interface has two parts (web/scripts/build.mjs): the shell, the web interface of the
platform, as manypens/static, and the bundle of the interface of Draw as manypens/draw/static. The
wheel carries both, so that an installed ManyPens needs no Node.js. Built from a checkout, the hook
builds them with npm (web/) into a temporary directory; without Node.js and npm the build stops
with a message. The source distribution carries the sources of the interface (web/, with
package-lock.json) and, in addition, both built parts in src/manypens; a wheel built from it uses
them and needs no Node.js.

The development build of the interface (scripts/dev.sh, npm run build:test: the test build, with
the interfaces for the browser tests) also goes to src/manypens, where the server finds it in a
checkout. It is ignored by git and never packed as it is: a checkout always builds afresh in
production mode, so neither an outdated build nor the test build can end up in a package.

Metadata hook: the description of the package. README.md is the description of the package on the
package index, where its relative links and images lead nowhere. In the repository they stay
relative; the hook puts the text into the metadata with every relative link as an absolute one into
the repository (`absolute_links`): pages as REPOSITORY/blob/TAG/..., images as files from
RAW_FILES. TAG is the tag of the version that is built ("v" and the version of pyproject.toml), so
that the description of a version leads to the files of that version, whatever the main branch
holds later. A target may stand on the line after `](` or after the colon of a link definition,
or in angle brackets with spaces in it (`[a](<docs/a file.md>)`, written with %20 then). The
attributes src and href are found in upper and lower case, quoted or not. The hook changes nothing
else. It refuses a README in which a link leaves the repository (`../`), and one in which the
attributes srcset (a list of addresses) or poster, which it does not rewrite, have a relative
address: the build stops with a message.
tests/test_package_description.py checks the README and what the hook makes of it.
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

from hatchling.builders.hooks.plugin.interface import BuildHookInterface
from hatchling.metadata.plugin.interface import MetadataHookInterface

PACKAGE = "src/manypens"  # where the built parts are in a checkout and in the source distribution
# The built parts, relative to the package, with a file each that every build of them has
PARTS = {"static": "index.html", "draw/static": "draw.js"}
NO_NODE = (
    "Building ManyPens from a checkout needs Node.js and npm to build the web interface (web/), "
    "but {missing} not in PATH. Install Node.js (with npm) and build again, or build the wheel "
    "from the source distribution, which contains the built web interface."
)

# The description of the package: README.md with absolute links
README = "README.md"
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


def absolute_target(target: str, base: str) -> str:
    """`target` of a link in README.md as an absolute address under `base`. An address that is
    absolute already stays. A target in angle brackets (`<docs/a file.md>`) stays in them, with
    its spaces encoded as %20. Raises ValueError for a path that leaves the repository (`../`):
    there is nothing to link to on the package index."""
    if not target.strip("<> "):
        return target  # no address at all: nothing to make absolute
    if target.startswith("<") and target.endswith(">"):
        return f"<{absolute_target(target[1:-1].strip().replace(' ', '%20'), base)}>"
    if _ABSOLUTE.match(target):
        return target
    if target.startswith("#"):
        return f"{PAGES}{README}{target}"
    path, mark, fragment = target.partition("#")
    path = posixpath.normpath(path.lstrip("/"))
    if path == ".." or path.startswith("../"):
        raise ValueError(
            f"{README}: the link {target} leaves the repository, so it has no address on the "
            "package index: link to an absolute address instead."
        )
    return f"{base}{path}{mark}{fragment}"


def refuse_relative_lists(text: str) -> None:
    """Raise ValueError if `text` has a srcset or poster attribute with a relative address. Every
    address of a srcset is the first word of one of its comma-separated candidates."""
    for found in _REFUSED.finditer(text):
        value = next((v for v in found.groups()[1:] if v is not None), "")
        addresses = [c.split()[0] for c in value.split(",") if c.strip()]
        if not addresses or any(not _ABSOLUTE.match(a) for a in addresses):
            raise ValueError(
                f"{README}: {found[0]} has a relative address, which leads nowhere in the "
                "description on the package index. The build makes src and href absolute, but "
                "not srcset and poster: give absolute addresses there."
            )


def absolute_links(text: str) -> str:
    """The Markdown `text` of README.md with every relative link as an absolute one: an image
    (`![text](path)`, `src="path"`) as its file under RAW_FILES, everything else as its page under
    PAGES. Code blocks and code spans stay as they are. Raises ValueError for a srcset or poster
    attribute with a relative address (`refuse_relative_lists`)."""

    def rewrite(part: str) -> str:
        refuse_relative_lists(part)
        part = _IMAGE.sub(lambda m: m[1] + absolute_target(m[2], RAW_FILES), part)
        part = _LINK.sub(lambda m: m[1] + absolute_target(m[2], PAGES), part)
        part = _DEFINITION.sub(definition, part)
        return _ATTRIBUTE.sub(attribute, part)

    def definition(found: re.Match[str]) -> str:
        if found[2] is not None:
            return found[1] + absolute_target(found[2], PAGES)
        between = found[0][len(found[1]) : found.start(3) - found.start()]
        return found[1] + between + absolute_target(found[3], PAGES)

    def attribute(found: re.Match[str]) -> str:
        base = RAW_FILES if found[2].lower() == "src" else PAGES
        if found[3] is not None:
            return f'{found[1]}"{absolute_target(found[3].strip(), base)}"'
        if found[4] is not None:
            return f"{found[1]}'{absolute_target(found[4].strip(), base)}'"
        return found[1] + absolute_target(found[5], base)

    out, end = [], 0
    for code in _CODE.finditer(text):
        out += [rewrite(text[end : code.start()]), code[0]]
        end = code.end()
    out.append(rewrite(text[end:]))
    return "".join(out)


class PackageDescriptionHook(MetadataHookInterface):
    PLUGIN_NAME = "custom"

    def update(self, metadata: dict[str, Any]) -> None:
        text = (Path(self.root) / README).read_text(encoding="utf-8")
        metadata["readme"] = {"content-type": "text/markdown", "text": absolute_links(text)}


class WebInterfaceHook(BuildHookInterface):
    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        self._temporary: Path | None = None
        if self.target_name == "wheel" and version == "editable":
            return  # an editable install serves the development build from the checkout
        root = Path(self.root)
        prebuilt = root / PACKAGE
        if (root / "PKG-INFO").is_file() and all(
            (prebuilt / part / marker).is_file() for part, marker in PARTS.items()
        ):
            built = prebuilt  # a source distribution: the interface was built when it was made
            self.app.display_info(f"Web interface: the prebuilt one in {PACKAGE}")
        else:
            built = self._build(root)
        target = "manypens" if self.target_name == "wheel" else PACKAGE
        for part in PARTS:
            build_data["force_include"][str(built / part)] = f"{target}/{part}"

    def finalize(self, version: str, build_data: dict[str, Any], artifact_path: str) -> None:
        if self._temporary is not None:
            shutil.rmtree(self._temporary, ignore_errors=True)
            self._temporary = None

    def _build(self, root: Path) -> Path:
        web = root / "web"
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
        out = self._temporary / "manypens"  # stands for the package: out/static, out/draw/static
        self.app.display_info(f"Web interface: npm run build into {out}")
        # Without source maps: they would carry the sources of the interface into the package.
        options = ["--outDir", str(out), "--emptyOutDir", "--sourcemap", "false"]
        try:
            subprocess.run([npm, "run", "build", "--", *options], cwd=web, check=True)
            for part, marker in PARTS.items():
                if not (out / part / marker).is_file():
                    raise RuntimeError(f"the build of the web interface wrote no {part}/{marker}")
        except BaseException:
            shutil.rmtree(self._temporary, ignore_errors=True)
            self._temporary = None
            raise
        return out
