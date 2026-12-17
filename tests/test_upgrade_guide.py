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
    """The check runs uv pip without a block of its own and expects the breakage the guide
    describes after pip's --upgrade."""
    text = check.GUIDE.read_text(encoding="utf-8")
    section = text[text.index(check.SECTION) :].split("\n## ", 1)[0]
    assert "an upgrade with `uv pip`" in section
    assert "`command not found`" in section
    assert "`ModuleNotFoundError: No module named 'manypens'`" in section
    assert set(check.WAYS) == {"pip", "uv", "repair"}


def test_a_block_the_guide_does_not_have_stops_the_check() -> None:
    with pytest.raises(check.Failure, match="0 blocks"):
        check.guide_block("pip install --upgrade manypens")


def test_the_wheels_are_named_as_the_build_names_them() -> None:
    assert check.wheel_name("manypens-core", "0.4.0") == "manypens_core-0.4.0-py3-none-any.whl"
    assert check.wheel_name("manypens", "0.4.0") == "manypens-0.4.0-py3-none-any.whl"
    assert set(check.PACKAGES) == {"manypens", "manypens-core", "manypens-draw"}


def test_a_missing_directory_of_wheels_is_wrong_usage(tmp_path: Path) -> None:
    assert check.main(["--wheels", str(tmp_path / "none")]) == 2
