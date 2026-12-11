"""scripts/prune_images.py deletes the images of closed pull requests, and nothing else.

The registry is a stand-in with the answers of the REST API of GitHub Packages and of the
registry: versions with their tags, the state of each pull request, and the platform manifests
that an index lists. Each test sets up a package and checks what is deleted, in which order, and
what stays: edge, latest, a version, a release candidate, the candidate of a release, an unknown
tag, the image of an open pull request, a manifest that another image still lists (with or
without a tag of its own), an index without a tag, and versions without a tag that belong to no
deleted index and are younger than AGE or of an unknown age are never deleted; a platform
manifest that no index lists goes once it is older than AGE. An index goes before its platform
manifests, so that an index that cannot be deleted stays with every manifest it lists. A deletion
that fails fails the run; only the answer 204 is a deletion.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from prune_images import AGE, ApiError, GitHub, PackageVersion, main, plan, prune

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
# Just over and just under the 7 days that leave a running workflow its images
OLD = NOW - timedelta(days=7, minutes=1)
RECENT = NOW - timedelta(days=6, hours=23, minutes=59)


def digest(number: int) -> str:
    return f"sha256:{number:064x}"


class FakeRegistry:
    def __init__(
        self,
        versions: list[PackageVersion],
        states: dict[int, str],
        indexes: dict[str, list[str]],
        refuse: set[int] | None = None,
    ) -> None:
        self._versions = versions
        self.states = states
        self.indexes = indexes
        self.refuse = refuse or set()
        self.deleted: list[int] = []
        self.asked: list[int] = []

    def versions(self) -> list[PackageVersion]:
        return list(self._versions)

    def pull_request_state(self, number: int) -> str | None:
        self.asked.append(number)
        return self.states.get(number)

    def platform_manifests(self, digest: str) -> list[str]:
        return self.indexes.get(digest, [])

    def delete(self, version: PackageVersion) -> None:
        if version.id in self.refuse:
            raise ApiError(f"deleting the version {version.id}: 403 Forbidden")
        self.deleted.append(version.id)


def image(
    number: int, tags: tuple[str, ...], platforms: tuple[int, ...] = ()
) -> tuple[PackageVersion, list[PackageVersion], dict[str, list[str]]]:
    """An index with its tags and its platform manifests, which have no tags."""
    index = PackageVersion(number, digest(number), tags)
    children = [PackageVersion(p, digest(p), ()) for p in platforms]
    return index, children, {index.digest: [child.digest for child in children]}


def registry(
    images: list[tuple[PackageVersion, list[PackageVersion], dict[str, list[str]]]],
    states: dict[int, str],
    others: list[PackageVersion] | None = None,
    refuse: set[int] | None = None,
) -> FakeRegistry:
    versions: list[PackageVersion] = []
    indexes: dict[str, list[str]] = {}
    for index, children, listed in images:
        versions += [index, *children]
        indexes |= listed
    return FakeRegistry(versions + (others or []), states, indexes, refuse)


def test_the_image_of_a_closed_pull_request_goes_before_its_platforms() -> None:
    fake = registry([image(10, ("pr-5",), (11, 12))], {5: "closed"})
    assert prune(fake, apply=True) == 0
    assert fake.deleted == [10, 11, 12]


def test_a_dry_run_deletes_nothing_and_says_what_it_would_delete(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = registry([image(10, ("pr-5",), (11, 12))], {5: "closed"})
    assert prune(fake, apply=False) == 0
    assert fake.deleted == []
    out = capsys.readouterr().out
    assert out.count("would delete version") == 3
    assert f"would delete version 10 ({digest(10)}, pr-5)" in out
    assert "dry run, nothing was deleted" in out


@pytest.mark.parametrize(
    "tags",
    [
        ("edge",),
        ("latest",),
        ("0.2.0",),
        ("0.2.0", "latest"),
        ("0.2.0rc1",),
        ("pr-5", "edge"),
        ("pr-5", "latest"),
        ("pr-5", "0.2.0"),
        ("0.2.0-candidate",),
        ("0.2.0-candidate", "pr-5"),
        ("pr-5-0123456789abcdef", "pr-5"),
        ("pr-5-0123456789a",),
        ("pr-5-0123456789AB",),
        ("pr-5-",),
        ("something",),
        ("pr-",),
        ("pr-05",),
        ("pr-5a",),
        ("PR-5",),
    ],
)
def test_edge_latest_versions_and_unknown_tags_are_never_deleted(tags: tuple[str, ...]) -> None:
    fake = registry([image(10, tags, (11, 12))], {5: "closed"})
    assert prune(fake, apply=True) == 0
    assert fake.deleted == []


@pytest.mark.parametrize("state", ["open", None, "unknown"])
def test_the_image_of_an_open_or_unknown_pull_request_stays(state: str | None) -> None:
    states = {6: "closed"} | ({5: state} if state is not None else {})
    fake = registry([image(10, ("pr-5",), (11,)), image(20, ("pr-5", "pr-6"), (21,))], states)
    assert prune(fake, apply=True) == 0
    assert fake.deleted == []


def test_every_push_of_a_closed_pull_request_goes() -> None:
    """The newest push has pr-5 and its own tag, every earlier one its own tag alone."""
    fake = registry(
        [
            image(10, ("pr-5-0123456789ab",), (11, 12)),
            image(20, ("pr-5", "pr-5-ba9876543210"), (21, 22)),
            image(30, ("pr-6-0123456789ab",), (31,)),
        ],
        {5: "closed", 6: "open"},
    )
    assert prune(fake, apply=True) == 0
    assert fake.deleted == [10, 20, 11, 12, 21, 22]


def test_an_image_of_several_closed_pull_requests_goes() -> None:
    fake = registry([image(10, ("pr-5", "pr-6"), (11,))], {5: "closed", 6: "closed"})
    assert prune(fake, apply=True) == 0
    assert fake.deleted == [10, 11]


def test_a_platform_manifest_that_another_image_lists_stays() -> None:
    old, old_children, old_index = image(10, ("pr-5",), (11, 12))
    edge = PackageVersion(20, digest(20), ("edge",))
    fake = registry(
        [(old, old_children, old_index), (edge, [], {edge.digest: [digest(12)]})], {5: "closed"}
    )
    assert prune(fake, apply=True) == 0
    assert fake.deleted == [10, 11]


def test_a_platform_manifest_that_an_index_without_a_tag_lists_stays() -> None:
    """An index stays whether it has a tag or not (an image whose tag moved on), and so do the
    platform manifests it lists."""
    old, old_children, old_index = image(10, ("pr-5",), (11, 12))
    orphan = PackageVersion(20, digest(20), ())
    fake = registry(
        [(old, old_children, old_index), (orphan, [], {orphan.digest: [digest(12)]})],
        {5: "closed"},
    )
    assert prune(fake, apply=True) == 0
    assert fake.deleted == [10, 11]


def test_a_platform_manifest_that_two_closed_images_list_is_deleted_once() -> None:
    first, children, listed = image(10, ("pr-5",), (11,))
    second = PackageVersion(20, digest(20), ("pr-6",))
    fake = registry(
        [(first, children, listed), (second, [], {second.digest: [digest(11)]})],
        {5: "closed", 6: "closed"},
    )
    assert prune(fake, apply=True) == 0
    assert fake.deleted == [10, 20, 11]


def test_versions_without_a_tag_that_no_deleted_image_lists_stay() -> None:
    strangers = [PackageVersion(30, digest(30), ()), PackageVersion(31, digest(31), ())]
    fake = registry([image(10, ("pr-5",), (11,))], {5: "closed"}, strangers)
    assert prune(fake, apply=True) == 0
    assert fake.deleted == [10, 11]
    # A platform manifest that is tagged itself is not one of them either
    tagged = PackageVersion(12, digest(12), ("pr-9",))
    fake = registry(
        [image(10, ("pr-5",), (11,)), (tagged, [], {})],
        {5: "closed", 9: "open"},
    )
    fake.indexes[digest(10)].append(digest(12))
    assert prune(fake, apply=True) == 0
    assert fake.deleted == [10, 11]


def test_an_old_platform_manifest_that_no_index_lists_goes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The image of a platform whose run ended before the index was put together."""
    left = PackageVersion(40, digest(40), (), OLD)
    recent = PackageVersion(41, digest(41), (), RECENT)
    listed = PackageVersion(42, digest(42), (), OLD)
    listed_by_untagged = PackageVersion(43, digest(43), (), OLD)
    unknown = PackageVersion(44, digest(44), ())
    edge = PackageVersion(50, digest(50), ("edge",), OLD)
    earlier_edge = PackageVersion(51, digest(51), (), OLD)
    fake = FakeRegistry(
        [left, recent, listed, listed_by_untagged, unknown, edge, earlier_edge],
        {},
        {edge.digest: [listed.digest], earlier_edge.digest: [listed_by_untagged.digest]},
    )
    assert prune(fake, apply=False, now=NOW) == 0
    assert fake.deleted == []
    assert f"would delete version 40 ({digest(40)}, no tag): no index lists it" in (
        capsys.readouterr().out
    )
    assert prune(fake, apply=True, now=NOW) == 0
    assert fake.deleted == [40]


@pytest.mark.parametrize(
    ("age", "deleted"),
    [
        (timedelta(days=7), False),
        (timedelta(days=7, seconds=-1), False),
        (timedelta(days=7, seconds=1), True),
        (timedelta(days=7, microseconds=1), True),
    ],
)
def test_a_platform_manifest_without_an_index_goes_only_after_more_than_7_days(
    age: timedelta, deleted: bool
) -> None:
    """Pushed more than 7 days ago, as the workflow and the development guide say: exactly 7 days
    is not more than 7 days."""
    assert timedelta(days=7) == AGE
    left = PackageVersion(40, digest(40), (), NOW - age)
    fake = FakeRegistry([left], {}, {})
    assert [version.id for version in plan(fake, NOW).orphans] == ([40] if deleted else [])
    assert prune(fake, apply=True, now=NOW) == 0
    assert fake.deleted == ([40] if deleted else [])


@pytest.mark.parametrize("tags", [("custom",), ("0.1.0-amd64",), ("edge",)])
def test_a_tagged_manifest_of_one_platform_that_no_index_lists_stays(tags: tuple[str, ...]) -> None:
    """Only a manifest without a tag can be what a run left behind: one with a tag was pushed
    under that tag, for example an image of one platform pushed by hand."""
    single = PackageVersion(40, digest(40), tags, OLD)
    left = PackageVersion(41, digest(41), (), OLD)
    fake = FakeRegistry([single, left], {}, {})
    assert prune(fake, apply=True, now=NOW) == 0
    assert fake.deleted == [41]


def test_platform_manifests_without_an_index_go_after_the_images_of_pull_requests() -> None:
    """A failed deletion of one of them fails the run, as any other."""
    left = PackageVersion(40, digest(40), (), OLD)
    fake = registry([image(10, ("pr-5",), (11,))], {5: "closed"}, [left], refuse={40})
    assert prune(fake, apply=True, now=NOW) == 1
    assert fake.deleted == [10, 11]  # 40 refused, after the images of the pull request
    assert [version.id for version in plan(fake, NOW).orphans] == [40]


def test_the_state_of_each_pull_request_is_asked_once() -> None:
    fake = registry(
        [image(10, ("pr-5",)), image(20, ("pr-5", "pr-6")), image(30, ("edge",))],
        {5: "closed", 6: "closed"},
    )
    assert [index.id for index, _ in plan(fake).indexes] == [10, 20]
    assert sorted(fake.asked) == [5, 6]


def test_a_platform_manifest_that_fails_after_its_index_is_left_to_the_rule_without_an_index(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The run fails and goes on; the manifest left behind is no longer listed by any index, so a
    later run deletes it once it is older than AGE."""
    fake = registry(
        [image(10, ("pr-5",), (11, 12)), image(20, ("pr-6",), (21,))],
        {5: "closed", 6: "closed"},
        refuse={11},
    )
    assert prune(fake, apply=True) == 1
    assert fake.deleted == [10, 20, 12, 21]
    captured = capsys.readouterr()
    assert "403 Forbidden" in captured.err
    assert "1 deletion(s) failed" in captured.err
    assert f"left version 11 ({digest(11)}, no tag) without an index" in captured.out
    later = FakeRegistry(
        [PackageVersion(11, digest(11), (), OLD)], {}, {}
    )  # what the registry holds afterwards, once the manifest is older than AGE
    assert plan(later, NOW).indexes == []
    assert [version.id for version in plan(later, NOW).orphans] == [11]


def test_an_index_that_cannot_be_deleted_stays_with_every_manifest_it_lists(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The answer of the registry when it refused the index of a pull request: the index and its
    platform manifests stay as they were, the run fails and names what is left, and the other
    images go on."""
    refusal = (
        "deleting the version 10: 400 Publicly visible package versions with more than 5000 "
        "downloads cannot be deleted"
    )

    class Refusing(FakeRegistry):
        def delete(self, version: PackageVersion) -> None:
            if version.id == 10:
                raise ApiError(refusal)
            super().delete(version)

    first, children, listed = image(10, ("pr-5",), (11, 12))
    second, other_children, other_listed = image(20, ("pr-6",), (21,))
    fake = Refusing(
        [first, *children, second, *other_children],
        {5: "closed", 6: "closed"},
        listed | other_listed,
    )
    assert prune(fake, apply=True) == 1
    assert fake.deleted == [20, 21]
    captured = capsys.readouterr()
    assert refusal in captured.err
    assert "1 deletion(s) failed" in captured.err
    assert (
        f"kept version 10 ({digest(10)}, pr-5) and its 2 platform manifest(s): the index could "
        "not be deleted" in captured.out
    )
    # Every manifest that an index left in the registry lists is still there
    remaining = {v.digest for v in fake.versions() if v.id not in fake.deleted}
    for version in fake.versions():
        if version.digest in remaining:
            assert set(fake.platform_manifests(version.digest)) <= remaining
    # The next run tries the same index again, and only the index
    again = Refusing(
        [v for v in fake.versions() if v.digest in remaining],
        {5: "closed", 6: "closed"},
        listed,
    )
    assert prune(again, apply=True) == 1
    assert again.deleted == []


def test_a_platform_manifest_shared_with_an_index_that_cannot_be_deleted_stays(
    capsys: pytest.CaptureFixture[str],
) -> None:
    first, children, listed = image(10, ("pr-5",), (11, 12))
    second = PackageVersion(20, digest(20), ("pr-6",))
    fake = registry(
        [(first, children, listed), (second, [], {second.digest: [digest(11)]})],
        {5: "closed", 6: "closed"},
        refuse={20},
    )
    assert prune(fake, apply=True) == 1
    assert fake.deleted == [10, 12]
    assert (
        f"kept version 20 ({digest(20)}, pr-6) and its 1 platform manifest(s)"
        in capsys.readouterr().out
    )


def test_without_a_token_nothing_runs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert main([]) == 2
    assert "GITHUB_TOKEN is not set or empty" in capsys.readouterr().err


# --- The requests to GitHub ----------------------------------------------------------------------


class FakeApi:
    """The answers of api.github.com and ghcr.io by method and address, for GitHub._request."""

    def __init__(self, answers: dict[tuple[str, str], tuple[int, bytes]]) -> None:
        self.answers = answers
        self.requests: list[tuple[str, str, dict[str, str]]] = []

    def __call__(
        self, url: str, method: str = "GET", headers: dict[str, str] | None = None
    ) -> tuple[int, bytes]:
        self.requests.append((method, url, headers or {}))
        return self.answers[(method, url)]


PACKAGE = "https://api.github.com/orgs/manypens-hq/packages/container/manypens"


def github(monkeypatch: pytest.MonkeyPatch, api: FakeApi) -> GitHub:
    client = GitHub("token-of-the-run", "manypens-hq", "manypens", "manypens-hq/manypens")
    monkeypatch.setattr(client, "_request", api)
    return client


def listing(first: int, count: int, tags: list[str]) -> bytes:
    return json.dumps(
        [
            {"id": n, "name": digest(n), "metadata": {"container": {"tags": tags}}}
            for n in range(first, first + count)
        ]
    ).encode()


def test_the_versions_are_read_page_by_page(monkeypatch: pytest.MonkeyPatch) -> None:
    api = FakeApi(
        {
            ("GET", f"{PACKAGE}/versions?per_page=100&page=1"): (200, listing(1, 100, ["edge"])),
            ("GET", f"{PACKAGE}/versions?per_page=100&page=2"): (200, listing(101, 2, [])),
        }
    )
    versions = github(monkeypatch, api).versions()
    assert [v.id for v in versions] == list(range(1, 103))
    assert versions[0] == PackageVersion(1, digest(1), ("edge",))
    assert versions[-1].tags == ()
    headers = api.requests[0][2]
    assert headers["Authorization"] == "Bearer token-of-the-run"
    assert headers["X-GitHub-Api-Version"] == "2022-11-28"


def test_the_time_of_the_last_push_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = [
        {"id": 1, "name": digest(1), "updated_at": "2026-11-30T12:00:00Z", "metadata": {}},
        {"id": 2, "name": digest(2), "metadata": {}},
    ]
    api = FakeApi(
        {("GET", f"{PACKAGE}/versions?per_page=100&page=1"): (200, json.dumps(entries).encode())}
    )
    first, second = github(monkeypatch, api).versions()
    assert first.pushed == datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    assert second.pushed is None


def test_answers_that_are_not_the_expected_ones_are_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    pulls = "https://api.github.com/repos/manypens-hq/manypens/pulls"
    api = FakeApi(
        {
            ("GET", f"{PACKAGE}/versions?per_page=100&page=1"): (403, b'{"message": "no"}'),
            ("GET", f"{pulls}/5"): (200, b'{"state": "closed"}'),
            ("GET", f"{pulls}/6"): (404, b'{"message": "Not Found"}'),
            ("GET", f"{pulls}/7"): (500, b"oops"),
            ("DELETE", f"{PACKAGE}/versions/10"): (204, b""),
            ("DELETE", f"{PACKAGE}/versions/11"): (403, b'{"message": "Forbidden"}'),
        }
    )
    client = github(monkeypatch, api)
    with pytest.raises(ApiError, match="listing the versions of the package: 403"):
        client.versions()
    assert client.pull_request_state(5) == "closed"
    assert client.pull_request_state(6) is None
    with pytest.raises(ApiError, match="the state of pull request 7: 500"):
        client.pull_request_state(7)
    client.delete(PackageVersion(10, digest(10), ("pr-5",)))
    with pytest.raises(ApiError, match=r"deleting the version 11 .*: 403"):
        client.delete(PackageVersion(11, digest(11), ()))


@pytest.mark.parametrize("status", [200, 202, 404, 403, 500])
def test_only_the_answer_204_is_a_deletion(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    api = FakeApi({("DELETE", f"{PACKAGE}/versions/10"): (status, b"")})
    with pytest.raises(ApiError, match=rf"deleting the version 10 .*: {status}"):
        github(monkeypatch, api).delete(PackageVersion(10, digest(10), ("pr-5",)))


def test_the_platforms_of_an_index_come_from_the_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    index = {"manifests": [{"digest": digest(11)}, {"digest": digest(12)}]}
    token = "https://ghcr.io/token?service=ghcr.io&scope=repository%3Amanypens-hq%2Fmanypens%3Apull"
    manifests = "https://ghcr.io/v2/manypens-hq/manypens/manifests"
    api = FakeApi(
        {
            ("GET", token): (200, b'{"token": "pull-token"}'),
            ("GET", f"{manifests}/{digest(10)}"): (200, json.dumps(index).encode()),
            ("GET", f"{manifests}/{digest(11)}"): (200, b'{"layers": []}'),
            ("GET", f"{manifests}/{digest(13)}"): (404, b""),
        }
    )
    client = github(monkeypatch, api)
    assert client.platform_manifests(digest(10)) == [digest(11), digest(12)]
    assert client.platform_manifests(digest(11)) == []
    with pytest.raises(ApiError, match="404"):
        client.platform_manifests(digest(13))
    assert [request[1] for request in api.requests].count(token) == 1  # one token for all
    assert api.requests[1][2]["Authorization"] == "Bearer pull-token"
    assert "application/vnd.oci.image.index.v1+json" in api.requests[1][2]["Accept"]
