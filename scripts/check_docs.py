#!/usr/bin/env python3
"""Check the links of the documentation.

Checked are the Markdown files in the root of the repository and everything
under docs/:

- every relative link leads to a file or directory of the repository,
- every anchor (`page.md#section`, `#section`) leads to a heading of the page,
  by the rules GitHub uses to derive anchors from headings,
- every image exists,
- every Markdown file under docs/ is reachable from docs/index.md by links,
- every external link (http, https, mailto) is well formed, and a link to a
  file of the own repository on GitHub names a file that exists here, with an
  anchor that exists in it.

A link may be wrapped: its text may go over several lines, and its target may
stand on the line after its text. A finding names the line the link starts on.

    scripts/check_docs.py             check, without any network access
    scripts/check_docs.py --external  also request every external link

Links and headings inside code blocks (fenced or indented) and code spans are
not Markdown and are left alone. Anchors come from ATX headings (`## Title`),
setext headings (a paragraph underlined with `=` or `-`), and the id and name
attributes of HTML tags.

Not checked: Markdown files outside the root and docs/ (for example under
.github/ or in the sources), and the targets of HTML tags other than a and
img. The block structure is followed only as far as these rules need: an
indented code block inside a block quote, for example, counts as text, so a
link in it is checked.

MP_DOCS_PENDING names files that do not exist yet, separated by commas (for
example MP_DOCS_PENDING=docs/later.md): a link to one of them is reported as
pending instead of as an error. It is meant for a branch that is merged
together with another one that brings the file; the continuous integration
does not set it.

Exit code 0: nothing found; 1: findings; 2: wrong usage.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = "docs/index.md"
# The own repository: its pages are not requested (it may not be public), but a path in it is
# looked up here.
OWN_REPOSITORY = "github.com/manypens-hq/manypens"
# Addresses of examples, which nothing answers.
EXAMPLE_HOSTS = re.compile(
    r"(^|\.)(example\.(org|com|net)|example|test|invalid|localhost)$|^127\.|^\[?::1\]?$"
)

_FENCE = re.compile(r"^ *(`{3,}|~{3,})")
_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*$")
_SETEXT = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
# The start of a list item: its marker, then the blanks before its content (none on an empty item)
_LIST_ITEM = re.compile(r"^( *)([-*+]|\d{1,9}[.)])([ \t]+|$)")
# A thematic break ("* * *", "- - -", "___"), which is not a list item
_BREAK = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
# The delimiter row under the header of a table ("|---|:--:|"), which makes the lines a table
_TABLE_DELIMITER = re.compile(r"^\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")
# A link or an image. Its text and the blanks around its target may go over line ends (the pages
# are wrapped), never over an empty line.
_INLINE = re.compile(
    r"(!?)\[((?:(?!\n[ \t]*\n)[^\[\]]|\[(?:(?!\n[ \t]*\n)[^\[\]])*\](?:\([^()\n]*\))?)*)\]"
    r"\((?:[ \t]*\n)?[ \t]*(<[^>\n]*>|[^\s()]*(?:\([^\s()]*\)[^\s()]*)*)"
    r"(?:(?:[ \t]*\n)?[ \t]+\"[^\"\n]*\")?(?:[ \t]*\n)?[ \t]*\)"
)
_DEFINITION = re.compile(
    r"^ {0,3}\[([^\]\n]+)\]:[ \t]*(?:\n[ \t]*)?(<[^>\n]*>|\S+)[^\n]*$", re.MULTILINE
)
_REFERENCE = re.compile(r"\[(?:(?!\n[ \t]*\n)[^\[\]])+\]\[([^\[\]\n]+)\]")
_CODE_SPAN = re.compile(r"(`+)(?:(?!\1)(?!\n[ \t]*\n)[\s\S])+?\1(?!`)")
_AUTOLINK = re.compile(r"<((?:https?|mailto):[^>\s]*)>")
# The attributes before the one looked for: quoted values are taken whole, so a ">" in one of them
# does not end the tag, and an attribute name inside a value does not count.
_ATTRIBUTES = r"(?:\"[^\"]*\"|'[^']*'|[^>\"'])*?"
_HTML_TARGET = re.compile(
    rf"<(?:a|img)\b{_ATTRIBUTES}(?<![\w-])(?:href|src)=[\"']([^\"']*)[\"']", re.I
)
_HTML_ANCHOR = re.compile(rf"<[a-z]\w*{_ATTRIBUTES}(?<![\w-])(?:id|name)=[\"']([^\"']+)[\"']", re.I)
_BARE_URL = re.compile(r"(?<![\w(<\[])https?://[^\s<>)\]]+")


@dataclass(frozen=True)
class Link:
    line: int
    target: str
    image: bool = False


@dataclass
class Page:
    """One Markdown file: its links and the anchors of its headings."""

    path: str
    links: list[Link] = field(default_factory=list)
    anchors: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.message}"


def _blank(match: re.Match[str]) -> str:
    """Blanks instead of what was found; line ends stay, so every place keeps its line."""
    return re.sub(r"[^\n]", " ", match.group(0))


def _prose(text: str) -> tuple[str, list[tuple[int, str]]]:
    """(the text with every code block and code span blanked out, the headings with their lines).
    The length and the lines of the text stay.

    Code blocks are fenced ones and indented ones: lines indented by four columns more than the
    content of the list item they belong to, which do not continue a paragraph. Headings are ATX
    headings (`## Title`) and setext headings, a paragraph underlined with `=` or `-`."""
    lines: list[str] = []
    headings: list[tuple[int, str]] = []
    fence = ""
    # The columns where the content of the open list items starts, innermost last
    items: list[int] = []
    # The lines of the paragraph that is open: (line number, its text)
    paragraph: list[tuple[int, str]] = []
    after_blank = True
    for number, raw in enumerate(text.splitlines(), 1):
        opened = _FENCE.match(raw)
        if fence:
            if opened and opened.group(1)[0] == fence[0] and len(opened.group(1)) >= len(fence):
                fence = ""
            lines.append("")
            continue
        expanded = raw.expandtabs(4)
        content = expanded.lstrip(" ")
        if not content.strip():
            lines.append(raw)
            paragraph, after_blank = [], True
            continue
        indent = len(expanded) - len(content)
        if after_blank or not paragraph:
            while items and indent < items[-1]:
                items.pop()
        base = items[-1] if items else 0
        blank_before, after_blank = after_blank, False
        if not paragraph and indent >= base + 4:
            lines.append("")  # a line of an indented code block
            continue
        if opened:
            fence = opened.group(1)
            paragraph = []
            lines.append("")
            continue
        lines.append(raw)
        heading = _HEADING.match(raw)
        if heading:
            headings.append((number, heading.group(2)))
            paragraph = []
            continue
        underline = _SETEXT.match(expanded)
        if (
            underline
            and paragraph
            and indent >= base
            and not paragraph[0][1].startswith(">")  # a block quote
            and not is_table(paragraph)
        ):
            headings.append((paragraph[0][0], " ".join(text for _, text in paragraph)))
            paragraph = []
            continue
        if _BREAK.match(expanded):
            paragraph = []
            continue
        item = _LIST_ITEM.match(expanded)
        if item and (blank_before or not paragraph or indent < base + 4):
            while items and items[-1] > indent:
                items.pop()
            gap = len(item.group(3))
            start = item.end(2) + (gap if 0 < gap <= 4 else 1)
            items.append(start)
            paragraph = [(number, expanded[start:].strip())] if expanded[start:].strip() else []
            continue
        paragraph.append((number, content.strip()))
    return _CODE_SPAN.sub(_blank, "\n".join(lines)), headings


def is_table(paragraph: list[tuple[int, str]]) -> bool:
    """Whether the lines are a table: a header row with a pipe and a delimiter row under it."""
    return (
        len(paragraph) > 1
        and "|" in paragraph[0][1]
        and "|" in paragraph[1][1]
        and _TABLE_DELIMITER.match(paragraph[1][1]) is not None
    )


def anchor_of(heading: str) -> str:
    """The anchor GitHub derives from the text of a heading: markup removed, lower case, everything
    but letters, digits, underscores, hyphens, and blanks dropped, every blank a hyphen."""
    text = re.sub(
        r"!?\[((?:[^\[\]]|\[[^\[\]]*\])*)\]\([^)]*\)", r"\1", heading
    )  # links: their text
    text = re.sub(r"<[^>]+>", "", text)  # HTML tags
    text = text.replace("`", "").replace("*", "")
    text = re.sub(r"[^\w\- ]", "", text.strip().lower())
    return text.replace(" ", "-")


def parse(path: str, text: str) -> Page:
    """The links and anchors of a page. Links are looked for in the whole text, not line by line:
    the text of a link, its target, and the attributes of an HTML tag may stand on the next line."""
    page = Page(path)
    prose, headings = _prose(text)
    seen: dict[str, int] = {}
    for _, heading in headings:
        anchor = anchor_of(heading)
        count = seen.get(anchor, 0)
        seen[anchor] = count + 1
        page.anchors.add(anchor if count == 0 else f"{anchor}-{count}")
    for match in _HTML_ANCHOR.finditer(prose):
        page.anchors.add(match.group(1))

    def line(position: int) -> int:
        return prose.count("\n", 0, position) + 1

    definitions: dict[str, tuple[int, str]] = {}
    for match in _DEFINITION.finditer(prose):
        definitions[match.group(1).lower()] = (line(match.start()), match.group(2).strip("<>"))
    rest = _DEFINITION.sub(_blank, prose)

    def inline(part: str, offset: int) -> None:
        """The links and images of a part of the text, and those inside their texts (an image
        that is a link)."""
        for match in _INLINE.finditer(part):
            start = offset + match.start()
            page.links.append(Link(line(start), match.group(3).strip("<>"), bool(match.group(1))))
            inline(match.group(2), offset + match.start(2))

    inline(rest, 0)
    rest = _INLINE.sub(_blank, rest)
    references = [(line(m.start()), m.group(1).lower()) for m in _REFERENCE.finditer(rest)]
    for match in _AUTOLINK.finditer(rest):
        page.links.append(Link(line(match.start()), match.group(1)))
    rest = _AUTOLINK.sub(_blank, rest)
    for match in _HTML_TARGET.finditer(rest):
        page.links.append(Link(line(match.start()), match.group(1)))
    rest = _HTML_TARGET.sub(_blank, rest)
    for match in _BARE_URL.finditer(rest):
        page.links.append(Link(line(match.start()), match.group(0).rstrip(".,;:!?'\"")))
    for number, target in definitions.values():
        page.links.append(Link(number, target))
    for number, name in references:
        if name not in definitions:
            page.links.append(Link(number, f"[{name}]"))
    page.links.sort(key=lambda found: found.line)
    return page


def markdown_files(root: Path) -> list[str]:
    """The checked files, relative to the root: *.md in the root and everything under docs/."""
    files = [p for p in root.glob("*.md") if p.is_file()]
    docs = root / "docs"
    if docs.is_dir():
        files += [p for p in docs.rglob("*.md") if p.is_file()]
    return sorted(p.relative_to(root).as_posix() for p in files)


def _scheme(target: str) -> str:
    match = re.match(r"([A-Za-z][A-Za-z0-9+.\-]*):", target)
    return match.group(1).lower() if match else ""


def external_problem(target: str) -> str | None:
    """What is wrong with the form of an external link, or None."""
    scheme = _scheme(target)
    if scheme == "mailto":
        return (
            None
            if re.fullmatch(r"mailto:[^@\s]+@[^@\s]+\.[^@\s]+", target)
            else "malformed mail address"
        )
    if scheme not in ("http", "https"):
        return f"links with the scheme {scheme}: are not allowed"
    if re.search(r"[\s<>\"{}|\\^`]", target):
        return "malformed address (a character that is not allowed in an address)"
    try:
        parts = urllib.parse.urlsplit(target)
        host, _ = parts.hostname, parts.port
    except ValueError as error:
        return f"malformed address ({error})"
    if not host or (not re.fullmatch(r"[a-z0-9.\-]+", host) and ":" not in host):
        return "malformed address (no valid host name)"
    return None


def own_repository_path(target: str) -> tuple[bool, str | None]:
    """(the link leads into the own repository, the path it names there or None)."""
    parts = urllib.parse.urlsplit(target)
    location = f"{(parts.hostname or '').lower()}{parts.path}"
    if location != OWN_REPOSITORY and not location.startswith(OWN_REPOSITORY + "/"):
        return False, None
    match = re.match(r"/(?:blob|tree|raw)/[^/]+/(.+)", parts.path[len("/manypens-hq/manypens") :])
    return True, urllib.parse.unquote(match.group(1)) if match else None


class Check:
    def __init__(self, root: Path, pending: frozenset[str] = frozenset()) -> None:
        self.root = root.resolve()
        self.pending = pending
        self.findings: list[Finding] = []
        self.notes: list[str] = []
        self.external: dict[str, list[tuple[str, int]]] = {}
        self.own: dict[str, list[tuple[str, int]]] = {}
        self.pages = {
            path: parse(path, (self.root / path).read_text(encoding="utf-8"))
            for path in markdown_files(self.root)
        }

    def page(self, path: str) -> Page | None:
        """The page of a Markdown file of the repository, also outside the checked directories."""
        if path not in self.pages:
            file = self.root / path
            if file.suffix.lower() != ".md" or not file.is_file():
                return None
            self.pages[path] = parse(path, file.read_text(encoding="utf-8"))
        return self.pages[path]

    def run(self) -> list[Finding]:
        checked = list(self.pages)
        targets: dict[str, set[str]] = {}
        for path in checked:
            targets[path] = set()
            for link in self.pages[path].links:
                target = self.check_link(path, link)
                if target:
                    targets[path].add(target)
        self.check_reachable(checked, targets)
        used = {note.split(":", 1)[0] for note in self.notes}
        for path in sorted(self.pending - used):
            if (self.root / path).exists():
                self.notes.append(
                    f"{path}: named in MP_DOCS_PENDING, but the file exists: no exception needed"
                )
        return sorted(self.findings, key=lambda f: (f.path, f.line, f.message))

    def report(self, path: str, link: Link, message: str) -> None:
        self.findings.append(Finding(path, link.line, f"{message}: {link.target}"))

    def check_link(self, path: str, link: Link) -> str | None:
        """Checks one link; returns the Markdown file of the repository it leads to, if any."""
        target = link.target
        if target.startswith("[") and target.endswith("]"):
            self.report(path, link, "reference without a definition")
            return None
        if not target:
            self.report(path, link, "empty link")
            return None
        if _scheme(target):
            self.check_external(path, link)
            return None
        if target.startswith("//"):
            self.report(path, link, "link without a scheme")
            return None
        location, _, fragment = target.partition("#")
        location = urllib.parse.unquote(location.partition("?")[0])
        if location.startswith("/"):
            self.report(path, link, "absolute path (links within the repository are relative)")
            return None
        if location:
            file = (self.root / path).parent / location
            resolved = file.resolve()
            if resolved != self.root and self.root not in resolved.parents:
                self.report(path, link, "the link leaves the repository")
                return None
            relative = resolved.relative_to(self.root).as_posix()
            if not file.exists():
                if relative in self.pending:
                    self.pending_link(path, link, relative, fragment)
                    return None
                self.report(
                    path, link, "missing image" if link.image else "the file does not exist"
                )
                return None
        else:
            relative = path
        if link.image or not fragment:
            return relative if relative.lower().endswith(".md") else None
        return relative if self.check_anchor(path, link, relative, fragment) else None

    def pending_link(self, path: str, link: Link, relative: str, fragment: str) -> None:
        """A link to a file that MP_DOCS_PENDING names. The file is not there, so an anchor in it
        cannot be checked, and a link with one is a finding."""
        self.notes.append(f"{relative}: pending (MP_DOCS_PENDING), linked from {path}:{link.line}")
        if fragment and not link.image:
            self.report(
                path, link, f"anchor in the pending file {relative}, which cannot be checked"
            )

    def check_anchor(self, path: str, link: Link, relative: str, fragment: str) -> bool:
        """Checks the anchor of a link to a file of the repository; True if the file is Markdown."""
        page = self.page(relative)
        if page is None:
            if not re.fullmatch(r"L\d+(-L\d+)?", fragment):
                self.report(path, link, "anchor in a file that is not Markdown")
            return False
        if urllib.parse.unquote(fragment) not in page.anchors:
            self.report(path, link, f"no heading with the anchor #{fragment} in {relative}")
        return True

    def check_external(self, path: str, link: Link) -> None:
        problem = external_problem(link.target)
        if problem:
            self.report(path, link, problem)
            return
        if _scheme(link.target) == "mailto":
            return
        own, inner = own_repository_path(link.target)
        if not own:
            self.external.setdefault(link.target.partition("#")[0], []).append((path, link.line))
            return
        self.own.setdefault(link.target, []).append((path, link.line))
        if inner is None:
            return
        inner = Path(inner).as_posix()
        fragment = urllib.parse.urlsplit(link.target).fragment
        if not (self.root / inner).exists():
            if inner in self.pending:
                self.pending_link(path, link, inner, fragment)
            else:
                self.report(path, link, f"the own repository has no {inner}")
        elif fragment and (self.root / inner).is_file():
            self.check_anchor(path, link, inner, fragment)

    def check_reachable(self, checked: list[str], targets: dict[str, set[str]]) -> None:
        docs = [path for path in checked if path.startswith("docs/")]
        if not docs:
            return
        if INDEX not in self.pages:
            self.findings.append(Finding(INDEX, 1, "the index of the documentation does not exist"))
            return
        reached, todo = {INDEX}, [INDEX]
        while todo:
            for target in targets.get(todo.pop(), ()):
                if target.startswith("docs/") and target not in reached and target in targets:
                    reached.add(target)
                    todo.append(target)
        for path in docs:
            if path not in reached:
                self.findings.append(Finding(path, 1, f"not reachable from {INDEX} by links"))


def request(url: str, timeout: float = 30.0) -> str | None:
    """Requests an address; None if it answers with a success, otherwise what went wrong."""
    headers = {"User-Agent": "Mozilla/5.0 (compatible; documentation link check)", "Accept": "*/*"}
    problem = "no answer"
    for method in ("HEAD", "GET"):
        try:
            with urllib.request.urlopen(
                urllib.request.Request(url, method=method, headers=headers), timeout=timeout
            ):
                return None
        except urllib.error.HTTPError as error:
            problem = f"HTTP {error.code}"
        except (urllib.error.URLError, OSError, ValueError) as error:
            problem = str(getattr(error, "reason", error))
    return problem


def check_external_links(check: Check) -> list[Finding]:
    """Requests every external link once, except links into the own repository and example
    addresses."""
    findings = []
    for url, places in sorted(check.external.items()):
        host = urllib.parse.urlsplit(url).hostname or ""
        if EXAMPLE_HOSTS.search(host):
            print(f"  example address, not requested: {url}")
            continue
        problem = request(url)
        print(f"  {'ok' if problem is None else 'FAILED (' + problem + ')'}: {url}")
        if problem is not None:
            findings += [
                Finding(path, line, f"not reachable ({problem}): {url}") for path, line in places
            ]
    for url in sorted(check.own):
        print(
            f"  own repository, not requested (it may not be public; paths are checked here): {url}"
        )
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check the links of the Markdown files in the root and under docs/."
    )
    parser.add_argument("--root", type=Path, default=ROOT, help="repository root")
    parser.add_argument(
        "--external", action="store_true", help="also request every external link (needs network)"
    )
    args = parser.parse_args(argv)
    pending = frozenset(
        p.strip() for p in os.environ.get("MP_DOCS_PENDING", "").split(",") if p.strip()
    )
    check = Check(args.root, pending)
    findings = check.run()
    for note in check.notes:
        print(f"check_docs: NOTE: {note}")
    if args.external:
        print(f"check_docs: requesting {len(check.external)} external address(es)")
        findings += check_external_links(check)
    for finding in findings:
        print(finding)
    links = sum(len(page.links) for page in check.pages.values())
    if findings:
        print(f"check_docs: {len(findings)} finding(s)", file=sys.stderr)
        return 1
    print(f"check_docs: {len(markdown_files(check.root))} files, {links} links, nothing found")
    return 0


if __name__ == "__main__":
    sys.exit(main())
