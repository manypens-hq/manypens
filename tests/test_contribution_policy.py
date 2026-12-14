"""External contributions are closed until the contribution process is published.

README.md (which is also the description of the package on the package index) and CONTRIBUTING.md
say so in the same words, the interim wording below, visibly (an HTML comment does not count).
Checked here, without a network: both files carry that wording; neither they nor another text a
visitor reads (the documentation, the other pages at the top of the repository, the files under
.github/ except the workflows, the metadata of the package, the sources of the web interface)
invites code, a signature, or acceptance of the agreement beside it; CLA.md, the agreement
contributors will accept, carries no note of a draft, keeps the terms of its recorded checksum, ends
with the source of its text, describes acceptance without asking for it and without a word of
signing, and names the confidential contact, as CONTRIBUTING.md does; the template of the
acceptance statement in CONTRIBUTING.md says that it is not yet in use and writes Contributions as
the agreement defines the term;
every workflow that uses the action of the agreement or asks for a signature or acceptance
stays switched off unless the repository variable CLA_ENABLED is set; and the other statements the
project made on purpose stay as they are: the open source promise of README.md (its three
sentences and its two points) and TRADEMARKS.md (by its checksum), which README.md names under
its license.

The patterns find the usual ways to invite code, a signature, or acceptance, not every wording.
They miss:
- invitations in free words ("we would love your help with the code", "send your changes by
  mail") or in another language (de.ts and the German mail texts);
- texts outside the search: the Python sources (mail texts, descriptions of the MCP tools, help of
  the command line), the settings of the repository on GitHub (description, discussions, labels),
  the releases, and the hosted documentation;
- text that is hidden in another way than an HTML comment, for example inside a link reference
  definition, or that stands in an image;
- in CLA.md, a sentence on acceptance that differs from the known ones only in its meaning, not
  in a pattern, and the meaning of the agreement itself;
- a request for a signature or acceptance from outside the workflows: an app installed on the
  repository, or a workflow that asks in words that match no pattern and does not use the action.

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
    "Please do not submit patches or accept the CLA. We will publish the contribution process "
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
# The confidential contact for matters of the agreement, which CONTRIBUTING.md names as well, and
# the words with which CLA.md names it
CONTACT = "cla@manypens.com"
CONTACT_REFERENCE = f"notify the Maintainer confidentially at {CONTACT}"
# The words with which CONTRIBUTING.md marks the template of the acceptance statement
TEMPLATE_NOT_IN_USE = "This template is not yet in use, and nobody is asked to post it."
# The words of the template with "Contributions", the term the agreement defines
TEMPLATE_CONTRIBUTIONS = "for my Contributions in manypens-hq/manypens#"
# A word of signing: the agreement is accepted, not signed
SIGNING_WORD = r"\bsign(?:s|ed|ing|atures?)?\b"
# The SHA-256 checksum of the terms of CLA.md (its title and every section before the note on its
# source), taken over the text with every run of white space as one space, so that wrapping the
# lines differently keeps it. Once contributions open, any change to the terms makes a new version
# of the agreement, which contributors accept separately: this value is changed on purpose, then
# together with the version.
TERMS_SHA256 = "de3ac8187130cfe4b3f2cd1360a595f37699a1c14515408655194839749bcfc0"

# The open source promise in README.md, the three sentences and the two points under its heading,
# with every run of white space as one space
PROMISE_HEADING = "## Open source promise"
PROMISE = (
    "Features released in the open-source edition will remain available for self-hosting under "
    "AGPL-3.0-or-later. We may also offer those features in paid services or under separate "
    "commercial licences. We will not make an existing open-source feature available only to "
    "paying customers.",
    "- **Your data is yours.** Every board can be exported at any time in the open, documented "
    "format [`manypens-board/v1`](docs/data-format.md) and imported into any ManyPens "
    "installation.",
    "- **You can always self-host.** Whatever you run with ManyPens can [move to an installation "
    "of your own](docs/operations.md#moving-to-another-installation).",
)
# The SHA-256 checksum of TRADEMARKS.md, taken over the text with every run of white space as one
# space; a change of the notice is made on purpose, together with this value
TRADEMARKS_SHA256 = "6d73597ae4b706e3af44d296cd46987cb9cfb2ef7c7ec09fe2a8a4d532f5c0ef"
TRADEMARKS_REFERENCE = (
    'For the use of the name "ManyPens", the logo, and the icons, see '
    "[TRADEMARKS.md](TRADEMARKS.md)."
)

# A request for a signature
SIGNING = (
    r"\bsign(?:s|ing)? (?:the |this |that |our |a |an |your )?(?:draft )?"
    r"(?:contributor license agreement|agreement|CLA)\b"
    r"|\bsigned (?:contributor license )?(?:agreement|CLA)\b"
    r"|\byou to sign\b"
    # "it" for the agreement: an imperative at the start of a sentence or after "please", or a
    # sentence that says that someone can, may, or must sign it
    r"|(?:^|[.!?:] |\bplease |\byou (?:can|may|must|need to|have to|should|are asked to) )"
    r"sign it\b"
)
# A request to accept the agreement: an imperative at the start of a sentence or after "please",
# or a sentence that says that someone must or is asked to accept. "You accept" alone describes.
ACCEPTING = (
    r"(?:^|[.!?:] |\bplease )accept (?:the |this |that |our |a |an |your )?(?:\w+ )?"
    r"(?:contributor license agreement|agreement|CLA)\b"
    r"|\byou (?:must|need to|have to|should|are asked to) accept\b"
    r"|\byou to accept\b"
)
# Up to four words between a subject and what is said of it, none of them a negation
GAP = r"(?:(?!(?:not|never|no|yet)\b)[\w-]+ ){0,4}?"
# Contributions said to be open: "open" as what a sentence says of them, after a verb, with no
# negation between them and no "not" or "yet" in the words after it ("not just" and "not only"
# widen what is open, they do not take it back). A sentence that starts with a condition ("once
# contributions are open, ...") or a clause without a verb ("once external contributions open")
# says when, not that they are. The project or its people said to be open to contributions count
# the same way, with the same exceptions; a contraction may have a straight or a typographic
# apostrophe (U+2019).
NOT_AFTER = r"(?![^.!?]{0,30}\b(?:not(?! just\b| only\b)|yet)\b)"
OPEN = (
    r"(?:^|[.!?:#*>|-] )(?:(?!(?:once|when|until|before|after|if|unless|while)\b)[\w-]+ ){0,2}?"
    rf"contributions? (?:are|is|will be|remain|stay) {GAP}open\b{NOT_AFTER}"
    r"|(?:^|[.!?:#*>|-] )"
    r"(?:(?!(?:once|when|until|before|after|if|unless|while|whether)\b)[\w-]+ ){0,2}?"
    r"(?:we|I|it|project|repository|repo|team|ManyPens)(?: (?:are|am|is)|['\u2019](?:re|m|s))"
    rf" {GAP}open (?:to|for) (?:[\w'\u2019-]+ ){{0,2}}"
    rf"(?:contributions?|pull requests?|patch(?:es)?|PRs?)\b{NOT_AFTER}"
)
# Statements that invite code, documentation, a signature, or acceptance. They are looked for in
# the text without the interim wording, whose refusals ("do not submit patches or accept the CLA")
# name the same things. "Code" is not taken with "accepted", which also stands for a status code.
INVITING = re.compile(
    rf"\b(?:contributions?|pull requests?|patch(?:es)?|PRs?|fixes) {GAP}"
    r"(?:accepted|welcome|appreciated|encouraged)\b"
    rf"|\bcode {GAP}(?:welcome|appreciated|encouraged)\b"
    r"|\b(?:welcome|accept|appreciate|encourage)s? (?:\w+ )?"
    r"(?:contributions?|pull requests?|patches)\b"
    r"|\bhow to contribute\b"
    rf"|{OPEN}"
    r"|\b(?:feel free to|you can|you may|invited to|want to|would like to) contribute\b"
    r"|\b(?:we|I) (?:are|am|'re) (?!not\b|no longer\b)(?:\w+ )?accepting\b"
    # "open" as the verb of opening a pull request: "open to pull requests" says that someone is
    # open to them, which OPEN decides together with the condition before it
    r"|\b(?:submit|open(?!(?:s|ing)? to\b)|send|create|file|make|rais)(?:s|es|e|ing)? "
    r"(?:us |me )?(?:a |an |your |the |their )?(?:\w+ )?(?:pull requests?|patch(?:es)?|PRs?)\b"
    r"|\byour (?:\w+ )?(?:pull requests?|patch(?:es)?|PRs?)\b"
    r"|\bfork (?:the |this |our )?(?:repository|repo|project)\b[^.!?]*?"
    r"\b(?:propose|submit|send|open|contribute)\b"
    rf"|{SIGNING}|{ACCEPTING}",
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
        "Please accept the CLA.",
        "Accept the\nagreement first.",
        "Please accept the ManyPens CLA with this statement.",
        "You must accept the CLA before the merge.",
        "A bot asks you to accept it.",
        "You can sign it now.",
        "Please sign it.",
        "Sign it with your GitHub account.",
        "You must sign it before the merge.",
        "Contributions are open.",
        "Contributions are open now.",
        "External contributions are now open.",
        "Contributions will be open from version 1.0.",
        "## Contributing\n\nContributions are open.",
        "- Contributions are open to everyone.",
        "Contributions are open, and not just for code.",
        "Contributions are open, not only for code.",
        "We are open to contributions.",
        "We're open to pull requests.",
        "We're open to patches.",
        "Open a pull request.",
        "Opening a pull request starts the review.",
        "We're open to contributions.",
        "We\u2019re open to contributions.",
        "I'm open to contributions.",
        "This repo is open to contributions.",
        "The team is open to contributions.",
        "The repository is open to everyone's contributions.",
        "The project is open to external contributions.",
        "ManyPens is open for contributions of all kinds.",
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
        "You accept this agreement separately for each identified Contribution.",
        "CLA.md is the agreement that contributors will accept once external contributions open.",
        "Until then it cannot be accepted.",
        "I accept the ManyPens CLA version [version] at [immutable commit link].",
        "Contributions are not open yet.",
        "External contributions are not yet open.",
        "Contributions are no longer open.",
        "Contributions are open, but not yet.",
        "Contributions are open, but not to code.",
        "We are not open to contributions yet.",
        "We are no longer open to contributions.",
        "We are open to contributions, but not yet.",
        "The project is not yet open to external contributions.",
        "The issue tracker is open for bug reports.",
        "Once the project is open to contributions, the template changes.",
        "When we are open to contributions, the template changes.",
        "When we are open to pull requests, the template changes.",
        "Once we are open to patches, we say so.",
        "If the project is open to PRs, this page says so.",
        "Whether ManyPens is open to contributions is decided later.",
        "Once external contributions open, the request on a pull request changes.",
        "Once contributions are open, the template is used.",
        "The process is published before contributions are open.",
        "We will publish the contribution process before opening external contributions.",
        "You cannot sign it yet.",
        "Nobody can sign it yet.",
        "Agents sign in with access keys, and people sign in with a password.",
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


def promise_problems(readme: str) -> list[str]:
    """What is missing of the open source promise in README.md, or out of its place."""
    if f"\n{PROMISE_HEADING}\n" not in readme:
        return ["no section of the promise"]
    start = readme.index(f"\n{PROMISE_HEADING}\n") + len(PROMISE_HEADING) + 2
    end = readme.find("\n## ", start)
    found = []
    for part in PROMISE:
        section = squeezed(readme[start : end if end >= 0 else len(readme)])
        if section.count(part) != 1:
            found.append(f"not in the section once: {part[:40]}")
    return found


def test_the_open_source_promise_stays_as_it_is() -> None:
    readme = visible(read("README.md"))
    assert promise_problems(readme) == []
    changed = readme.replace("commercial licences", "commercial licenses")
    assert promise_problems(changed) == [f"not in the section once: {PROMISE[0][:40]}"]
    point = "- **You can always self-host.**"
    assert promise_problems(readme.replace(point, "- **You can self-host.**")) == [
        f"not in the section once: {PROMISE[2][:40]}"
    ]
    moved = readme.replace(f"\n{PROMISE_HEADING}\n", "\n## Promise\n")
    assert promise_problems(moved) == ["no section of the promise"]


def test_the_notice_on_the_trademarks_changes_only_on_purpose() -> None:
    text = squeezed(read("TRADEMARKS.md"))
    assert hashlib.sha256(text.encode("utf-8")).hexdigest() == TRADEMARKS_SHA256
    readme = squeezed(visible(read("README.md")))
    assert readme.count(TRADEMARKS_REFERENCE) == 1
    license_section = readme[readme.index("## License ") :]
    assert TRADEMARKS_REFERENCE in license_section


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


def test_the_agreement_describes_acceptance_without_asking_for_it() -> None:
    terms, _ = agreement()
    assert invitations(terms) == []
    assert re.findall(SIGNING_WORD, terms, re.IGNORECASE) == []
    assert re.findall(SIGNING_WORD, "If You sign on behalf", re.IGNORECASE) == ["sign"]
    assert re.findall(SIGNING_WORD, "The design is signed.", re.IGNORECASE) == ["signed"]


def test_the_agreement_and_contributing_md_name_the_confidential_contact() -> None:
    terms, _ = agreement()
    assert CONTACT_REFERENCE in squeezed(terms)
    assert CONTACT in squeezed(visible(read("CONTRIBUTING.md")))


def test_the_template_of_the_acceptance_statement_is_not_in_use() -> None:
    assert squeezed(visible(read("CONTRIBUTING.md"))).count(TEMPLATE_NOT_IN_USE) == 1


def test_the_template_uses_the_defined_term_for_contributions() -> None:
    assert TEMPLATE_CONTRIBUTIONS in squeezed(visible(read("CONTRIBUTING.md")))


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
    signature or acceptance in its text."""
    jobs = (yaml.safe_load(text) or {}).get("jobs") or {}
    uses = [job.get("uses", "") for job in jobs.values()]
    uses += [step.get("uses", "") for job in jobs.values() for step in job.get("steps") or []]
    action = any(str(name).lower().startswith(AGREEMENT_ACTION) for name in uses)
    request = rf"{SIGNING}|{ACCEPTING}"
    return action or re.search(request, squeezed(text), re.IGNORECASE) is not None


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
    assert asks_for_signatures(step.format("actions/checkout@v4") + "# Please accept the CLA.\n")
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
