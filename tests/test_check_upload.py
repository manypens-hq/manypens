"""scripts/check_upload.py: the files of a release on the package index, in the order of the
upload."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import check_upload
import pytest

VERSION = "1.2.3"
NAMES = ["manypens-core", "manypens-draw", "manypens-projects", "manypens"]
START = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)


def index(order: list[str], skip: frozenset[str] = frozenset()) -> check_upload.Fetch:
    """A stand-in for the JSON API of the index: the files of the packages uploaded in `order`,
    one second apart, the wheel before the source distribution, without the files in `skip`."""
    times = {}
    for number, file in enumerate(
        file for name in order for file in sorted(check_upload.expected_files(name, VERSION))
    ):
        times[file] = START + timedelta(seconds=number)

    def get(address: str, name: str, version: str) -> list[tuple[str, datetime]] | None:
        assert (address, version) == (check_upload.INDEX, VERSION)
        if name not in order:
            return None
        files = check_upload.expected_files(name, version) - skip
        return [(file, times[file]) for file in files] + [("unrelated.txt", START)]

    return get


def test_the_order_of_the_upload_is_that_of_the_packages_of_the_repository() -> None:
    assert check_upload.upload_order() == NAMES


def test_the_files_of_every_package_in_the_order_of_the_upload_pass() -> None:
    found, wrong = check_upload.problems(VERSION, names=NAMES, get=index(NAMES))
    assert wrong == []
    assert [line.split()[1] for line in found] == [
        file for name in NAMES for file in sorted(check_upload.expected_files(name, VERSION))
    ]


def test_the_suite_before_the_packages_it_requires_is_found() -> None:
    order = ["manypens", "manypens-core", "manypens-draw", "manypens-projects"]
    _, wrong = check_upload.problems(VERSION, names=NAMES, get=index(order))
    assert wrong == ["manypens was uploaded before manypens-projects was complete"]


def test_two_packages_in_the_wrong_order_are_found() -> None:
    order = ["manypens-draw", "manypens-core", "manypens-projects", "manypens"]
    _, wrong = check_upload.problems(VERSION, names=NAMES, get=index(order))
    assert wrong == ["manypens-draw was uploaded before manypens-core was complete"]


def test_a_package_not_on_the_index_is_found() -> None:
    order = ["manypens-core", "manypens-draw", "manypens-projects"]
    _, wrong = check_upload.problems(VERSION, names=NAMES, get=index(order))
    assert wrong == ["manypens 1.2.3 is not on the index"]


def test_a_missing_file_is_found() -> None:
    skip = frozenset({"manypens_draw-1.2.3.tar.gz"})
    _, wrong = check_upload.problems(VERSION, names=NAMES, get=index(NAMES, skip))
    assert wrong == ["manypens-draw 1.2.3 lacks manypens_draw-1.2.3.tar.gz"]


@pytest.mark.parametrize("address", ["http://pypi.org", "file:///etc"])
def test_only_an_index_over_https_is_read(address: str) -> None:
    with pytest.raises(ValueError, match="no HTTPS address"):
        check_upload.fetch(address, "manypens", VERSION)


def test_the_exit_code_says_whether_the_upload_is_complete(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(check_upload, "fetch", index(NAMES))
    assert check_upload.main([VERSION]) == 0
    assert "in the order of the upload" in capsys.readouterr().out
    monkeypatch.setattr(check_upload, "fetch", index(["manypens", *NAMES[:3]]))
    assert check_upload.main([VERSION]) == 1
    assert "manypens was uploaded before" in capsys.readouterr().err


def test_an_answer_of_the_index_without_its_fields_is_reported(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(address: str, name: str, version: str) -> list[tuple[str, datetime]] | None:
        raise KeyError("upload_time_iso_8601")

    monkeypatch.setattr(check_upload, "fetch", broken)
    assert check_upload.main([VERSION]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "the index could not be read" in captured.err
