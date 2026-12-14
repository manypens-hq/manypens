"""scripts/check_docs.py finds what is wrong with the links of the documentation: a link to a file
that does not exist, an anchor without its heading, a missing image, a page under docs/ that the
index does not lead to, a malformed external link, and a link into the own repository to a file it
does not have. It leaves code alone, and it derives anchors from headings as GitHub does."""

from __future__ import annotations

from pathlib import Path

import check_docs
import pytest

INDEX = "# Documentation\n\n- [Install](install.md)\n- [Use](use.md#first-steps)\n"
INSTALL = (
    "# Install\n\n## Requirements\n\nSee [the start](../README.md) and [below](#requirements).\n"
)
USE = "# Use\n\n## First steps\n\n![A board](images/board.png)\n"


def path_of(key: str) -> str:
    return key.replace("__", "/").replace("_md", ".md").replace("_png", ".png")


def tree(tmp_path: Path, **changed: str | None) -> Path:
    """A small repository whose documentation is in order; `changed` replaces or removes files
    (keys with "__" for "/", "_md" for ".md", "_png" for ".png")."""
    files: dict[str, str | None] = {
        "README.md": "# Project\n\nRead [the documentation](docs/index.md).\n",
        "docs/index.md": INDEX,
        "docs/install.md": INSTALL,
        "docs/use.md": USE,
        "docs/images/board.png": "png",
        "src/code.py": "print()\n",
    }
    files.update({path_of(k): v for k, v in changed.items()})
    for name, content in files.items():
        if content is None:
            continue
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")
    return tmp_path


def findings(root: Path, pending: frozenset[str] = frozenset()) -> list[str]:
    return [str(f) for f in check_docs.Check(root, pending).run()]


def test_documentation_in_order_has_no_findings(tmp_path: Path) -> None:
    assert findings(tree(tmp_path)) == []
    assert check_docs.main(["--root", str(tmp_path)]) == 0


def test_a_link_to_a_missing_file_is_found(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tree(tmp_path, docs__install_md=INSTALL + "\nThen [configure](configure.md).\n")
    assert findings(root) == ["docs/install.md:7: the file does not exist: configure.md"]
    assert check_docs.main(["--root", str(root)]) == 1
    assert "docs/install.md:7: the file does not exist: configure.md" in capsys.readouterr().out


def test_a_link_from_the_root_to_a_missing_page_is_found(tmp_path: Path) -> None:
    root = tree(tmp_path, README_md="# Project\n\n[Docs](docs/index.md), [more](docs/more.md)\n")
    assert findings(root) == ["README.md:3: the file does not exist: docs/more.md"]


@pytest.mark.parametrize(
    ("page", "link", "finding"),
    [
        (
            "docs/index.md",
            "[Use](use.md#second-steps)",
            "no heading with the anchor #second-steps in docs/use.md",
        ),
        (
            "docs/install.md",
            "[above](#requirement)",
            "no heading with the anchor #requirement in docs/install.md",
        ),
        (
            "docs/install.md",
            "[start](../README.md#usage)",
            "no heading with the anchor #usage in README.md",
        ),
        (
            "docs/install.md",
            "[Use](use.md#First-steps)",
            "no heading with the anchor #First-steps in docs/use.md",
        ),
        ("docs/install.md", "[code](../src/code.py#main)", "anchor in a file that is not Markdown"),
    ],
)
def test_an_anchor_without_its_heading_is_found(
    tmp_path: Path, page: str, link: str, finding: str
) -> None:
    key = page.replace("/", "__").replace(".md", "_md")
    before = {"docs/index.md": INDEX, "docs/install.md": INSTALL}[page]
    root = tree(tmp_path, **{key: before + f"\n{link}\n"})
    target = link[link.index("(") + 1 : -1]
    assert findings(root) == [f"{page}:{len(before.splitlines()) + 2}: {finding}: {target}"]


def test_a_missing_image_is_found(tmp_path: Path) -> None:
    assert findings(tree(tmp_path, docs__images__board_png=None)) == [
        "docs/use.md:5: missing image: images/board.png"
    ]
    root = tree(tmp_path / "html", docs__use_md=USE + '\n<img src="images/other.png" alt="">\n')
    assert findings(root) == ["docs/use.md:7: the file does not exist: images/other.png"]


def test_a_page_the_index_does_not_lead_to_is_found(tmp_path: Path) -> None:
    root = tree(tmp_path, docs__orphan_md="# Orphan\n", docs__deep__page_md="# Deep\n")
    assert findings(root) == [
        "docs/deep/page.md:1: not reachable from docs/index.md by links",
        "docs/orphan.md:1: not reachable from docs/index.md by links",
    ]


def test_a_page_is_reachable_through_other_pages_but_not_through_the_root(tmp_path: Path) -> None:
    root = tree(
        tmp_path,
        docs__install_md=INSTALL + "\n[Details](details.md)\n",
        docs__details_md="# Details\n",
    )
    assert findings(root) == []
    # A link from README.md alone does not make a page part of the documentation
    root = tree(
        tmp_path / "root",
        README_md="# Project\n\n[Docs](docs/index.md), [more](docs/more.md)\n",
        docs__more_md="# More\n",
    )
    assert findings(root) == ["docs/more.md:1: not reachable from docs/index.md by links"]


def test_a_missing_index_is_found(tmp_path: Path) -> None:
    root = tree(tmp_path, docs__index_md=None, README_md="# Project\n")
    assert findings(root) == ["docs/index.md:1: the index of the documentation does not exist"]


@pytest.mark.parametrize(
    ("link", "finding"),
    [
        ("[x](/docs/use.md)", "absolute path (links within the repository are relative)"),
        ("[x](../../outside.md)", "the link leaves the repository"),
        ("[x](//example.org/page)", "link without a scheme"),
        ("[x]()", "empty link"),
        ("[x](ftp://example.org/file)", "links with the scheme ftp: are not allowed"),
        ("[x](javascript:alert(1))", "links with the scheme javascript: are not allowed"),
        ("[x](https:///path)", "malformed address (no valid host name)"),
        ("[x](https://exa_mple.org/)", "malformed address (no valid host name)"),
        ("[x](https://example.org:port/)", None),
        (
            "[x](<https://example.org/a b>)",
            "malformed address (a character that is not allowed in an address)",
        ),
        ("[x](mailto:nobody)", "malformed mail address"),
        (
            "<https://example.org/{id}>",
            "malformed address (a character that is not allowed in an address)",
        ),
    ],
)
def test_links_of_the_wrong_form_are_found(tmp_path: Path, link: str, finding: str | None) -> None:
    root = tree(tmp_path, docs__use_md=USE + f"\n{link}\n")
    found = findings(root)
    assert len(found) == 1, found
    assert found[0].startswith("docs/use.md:7: " + (finding or "malformed address (")), found


def test_well_formed_external_links_pass_without_a_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_request(*args: object, **kwargs: object) -> None:
        raise AssertionError("the check without --external requests nothing")

    monkeypatch.setattr(check_docs.urllib.request, "urlopen", no_request)
    links = (
        "[a](https://example.org/a_b?c=d#e) <https://example.org/> <mailto:security@example.org>\n"
        '[b](http://127.0.0.1:8100/setup "title") https://example.org/bare, and [c][ref].\n\n'
        "[ref]: https://example.org/reference\n"
    )
    root = tree(tmp_path, docs__use_md=USE + "\n" + links)
    check = check_docs.Check(root)
    assert check.run() == []
    assert sorted(check.external) == [
        "http://127.0.0.1:8100/setup",
        "https://example.org/",
        "https://example.org/a_b?c=d",
        "https://example.org/bare",
        "https://example.org/reference",
    ]


def test_a_reference_needs_its_definition_and_a_definition_is_checked(tmp_path: Path) -> None:
    root = tree(
        tmp_path,
        docs__use_md=USE + "\nSee [the page][page] and [other][gone].\n\n[page]: nowhere.md\n",
    )
    assert findings(root) == [
        "docs/use.md:7: reference without a definition: [gone]",
        "docs/use.md:9: the file does not exist: nowhere.md",
    ]


def test_links_into_the_own_repository_name_files_that_exist(tmp_path: Path) -> None:
    own = "https://github.com/manypens-hq/manypens"
    links = (
        f"[a]({own}/blob/main/docs/use.md) [b]({own}/tree/main/docs) [c]({own}/issues)\n"
        f"[d]({own}/blob/main/docs/gone.md) [e]({own}/blob/main/src/gone.py#L120) [f]({own})\n"
    )
    root = tree(tmp_path, README_md="# Project\n\n[Docs](docs/index.md)\n\n" + links)
    check = check_docs.Check(root)
    assert [str(f) for f in check.run()] == [
        f"README.md:6: the own repository has no docs/gone.md: {own}/blob/main/docs/gone.md",
        f"README.md:6: the own repository has no src/gone.py: {own}/blob/main/src/gone.py#L120",
    ]
    assert check.external == {}
    assert len(check.own) == 6
    # Another repository with a similar name is an external address like any other
    other = check_docs.Check(
        tree(
            tmp_path / "o", README_md=f"# P\n\n[D](docs/index.md) [x]({own}-tools/blob/main/a.md)\n"
        )
    )
    assert other.run() == []
    assert list(other.external) == [f"{own}-tools/blob/main/a.md"]
    assert other.own == {}


def test_a_wrapped_link_is_checked_like_one_on_a_single_line(tmp_path: Path) -> None:
    """The pages are wrapped, so a link may break anywhere: inside its text, between its text and
    its target, and before its title."""
    wrapped = (
        "\nThe text goes [over the end of\nthe line](gone-a.md), the target stands [on the next](\n"
        'gone-b.md) line, and the title [too](gone-c.md\n  "Title"). Without a mistake:\n'
        "[the\ninstallation](install.md#requirements) and [use](\n  #use).\n\n"
        "A paragraph with [an open bracket\n\nand another one](gone-d.md) is no link.\n"
    )
    root = tree(tmp_path, docs__use_md=USE + wrapped)
    assert findings(root) == [
        "docs/use.md:7: the file does not exist: gone-a.md",
        "docs/use.md:8: the file does not exist: gone-b.md",
        "docs/use.md:9: the file does not exist: gone-c.md",
    ]
    # A wrapped link counts for the way from the index as well
    index = INDEX.replace("[Install](install.md)", "[The\n  installation](\n  install.md)")
    assert index != INDEX
    assert findings(tree(tmp_path / "w", docs__index_md=index)) == []
    index = index.replace("install.md", "gone.md")
    assert findings(tree(tmp_path / "x", docs__index_md=index)) == [
        "docs/index.md:3: the file does not exist: gone.md",
        "docs/install.md:1: not reachable from docs/index.md by links",
    ]


def test_a_wrapped_reference_and_a_definition_on_two_lines_are_checked(tmp_path: Path) -> None:
    text = "\nSee [the\npage][page] and [the other\none][gone].\n\n[page]:\n  nowhere.md\n"
    root = tree(tmp_path, docs__use_md=USE + text)
    assert findings(root) == [
        "docs/use.md:8: reference without a definition: [gone]",
        "docs/use.md:11: the file does not exist: nowhere.md",
    ]


def test_an_image_that_is_a_link_is_checked_with_its_target(tmp_path: Path) -> None:
    both = "\n[![A board](images/gone.png)](install.md) [![A board](images/board.png)](gone.md)\n"
    both += "\n[![A\nboard](images/gone-2.png)](\ninstall.md#nowhere)\n"
    root = tree(tmp_path, docs__use_md=USE + both)
    assert findings(root) == [
        "docs/use.md:7: missing image: images/gone.png",
        "docs/use.md:7: the file does not exist: gone.md",
        "docs/use.md:9: missing image: images/gone-2.png",
        "docs/use.md:9: no heading with the anchor #nowhere in docs/install.md: install.md#nowhere",
    ]
    fine = "\n[![A board](images/board.png)](install.md#requirements)\n"
    assert findings(tree(tmp_path / "f", docs__use_md=USE + fine)) == []


def test_an_html_tag_over_several_lines_is_checked(tmp_path: Path) -> None:
    tags = (
        '\n<img alt="A board"\n     src="images/gone.png">\n\n<a\n  href="gone.md">text</a>\n'
        '\n<a\n  id="here"></a>\n\n[there](#here) <img\n  src="images/board.png" alt="b">\n'
    )
    root = tree(tmp_path, docs__use_md=USE + tags)
    assert findings(root) == [
        "docs/use.md:7: the file does not exist: images/gone.png",
        "docs/use.md:10: the file does not exist: gone.md",
    ]


def test_a_greater_than_sign_in_an_attribute_does_not_end_the_tag(tmp_path: Path) -> None:
    tags = (
        '\n<a title="a > b"\n   href="gone.md">text</a>\n'
        "\n<img alt='1 > 0' src=\"images/lost.png\">\n"
        '\n<a title="href=\'gone.md\'" href="install.md">fine</a>\n'
        '\n<p data-x="1 > 0"\n   id="kept">text</p>\n\n[kept](#kept)\n'
    )
    root = tree(tmp_path, docs__use_md=USE + tags)
    assert findings(root) == [
        "docs/use.md:7: the file does not exist: gone.md",
        "docs/use.md:10: the file does not exist: images/lost.png",
    ]


def test_an_anchor_in_a_link_into_the_own_repository_is_checked(tmp_path: Path) -> None:
    own = "https://github.com/manypens-hq/manypens/blob/main"
    links = (
        f"[a]({own}/docs/install.md#requirements) [b]({own}/docs/install.md#nowhere)\n"
        f"[c]({own}/src/code.py#L120) [d]({own}/src/code.py#part) [e]({own}/README.md#project)\n"
    )
    root = tree(tmp_path, README_md="# Project\n\n[Docs](docs/index.md)\n\n" + links)
    assert findings(root) == [
        "README.md:5: no heading with the anchor #nowhere in docs/install.md: "
        f"{own}/docs/install.md#nowhere",
        f"README.md:6: anchor in a file that is not Markdown: {own}/src/code.py#part",
    ]


def test_an_anchor_in_a_pending_file_is_a_finding(tmp_path: Path) -> None:
    """The file is not there, so nobody can say whether it will have the heading."""
    own = "https://github.com/manypens-hq/manypens/blob/main"
    index = INDEX + f"- [Later](later.md#part)\n- [Later]({own}/docs/later.md#part)\n"
    index += f"- [Later](later.md) and [later]({own}/docs/later.md)\n"
    check = check_docs.Check(tree(tmp_path, docs__index_md=index), frozenset({"docs/later.md"}))
    assert [str(f) for f in check.run()] == [
        "docs/index.md:5: anchor in the pending file docs/later.md, which cannot be checked: "
        "later.md#part",
        "docs/index.md:6: anchor in the pending file docs/later.md, which cannot be checked: "
        f"{own}/docs/later.md#part",
    ]
    assert len(check.notes) == 4


def test_code_is_not_markdown(tmp_path: Path) -> None:
    code = (
        "\nUse `[text](missing.md)` and ``[a](`b`.md)``.\n\n"
        "```markdown\n[text](missing.md)\n# Not a heading\n```\n\n"
        "1. A step:\n\n   ```bash\n   echo '[x](gone.md)' # comment\n   ```\n\n"
        "~~~\n[y](gone.md)\n```\n~~~\n\n"
        "[real](#not-a-heading)\n"
    )
    root = tree(tmp_path, docs__use_md=USE + code)
    assert findings(root) == [
        "docs/use.md:25: no heading with the anchor #not-a-heading in docs/use.md: #not-a-heading"
    ]


def test_an_indented_code_block_is_code(tmp_path: Path) -> None:
    """Four columns of indentation more than the list item around make a code block, unless the
    line continues a paragraph; in a list item, four columns are its content."""
    code = (
        "\nAn example:\n\n    [text](missing.md)\n    # Not a heading\n\n"
        "\t[tab](missing.md)\n\n"
        "- An item:\n\n      [nested](gone.md)\n\n"
        "A paragraph that goes on\n    [over](lines.md) the next line.\n\n"
        "- An item\n\n    [inside](item.md) the item, not code.\n\n"
        "* * *\n\n    [after a break](missing.md)\n\n"
        "[real](#not-a-heading)\n"
    )
    root = tree(tmp_path, docs__use_md=USE + code)
    assert findings(root) == [
        "docs/use.md:19: the file does not exist: lines.md",
        "docs/use.md:23: the file does not exist: item.md",
        "docs/use.md:29: no heading with the anchor #not-a-heading in docs/use.md: #not-a-heading",
    ]


def test_a_setext_heading_has_an_anchor(tmp_path: Path) -> None:
    page = (
        "Page\n====\n\nFirst steps\n-----------\n\nA heading over\ntwo lines\n---\n\n"
        "Text.\n\n---\n\nNot a heading\n\n- An item\n---\n\n"
        "| a | b |\n|---|:-:|\n| c | d |\n---\n\n| e | f |\n---\n\n"
    )
    # A table is no heading; lines with pipes but without a delimiter row are a paragraph
    links = "[1](#page) [2](#first-steps) [3](#a-heading-over-two-lines) [4](#an-item)\n"
    links += "[5](#-a--b-) [6](#-c--d-) [7](#-e--f-)\n"
    root = tree(tmp_path, docs__use_md=page + links)
    assert findings(root) == [
        "docs/use.md:28: no heading with the anchor #an-item in docs/use.md: #an-item",
        "docs/use.md:29: no heading with the anchor #-a--b- in docs/use.md: #-a--b-",
        "docs/use.md:29: no heading with the anchor #-c--d- in docs/use.md: #-c--d-",
    ]


@pytest.mark.parametrize(
    ("heading", "anchor"),
    [
        ("Running the tests", "running-the-tests"),
        ("What is stable", "what-is-stable"),
        ("The board format `manypens-board/v1`", "the-board-format-manypens-boardv1"),
        ("`draw_read_board`", "draw_read_board"),
        ("MCP: connecting agents", "mcp-connecting-agents"),
        ("Uploads, imports, and images", "uploads-imports-and-images"),
        ("Step 1.2 (optional)", "step-12-optional"),
        ("A [link](other.md) and **bold** text", "a-link-and-bold-text"),
        ("Sign-in  twice", "sign-in--twice"),
        ("Café & crème", "café--crème"),
    ],
)
def test_anchors_follow_the_rules_of_github(heading: str, anchor: str) -> None:
    assert check_docs.anchor_of(heading) == anchor


def test_equal_headings_are_numbered_and_explicit_anchors_count(tmp_path: Path) -> None:
    page = "# Page\n\n## Example\n\n## Example\n\n### Example ###\n\n"
    page += '<a id="fixed"></a>\n\n## First steps\n'
    links = "\n[1](#example) [2](#example-1) [3](#example-2) [4](#fixed) [5](#example-3)\n"
    root = tree(tmp_path, docs__use_md=page + links)
    assert findings(root) == [
        "docs/use.md:13: no heading with the anchor #example-3 in docs/use.md: #example-3"
    ]


def test_a_pending_file_is_reported_as_a_note_not_as_a_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tree(tmp_path, docs__index_md=INDEX + "- [Later](later.md)\n- [Never](never.md)\n")
    assert len(findings(root)) == 2
    assert findings(root, frozenset({"docs/later.md"})) == [
        "docs/index.md:6: the file does not exist: never.md"
    ]
    monkeypatch.setenv("MP_DOCS_PENDING", "docs/later.md, docs/never.md")
    assert check_docs.main(["--root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "NOTE: docs/later.md: pending (MP_DOCS_PENDING), linked from docs/index.md:5" in out
    assert "NOTE: docs/never.md: pending (MP_DOCS_PENDING), linked from docs/index.md:6" in out
    monkeypatch.delenv("MP_DOCS_PENDING")
    assert check_docs.main(["--root", str(root)]) == 1


def test_the_network_mode_requests_each_external_address_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    own = "https://github.com/manypens-hq/manypens/blob/main/README.md"
    links = (
        "[a](https://docs.example-project.dev/a#x) [b](https://docs.example-project.dev/a#y)\n"
        f"[c](https://gone.example-project.dev/) [d](https://board.example.org/mcp) [e]({own})\n"
    )
    root = tree(tmp_path, docs__use_md=USE + "\n" + links)
    asked: list[str] = []

    def request(url: str, timeout: float = 30.0) -> str | None:
        asked.append(url)
        return "HTTP 404" if "gone" in url else None

    monkeypatch.setattr(check_docs, "request", request)
    assert check_docs.main(["--root", str(root), "--external"]) == 1
    assert asked == ["https://docs.example-project.dev/a", "https://gone.example-project.dev/"]
    out = capsys.readouterr().out
    assert "docs/use.md:8: not reachable (HTTP 404): https://gone.example-project.dev/" in out
    assert "example address, not requested: https://board.example.org/mcp" in out
    assert (
        f"own repository, not requested (it may not be public; paths are checked here): {own}"
        in out
    )


def test_the_documentation_of_this_repository_passes(capsys: pytest.CaptureFixture[str]) -> None:
    """The link check on the repository itself, as `scripts/test.sh docs` runs it: with this test
    it is part of the Python tests as well, so a change to code that removes a file the
    documentation links to fails there."""
    assert check_docs.main([]) == 0, capsys.readouterr().out
