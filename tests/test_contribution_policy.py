"""External contributions are closed until the final contributor license agreement is published.

README.md (which is also the description of the package on the package index) and CONTRIBUTING.md
say so in the same words, the interim wording below. Checked here, without a network: both files
carry that wording, neither they nor a page of the documentation nor a template under .github/
invites code or a signature beside it, CLA.md is marked as a draft that is not in effect at its top,
and the workflow that would ask for signatures stays switched off unless the repository variable
CLA_ENABLED is set.

When contributions open, the wording here changes together with the two files.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]

INTERIM = (
    "ManyPens is available under AGPL-3.0-or-later. Bug reports and feature suggestions are "
    "welcome. We are not accepting external code, documentation or design contributions yet. "
    "Please do not submit patches or sign the draft CLA. We will publish the final terms and the "
    "contribution process before opening external contributions."
)
DRAFT_NOTE = "Draft \N{EN DASH} not in effect, do not sign"
STATEMENTS = ("README.md", "CONTRIBUTING.md")

# Statements that invite code, documentation, or a signature. They are looked for in the text
# without the interim wording, whose refusals ("do not submit patches or sign the draft CLA") name
# the same things.
INVITING = re.compile(
    r"\b(?:contributions?|pull requests?|patch(?:es)?|PRs?) (?:are|is) (?:(?!not\b|never\b)\w+ )?"
    r"(?:accepted|welcome|appreciated|encouraged)\b"
    r"|\b(?:welcome|accept|appreciate|encourage)s? (?:\w+ )?"
    r"(?:contributions?|pull requests?|patches)\b"
    r"|\bhow to contribute\b"
    r"|\b(?:submit|open|send|create|file|make|rais)(?:s|es|e|ing)? "
    r"(?:us |me )?(?:a |an |your |the |their )?(?:\w+ )?(?:pull requests?|patch(?:es)?|PRs?)\b"
    r"|\bsign(?:s|ing)? (?:the |this |that |our |a |an |your )?(?:draft )?"
    r"(?:contributor license agreement|agreement|CLA)\b"
    r"|\bsigned (?:contributor license )?(?:agreement|CLA)\b"
    r"|\byou to sign\b",
    re.IGNORECASE,
)


def squeezed(text: str) -> str:
    """The text with every run of white space as one space: line breaks in Markdown do not count."""
    return " ".join(text.split())


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def invitations(text: str) -> list[str]:
    """The inviting statements of a text beside the interim wording."""
    return [found.group(0) for found in INVITING.finditer(squeezed(text).replace(INTERIM, " "))]


def public_texts() -> list[str]:
    """The texts a visitor reads about the project: the two statements, the pages of the
    documentation, the other pages at the top of the repository that the project writes itself,
    and the templates of issues and pull requests."""
    pages = {*STATEMENTS, "SECURITY.md", "ROADMAP.md", "CHANGELOG.md", "TRADEMARKS.md"}
    pages |= {str(p.relative_to(ROOT)) for p in (ROOT / "docs").rglob("*.md")}
    github = ROOT / ".github"
    pages |= {
        str(p.relative_to(ROOT))
        for p in github.rglob("*")
        if p.is_file() and p.suffix in (".md", ".yml", ".yaml") and p.parent.name != "workflows"
    }
    return sorted(pages)


@pytest.mark.parametrize("path", STATEMENTS)
def test_the_interim_wording_is_in_both_statements(path: str) -> None:
    assert squeezed(read(path)).count(INTERIM) == 1, path


def test_the_patterns_find_invitations_and_leave_the_interim_wording() -> None:
    for sentence in (
        "Contributions are accepted under a contributor license agreement.",
        "Contributions are very welcome!",
        "Pull requests are welcome.",
        "We welcome contributions.",
        "CONTRIBUTING.md: how to contribute",
        "Run it before you open a pull request.",
        "Please submit a pull request.",
        "Send us a patch.",
        "Every pull request needs a signed Contributor License Agreement.",
        "A bot asks you to sign it in your first pull request.",
        "Sign the\nCLA first.",
        "You have to sign the agreement.",
    ):
        assert invitations(sentence), sentence
    for sentence in (
        INTERIM,
        INTERIM.replace(". ", ".\n"),
        "Bug reports and feature suggestions are welcome.",
        "External contributions are not accepted yet.",
        "The draft cannot be signed.",
        "Agents sign in with access keys.",
        "A design decision that is welcome to some.",
    ):
        assert invitations(sentence) == [], sentence
    # A changed word takes the protection of the interim wording away
    assert invitations(INTERIM.replace("do not submit", "do submit"))


def test_nothing_public_invites_code_or_a_signature() -> None:
    pages = public_texts()
    assert set(STATEMENTS) <= set(pages)
    assert "docs/development.md" in pages
    found = {path: invitations(read(path)) for path in pages}
    assert {path: hits for path, hits in found.items() if hits} == {}


def test_the_agreement_is_marked_as_a_draft_at_its_top() -> None:
    lines = read("CLA.md").splitlines()
    assert lines[0].startswith("# ")
    assert DRAFT_NOTE in "\n".join(lines[:5])
    # The first text after the heading
    assert DRAFT_NOTE in next(line for line in lines[1:] if line.strip())


def condition_on_the_variable(condition: str) -> bool:
    """Whether a condition of a job holds only with CLA_ENABLED set to "true": that comparison
    alone, or joined by `&&` to one expression in parentheses."""
    text = squeezed(str(condition)).removeprefix("${{").removesuffix("}}").strip()
    required = "vars.CLA_ENABLED == 'true'"
    if text == required:
        return True
    rest = text.removeprefix(required + " && ")
    if rest == text or not (rest.startswith("(") and rest.endswith(")")):
        return False
    depth = 0
    for position, character in enumerate(rest):
        depth += (character == "(") - (character == ")")
        if depth == 0:
            return position == len(rest) - 1
    return False


def test_every_job_of_the_agreement_workflow_needs_the_variable() -> None:
    workflow = yaml.safe_load(read(".github/workflows/cla.yml"))
    assert workflow["jobs"]
    for name, job in workflow["jobs"].items():
        assert condition_on_the_variable(job.get("if", "")), name
    assert "env" not in workflow  # nothing in the file sets the variable itself
    assert "CLA_ENABLED: " not in read(".github/workflows/cla.yml")
    for wrong in (
        "",
        "true",
        "vars.CLA_ENABLED != 'true'",
        "vars.CLA_ENABLED == 'true' || github.event_name == 'pull_request_target'",
        "vars.CLA_ENABLED == 'true' && (a) || (b)",
        "github.event_name == 'pull_request_target' || vars.CLA_ENABLED == 'true'",
    ):
        assert not condition_on_the_variable(wrong), wrong
    assert condition_on_the_variable("${{ vars.CLA_ENABLED == 'true' }}")
    assert condition_on_the_variable("vars.CLA_ENABLED == 'true' &&\n  (a || (b && c))")
