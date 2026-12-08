"""scripts/release_notes.py: the text of the GitHub release of a tag."""

from __future__ import annotations

from pathlib import Path

import pytest
import release_notes

CHANGELOG = """# Changelog

Text before the first version.

## Unreleased

### Added

- Something not yet released.

## 1.3.0rc2 - 2027-01-10

### Fixed

- A fix only in the second candidate.

## 1.2.0 - 2026-12-20

### Added

- A board of many pens.

## 1.1.0

- Older.
"""


def test_the_section_of_a_version_ends_at_the_next_version() -> None:
    assert release_notes.section(CHANGELOG, "1.2.0") == "### Added\n\n- A board of many pens."
    assert release_notes.section(CHANGELOG, "1.1.0") == "- Older."
    assert release_notes.section(CHANGELOG, "1.2") is None
    assert release_notes.section(CHANGELOG, "1.0.0") is None


def test_a_release_is_installed_from_the_package_index() -> None:
    text = release_notes.notes("1.2.0", CHANGELOG)
    assert text.startswith("ManyPens 1.2.0\n")
    assert 'pip install "manypens==1.2.0"' in text
    assert "python3 -m venv" in text
    assert "release candidate" not in text
    assert "`ghcr.io/manypens-hq/manypens:1.2.0`" in text
    assert "/blob/v1.2.0/docs/installation.md" in text
    assert "gh attestation verify manypens-1.2.0-py3-none-any.whl" in text
    assert text.endswith("## Changes\n\n### Added\n\n- A board of many pens.\n")


def test_files_replaced_by_the_uploaded_ones_are_not_called_attested() -> None:
    workflow = release_notes.notes("1.2.0", CHANGELOG)
    replaced = release_notes.notes("1.2.0", CHANGELOG, replaced=True)
    assert "built and checked by the workflow of this tag" in workflow
    assert "attestation" not in replaced
    assert "workflow" not in replaced
    assert (
        "The attached files are the ones published on the package index (PyPI); their SHA-256 "
        "sums are in SHA256SUMS."
    ) in replaced
    # Everything else stays the same
    drop = [line for line in workflow.splitlines() if "attached files" not in line]
    assert drop == [line for line in replaced.splitlines() if "attached files" not in line]


def test_the_files_of_a_release_candidate_are_never_replaced() -> None:
    with pytest.raises(ValueError, match="not on the package index"):
        release_notes.notes("1.3.0rc2", CHANGELOG, replaced=True)


def test_a_release_candidate_is_installed_from_its_checked_wheel() -> None:
    text = release_notes.notes("1.3.0rc2", CHANGELOG)
    assert "**A release candidate, for trials: not for production.**" in text
    assert "sha256sum --check --ignore-missing SHA256SUMS" in text
    assert 'pip install "./manypens-1.3.0rc2-py3-none-any.whl"' in text
    assert "manypens==" not in text
    assert text.index("sha256sum --check") < text.index("pip install")
    assert text.endswith("- A fix only in the second candidate.\n")


def test_a_release_candidate_without_a_section_takes_the_one_of_its_release() -> None:
    assert release_notes.notes("1.2.0rc1", CHANGELOG).endswith("- A board of many pens.\n")


def test_a_version_without_a_section_links_the_changelog_of_its_tag() -> None:
    for version in ("1.4.0", "1.4.0rc1"):
        assert release_notes.notes(version, CHANGELOG).endswith(
            f"See the [changelog](https://github.com/manypens-hq/manypens/blob/v{version}/"
            "CHANGELOG.md).\n"
        )


@pytest.mark.parametrize("version", ["1.2", "v1.2.0", "1.2.0.dev1", "1.2.0+local", "01.2.0", ""])
def test_anything_but_a_release_or_a_candidate_is_refused(version: str) -> None:
    with pytest.raises(ValueError, match="neither a release nor a release candidate"):
        release_notes.notes(version, CHANGELOG)


def test_the_script_writes_the_notes_and_fails_on_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    changelog = tmp_path / "changes.md"
    changelog.write_text(CHANGELOG, encoding="utf-8")
    assert release_notes.main(["--changelog", str(changelog), "1.2.0"]) == 0
    assert capsys.readouterr().out == release_notes.notes("1.2.0", CHANGELOG)

    assert release_notes.main(["--changelog", str(changelog), "--replaced", "1.2.0"]) == 0
    assert capsys.readouterr().out == release_notes.notes("1.2.0", CHANGELOG, replaced=True)

    assert release_notes.main(["--changelog", str(changelog), "1.2.0.dev3"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "release_notes: error:" in captured.err

    assert release_notes.main(["--changelog", str(tmp_path / "missing.md"), "1.2.0"]) == 1
    assert capsys.readouterr().out == ""
