"""The guide "From 0.3 to 0.4" (docs/installation.md) and the check that runs its commands
(scripts/upgrade_test.py) stay together.

The check installs 0.3.0 from the package index, which the tests here do not need: they make sure
that it finds the blocks of the guide it runs, that these are the commands the guide explains,
and that it refuses what it cannot check.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import upgrade_test as check


def test_the_check_finds_the_blocks_it_runs() -> None:
    venv = f"source {check.GUIDE_VENV}/bin/activate"
    assert check.guide_block("pip uninstall --yes manypens") == (
        f"{venv}\npip uninstall --yes manypens\npip install manypens\n"
    )
    repair = check.guide_block('version="$(python -c')
    assert repair.startswith(venv + "\n")
    assert repair.endswith(
        '\npip install --force-reinstall --no-deps "manypens-core==$version" '
        '"manypens-draw==$version"\n'
    )
    assert 'importlib.metadata.version("manypens")' in repair


def test_the_installation_as_a_service_removes_the_old_version_first() -> None:
    blocks = check.guide_blocks()
    (service,) = [block for block in blocks if "/opt/manypens/venv/bin/pip" in block]
    assert service.splitlines() == [
        "sudo /opt/manypens/venv/bin/pip uninstall --yes manypens",
        "sudo /opt/manypens/venv/bin/pip install manypens",
    ]


def test_the_guide_says_what_the_check_runs_and_finds() -> None:
    """The check runs the commands the text names without a block of their own, and expects the
    breakage the guide describes after pip's --upgrade."""
    text = check.GUIDE.read_text(encoding="utf-8")
    section = text[text.index(check.SECTION) : text.index(check.REMOVED_SECTION)]
    assert "an upgrade with `uv pip`" in section
    assert "`uv tool upgrade manypens`" in section
    assert "`pipx reinstall manypens`" in section
    assert "`pipx upgrade\nmanypens` in a pipx that installs with pip" in section
    assert "`ModuleNotFoundError: No module named 'manypens.cli'`" in section
    assert set(check.WAYS) == {"pip", "uv", "repair", "uv-tool", "pipx", "pipx-uv", "removed"}


def test_the_check_finds_the_block_that_brings_the_command_back() -> None:
    venv = f"source {check.GUIDE_VENV}/bin/activate"
    block = check.guide_block('version="$(python -c', check.REMOVED_SECTION)
    assert block.startswith(venv + "\n")
    assert 'importlib.metadata.version("manypens-core")' in block
    assert block.endswith('\npip install --force-reinstall --no-deps "manypens-core==$version"\n')
    # The repair of an update with --upgrade is a block of the section before, not of this one;
    # the other block of the section installs the suite again after manypens-core was removed
    assert check.guide_blocks(check.REMOVED_SECTION) == [block, f"{venv}\npip install manypens\n"]


def test_a_block_the_guide_does_not_have_stops_the_check() -> None:
    with pytest.raises(check.Failure, match="0 blocks"):
        check.guide_block("pip install --upgrade manypens")


def test_the_wheels_are_named_as_the_build_names_them() -> None:
    assert check.wheel_name("manypens-core", "0.4.0") == "manypens_core-0.4.0-py3-none-any.whl"
    assert check.wheel_name("manypens", "0.4.0") == "manypens-0.4.0-py3-none-any.whl"
    assert set(check.PACKAGES) == {
        "manypens",
        "manypens-core",
        "manypens-draw",
        "manypens-projects",
    }


def test_a_missing_directory_of_wheels_is_wrong_usage(tmp_path: Path) -> None:
    assert check.main(["--wheels", str(tmp_path / "none")]) == 2
