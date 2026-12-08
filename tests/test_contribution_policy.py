"""External contributions are closed until the contribution process is published.

README.md (which is also the description of the package on the package index) and CONTRIBUTING.md
say so in the same words, the interim wording below, visibly (an HTML comment does not count).
Checked here, without a network: both files carry that wording; neither they nor another text a
visitor reads (the documentation, the other pages at the top of the repository, the files under
.github/ except the workflows, the metadata of the package, the sources of the web interface)
invites code or a signature beside it; CLA.md, the agreement contributors will sign, carries no
note of a draft, keeps the terms of its recorded checksum, ends with the source of its text, and
describes signing without asking for it;
and every workflow that uses the action of the agreement or asks for a signature stays switched off
unless the repository variable CLA_ENABLED is set.

The patterns find the usual ways to invite code or a signature, not every wording. They miss:
- invitations in free words ("we would love your help with the code", "send your changes by
  mail") or in another language (de.ts and the German mail texts);
- texts outside the search: the Python sources (mail texts, descriptions of the MCP tools, help of
  the command line), the settings of the repository on GitHub (description, discussions, labels),
  the releases, and the hosted documentation;
- text that is hidden in another way than an HTML comment, for example inside a link reference
  definition, or that stands in an image;
- in CLA.md, a sentence on signing that differs from the known ones only in its meaning, not in
  a pattern, and the meaning of the agreement itself;
- a request for a signature from outside the workflows: an app installed on the repository, or a
  workflow that asks in words that match no pattern and does not use the action.

When contributions open, the wording here changes together with the two files.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]

INTERIM = (
    "ManyPens is available under AGPL-3.0-or-later. Bug reports and feature suggestions are "
    "welcome. We are not accepting external code, documentation or design contributions yet. "
    "Please do not submit patches or sign the CLA. We will publish the contribution process "
    "before opening external contributions."
)
STATEMENTS = ("README.md", "CONTRIBUTING.md")

# The last paragraph of CLA.md, after a horizontal rule: where its text comes from. The license
# of the Harmony template (CC BY 3.0) asks for its title, its authors, the license with its address,
# a note that the text was changed, and no suggestion of endorsement; the Apache Software
# Foundation allows an adapted agreement to name it only to say that it is derived and differs,
# so the note names it once, as the author of the original, and not by its short name.
SOURCE_NOTE = (
    "**About this text.** This agreement is adapted from the Harmony Individual Contributor "
    "License Agreement (HA-CLA-I), version 1.0, by Project Harmony "
    "(https://www.harmonyagreements.org/), licensed under the Creative Commons Attribution 3.0 "
    "Unported License (https://creativecommons.org/licenses/by/3.0/), and from the Individual "
    "Contributor License Agreement V2.2 of the Apache Software Foundation "
    "(https://www.apache.org/licenses/icla.pdf). It has been changed from both originals, and "
    "neither of their authors is a party to this agreement or endorses it."
)
ATTRIBUTION = (
    "Harmony Individual Contributor License Agreement (HA-CLA-I), version 1.0",
    "by Project Harmony",
    "https://www.harmonyagreements.org/",
    "Creative Commons Attribution 3.0 Unported License",
    "https://creativecommons.org/licenses/by/3.0/",
    "Individual Contributor License Agreement V2.2 of the Apache Software Foundation",
    "https://www.apache.org/licenses/icla.pdf",
    "changed from both originals",
    "neither of their authors is a party to this agreement or endorses it",
)
# Words of a text that is not final yet, looked for in CLA.md without regard to case
NOT_FINAL = ("draft", "not in effect", "do not sign", "not final", "pending", "do not rely")
# The sentences of CLA.md that say what signing means or when it happens, without asking for it
ON_SIGNING = ("the individual who signs this agreement",)
# The SHA-256 checksum of the terms of CLA.md (its title and every section before the note on its
# source), taken over the text with every run of white space as one space, so that wrapping the
# lines differently keeps it. Any change to the terms makes a new version of the agreement, which
# contributors accept separately: this value is changed on purpose, together with the version.
TERMS_SHA256 = "52cd382d7773bc8d0e19ab44446be6f6c04dbdfc95c496e5f76013af21935f01"

# A request for a signature
SIGNING = (
    r"\bsign(?:s|ing)? (?:the |this |that |our |a |an |your )?(?:draft )?"
    r"(?:contributor license agreement|agreement|CLA)\b"
    r"|\bsigned (?:contributor license )?(?:agreement|CLA)\b"
    r"|\byou to sign\b"
)
# Up to four words between a subject and what is said of it, none of them a negation
GAP = r"(?:(?!(?:not|never|no|yet)\b)[\w-]+ ){0,4}?"
# Statements that invite code, documentation, or a signature. They are looked for in the text
# without the interim wording, whose refusals ("do not submit patches or sign the CLA") name the
# same things. "Code" is not taken with "accepted", which also stands for a status code.
INVITING = re.compile(
    rf"\b(?:contributions?|pull requests?|patch(?:es)?|PRs?|fixes) {GAP}"
    r"(?:accepted|welcome|appreciated|encouraged)\b"
    rf"|\bcode {GAP}(?:welcome|appreciated|encouraged)\b"
    r"|\b(?:welcome|accept|appreciate|encourage)s? (?:\w+ )?"
    r"(?:contributions?|pull requests?|patches)\b"
    r"|\bhow to contribute\b"
    r"|\b(?:feel free to|you can|you may|invited to|want to|would like to) contribute\b"
    r"|\b(?:we|I) (?:are|am|'re) (?!not\b|no longer\b)(?:\w+ )?accepting\b"
    r"|\b(?:submit|open|send|create|file|make|rais)(?:s|es|e|ing)? "
    r"(?:us |me )?(?:a |an |your |the |their )?(?:\w+ )?(?:pull requests?|patch(?:es)?|PRs?)\b"
    r"|\byour (?:\w+ )?(?:pull requests?|patch(?:es)?|PRs?)\b"
    r"|\bfork (?:the |this |our )?(?:repository|repo|project)\b[^.!?]*?"
    r"\b(?:propose|submit|send|open|contribute)\b"
    rf"|{SIGNING}",
    re.IGNORECASE,
)
# The action that asks the authors of pull requests to sign and records their signatures
AGREEMENT_ACTION = "contributor-assistant/"


def squeezed(text: str) -> str:
    """The text with every run of white space as one space: line breaks in Markdown do not count."""
    return " ".join(text.split())


def visible(text: str) -> str:
    """The text without HTML comments, which the rendered page does not show. A comment that is
    not closed hides the rest of the text."""
    return re.sub(r"<!--.*?(?:-->|\Z)", " ", text, flags=re.DOTALL)


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def invitations(text: str) -> list[str]:
    """The inviting statements of a text beside the interim wording."""
    return [found.group(0) for found in INVITING.finditer(squeezed(text).replace(INTERIM, " "))]


def public_texts() -> list[str]:
    """The texts a visitor reads about the project: the two statements, the pages of the
    documentation, the other pages at the top of the repository that the project writes itself,
    the templates of issues and pull requests and the other files under .github/ except the
    workflows, the metadata of the package, and the sources of the web interface with its texts
    (without their tests, which hold examples)."""
    pages = {*STATEMENTS, "SECURITY.md", "ROADMAP.md", "CHANGELOG.md", "TRADEMARKS.md"}
    pages |= {"pyproject.toml", "web/index.html", "web/public/manifest.webmanifest"}
    pages |= {str(p.relative_to(ROOT)) for p in (ROOT / "docs").rglob("*.md")}
    github = ROOT / ".github"
    pages |= {
        str(p.relative_to(ROOT))
        for p in github.rglob("*")
        if p.is_file() and p.suffix in (".md", ".yml", ".yaml") and p.parent.name != "workflows"
    }
    for web in (ROOT / "web" / "src", ROOT / "web" / "draw"):
        pages |= {
            str(p.relative_to(ROOT))
            for p in web.rglob("*")
            if p.suffix in (".ts", ".tsx") and not p.name.endswith(".test.ts")
        }
    return sorted(pages)


@pytest.mark.parametrize("path", STATEMENTS)
def test_the_interim_wording_is_in_both_statements(path: str) -> None:
    assert squeezed(visible(read(path))).count(INTERIM) == 1, path


def test_only_visible_text_counts_as_the_interim_wording() -> None:
    assert squeezed(visible(f"Intro\n\n{INTERIM}\n")).count(INTERIM) == 1
    for hidden in (f"<!--\n{INTERIM}\n-->", f"<!-- {INTERIM} -->", f"<!-- note\n\n{INTERIM}\n"):
        assert squeezed(visible(f"Intro\n\n{hidden}\n")).count(INTERIM) == 0, hidden
    assert visible("a <!-- b --> c <!-- d --> e").split() == ["a", "c", "e"]


def test_the_patterns_find_invitations_and_leave_the_interim_wording() -> None:
    for sentence in (
        "Contributions are accepted under a contributor license agreement.",
        "Contributions are very welcome!",
        "Pull requests are welcome.",
        "PRs welcome",
        "Pull requests with fixes are welcome.",
        "Code is welcome as well.",
        "Bug fixes are always appreciated.",
        "We welcome contributions.",
        "CONTRIBUTING.md: how to contribute",
        "Feel free to contribute.",
        "If you want to contribute, read on.",
        "We are accepting documentation now.",
        "We are now accepting code.",
        "Fork the repository, make your change, and propose it.",
        "Run it before you open a pull request.",
        "Please submit a pull request.",
        "Send us a patch.",
        "Describe the change in your pull request.",
        "Every pull request needs a signed Contributor License Agreement.",
        "A bot asks you to sign it in your first pull request.",
        "Sign the\nCLA first.",
        "You have to sign the agreement.",
        "Sign this agreement in Your first pull request.",
        "Sign this agreement before you open a pull request.",
    ):
        assert invitations(sentence), sentence
    for sentence in (
        INTERIM,
        INTERIM.replace(". ", ".\n"),
        "Bug reports and feature suggestions are welcome.",
        "External contributions are not accepted yet.",
        "Pull requests are not welcome yet.",
        "Patches are no longer accepted.",
        "We are not accepting external code yet.",
        "The draft cannot be signed.",
        "Until then it cannot be signed.",
        "Agents sign in with access keys.",
        "A design decision that is welcome to some.",
        "Agents propose, people decide.",
        "Fixes are released as a new 0.1.x version.",
        "The server answers with the status code 202 Accepted.",
        "A push or pull request that changes a Markdown file starts this workflow.",
        "Thank you for your interest in contributing to ManyPens.",
    ):
        assert invitations(sentence) == [], sentence
    # A changed word takes the protection of the interim wording away
    assert invitations(INTERIM.replace("do not submit", "do submit"))


def test_nothing_public_invites_code_or_a_signature() -> None:
    pages = public_texts()
    assert set(STATEMENTS) <= set(pages)
    assert {"docs/development.md", "SECURITY.md", "pyproject.toml"} <= set(pages)
    assert {"web/src/locales/en.ts", "web/draw/locales/en.ts", "web/src/App.tsx"} <= set(pages)
    found = {path: invitations(read(path)) for path in pages}
    assert {path: hits for path, hits in found.items() if hits} == {}


def agreement() -> tuple[str, str]:
    """CLA.md as its terms and the note on its source, the paragraph after the last horizontal
    rule."""
    terms, rule, note = read("CLA.md").rpartition("\n---\n")
    assert rule, "CLA.md ends with a horizontal rule and the note on its source"
    return terms, note


def test_the_agreement_is_final() -> None:
    text = squeezed(read("CLA.md")).lower()
    assert read("CLA.md").startswith("# ")
    assert [words for words in NOT_FINAL if words in text] == []


def terms_checksum(terms: str) -> str:
    return hashlib.sha256(squeezed(terms).encode("utf-8")).hexdigest()


def test_the_terms_of_the_agreement_change_only_on_purpose() -> None:
    terms, note = agreement()
    assert terms_checksum(terms) == TERMS_SHA256
    # A changed word in a section changes the checksum; line breaks and the note do not
    assert terms_checksum(terms.replace("non-exclusive", "exclusive", 1)) != TERMS_SHA256
    assert terms_checksum(terms.replace(" ", "\n", 3)) == TERMS_SHA256
    changed = read("CLA.md").replace(note, note.replace("adapted", "derived"))
    assert terms_checksum(changed.rpartition("\n---\n")[0]) == TERMS_SHA256


def test_the_agreement_ends_with_the_source_of_its_text() -> None:
    terms, note = agreement()
    assert terms.strip()
    assert squeezed(note) == SOURCE_NOTE
    for part in ATTRIBUTION:
        assert part in squeezed(note), part


def test_the_agreement_names_its_sources_only_in_the_note() -> None:
    terms, note = agreement()
    for name in ("Apache", "Harmony"):
        assert name.lower() not in terms.lower(), name
        assert name in note, name
    # The Apache Software Foundation once, as the author of the original, besides the address
    assert read("CLA.md").count("Apache") == 1
    assert re.search(r"\bASF\b", read("CLA.md"), re.IGNORECASE) is None


def test_the_agreement_describes_signing_without_asking_for_it() -> None:
    terms, _ = agreement()
    text = squeezed(terms)
    for sentence in ON_SIGNING:
        text = text.replace(sentence, " ")
    assert invitations(text) == []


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


def asks_for_signatures(text: str) -> bool:
    """Whether a workflow uses the action of the agreement, in a job or in a step, or asks for a
    signature in its text."""
    jobs = (yaml.safe_load(text) or {}).get("jobs") or {}
    uses = [job.get("uses", "") for job in jobs.values()]
    uses += [step.get("uses", "") for job in jobs.values() for step in job.get("steps") or []]
    action = any(str(name).lower().startswith(AGREEMENT_ACTION) for name in uses)
    return action or re.search(SIGNING, squeezed(text), re.IGNORECASE) is not None


def workflows() -> dict[str, str]:
    folder = ROOT / ".github" / "workflows"
    return {
        str(p.relative_to(ROOT)): p.read_text(encoding="utf-8")
        for p in sorted(folder.iterdir())
        if p.suffix in (".yml", ".yaml")
    }


def test_the_workflows_that_ask_for_signatures_are_found() -> None:
    found = [path for path, text in workflows().items() if asks_for_signatures(text)]
    assert ".github/workflows/cla.yml" in found
    step = "jobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: {}\n"
    assert asks_for_signatures(step.format("Contributor-Assistant/github-action@v2"))
    assert asks_for_signatures(step.format("actions/checkout@v4") + "# Please sign the CLA.\n")
    assert asks_for_signatures("jobs:\n  a:\n    uses: contributor-assistant/x/.github/w.yml@v1\n")
    assert not asks_for_signatures(step.format("actions/checkout@v4"))


def test_every_job_of_a_workflow_that_asks_for_signatures_needs_the_variable() -> None:
    for path, text in workflows().items():
        if not asks_for_signatures(text):
            continue
        workflow = yaml.safe_load(text)
        assert workflow["jobs"], path
        for name, job in workflow["jobs"].items():
            assert condition_on_the_variable(job.get("if", "")), (path, name)
        assert "env" not in workflow, path  # nothing in the file sets the variable itself
        assert "CLA_ENABLED: " not in text, path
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
