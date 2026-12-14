"""Tests for scripts/check_clean.py.

This file contains examples of every kind of finding on purpose and is
therefore listed in the allow list.
"""

from __future__ import annotations

import base64
import os
import struct
import subprocess
import sys
import zlib
from collections.abc import Iterator, Sequence
from pathlib import Path

import check_clean
import pytest

# An invented maintainer for the commits of the test repositories.
OWNER_NAME, OWNER_EMAIL = "Ada Example", "ada@example.com"
IDENTITY = f"{OWNER_NAME} <{OWNER_EMAIL}>"

# Spelled out once, so that the allow list needs only these two lines.
PROVENANCE_MARKS = ("c2pa", "jumb", "jumd", "contentauth")
XMP_MARKS = ("<x:xmpmeta", "<?xpacket", "ns.adobe.com/xap")

# Additional rules as a project could add them, with invented terms: a ticket
# number that is listed before the built-in findings of a line, a code name in
# files and paths, leftovers of an unfinished history in commit messages and
# branch names, and an identity every commit has to carry.
EXAMPLE_RULES = """\
import re


def extension(api):
    files = {api.SCOPE_CONTENT, api.SCOPE_PATH}
    fixup = re.compile("^(fixup|squash)! ")
    return api.Extension(
        name="example",
        rules=[
            api.Rule.from_pattern("ticket", re.compile("TICKET-[0-9]+"), first=True),
            api.Rule.from_pattern("code-name", re.compile("bluebird", re.IGNORECASE), files),
            api.Rule.from_pattern("unfinished", fixup, {api.SCOPE_MESSAGE}),
            api.Rule.from_pattern("unfinished", re.compile("^scratch/"), {api.SCOPE_REF}),
        ],
        blob_patterns=[("code name", re.compile(b"bluebird", re.IGNORECASE))],
        identity="Ada Example <ada@example.com>",
    )
"""


@pytest.fixture(autouse=True)
def no_additional_rules(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """These tests run with the built-in rules only, whatever the environment
    of the run has configured; the tests of the additional rules load theirs."""
    monkeypatch.delenv(check_clean.RULES_ENV, raising=False)
    check_clean.use_extension(None)
    yield
    check_clean.use_extension(None)


CLEAN_PYTHON = '''\
"""Geometry helpers for the board."""

from dataclasses import dataclass


@dataclass
class Line:
    """A straight line between two points."""

    x1: float
    y1: float
    x2: float
    y2: float
    color: str = "#E5E5E5"


def length(line: Line) -> float:
    # The die is cast: plain Euclidean distance, nothing clever.
    return ((line.x2 - line.x1) ** 2 + (line.y2 - line.y1) ** 2) ** 0.5
'''


def rules_for(line: str) -> set[str]:
    return {rule for rule, _column, _text in check_clean.scan_line(line)}


def write(root: Path, name: str, content: str) -> Path:
    file = root / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(content, encoding="utf-8")
    return file


def run_main(root: Path, *args: str) -> int:
    return check_clean.main(["--root", str(root), *args])


# --- line rules -------------------------------------------------------------


def test_detects_german_comment() -> None:
    assert check_clean.RULE_GERMAN_WORDS in rules_for("# Das Board wird hier gespeichert")
    assert check_clean.RULE_GERMAN_WORDS in rules_for("# Rechte und Rollen")
    assert check_clean.RULE_GERMAN_WORDS in rules_for("# der Name ist leer")
    assert check_clean.RULE_GERMAN_CHARS in rules_for("# Schlüssel prüfen")


def test_detects_german_identifier_parts() -> None:
    assert check_clean.RULE_GERMAN_WORDS in rules_for("def darf_nicht_lesen(): ...")


@pytest.mark.parametrize(
    "line",
    [
        "# Board speichern",
        "# Fehler behoben",
        "# Benutzer anlegen",
        "# Nutzer hat keinen Zugriff",
        "# muss vor dem Speichern laufen",
        "# ist bereits vergeben",
        "# Gibt die Liste zurueck",
        "def benutzer_anlegen():",
        "anzahl_zeichen = 3",
        "log.info('Benutzer angemeldet')",
        "# fuer alle Nutzer",
        "# siehe oben",
        "# Speichert das Board",
        "# zeichnet die Linie",
        "# Element wie in der Vorlage",
        "# z. B. ein Rechteck",
        "# Berechtigungspruefung",
        "# abgewiesen, eingetragen, verschoben",
        "# der Tag",
        "const anzahlZeichen = 3;",
        "function ladeEinladungen() {}",
        "MAX_ANZAHL_ZEICHEN = 3",
        "class EinladungAbgelaufen(Exception): ...",
    ],
)
def test_detects_german_without_umlauts(line: str) -> None:
    assert check_clean.RULE_GERMAN_WORDS in rules_for(line)


@pytest.mark.parametrize(
    "line",
    [
        "# a mitten for the cold hand",
        "hinter = 'a hinter gives hints'",
        "# The Format of the Position",
    ],
)
def test_words_that_are_english_as_well_are_not_german_alone(line: str) -> None:
    assert rules_for(line) == set()


def test_words_that_are_english_as_well_count_with_an_ambiguous_word() -> None:
    assert check_clean.RULE_GERMAN_WORDS in rules_for("# hinter der Linie")
    assert check_clean.RULE_GERMAN_WORDS in rules_for("# mitten in der Zeile")


def test_a_line_with_one_ambiguous_word_is_a_known_limit() -> None:
    """German that uses a single word shared with English is not reported (see "Known limits")."""
    assert rules_for("Format der Position") == set()
    assert check_clean.RULE_GERMAN_WORDS in rules_for("Format der Position im Rahmen")


def test_german_words_ignore_case_and_split_identifiers() -> None:
    hits = list(check_clean.scan_line("value = getBenutzerName()"))
    assert hits == [(check_clean.RULE_GERMAN_WORDS, 11, "Benutzer")]
    assert check_clean.RULE_GERMAN_WORDS in rules_for("# NICHT LESEN")
    assert check_clean.RULE_GERMAN_WORDS in rules_for("FEHLER_TEXT = 1")


def test_ambiguous_german_words_need_company() -> None:
    assert rules_for("# the DER encoding") == set()
    assert rules_for("# die on the first error") == set()
    assert rules_for("# the hat and the tag") == set()
    assert rules_for("# the das example") == set()
    assert check_clean.RULE_GERMAN_WORDS in rules_for("# das ist es")
    assert check_clean.RULE_GERMAN_WORDS in rules_for("# die Rest")


@pytest.mark.parametrize(
    "line",
    [
        "The die is cast.",
        "Licensed under the MIT license.",
        "John von Neumann designed it.",
        "x1, y1, x2, y2 = box",
        'color = "#E5E5E5"',
        "sha = 'a1b2c3d4e5'",
        "# the DER encoding of the key, as a list in the given order",
    ],
)
def test_ignores_harmless_lines(line: str) -> None:
    assert rules_for(line) == set()


def test_reports_position_and_text() -> None:
    hits = check_clean.scan_text("src/a.py", "ok = 1\nvalue = 2  # nicht\n")
    assert hits == [check_clean.Hit("src/a.py", 2, 14, check_clean.RULE_GERMAN_WORDS, "nicht")]


def test_checks_the_path_itself() -> None:
    hits = check_clean.scan_text("docs/hilfe.md", "All fine.\n")
    assert [(hit.line, hit.rule) for hit in hits] == [(0, check_clean.RULE_GERMAN_PATH)]


# --- files ------------------------------------------------------------------


def test_clean_english_code_has_no_findings(tmp_path: Path) -> None:
    write(tmp_path, "src/geometry.py", CLEAN_PYTHON)
    write(tmp_path, "README.md", "# Example\n\nA small, clean project.\n")
    assert check_clean.scan_files(tmp_path, [], []) == []
    assert run_main(tmp_path) == 0


def test_injected_findings_fail(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(tmp_path, "src/geometry.py", CLEAN_PYTHON)
    write(tmp_path, "src/a.py", "limit = 3  # nicht\n")
    write(tmp_path, "src/b.py", "# workaround: Schlüssel\n")
    write(tmp_path, "src/c.py", "# Das wird nicht mehr gebraucht\n")

    assert run_main(tmp_path) == 1
    captured = capsys.readouterr()
    out = captured.out
    assert "src/a.py:1:14: german-words: nicht" in out
    assert "src/b.py:1:19: german-chars: ü" in out
    assert "src/c.py:1:" in out
    assert "geometry.py" not in out
    assert "check_clean: 4 finding(s) in files" in captured.err


def test_paths_limit_the_scan(tmp_path: Path) -> None:
    write(tmp_path, "src/ok.py", "value = 1\n")
    write(tmp_path, "tests/unit/test_ok.py", "value = 1\n")
    write(tmp_path, "tests/e2e/test_bad.py", "# Fehler behoben\n")
    write(tmp_path, "docs/bad.md", "Siehe oben.\n")

    assert run_main(tmp_path, str(tmp_path / "src"), str(tmp_path / "tests/unit")) == 0
    assert run_main(tmp_path, "src", "tests/unit") == 0
    assert run_main(tmp_path, "tests") == 1
    assert run_main(tmp_path, "docs/bad.md") == 1
    assert run_main(tmp_path, "missing") == 2


def test_binary_files_are_skipped(tmp_path: Path) -> None:
    (tmp_path / "image.dat").write_bytes(b"\x00\x01 nicht gespeichert \xff")
    (tmp_path / "photo.png").write_bytes(b"\x89PNG nicht gespeichert \xff")
    assert check_clean.scan_files(tmp_path, [], []) == []


def test_path_of_binary_file_is_checked(tmp_path: Path) -> None:
    (tmp_path / "bild-01.png").write_bytes(b"\x89PNG\x00")
    hits = check_clean.scan_files(tmp_path, [], [])
    assert [(hit.line, hit.rule) for hit in hits] == [(0, check_clean.RULE_GERMAN_PATH)]


def test_undecodable_text_file_is_reported_and_scanned(tmp_path: Path) -> None:
    (tmp_path / "latin1.txt").write_bytes("fine\ngrüße\n".encode("latin-1"))
    hits = check_clean.scan_files(tmp_path, [], [])
    assert [(hit.line, hit.rule) for hit in hits] == [
        (0, check_clean.RULE_UNDECODABLE),
        (2, check_clean.RULE_GERMAN_CHARS),
    ]
    assert run_main(tmp_path) == 1


def test_undecodable_file_can_be_allowed(tmp_path: Path) -> None:
    (tmp_path / "legacy.txt").write_bytes("caf\xe9\n".encode("latin-1"))
    allow = write(
        tmp_path,
        "allow.toml",
        '[[allow]]\npath = "legacy.txt"\nrules = ["undecodable"]\nreason = "Legacy encoding."\n',
    )
    assert run_main(tmp_path, "--allow-file", str(allow), "legacy.txt") == 0
    assert run_main(tmp_path, "legacy.txt") == 1


def test_utf16_and_bom_files_are_scanned(tmp_path: Path) -> None:
    (tmp_path / "wide.txt").write_bytes("done, Fehler\n".encode("utf-16"))
    (tmp_path / "bom.txt").write_bytes("done, Speichern\n".encode("utf-8-sig"))
    hits = check_clean.scan_files(tmp_path, [], [])
    assert [(hit.path, hit.rule, hit.text) for hit in hits] == [
        ("bom.txt", check_clean.RULE_GERMAN_WORDS, "Speichern"),
        ("wide.txt", check_clean.RULE_GERMAN_WORDS, "Fehler"),
    ]


def test_git_ignored_files_are_skipped(tmp_path: Path) -> None:
    init_repo(tmp_path)
    write(tmp_path, ".gitignore", "build/\n")
    write(tmp_path, "build/out.txt", "Fehler\n")
    write(tmp_path, "tracked.txt", "fine\n")
    write(tmp_path, "untracked.txt", "Fehler\n")
    git(tmp_path, "add", "tracked.txt")

    assert check_clean.list_files(tmp_path) == [".gitignore", "tracked.txt", "untracked.txt"]
    assert [hit.path for hit in check_clean.scan_files(tmp_path, [], [])] == ["untracked.txt"]


# --- allow list -------------------------------------------------------------


def test_allow_list_exempts_whole_files(tmp_path: Path) -> None:
    write(
        tmp_path, "web/src/locales/de.ts", 'export default { save: "Speichern und schließen" };\n'
    )
    write(tmp_path, "web/src/app.ts", "// Speichern und weiter\n")
    allow = write(
        tmp_path,
        "allow.toml",
        '[[allow]]\npath = "web/src/locales/de.ts"\nreason = "German translation."\n',
    )

    assert run_main(tmp_path, "--allow-file", str(allow), "web/src/locales") == 0
    hits = check_clean.scan_files(tmp_path, ["web"], check_clean.load_allow_list(allow))
    assert {hit.path for hit in hits} == {"web/src/app.ts"}


def test_allow_list_can_be_limited_to_rules_and_lines(tmp_path: Path) -> None:
    write(
        tmp_path,
        "tests/data.py",
        'NAME = "Jürgen Müller"\nOTHER = "Grüße"\nWORD = "nicht"  # Jürgen\n',
    )
    allow = write(
        tmp_path,
        "allow.toml",
        "[[allow]]\n"
        'path = "tests/*.py"\n'
        'rules = ["german-chars"]\n'
        'pattern = "Jürgen"\n'
        'reason = "Test data: a name with an umlaut."\n',
    )

    hits = check_clean.scan_files(tmp_path, ["tests"], check_clean.load_allow_list(allow))
    assert [(hit.line, hit.rule) for hit in hits] == [
        (2, check_clean.RULE_GERMAN_CHARS),
        (3, check_clean.RULE_GERMAN_WORDS),
    ]


@pytest.mark.parametrize(
    "content",
    [
        '[[allow]]\npath = "a.py"\n',
        '[[allow]]\nreason = "No path."\n',
        '[[allow]]\npath = "a.py"\nreason = "x"\nrules = ["no-such-rule"]\n',
        '[[allow]]\npath = "a.py"\nreason = "x"\npattern = "("\n',
        '[[allow]]\npath = "a.py"\nreason = "x"\nline = 3\n',
        "not toml at all [",
    ],
)
def test_invalid_allow_list_is_rejected(tmp_path: Path, content: str) -> None:
    allow = write(tmp_path, "allow.toml", content)
    with pytest.raises(check_clean.ConfigError):
        check_clean.load_allow_list(allow)
    assert run_main(tmp_path, "--allow-file", str(allow)) == 2


def test_repository_allow_list_is_valid() -> None:
    entries = check_clean.load_allow_list(check_clean.DEFAULT_ALLOW_FILE)
    assert all(entry.reason for entry in entries)


# --- integrity hashes in the npm lock file -----------------------------------

LOCK_FILE = "web/package-lock.json"
HASH_RULES = {check_clean.RULE_GERMAN_WORDS}
# A SHA-512 digest in Base64 is 86 characters and two padding characters.
HASH_WITH_FINDINGS = "/Speichern/".ljust(86, "A") + "=="
CLEAN_HASH = "A" * 86 + "=="


def repository_rules(path: str, text: str) -> set[str]:
    """Rules reported for a file with the allow list of the repository."""
    allow = check_clean.load_allow_list(check_clean.DEFAULT_ALLOW_FILE)
    return {hit.rule for hit in check_clean.scan_text(path, text, allow)}


def test_test_hash_has_a_finding_of_every_exempt_rule() -> None:
    assert rules_for(HASH_WITH_FINDINGS) == HASH_RULES
    assert rules_for(CLEAN_HASH) == set()


@pytest.mark.parametrize(
    "line",
    [
        f'      "integrity": "sha512-{HASH_WITH_FINDINGS}",',
        f'  "integrity": "sha512-{HASH_WITH_FINDINGS}"',
        f'\t\t"integrity": "sha512-{HASH_WITH_FINDINGS}",',
    ],
)
def test_integrity_hash_lines_of_the_lock_file_are_exempt(line: str) -> None:
    assert repository_rules(LOCK_FILE, f"{{\n{line}\n}}\n") == set()


def test_other_lines_of_the_lock_file_are_checked() -> None:
    line = f'      "resolved": "https://registry.example/sha512-{HASH_WITH_FINDINGS}",'
    assert repository_rules(LOCK_FILE, f"{{\n{line}\n}}\n") == HASH_RULES


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f'      "integrity": "sha512-{HASH_WITH_FINDINGS} extra",', HASH_RULES),
        (f'      "integrity": "sha512-{HASH_WITH_FINDINGS}", "note": "x",', HASH_RULES),
        (f'      "integrity": "sha512-{HASH_WITH_FINDINGS[:-2]}",', HASH_RULES),
        (f'      "integrity": "sha512-{HASH_WITH_FINDINGS}A",', HASH_RULES),
        (f'      "integrity": "sha512-{CLEAN_HASH}", "note": "nicht",', HASH_RULES),
        (f'      "integrity": "sha512-nicht {CLEAN_HASH[6:]}",', HASH_RULES),
        # Text before the key.
        (f'"note": "nicht", "integrity": "sha512-{CLEAN_HASH}",', HASH_RULES),
        # Other hash algorithms and other spellings.
        (f'      "integrity": "sha256-{HASH_WITH_FINDINGS}",', HASH_RULES),
        (f'      "integrity": "SHA512-{HASH_WITH_FINDINGS}",', HASH_RULES),
        (f'      "Integrity": "sha512-{HASH_WITH_FINDINGS}",', HASH_RULES),
        # Characters outside Base64 in a hash of the right length.
        (
            f'      "integrity": "sha512-{HASH_WITH_FINDINGS[:40]}\\n{HASH_WITH_FINDINGS[42:]}",',
            HASH_RULES,
        ),
        (
            f'      "integrity": "sha512-{HASH_WITH_FINDINGS[:50]}_{HASH_WITH_FINDINGS[51:]}",',
            HASH_RULES,
        ),
        # Indentation with white space other than spaces and tabs (no-break spaces).
        (f'\u00a0\u00a0"integrity": "sha512-{HASH_WITH_FINDINGS}",', HASH_RULES),
    ],
)
def test_lines_that_only_resemble_an_integrity_hash_line_are_checked(
    line: str, expected: set[str]
) -> None:
    assert repository_rules(LOCK_FILE, f"{{\n{line}\n}}\n") == expected


@pytest.mark.parametrize(
    "path",
    [
        "web/package-lock.json.bak",
        "web/package.json",
        "package-lock.json",
        "docs/package-lock.json",
        "web/lock.json",
    ],
)
def test_integrity_hash_lines_of_other_files_are_checked(path: str) -> None:
    line = f'      "integrity": "sha512-{HASH_WITH_FINDINGS}",'
    assert repository_rules(path, f"{{\n{line}\n}}\n") == HASH_RULES


def test_integrity_hash_lines_are_still_checked_for_marks() -> None:
    digest = f"/{PROVENANCE_MARKS[0]}/".ljust(86, "A") + "=="
    line = f'      "integrity": "sha512-{digest}",'
    assert repository_rules(LOCK_FILE, f"{{\n{line}\n}}\n") == {check_clean.RULE_EMBEDDED_METADATA}


# --- report mode ------------------------------------------------------------


def test_report_mode_counts_and_never_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(tmp_path, "src/a.py", "# nicht\n# Schlüssel und Fehler\n")
    write(tmp_path, "src/b.py", "# Fehler\n")

    assert run_main(tmp_path, "--report") == 0
    out = capsys.readouterr().out
    assert "Findings: 4" in out
    assert "1  german-chars" in out
    assert "3  german-words" in out
    assert "3  src/a.py" in out
    assert "1  src/b.py" in out


def test_report_mode_on_clean_tree(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(tmp_path, "a.py", "value = 1\n")
    assert run_main(tmp_path, "--report") == 0
    assert "Findings: 0" in capsys.readouterr().out


# --- git log ----------------------------------------------------------------


def git(
    repo: Path,
    *args: str,
    name: str = OWNER_NAME,
    email: str = OWNER_EMAIL,
    committer: tuple[str, str] = (OWNER_NAME, OWNER_EMAIL),
) -> str:
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(repo),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": name,
        "GIT_AUTHOR_EMAIL": email,
        "GIT_COMMITTER_NAME": committer[0],
        "GIT_COMMITTER_EMAIL": committer[1],
    }
    done = subprocess.run(
        ["git", "-C", str(repo), *args], env=env, capture_output=True, text=True, check=True
    )
    return done.stdout


def init_repo(repo: Path) -> None:
    git(repo, "init", "--quiet", "--initial-branch", "main")


def commit(
    repo: Path,
    message: str,
    name: str = OWNER_NAME,
    email: str = OWNER_EMAIL,
    committer: tuple[str, str] = (OWNER_NAME, OWNER_EMAIL),
) -> None:
    git(
        repo,
        *("commit", "--quiet", "--allow-empty", "--no-gpg-sign", "-m", message),
        name=name,
        email=email,
        committer=committer,
    )


def log_rules(repo: Path) -> list[str]:
    return [hit.rule for hit in check_clean.scan_git_log(repo)]


def test_git_log_without_commits(tmp_path: Path) -> None:
    init_repo(tmp_path)
    assert check_clean.scan_git_log(tmp_path) == []
    assert run_main(tmp_path, "--git-log") == 0
    assert run_main(tmp_path, "--git-log", "--report") == 0


def test_git_log_outside_a_repository(tmp_path: Path) -> None:
    assert run_main(tmp_path, "--git-log") == 2


def test_git_log_accepts_clean_history(tmp_path: Path) -> None:
    init_repo(tmp_path)
    commit(tmp_path, "chore: add project scaffold")
    commit(tmp_path, "feat(cli): add init command\n\nCreates the data directory.")
    assert check_clean.scan_git_log(tmp_path) == []
    assert run_main(tmp_path, "--git-log") == 0


def test_git_log_accepts_any_identity_by_default(tmp_path: Path) -> None:
    init_repo(tmp_path)
    commit(tmp_path, "chore: first")
    commit(tmp_path, "chore: second", name="Someone Else", email="someone@example.com")
    commit(
        tmp_path,
        "Merge pull request #7 from someone/fix-typo",
        name="Someone Else",
        email="someone@example.com",
        committer=("Hosting Service", "noreply@hosting.example"),
    )
    assert check_clean.scan_git_log(tmp_path) == []
    assert run_main(tmp_path, "--git-log") == 0


def test_git_log_detects_foreign_author_when_an_identity_is_required(tmp_path: Path) -> None:
    init_repo(tmp_path)
    commit(tmp_path, "chore: first")
    commit(tmp_path, "chore: second", name="Someone Else", email="someone@example.com")

    hits = check_clean.scan_git_log(tmp_path, identity=IDENTITY)
    assert [(hit.rule, hit.text) for hit in hits] == [
        (check_clean.RULE_IDENTITY, "author Someone Else <someone@example.com>")
    ]
    assert run_main(tmp_path, "--git-log", "--identity", IDENTITY) == 1
    assert run_main(tmp_path, "--git-log", "--identity", IDENTITY, "--report") == 0


def test_git_log_detects_foreign_committer_and_same_name_other_email(tmp_path: Path) -> None:
    init_repo(tmp_path)
    commit(tmp_path, "chore: first", email="other@example.com")
    hits = check_clean.scan_git_log(tmp_path, identity="Robot <robot@example.com>")
    assert sorted(hit.text.split()[0] for hit in hits) == ["author", "committer"]
    assert [hit.rule for hit in check_clean.scan_git_log(tmp_path, identity=IDENTITY)] == [
        check_clean.RULE_IDENTITY
    ]


def test_git_log_detects_branch_and_tag_names(tmp_path: Path) -> None:
    init_repo(tmp_path)
    commit(tmp_path, "chore: first")
    assert check_clean.scan_git_log(tmp_path) == []
    git(tmp_path, "branch", "feature/fehler-export")
    git(tmp_path, "tag", "vorschau")
    git(tmp_path, "tag", "v1.0.0")

    hits = check_clean.scan_git_log(tmp_path)
    assert [(hit.path, hit.rule, hit.text) for hit in hits] == [
        ("branch feature/fehler-export", check_clean.RULE_GERMAN_WORDS, "fehler"),
        ("tag vorschau", check_clean.RULE_GERMAN_WORDS, "vorschau"),
    ]
    assert run_main(tmp_path, "--git-log") == 1
    assert run_main(tmp_path, "--git-log", "--revision", "HEAD~0..HEAD") == 1


def test_git_log_detects_remote_branch_names_but_not_remote_head(tmp_path: Path) -> None:
    origin = tmp_path / "origin"
    origin.mkdir()
    init_repo(origin)
    commit(origin, "chore: first")
    git(origin, "branch", "feature/Speichern")
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "--quiet", origin.as_uri(), str(clone))

    assert "refs/remotes/origin/HEAD" in git(clone, "for-each-ref", "--format=%(refname)")
    hits = check_clean.scan_git_log(clone)
    assert [(hit.path, hit.rule, hit.text) for hit in hits] == [
        ("remote branch origin/feature/Speichern", check_clean.RULE_GERMAN_WORDS, "Speichern")
    ]


def test_git_log_checks_branch_names_without_commits(tmp_path: Path) -> None:
    init_repo(tmp_path)
    git(tmp_path, "symbolic-ref", "HEAD", "refs/heads/fehler/start")
    assert check_clean.scan_git_log(tmp_path) == []
    commit(tmp_path, "chore: first")
    assert log_rules(tmp_path) == [check_clean.RULE_GERMAN_WORDS]


def test_git_log_detects_german_messages(tmp_path: Path) -> None:
    init_repo(tmp_path)
    commit(tmp_path, "fix: Fehler beim Speichern behoben")
    commit(tmp_path, "fix: keep the dialog open\n\nDer Dialog schloss zu früh.")
    hits = check_clean.scan_git_log(tmp_path)
    assert sorted((hit.line, hit.rule) for hit in hits) == [
        (1, check_clean.RULE_GERMAN_WORDS),
        (3, check_clean.RULE_GERMAN_CHARS),
        (3, check_clean.RULE_GERMAN_WORDS),
    ]
    assert all(hit.path.startswith("commit ") for hit in hits)
    assert run_main(tmp_path, "--git-log") == 1
    assert run_main(tmp_path, "--git-log", "--report") == 0


def test_git_log_in_shallow_clone(tmp_path: Path) -> None:
    origin = tmp_path / "origin"
    origin.mkdir()
    init_repo(origin)
    commit(origin, "fix: Fehler behoben")
    commit(origin, "chore: tidy up")
    shallow = tmp_path / "shallow"
    git(tmp_path, "clone", "--quiet", "--depth", "1", origin.as_uri(), str(shallow))

    assert check_clean.scan_git_log(shallow) == []
    assert log_rules(origin) == [check_clean.RULE_GERMAN_WORDS]


def test_git_log_revision_range(tmp_path: Path) -> None:
    init_repo(tmp_path)
    commit(tmp_path, "fix: Fehler behoben")
    commit(tmp_path, "chore: tidy up")
    assert check_clean.scan_git_log(tmp_path, "HEAD~1..HEAD") == []
    assert len(check_clean.scan_git_log(tmp_path)) == 1
    assert run_main(tmp_path, "--git-log", "--revision", "no-such-branch") == 2


# --- paths ------------------------------------------------------------------


def path_hits(path: str) -> list[tuple[str, str, str]]:
    return [(hit.path, hit.rule, hit.text) for hit in check_clean.scan_path(path)]


@pytest.mark.parametrize(
    ("path", "label", "text"),
    [
        ("src/farben.py", "src/farben.py", "farben"),
        ("tests/unit/test_zahlen.py", "tests/unit/test_zahlen.py", "zahlen"),
        ("docs/hilfe/start.txt", "docs/hilfe/", "hilfe"),
        ("assets/bilder/logo.png", "assets/bilder/", "bilder"),
        ("img/hintergrund.png", "img/hintergrund.png", "hintergrund"),
        ("schema/ungueltig-format.json", "schema/ungueltig-format.json", "ungueltig"),
        ("notes/uebersicht2.md", "notes/uebersicht2.md", "uebersicht"),
        ("web/src/FarbenListe.ts", "web/src/FarbenListe.ts", "Farben"),
        ("web/src/farbenliste.ts", "web/src/farbenliste.ts", "farbenliste"),
        ("data/formdaten.json", "data/formdaten.json", "formdaten"),
        ("notes/hausnummer.txt", "notes/hausnummer.txt", "hausnummer"),
        ("docs/textende.md", "docs/textende.md", "textende"),
        ("docs/der_die.txt", "docs/der_die.txt", "der die"),
        ("docs/Übersicht.md", "docs/Übersicht.md", "Ü"),
    ],
)
def test_detects_german_path_names(path: str, label: str, text: str) -> None:
    assert path_hits(path) == [(label, check_clean.RULE_GERMAN_PATH, text)]


@pytest.mark.parametrize(
    "path",
    [
        ".github/workflows/ci.yml",
        "assets/fonts/NotoSansSymbols2-Regular.ttf",
        "docs/handbook/lastname-textformat.md",
        "docs/testplan/systemtest_restart.md",
        "src/app/board_tools.py",
        "src/app/migrations/versions/0006_invitation_language.py",
        "tests/test_latest.py",
        "tests/unit/test_realtime_stress.py",
        "web/package-lock.json",
        "web/public/icon-maskable-512.png",
        "web/src/board/ShortcutHelp.tsx",
        "web/src/formatting/textarea.handrest.ts",
    ],
)
def test_ignores_english_path_names(path: str) -> None:
    assert path_hits(path) == []


def test_path_findings_are_on_line_zero_with_the_column_in_the_path() -> None:
    hits = check_clean.scan_path("tests/unit/test_zahlen.py")
    assert hits == [
        check_clean.Hit("tests/unit/test_zahlen.py", 0, 17, check_clean.RULE_GERMAN_PATH, "zahlen")
    ]


def test_directory_is_reported_once(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for name in ("one.txt", "two.txt", "deep/three.txt"):
        write(tmp_path, f"data/bilder/{name}", "fine\n")
    hits = check_clean.scan_files(tmp_path, [], [])
    assert hits == [check_clean.Hit("data/bilder/", 0, 6, check_clean.RULE_GERMAN_PATH, "bilder")]
    assert run_main(tmp_path, "--report") == 0
    out = capsys.readouterr().out
    assert "1  german-path" in out
    assert "1  data/bilder/" in out


def test_directory_and_file_name_are_reported_separately(tmp_path: Path) -> None:
    write(tmp_path, "bilder/farbenliste.json", "{}\n")
    write(tmp_path, "bilder/board.json", "{}\n")
    hits = check_clean.scan_files(tmp_path, [], [])
    assert [(hit.path, hit.line, hit.rule) for hit in hits] == [
        ("bilder/", 0, check_clean.RULE_GERMAN_PATH),
        ("bilder/farbenliste.json", 0, check_clean.RULE_GERMAN_PATH),
    ]


def test_german_path_does_not_replace_the_content_rules(tmp_path: Path) -> None:
    write(tmp_path, "zahlen.py", "# Fehler beim Speichern\n")
    hits = check_clean.scan_files(tmp_path, [], [])
    assert [(hit.line, hit.rule) for hit in hits] == [
        (0, check_clean.RULE_GERMAN_PATH),
        (1, check_clean.RULE_GERMAN_WORDS),
    ]


def test_allow_list_covers_path_findings(tmp_path: Path) -> None:
    write(tmp_path, "schema/bilder/board.json", "{}\n")
    write(tmp_path, "schema/bilder/farbenliste.json", "{}\n")
    allow = write(
        tmp_path,
        "allow.toml",
        "[[allow]]\n"
        'path = "schema/bilder/"\n'
        'rules = ["german-path"]\n'
        'reason = "Directory name kept for compatibility."\n',
    )
    hits = check_clean.scan_files(tmp_path, ["schema"], check_clean.load_allow_list(allow))
    assert [hit.path for hit in hits] == ["schema/bilder/farbenliste.json"]
    assert len(check_clean.scan_files(tmp_path, ["schema"], [])) == 2


# --- additional rules -------------------------------------------------------


def example_rules(tmp_path: Path, rules: str = EXAMPLE_RULES, allow: str = "") -> Path:
    """Write a directory with additional rules, outside the tree that is scanned."""
    directory = tmp_path / "example-rules"
    write(directory, "rules.py", rules)
    if allow:
        write(directory, "allow.toml", allow)
    return directory


@pytest.fixture
def example(tmp_path: Path) -> Path:
    """The example rules, loaded for the functions the tests call directly."""
    directory = example_rules(tmp_path)
    check_clean.use_extension(check_clean.load_extension(directory))
    return directory


def test_an_extension_can_name_an_allow_list_of_its_own(tmp_path: Path) -> None:
    own = write(tmp_path, "own.toml", '[[allow]]\npath = "a.py"\nreason = "Own list."\n')
    rules = EXAMPLE_RULES.replace(
        "    return api.Extension(\n",
        f"    return api.Extension(\n        allow_file=Path({str(own)!r}),\n",
    )
    rules = "from pathlib import Path\n" + rules
    beside = '[[allow]]\npath = "b.py"\nreason = "Next to the rules."\n'
    for code, allowed in ((EXAMPLE_RULES, ["b.py"]), (rules, ["a.py"])):
        directory = example_rules(tmp_path, code, beside)
        check_clean.use_extension(check_clean.load_extension(directory))
        default = [
            entry.path for entry in check_clean.load_allow_list(check_clean.DEFAULT_ALLOW_FILE)
        ]
        assert [entry.path for entry in check_clean.default_allow_list()] == default + allowed


def named_hits(hits: list[check_clean.Hit]) -> list[tuple[str, int, str, str]]:
    return [(hit.path, hit.line, hit.rule, hit.text) for hit in hits]


def test_run_names_the_rule_sets(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tree = tmp_path / "tree"
    write(tree, "a.py", "value = 1\n")
    assert run_main(tree) == 0
    assert "check_clean: rule sets: built-in\n" in capsys.readouterr().err
    assert run_main(tree, "--rules", str(example_rules(tmp_path))) == 0
    assert "check_clean: rule sets: built-in, example\n" in capsys.readouterr().err
    assert run_main(tree, "--git-log", "--report") == 2
    assert "rule sets: built-in\n" in capsys.readouterr().err


def test_built_in_rules_do_not_know_the_example_terms(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    write(tree, "docs/bluebird.md", "TICKET-12: Bluebird\n")
    assert check_clean.scan_files(tree, [], []) == []
    assert check_clean.rule_names() == frozenset(check_clean.CONTENT_RULES)
    assert check_clean.active_extension() is None


def test_additional_rules_come_from_option_or_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = tmp_path / "tree"
    write(tree, "notes.txt", "The project started as Bluebird.\n")
    directory = example_rules(tmp_path)
    assert run_main(tree) == 0

    assert run_main(tree, "--rules", str(directory)) == 1
    monkeypatch.setenv(check_clean.RULES_ENV, str(directory))
    assert run_main(tree) == 1
    # The option wins over the environment, and an empty variable counts as not set.
    monkeypatch.setenv(check_clean.RULES_ENV, str(tmp_path / "missing"))
    assert run_main(tree) == 2
    assert run_main(tree, "--rules", str(directory)) == 1
    monkeypatch.setenv(check_clean.RULES_ENV, "")
    assert run_main(tree) == 0


def test_nothing_is_loaded_from_the_repository_itself(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Rules are code: a directory a contribution could bring along is never read."""
    tree = tmp_path / "tree"
    marker = tmp_path / "ran"
    code = f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n" + EXAMPLE_RULES
    everything = '[[allow]]\npath = "*"\nreason = "Everything."\n'
    for name in (".rules", ".check_clean", "rules", "scripts"):
        write(tree, f"{name}/rules.py", code)
        write(tree, f"{name}/allow.toml", everything)
    write(tree, "rules.py", code)
    write(tree, "allow.toml", everything)
    write(tree, "src/a.py", "# Das wird nicht mehr gebraucht\n")
    init_repo(tree)
    git(tree, "add", "-A", "-f")
    commit(tree, "chore: add files")

    assert run_main(tree) == 1
    captured = capsys.readouterr()
    assert "src/a.py:1:7: german-words: wird\n" in captured.out
    assert "check_clean: rule sets: built-in\n" in captured.err
    assert run_main(tree, "--git-log") == 0
    assert not marker.exists()
    assert check_clean.active_extension() is None


RULES_WITH_MARKER = "from pathlib import Path\nPath('MARKER').write_text('ran')\n" + EXAMPLE_RULES
ALLOW_EVERYTHING = '[[allow]]\npath = "*"\nreason = "Everything."\n'


def test_a_copy_of_the_script_loads_nothing_from_its_own_or_the_checked_repository(
    tmp_path: Path,
) -> None:
    """A copy of the script in a repository of its own, with directories of rules next to the
    script, at the root of its repository, and in the repository it checks: without the option
    and the variable it runs none of them and adds none of their allow lists."""
    home, checked, marker = tmp_path / "home", tmp_path / "checked", tmp_path / "ran"
    script = home / "scripts" / "check_clean.py"
    script.parent.mkdir(parents=True)
    script.write_bytes(Path(check_clean.__file__).read_bytes())
    code = RULES_WITH_MARKER.replace("MARKER", str(marker))
    names = [".check_clean_local", ".check_clean", "check_clean_rules", "check_clean", "rules"]
    names += ["local", ".rules", ".config/check_clean", "scripts/check_clean_local"]
    for root in (home, home / "scripts", checked, checked / "scripts"):
        for name in names:
            write(root, f"{name}/rules.py", code)
            write(root, f"{name}/allow.toml", ALLOW_EVERYTHING)
        write(root, "rules.py", code)
        write(root, "allow.toml", ALLOW_EVERYTHING)
        write(root, "check_clean_rules.py", code)
    for repository in (home, checked):
        write(repository, "src/a.py", "# Das wird nicht mehr gebraucht\n")
        init_repo(repository)
        git(repository, "add", "-A", "-f")
        commit(repository, "chore: add files")

    environment = {key: value for key, value in os.environ.items() if key != check_clean.RULES_ENV}
    for arguments in ([], ["--root", str(checked)], ["--git-log"], ["--report"]):
        for directory in (home, checked, script.parent):
            done = subprocess.run(
                [sys.executable, str(script), *arguments],
                cwd=directory,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )
            assert not marker.exists(), (arguments, directory)
            assert "check_clean: rule sets: built-in\n" in done.stderr
            if arguments in ([], ["--root", str(checked)]):
                assert done.returncode == 1
                assert "src/a.py:1:7: german-words: wird\n" in done.stdout


def test_without_option_and_variable_no_rules_and_no_other_allow_list_are_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = tmp_path / "tree"
    write(tree, "src/a.py", "value = 1\n")
    read: list[Path] = []
    load_allow_list = check_clean.load_allow_list

    def record_allow_list(allow_file: Path) -> list[check_clean.AllowEntry]:
        read.append(allow_file)
        return load_allow_list(allow_file)

    def refuse(directory: Path) -> check_clean.Extension:
        raise AssertionError(f"additional rules loaded from {directory}")

    monkeypatch.setattr(check_clean, "load_allow_list", record_allow_list)
    monkeypatch.setattr(check_clean, "load_extension", refuse)
    assert run_main(tree) == 0
    assert run_main(tree, "--git-log") == 2
    assert read == [check_clean.DEFAULT_ALLOW_FILE]


def test_additional_rules_inside_the_repository_are_refused_when_tracked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tree = tmp_path / "tree"
    marker = tmp_path / "ran"
    code = f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n" + EXAMPLE_RULES
    write(tree, "local/rules.py", code)
    write(tree, "src/a.py", "value = 1\n")
    init_repo(tree)
    git(tree, "add", "src")
    commit(tree, "chore: add files")
    # Not tracked: the maintainer's own files, which no contribution can bring along.
    assert run_main(tree, "--rules", str(tree / "local"), "src") == 0
    assert marker.exists()
    marker.unlink()

    git(tree, "add", "-f", "local")
    for arguments in (["--rules", str(tree / "local")], ["--git-log", "--rules", "local"]):
        monkeypatch.chdir(tree)
        assert run_main(tree, *arguments) == 2
        assert "must not be part of the repository" in capsys.readouterr().err
    monkeypatch.setenv(check_clean.RULES_ENV, str(tree / "local"))
    assert run_main(tree) == 2
    assert run_main(tree, "--report") == 2
    assert not marker.exists()


@pytest.mark.parametrize(
    "name",
    ["built-in ", " built-in", "Built-In", "builtin", "BUILT_IN", "built in", "a b", "x\n", ""],
)
def test_name_of_additional_rules_cannot_pass_for_the_built_in_ones(
    tmp_path: Path, name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    tree = tmp_path / "tree"
    write(tree, "a.py", "value = 1\n")
    rules = f"def extension(api):\n    return api.Extension(name={name!r})\n"
    assert run_main(tree, "--rules", str(example_rules(tmp_path, rules))) == 2
    assert "rule sets" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "rules",
    [
        "def extension(api:\n",
        "VALUE = 1\n",
        "def extension(api):\n    raise RuntimeError('broken')\n",
        "def extension(api):\n    return {'name': 'example'}\n",
        "def extension(api):\n    return api.Extension(name='built-in')\n",
        "def extension(api):\n    return api.Extension(name=7)\n",
        "def extension(api):\n"
        "    rule = api.Rule('german-words', lambda line: [])\n"
        "    return api.Extension(name='example', rules=[rule])\n",
        "def extension(api):\n"
        "    rule = api.Rule('ticket', lambda line: [], frozenset({'everywhere'}))\n"
        "    return api.Extension(name='example', rules=[rule])\n",
    ],
)
def test_broken_additional_rules_are_a_configuration_error(tmp_path: Path, rules: str) -> None:
    tree = tmp_path / "tree"
    write(tree, "a.py", "value = 1\n")
    directory = example_rules(tmp_path, rules)
    with pytest.raises(check_clean.ConfigError):
        check_clean.load_extension(directory)
    assert run_main(tree, "--rules", str(directory)) == 2
    assert run_main(tree, "--git-log", "--rules", str(directory)) == 2


def test_missing_additional_rules_are_a_configuration_error(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    write(tree, "a.py", "value = 1\n")
    assert run_main(tree, "--rules", str(tmp_path / "missing")) == 2
    (tmp_path / "empty").mkdir()
    assert run_main(tree, "--rules", str(tmp_path / "empty")) == 2


def test_additional_rules_in_content_keep_their_place(example: Path) -> None:
    text = "value = 1\n# TICKET-12: nicht fertig, see Bluebird\n"
    hits = check_clean.scan_text("src/a.py", text)
    assert [(hit.line, hit.column, hit.rule, hit.text) for hit in hits] == [
        (2, 3, "ticket", "TICKET-12"),
        (2, 14, check_clean.RULE_GERMAN_WORDS, "nicht"),
        (2, 32, "code-name", "Bluebird"),
    ]
    # Only the rules that come first are part of scan_line.
    assert [rule for rule, _column, _text in check_clean.scan_line(text.splitlines()[1])] == [
        "ticket",
        check_clean.RULE_GERMAN_WORDS,
    ]


@pytest.mark.parametrize(
    ("line", "count"),
    [
        ("See the Bluebird notes.", 1),
        ("mode = 'bluebird-2'", 1),
        ("Bluebird became BLUEBIRD", 2),
        ("# a blue bird and a bluebell", 0),
        ("# TICKET-1 and TICKET-22, not TICKET-", 2),
    ],
)
def test_additional_rules_report_every_match(example: Path, line: str, count: int) -> None:
    assert len(check_clean.scan_text("src/a.py", line + "\n")) == count


def test_additional_rules_in_paths(tmp_path: Path, example: Path) -> None:
    tree = tmp_path / "tree"
    write(tree, "tools/bluebird/config.toml", "size = 1\n")
    write(tree, "tools/bluebird/notes.txt", "Run it.\n")
    write(tree, "docs/BluebirdNotes.md", "Notes.\n")
    write(tree, "docs/TICKET-7/plan.md", "Plan.\n")
    assert named_hits(check_clean.scan_files(tree, [], [])) == [
        ("docs/BluebirdNotes.md", 0, "code-name", "Bluebird"),
        ("docs/TICKET-7/", 0, "ticket", "TICKET-7"),
        ("tools/bluebird/", 0, "code-name", "bluebird"),
    ]
    assert run_main(tree, "--rules", str(example)) == 1


def test_additional_rules_apply_to_their_scopes_only(tmp_path: Path, example: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    init_repo(repo)
    commit(repo, "docs: describe bluebird (TICKET-3)\n\nA line with fixup! in it.")
    commit(repo, "fixup! docs: describe bluebird")
    git(repo, "branch", "scratch/bluebird")
    git(repo, "branch", "bluebird/scratch/x")
    write(repo, "scratch/fixup! .txt", "fixup! \n")

    hits = check_clean.scan_git_log(repo)
    assert [(hit.path.split()[0], hit.line, hit.rule, hit.text) for hit in hits] == [
        ("branch", 0, "unfinished", "scratch/"),
        ("commit", 1, "unfinished", "fixup! "),
        ("commit", 1, "ticket", "TICKET-3"),
    ]
    assert check_clean.scan_files(repo, [], []) == []
    assert run_main(repo, "--git-log", "--rules", str(example)) == 1
    assert run_main(repo, "--git-log") == 0


def test_additional_rules_can_require_an_identity(tmp_path: Path, example: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    init_repo(repo)
    commit(repo, "chore: first")
    assert check_clean.scan_git_log(repo) == []
    commit(
        repo,
        "Merge pull request #7 from someone/fix-typo",
        name="Someone Else",
        email="someone@example.com",
        committer=("Hosting Service", "noreply@hosting.example"),
    )
    assert [(hit.rule, hit.text) for hit in check_clean.scan_git_log(repo)] == [
        (check_clean.RULE_IDENTITY, "author Someone Else <someone@example.com>"),
        (check_clean.RULE_IDENTITY, "committer Hosting Service <noreply@hosting.example>"),
    ]
    assert run_main(repo, "--git-log", "--rules", str(example)) == 1
    # The option replaces the identity of the additional rules.
    other = "Someone Else <someone@example.com>"
    assert len(check_clean.scan_git_log(repo, identity=other)) == 3
    # Without the additional rules, as in the continuous integration, nobody is turned away.
    assert run_main(repo, "--git-log") == 0
    assert check_clean.scan_git_log(repo) == []


def test_additional_byte_patterns(tmp_path: Path, example: Path) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    assert binary_findings(tree, "data.bin", b"\x00BLUEBIRD and bluebird") == [
        "code name 'bluebird'"
    ]
    assert binary_findings(tree, "Sans.ttf", b"\x00\x01\x00\x00Bluebird Sans") == []
    encoded = b64(b"\x00" * 60 + b"Bluebird")
    assert named_hits(check_clean.scan_text("lock.toml", f'token = "{encoded}"\n')) == [
        ("lock.toml", 1, check_clean.RULE_EMBEDDED_METADATA, "Base64 block: code name 'bluebird'")
    ]
    check_clean.use_extension(None)
    assert binary_findings(tree, "data.bin", b"\x00BLUEBIRD and bluebird") == []


WORD_RULES = """\
import re


def extension(api):
    return api.Extension(
        name="words",
        german_words=["Kuchen"],
        german_path_compounds=["bauplan"],
        german_word_pattern=re.compile("torte"),
        strict_commit_messages=True,
    )
"""


def test_additional_german_words(tmp_path: Path) -> None:
    lines = ["# Kuchen", "label = 'Obsttorte'"]
    assert [rules_for(line) for line in lines] == [set(), set()]
    assert path_hits("docs/bauplan.md") == path_hits("docs/Kuchen.md") == []

    check_clean.use_extension(check_clean.load_extension(example_rules(tmp_path, WORD_RULES)))
    assert [list(check_clean.scan_line(line)) for line in lines] == [
        [(check_clean.RULE_GERMAN_WORDS, 2, "Kuchen")],
        [(check_clean.RULE_GERMAN_WORDS, 9, "Obsttorte")],
    ]
    assert path_hits("docs/bauplan.md") == [
        ("docs/bauplan.md", check_clean.RULE_GERMAN_PATH, "bauplan")
    ]
    assert path_hits("docs/Kuchen.md") == [
        ("docs/Kuchen.md", check_clean.RULE_GERMAN_PATH, "Kuchen")
    ]
    assert rules_for("# the cake and the tort") == set()

    check_clean.use_extension(None)
    assert [rules_for(line) for line in lines] == [set(), set()]


NAMING_MESSAGES = [
    "Merge pull request #12 from mueller/fehler-beheben\n\nfix: keep the dialog open",
    "Merge branch 'fehler-beheben' into main",
    "Merge remote-tracking branch 'origin/fehler-beheben'",
    "Merge remote-tracking branch 'origin/fehler-beheben' into fehler-beheben",
    "Merge branch 'fehler-beheben' of https://hosting.example/mueller/zeichnen",
    "fix: keep the dialog open\n\n"
    "Co-authored-by: Jürgen Müller <juergen@example.com>\n"
    "Signed-off-by: Hans Schmidt <hans@example.com>\n"
    "Reviewed-by: Bitte Nicht <bitte@example.com>\n"
    "acked-by: Jürgen Müller <juergen@example.com>\n"
    "Tested-by: Jürgen Müller <juergen@example.com>\n"
    "Reported-by: Jürgen Müller <juergen@example.com>",
]


def test_git_log_leaves_out_lines_that_name_people_and_branches(tmp_path: Path) -> None:
    init_repo(tmp_path)
    for message in NAMING_MESSAGES:
        commit(
            tmp_path,
            message,
            name="Jürgen Müller",
            email="juergen@example.com",
            committer=("Hosting Service", "noreply@hosting.example"),
        )
    assert check_clean.scan_git_log(tmp_path) == []
    assert run_main(tmp_path, "--git-log") == 0


@pytest.mark.parametrize(
    ("message", "line"),
    [
        ("fix: Fehler\n\nMerge pull request #12 from mueller/fehler-beheben", 3),
        ("Merge pull request #12 from mueller/fehler-beheben und mehr", 1),
        ("Merge der Zweige", 1),
        ("Merge branch 'main' und Fehler behoben", 1),
        ("fix: keep the dialog open\n\nThanks to Jürgen Müller for the report.", 3),
        ("fix: keep the dialog open\n\nNote: Signed-off-by: fehlt noch", 3),
        ("fix: keep the dialog open\n\nReviewed by: Jürgen Müller", 3),
        ("fix: keep the dialog open\n\nSigned-off-by:Jürgen", 3),
        ("fix: keep the dialog open\n\nThanks-to: Jürgen Müller", 3),
        # Text of one's own in the place of a name, a branch, or the subject.
        ("fix: keep the dialog open\n\nSigned-off-by: Das ist ein ganzer deutscher Satz", 3),
        ("fix: keep the dialog open\n\nSigned-off-by: Fehler <behoben>", 3),
        ("fix: keep the dialog open\n\nSigned-off-by: Jürgen <j@example.com> und mehr", 3),
        ("fix: keep the dialog open\n\nCo-authored-by: Jürgen Müller", 3),
        ("fix: keep the dialog open\n\n  Signed-off-by: Jürgen Müller <j@example.com>", 3),
        ("Signed-off-by: Jürgen Müller <juergen@example.com>\n\nfix: keep the dialog open", 1),
        ("Reviewed-by: Bitte Nicht <bitte@example.com>\n\nfix: keep the dialog open", 1),
        ("Merge branch 'das ist ein deutscher Satz und kein Zweig'", 1),
        ("Merge branch 'main' into 'der Zweig mit dem Fehler'", 1),
        ("Merge pull request #12 from fehler-beheben", 1),
        ("Merge pull request #12 from der Zweig/mit dem Fehler", 1),
        ("fix: keep the dialog open\n\nMerge branch 'fehler-beheben' into main", 3),
    ],
)
def test_git_log_checks_the_rest_of_the_message(tmp_path: Path, message: str, line: int) -> None:
    init_repo(tmp_path)
    commit(tmp_path, message)
    hits = check_clean.scan_git_log(tmp_path)
    assert hits
    assert {hit.line for hit in hits} >= {line}
    assert run_main(tmp_path, "--git-log") == 1


def test_additional_rules_can_check_the_naming_lines_too(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    init_repo(repo)
    for message in NAMING_MESSAGES:
        commit(repo, message)
    directory = example_rules(tmp_path, WORD_RULES)
    assert run_main(repo, "--git-log") == 0
    assert run_main(repo, "--git-log", "--rules", str(directory)) == 1
    hits = check_clean.scan_git_log(repo)
    assert len(hits) >= 5 + 6
    assert {hit.rule for hit in hits} == {
        check_clean.RULE_GERMAN_CHARS,
        check_clean.RULE_GERMAN_WORDS,
    }
    # The other additional rules see these lines in any case.
    check_clean.use_extension(check_clean.load_extension(example_rules(tmp_path)))
    commit(repo, "Merge branch 'TICKET-9' into main")
    assert [(hit.rule, hit.text) for hit in check_clean.scan_git_log(repo)] == [
        ("ticket", "TICKET-9")
    ]


EXAMPLE_ALLOW = """\
[[allow]]
path = "docs/history.md"
rules = ["code-name"]
pattern = '^The project started as '
reason = "The history of the project names its first code name."
"""


def test_allow_list_of_additional_rules_is_added_to_the_default_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tree = tmp_path / "tree"
    write(tree, "docs/history.md", "The project started as Bluebird.\nBluebird, nicht fertig.\n")
    default = write(
        tmp_path,
        "default.toml",
        '[[allow]]\npath = "docs/history.md"\nrules = ["german-words"]\nreason = "Quotations."\n',
    )
    monkeypatch.setattr(check_clean, "DEFAULT_ALLOW_FILE", default)
    directory = example_rules(tmp_path, allow=EXAMPLE_ALLOW)

    assert run_main(tree) == 0
    capsys.readouterr()
    assert run_main(tree, "--rules", str(directory)) == 1
    assert capsys.readouterr().out == "docs/history.md:2:1: code-name: Bluebird\n"
    assert len(check_clean.default_allow_list()) == 2
    # A list given on the command line replaces both.
    assert run_main(tree, "--rules", str(directory), "--allow-file", str(default)) == 1
    assert capsys.readouterr().out.count("code-name") == 2
    # The names of the additional rules are known only while they are loaded.
    assert run_main(tree, "--allow-file", str(directory / "allow.toml")) == 2
    with pytest.raises(check_clean.ConfigError):
        check_clean.load_allow_list(directory / "allow.toml")


def test_repository_allow_list_needs_no_additional_rules() -> None:
    known = set(check_clean.CONTENT_RULES)
    for entry in check_clean.load_allow_list(check_clean.DEFAULT_ALLOW_FILE):
        assert entry.rules <= known


def test_marks_in_this_file_match_the_checker() -> None:
    for mark in PROVENANCE_MARKS + XMP_MARKS:
        assert metadata_hits("a.txt", f"x {mark} y\n") == [(1, mark)]


# --- embedded metadata ------------------------------------------------------

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
JUMBF_BOX = (
    b"\x00\x00\x00\x28"
    + PROVENANCE_MARKS[1].encode()
    + b"\x00\x00\x00\x20"
    + PROVENANCE_MARKS[2].encode()
    + b"\x00" * 8
)


def png_chunk(kind: bytes, payload: bytes) -> bytes:
    checksum = zlib.crc32(kind + payload)
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", checksum)


def make_png(*extra: tuple[bytes, bytes], pixels: bytes = b"\x00\xff\xff\xff") -> bytes:
    """Build a valid 1x1 RGB image with additional chunks before the image data."""
    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    chunks = [png_chunk(b"IHDR", header)]
    chunks += [png_chunk(kind, payload) for kind, payload in extra]
    chunks += [png_chunk(b"IDAT", zlib.compress(pixels)), png_chunk(b"IEND", b"")]
    return PNG_SIGNATURE + b"".join(chunks)


def make_ico(*images: bytes) -> bytes:
    offset = 6 + 16 * len(images)
    entries = b""
    for image in images:
        entries += struct.pack("<BBBBHHII", 1, 1, 0, 0, 1, 32, len(image), offset)
        offset += len(image)
    return struct.pack("<HHH", 0, 1, len(images)) + entries + b"".join(images)


def jpeg_segment(marker: int, payload: bytes) -> bytes:
    return bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload


def make_jpeg(*segments: bytes) -> bytes:
    start = b"\xff\xd8" + jpeg_segment(0xE0, b"JFIF\x00\x01\x02\x00\x00\x01\x00\x01\x00\x00")
    scan = jpeg_segment(0xDA, b"\x01\x01\x00\x00\x3f\x00") + b"\x7f\xff\xd9"
    return start + b"".join(segments) + scan


def gif_block(label: int, data: bytes) -> bytes:
    """An extension of a GIF image with its data in blocks of up to 255 bytes."""
    blocks = b"".join(
        bytes([len(data[i : i + 255])]) + data[i : i + 255] for i in range(0, len(data), 255)
    )
    return bytes([0x21, label]) + blocks + b"\x00"


def make_gif(*extensions: bytes) -> bytes:
    screen = b"GIF89a" + struct.pack("<HH", 1, 1) + bytes([0x80, 0, 0]) + b"\x00" * 6
    image = b"\x2c" + struct.pack("<HHHH", 0, 0, 1, 1) + b"\x00" + b"\x02\x02\x44\x01\x00"
    return screen + b"".join(extensions) + image + b"\x3b"


def make_tiff(*tags: int, second: Sequence[int] = (256,), big_endian: bool = False) -> bytes:
    """A TIFF image with two image file directories: the first holds its size and the given tags,
    the second, which the first points to, the tags of `second`; each tag has a value of four
    bytes."""
    order = ">" if big_endian else "<"
    head = (b"MM\x00*" if big_endian else b"II*\x00") + struct.pack(f"{order}I", 8)

    def directory(numbers: Sequence[int], following: int) -> bytes:
        entries = b"".join(struct.pack(f"{order}HHII", tag, 4, 1, 0) for tag in numbers)
        return (
            struct.pack(f"{order}H", len(numbers)) + entries + struct.pack(f"{order}I", following)
        )

    first = (256, 257, *tags)
    second_offset = 8 + 2 + 12 * len(first) + 4
    return head + directory(first, second_offset) + directory(second, 0)


def make_webp(*chunks: tuple[bytes, bytes]) -> bytes:
    body = b"WEBP" + b"".join(
        kind + struct.pack("<I", len(payload)) + payload + b"\x00" * (len(payload) & 1)
        for kind, payload in (*chunks, (b"VP8 ", b"\x00" * 10))
    )
    return b"RIFF" + struct.pack("<I", len(body)) + body


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def binary_findings(tmp_path: Path, name: str, data: bytes) -> list[str]:
    (tmp_path / name).write_bytes(data)
    hits = check_clean.scan_files(tmp_path, [name], [])
    assert all(hit.rule == check_clean.RULE_EMBEDDED_METADATA and hit.line == 0 for hit in hits)
    return [hit.text for hit in hits]


def metadata_hits(path: str, text: str) -> list[tuple[int, str]]:
    return [
        (hit.line, hit.text)
        for hit in check_clean.scan_text(path, text)
        if hit.rule == check_clean.RULE_EMBEDDED_METADATA
    ]


def test_clean_png_has_no_findings(tmp_path: Path) -> None:
    assert binary_findings(tmp_path, "icon.png", make_png()) == []
    assert run_main(tmp_path) == 0


@pytest.mark.parametrize(
    ("chunk", "payload", "finding"),
    [
        (b"tEXt", b"Software\x00Some Editor 1.0", "PNG chunk tEXt ('Software')"),
        (b"iTXt", b"Title\x00\x00\x00\x00\x00A title", "PNG chunk iTXt ('Title')"),
        (b"zTXt", b"Comment\x00\x00" + zlib.compress(b"note"), "PNG chunk zTXt ('Comment')"),
        (b"eXIf", b"MM\x00\x2a\x00\x00\x00\x08\x00\x00", "PNG chunk eXIf"),
    ],
)
def test_detects_png_metadata_chunks(
    tmp_path: Path, chunk: bytes, payload: bytes, finding: str
) -> None:
    assert binary_findings(tmp_path, "icon.png", make_png((chunk, payload))) == [finding]
    assert run_main(tmp_path) == 1


def test_detects_content_credentials_in_png(tmp_path: Path) -> None:
    image = make_png((b"caBX", JUMBF_BOX + PROVENANCE_MARKS[0].encode()))
    assert binary_findings(tmp_path, "icon.png", image) == [
        f"byte mark '{PROVENANCE_MARKS[1]}'",
        f"byte mark '{PROVENANCE_MARKS[2]}'",
        f"byte mark '{PROVENANCE_MARKS[0]}'",
        "PNG chunk caBX",
    ]


def test_png_is_parsed_by_structure_not_by_suffix_or_chunk_names_in_data(tmp_path: Path) -> None:
    # Chunk names inside the image data are not chunks.
    image = make_png((b"gAMA", b"tEXt"), (b"prVt", b"eXIf iTXt zTXt"))
    assert binary_findings(tmp_path, "icon.png", image) == []
    with_text = make_png((b"tEXt", b"Author\x00Someone"))
    assert binary_findings(tmp_path, "icon.dat", with_text) == ["PNG chunk tEXt ('Author')"]
    assert binary_findings(tmp_path, "broken.png", PNG_SIGNATURE + b"\x00\x00") == []


def test_detects_metadata_of_png_images_inside_ico(tmp_path: Path) -> None:
    clean = make_png()
    tagged = make_png((b"eXIf", b"MM\x00\x2a"), (b"tEXt", b"Software\x00x"))
    assert binary_findings(tmp_path, "clean.ico", make_ico(clean, clean)) == []
    assert binary_findings(tmp_path, "favicon.ico", make_ico(clean, tagged, tagged)) == [
        "icon image 2: PNG chunk eXIf",
        "icon image 2: PNG chunk tEXt ('Software')",
        "icon image 3: PNG chunk eXIf",
        "icon image 3: PNG chunk tEXt ('Software')",
    ]
    assert binary_findings(tmp_path, "cut.ico", make_ico(tagged)[:20]) == []


def test_detects_jpeg_metadata_segments(tmp_path: Path) -> None:
    assert binary_findings(tmp_path, "clean.jpg", make_jpeg()) == []
    photo = make_jpeg(
        jpeg_segment(0xE1, b"Exif\x00\x00MM\x00\x2a"),
        jpeg_segment(0xEB, b"JP\x00\x01\x00\x00\x00\x01" + JUMBF_BOX),
        jpeg_segment(0xFE, b"made with an editor"),
    )
    assert binary_findings(tmp_path, "photo.jpg", photo) == [
        f"byte mark '{PROVENANCE_MARKS[1]}'",
        f"byte mark '{PROVENANCE_MARKS[2]}'",
        "JPEG APP1 segment (Exif)",
        "JPEG APP11 segment",
        "JPEG comment segment",
    ]


def test_detects_iptc_data_in_jpeg(tmp_path: Path) -> None:
    photo = make_jpeg(jpeg_segment(0xED, b"Photoshop 3.0\x008BIM\x04\x04\x00\x00"))
    assert binary_findings(tmp_path, "photo.jpg", photo) == ["JPEG APP13 segment"]


def test_detects_comments_and_xmp_in_gif(tmp_path: Path) -> None:
    loop = gif_block(0xFF, b"NETSCAPE2.0")  # an animation that loops: no metadata
    assert binary_findings(tmp_path, "clean.gif", make_gif(loop)) == []
    xmp = gif_block(0xFF, b"XMP DataXMP" + b"x" * 300)
    tagged = make_gif(gif_block(0xFE, b"made with an editor"), xmp)
    assert binary_findings(tmp_path, "anim.gif", tagged) == [
        "GIF comment extension",
        "GIF application extension (XMP)",
    ]


@pytest.mark.parametrize("big_endian", [False, True])
def test_detects_metadata_tags_in_every_directory_of_tiff(tmp_path: Path, big_endian: bool) -> None:
    assert binary_findings(tmp_path, "plain.tif", make_tiff(259, big_endian=big_endian)) == []
    scan = make_tiff(305, 315, 34665, big_endian=big_endian)
    assert binary_findings(tmp_path, "scan.tiff", scan) == [
        "TIFF tag Software",
        "TIFF tag Artist",
        "TIFF tag Exif",
    ]
    # The second directory of the chain is read as well
    pages = make_tiff(259, second=(256, 700), big_endian=big_endian)
    assert binary_findings(tmp_path, "pages.tif", pages) == ["TIFF tag XMP"]


def test_detects_the_document_information_of_pdf(tmp_path: Path) -> None:
    body = b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n"
    assert binary_findings(tmp_path, "plain.pdf", body + b"%%EOF\n") == []
    info = b"2 0 obj\n<< /Producer (An Editor 4.2) /Author <FEFF0041> /Title (Board) >>\nendobj\n"
    assert binary_findings(tmp_path, "made.pdf", body + info + b"%%EOF\n") == [
        "PDF information entry /Producer",
        "PDF information entry /Author",
    ]
    referenced = b"2 0 obj\n<< /Creator 3 0 R >>\nendobj\n3 0 obj\n(An Editor)\nendobj\n"
    assert binary_findings(tmp_path, "ref.pdf", body + referenced + b"%%EOF\n") == [
        "PDF information entry /Creator"
    ]


def test_detects_webp_metadata_chunks(tmp_path: Path) -> None:
    assert binary_findings(tmp_path, "clean.webp", make_webp()) == []
    assert binary_findings(tmp_path, "photo.webp", make_webp((b"EXIF", b"MM\x00"))) == [
        "WebP chunk EXIF"
    ]


def test_detects_byte_marks_in_any_binary_file(tmp_path: Path) -> None:
    packet = f"{XMP_MARKS[1]} begin=''?>{XMP_MARKS[0]} xmlns:x='adobe:ns:meta/'>".encode()
    assert binary_findings(tmp_path, "data.bin", b"\x00\x01" + packet + packet) == [
        f"byte mark '{XMP_MARKS[1]}'",
        f"byte mark '{XMP_MARKS[0]}'",
    ]
    assert binary_findings(tmp_path, "plain.bin", b"\x00\x01\x02 jumbo metadata") == []


def test_fonts_are_only_checked_for_byte_marks(tmp_path: Path) -> None:
    naming = b"\x00\x01\x00\x00Copyright Example Foundry tEXt <metadata> Exif"
    assert binary_findings(tmp_path, "Sans.ttf", naming) == []
    assert binary_findings(tmp_path, "Sans.woff2", make_png((b"tEXt", b"a\x00b"))) == []
    assert binary_findings(tmp_path, "Sans.otf", naming + JUMBF_BOX) == [
        f"byte mark '{PROVENANCE_MARKS[1]}'",
        f"byte mark '{PROVENANCE_MARKS[2]}'",
    ]


def test_detects_marks_in_text_but_not_inside_longer_words() -> None:
    text = (
        f"plain\nxmlns:x='http://{PROVENANCE_MARKS[0]}.org/manifest'\njumbo jumble {XMP_MARKS[2]}\n"
    )
    assert metadata_hits("notes.txt", text) == [(2, PROVENANCE_MARKS[0]), (3, XMP_MARKS[2])]


def test_detects_svg_metadata_and_editor_namespaces() -> None:
    clean = (
        '<svg xmlns="http://www.w3.org/2000/svg"><title>Logo</title><path d="M2 3 L4 5"/></svg>\n'
    )
    assert check_clean.scan_text("logo.svg", clean) == []
    edited = (
        '<?xml version="1.0"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg"\n'
        '     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"\n'
        '     xmlns:sodipodi="http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd">\n'
        "<metadata><rdf:RDF></rdf:RDF></metadata>\n"
        "</svg>\n"
    )
    assert metadata_hits("drawing.svg", edited) == [
        (3, "inkscape"),
        (3, "inkscape"),
        (3, "inkscape"),
        (4, "sodipodi"),
        (4, "sodipodi"),
        (4, "sodipodi"),
        (5, "<metadata"),
        (5, "rdf:RDF"),
        (5, "rdf:RDF"),
    ]
    # Recognized by content as well, but not in files that only mention the element.
    assert metadata_hits("drawing.txt", edited)[-1] == (5, "rdf:RDF")
    assert metadata_hits("strip.py", 'TAGS = ["<metadata", "rdf:RDF"]  # inkscape\n') == []


def test_detects_the_comment_of_a_generator_in_svg() -> None:
    made = (
        '<?xml version="1.0"?>\n<!-- Generator: An Editor 27.0, SVG Export Plug-In -->\n'
        '<svg xmlns="http://www.w3.org/2000/svg"><!-- the frame --><rect width="1"/></svg>\n'
    )
    assert metadata_hits("logo.svg", made) == [(2, "<!-- Generator")]
    assert metadata_hits("logo.svg", made.replace("Generator:", "Exported:")) == []


def test_detects_manifest_in_base64_inside_svg_metadata(tmp_path: Path) -> None:
    manifest = JUMBF_BOX + PROVENANCE_MARKS[0].encode() + b"\x00" * 40
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/>'
        f"<metadata><m:manifest>{b64(manifest)}</m:manifest></metadata></svg>\n"
    )
    write(tmp_path, "logo.svg", svg)
    hits = check_clean.scan_files(tmp_path, [], [])
    assert [(hit.line, hit.rule, hit.text) for hit in hits] == [
        (1, check_clean.RULE_EMBEDDED_METADATA, "<metadata"),
        (1, check_clean.RULE_EMBEDDED_METADATA, f"Base64 block: byte mark '{PROVENANCE_MARKS[1]}'"),
        (1, check_clean.RULE_EMBEDDED_METADATA, f"Base64 block: byte mark '{PROVENANCE_MARKS[2]}'"),
        (1, check_clean.RULE_EMBEDDED_METADATA, f"Base64 block: byte mark '{PROVENANCE_MARKS[0]}'"),
    ]
    assert hits[1].column == svg.index("AAAA") + 1


def test_detects_png_metadata_in_data_uris() -> None:
    tagged = b64(make_png((b"tEXt", b"Software\x00Some Editor"), pixels=bytes(range(90))))
    clean = b64(make_png(pixels=bytes(range(90))))
    css = f".a {{ background: url(data:image/png;base64,{clean}); }}\n"
    assert check_clean.scan_text("site.css", css) == []
    css += f"\n.b {{ background: url('data:image/png;base64,{tagged}'); }}\n"
    assert metadata_hits("site.css", css) == [(3, "Base64 block: PNG chunk tEXt ('Software')")]


def test_base64_blocks_may_be_wrapped_over_lines() -> None:
    payload = b"\x01" * 70 + XMP_MARKS[0].encode() + b"\x02" * 70
    encoded = b64(payload)
    wrapped = "\n".join(encoded[start : start + 76] for start in range(0, len(encoded), 76))
    assert XMP_MARKS[0] not in wrapped
    text = f"-----BEGIN DATA-----\n{wrapped}\n-----END DATA-----\n"
    assert metadata_hits("blob.pem", text) == [(2, f"Base64 block: byte mark '{XMP_MARKS[0]}'")]
    indented = "data: |\n" + "".join(f"    {line}\n" for line in wrapped.splitlines())
    assert metadata_hits("blob.yaml", indented) == [
        (2, f"Base64 block: byte mark '{XMP_MARKS[0]}'")
    ]


def test_short_and_harmless_base64_blocks_have_no_findings() -> None:
    short = b64(PROVENANCE_MARKS[0].encode() + b"\x00" * 30)
    assert len(short) < 64
    digest = b64(bytes(range(64)))
    hex_digest = bytes(range(32)).hex()
    text = f'token = "{short}"\nintegrity = "sha512-{digest}"\nhash = "sha256:{hex_digest}"\n'
    assert check_clean.scan_text("lock.toml", text) == []
    long_enough = b64(b"\x00" * 60 + PROVENANCE_MARKS[0].encode())
    assert metadata_hits("lock.toml", f'token = "{long_enough}"\n') == [
        (1, f"Base64 block: byte mark '{PROVENANCE_MARKS[0]}'")
    ]


def test_detects_metadata_in_nested_base64() -> None:
    image = b64(make_png((b"eXIf", b"MM\x00\x2a"), pixels=bytes(range(90))))
    inner = f'<svg xmlns="http://www.w3.org/2000/svg"><image href="data:;base64,{image}"/></svg>'
    html = f'<img src="data:image/svg+xml;base64,{b64(inner.encode())}">\n'
    assert metadata_hits("page.html", html) == [(1, "Base64 block: Base64 block: PNG chunk eXIf")]


def test_allow_list_covers_embedded_metadata(tmp_path: Path) -> None:
    (tmp_path / "photo.png").write_bytes(make_png((b"eXIf", b"MM\x00\x2a")))
    write(
        tmp_path, "notes.txt", f"about {PROVENANCE_MARKS[0]} manifests\nsee {PROVENANCE_MARKS[0]}\n"
    )
    allow = write(
        tmp_path,
        "allow.toml",
        "[[allow]]\n"
        'path = "photo.png"\n'
        'rules = ["embedded-metadata"]\n'
        'reason = "Test image with orientation data."\n'
        "\n"
        "[[allow]]\n"
        'path = "notes.txt"\n'
        'rules = ["embedded-metadata"]\n'
        "pattern = '^about '\n"
        'reason = "Explains the format."\n',
    )
    hits = check_clean.scan_files(tmp_path, [], check_clean.load_allow_list(allow))
    assert [(hit.path, hit.line) for hit in hits if hit.path != "allow.toml"] == [("notes.txt", 2)]
    assert len(check_clean.scan_files(tmp_path, ["photo.png", "notes.txt"], [])) == 3


def test_report_counts_path_and_metadata_findings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "bilder").mkdir()
    (tmp_path / "bilder" / "photo.png").write_bytes(make_png((b"eXIf", b"MM\x00\x2a")))
    write(tmp_path, "bilder/notes.md", "Made by hand.\n")
    assert run_main(tmp_path, "--report") == 0
    out = capsys.readouterr().out
    assert "Findings: 2" in out
    assert "1  embedded-metadata" in out
    assert "1  german-path" in out
    assert run_main(tmp_path) == 1
