"""scripts/release_notes.py: the text of the GitHub release of a tag."""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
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
    assert "(and so on for the others)" in text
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
    with pytest.raises(ValueError, match="its files are never replaced"):
        release_notes.notes("1.3.0rc2", CHANGELOG, replaced=True)


def test_a_release_candidate_is_installed_from_its_checked_wheel() -> None:
    text = release_notes.notes("1.3.0rc2", CHANGELOG)
    assert "**A release candidate, for trials: not for production.**" in text
    assert "shasum -a 256 --check --ignore-missing SHA256SUMS" in text
    # Every package of the repository from its wheel, the suite with the packages it installs
    assert (
        'pip install "./manypens-1.3.0rc2-py3-none-any.whl" '
        '"./manypens_core-1.3.0rc2-py3-none-any.whl" "./manypens_draw-1.3.0rc2-py3-none-any.whl" '
        '"./manypens_projects-1.3.0rc2-py3-none-any.whl"\n'
    ) in text
    assert release_notes.package_names() == [
        "manypens",
        "manypens-core",
        "manypens-draw",
        "manypens-projects",
    ]
    assert "manypens==" not in text
    assert "package index" not in text  # uploaded there only after the release is published
    assert text.index("shasum -a 256 --check") < text.index("pip install")
    assert text.endswith("- A fix only in the second candidate.\n")


def checks_of_the_wheel(text: str) -> list[str]:
    """The commands of `text` that check the wheel against SHA256SUMS: the line of the code block,
    and the one for Linux without shasum in the sentence after it."""
    block = [line for line in text.splitlines() if line.startswith("shasum ")]
    return block + re.findall(r"`(sha256sum [^`]*)`", text)


def test_a_linux_system_without_shasum_is_given_sha256sum() -> None:
    text = release_notes.notes("1.3.0rc2", CHANGELOG)
    assert checks_of_the_wheel(text) == [
        "shasum -a 256 --check --ignore-missing SHA256SUMS",
        "sha256sum --check --ignore-missing SHA256SUMS",
    ]
    assert "On a Linux system without `shasum` (it comes with Perl)" in text
    assert text.index("pip install") < text.index("sha256sum")  # after the commands, not among them
    assert "sha256sum" not in release_notes.notes("1.3.0", CHANGELOG)


@pytest.mark.parametrize("tool", ["shasum", "sha256sum"])
def test_the_check_of_the_wheel_of_a_release_candidate_runs_as_written(
    tmp_path: Path, tool: str
) -> None:
    """The commands of the text, in the directory with the downloaded wheel and SHA256SUMS as the
    workflow writes them (the source distribution not downloaded): each passes, and fails for a
    wheel that is not the one of SHA256SUMS. shasum is there on macOS and on most Linux systems
    (with Perl), sha256sum on every Linux system and not on every macOS."""
    if shutil.which(tool) is None:
        pytest.skip(f"{tool} is not installed")
    text = release_notes.notes("1.3.0rc2", CHANGELOG)
    (command,) = [line for line in checks_of_the_wheel(text) if line.startswith(f"{tool} ")]
    wheel = tmp_path / "manypens-1.3.0rc2-py3-none-any.whl"
    wheel.write_bytes(b"the wheel\n")
    sums = "".join(
        f"{hashlib.sha256(content).hexdigest()}  {name}\n"
        for name, content in ((wheel.name, b"the wheel\n"), ("manypens-1.3.0rc2.tar.gz", b"x"))
    )
    (tmp_path / "SHA256SUMS").write_text(sums, encoding="utf-8")

    def check() -> int:
        done = subprocess.run(["sh", "-c", command], cwd=tmp_path, capture_output=True, check=False)
        return done.returncode

    assert check() == 0
    wheel.write_bytes(b"another wheel\n")
    assert check() != 0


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


def test_the_wheels_are_those_of_the_packages_given() -> None:
    text = release_notes.notes("1.3.0rc2", CHANGELOG, packages=["manypens", "manypens-x.y"])
    assert 'pip install "./manypens-1.3.0rc2-py3-none-any.whl" "./manypens_x_y-1.3.0rc2-' in text
