"""The commands to install ManyPens work as they are written, on a system that manages its Python.

Current Debian, Ubuntu, and Homebrew systems refuse `pip install` into the Python of the system
(externally-managed-environment, PEP 668). README.md and docs/installation.md therefore install
into a virtual environment. Checked here, without a network: every `pip install` with arguments in
the two files is in a code block that creates or activates a virtual environment before it, or
calls the pip of a virtual environment by its path; and the quick start of the README and the
section of the page that installs start with the same commands.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PAGES = ("README.md", "docs/installation.md")

FENCED = re.compile(r"^(`{3,}|~{3,})[^\n]*\n(.*?)^\1[ \t]*$", re.MULTILINE | re.DOTALL)
# A call of pip that installs: `pip install`, `pip3 install`, `python3 -m pip install`, each with
# what is attached in front of it (a path) and its arguments
PIP = re.compile(r"(\S*?)\b(?:python[\d.]* -m )?pip[\d.]* install\b([^\n`]*)")
# Lines that put the commands after them into a virtual environment
CREATES = re.compile(r"^python3 -m venv \S+$")
ACTIVATES = re.compile(r"^(?:source|\.) \S+/bin/activate$")
# The pip of a virtual environment, called by its path
OF_A_VENV = re.compile(r"^\S*venv\S*/bin/$")


def problems(text: str) -> list[str]:
    """The calls of `pip install` in a Markdown text that would run outside a virtual environment,
    each with its line number."""
    inside: dict[int, bool] = {}  # position of a line in a code block -> a venv is active there
    for block in FENCED.finditer(text):
        position, active = block.start(2), False
        for line in block.group(2).splitlines(keepends=True):
            inside[position] = active
            if ACTIVATES.match(line.strip()):
                active = True
            position += len(line)
    found = []
    for call in PIP.finditer(text):
        path, arguments = call.group(1), call.group(2).strip()
        if not arguments:
            continue  # the command as a word in a sentence, not something to run
        start = text.rfind("\n", 0, call.start()) + 1
        line = text[start : text.find("\n", call.start())]
        if OF_A_VENV.match(path) or (inside.get(start) and "sudo " not in line):
            continue
        found.append(f"{text.count(chr(10), 0, call.start()) + 1}: {call.group(0).strip()}")
    return found


def first_block(text: str, heading: str) -> list[str]:
    """The lines of the first code block under a heading."""
    section = text[text.index(f"\n## {heading}\n") :]
    return FENCED.search(section).group(2).splitlines()  # type: ignore[union-attr]


@pytest.mark.parametrize("name", PAGES)
def test_every_pip_install_runs_in_a_virtual_environment(name: str) -> None:
    text = (ROOT / name).read_text(encoding="utf-8")
    assert PIP.search(text), name
    assert problems(text) == [], name


def test_the_quick_start_and_the_installation_page_start_alike() -> None:
    readme = first_block((ROOT / PAGES[0]).read_text(encoding="utf-8"), "Quick start")
    page = first_block((ROOT / PAGES[1]).read_text(encoding="utf-8"), "Install and start")
    assert readme == page
    assert CREATES.match(readme[0]), readme
    assert ACTIVATES.match(readme[1]), readme
    environment = readme[0].split()[-1]
    assert readme[1].split()[-1] == f"{environment}/bin/activate"
    assert readme[2:] == ["pip install manypens", "manypens init", "manypens serve"]
    # Every block of the two files that activates an environment activates this one
    for name in PAGES:
        text = (ROOT / name).read_text(encoding="utf-8")
        activated = {
            line.split()[-1]
            for block in FENCED.finditer(text)
            for line in block.group(2).splitlines()
            if ACTIVATES.match(line.strip())
        }
        assert activated == {f"{environment}/bin/activate"}, name


def test_the_check_finds_an_install_outside_a_virtual_environment() -> None:
    for text, lines in {
        "```bash\npip install manypens\nmanypens init\n```\n": [1 + 1],
        "Text.\n\n```bash\npip install --upgrade manypens\n```\n": [4],
        '```bash\npip install "manypens[postgres]"\n```\n': [2],
        "```bash\npython3 -m pip install manypens\n```\n": [2],
        "```bash\npip3 install manypens\n```\n": [2],
        "Run `pip install manypens`, then `manypens init`.\n": [1],
        'PostgreSQL with `pip install "manypens[postgres]"`.\n': [1],
        # Created, but not activated and not called by its path
        "```bash\npython3 -m venv venv\npip install manypens\n```\n": [3],
        # Activated in another block: a block is copied on its own
        "```bash\nsource venv/bin/activate\n```\n\n```bash\npip install manypens\n```\n": [6],
        # After the install
        "```bash\npip install manypens\nsource venv/bin/activate\n```\n": [2],
        # sudo runs the pip of the system, whatever is activated
        "```bash\nsource venv/bin/activate\nsudo pip install manypens\n```\n": [3],
        "```bash\nsudo /usr/bin/pip install manypens\n```\n": [2],
        "```bash\n# source venv/bin/activate\npip install manypens\n```\n": [3],
    }.items():
        assert [int(p.split(":")[0]) for p in problems(text)] == lines, text
    for text in (
        "```bash\npython3 -m venv ~/v\nsource ~/v/bin/activate\npip install manypens\n```\n",
        "```bash\n. venv/bin/activate\npip install --upgrade manypens\n```\n",
        "```bash\nsudo python3 -m venv /opt/manypens/venv\n"
        "sudo /opt/manypens/venv/bin/pip install manypens\n```\n",
        "Then `venv/bin/pip install manypens`.\n",
        "Systems refuse `pip install` outside of a virtual environment.\n",
        "`pipx install manypens` and `uv tool install manypens` work as well.\n",
        "```bash\nsource venv/bin/activate\nvenv/bin/python -m pip install manypens\n```\n",
    ):
        assert problems(text) == [], text
