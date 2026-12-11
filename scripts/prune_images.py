#!/usr/bin/env python3
"""Delete the images of pull requests that are closed from the GitHub container registry.

    prune_images.py [--owner ORG] [--package NAME] [--repository OWNER/NAME] [--apply]

The workflow Packages (.github/workflows/packages.yml) pushes an image ghcr.io/ORG/NAME for every
push to a pull request N of the repository, with the tags pr-N (which moves on to the next push)
and pr-N-HASH (the first 12 hex digits of the commit, which stays). Once a pull request is closed,
its images are of no use. This script lists the versions of the container package (the REST API
of GitHub Packages), asks for the state of the pull requests their tags name, and deletes:

- every version whose tags are all of the form pr-N or pr-N-HASH and whose pull requests are all
  closed (merged or not);
- the platform manifests of such a version (the image of each platform that its index lists),
  which the registry keeps as versions without a tag of their own, unless a version that stays
  lists them too. A version that stays is every other one, with or without a tag: the manifest of
  each is read from the registry, and the platform manifests that an index among them lists stay;
- every platform manifest without a tag that no index lists and that was last pushed more than
  7 days ago (AGE). The workflow pushes the image of each platform by its digest and only then
  puts them together into an index; when a run fails or is cancelled in between, the image of a
  platform is left without an index. The 7 days leave a run that is still going its images.

Nothing else is ever deleted: not edge, latest, a version (0.2.0, 0.2.0rc1), the candidate of a
release (0.2.0-candidate), a tag it does not know, the image of a pull request that is open or
that the API does not find, an index without a tag (an earlier image of edge, whose tag moved on),
a platform manifest that an index lists, and no version whose time of the last push is unknown.

Without --apply the script only says what it would delete (a dry run). With --apply it deletes
the indexes first and their platform manifests only after them, so that no index is ever left
pointing to manifests that are gone: an index that cannot be deleted stays complete, with every
platform manifest it lists (one it shares with another index too), and the run says that it is
left and has to be deleted by hand (in the settings of the package); a platform manifest that
cannot be deleted after its index is left without an index, and a later run deletes it once it
is older than AGE. An error stops nothing else, is reported, and ends the script with exit code
1, so that a run that could not delete fails.

The token is read from the environment variable GITHUB_TOKEN; it needs the permission to read
the pull requests of the repository and to delete versions of the package (in a workflow:
`packages: write` and `pull-requests: read`). Exit codes: 0 = done, 1 = an error of the API or
of a deletion, 2 = wrong usage.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

API = "https://api.github.com"
REGISTRY = "https://ghcr.io"
# How old a platform manifest that no index lists has to be before it is deleted
AGE = timedelta(days=7)
# pr-N, and pr-N-HASH with the 12 hex digits of the commit (scripts/build_version.py)
PULL_REQUEST_TAG = re.compile(r"pr-([1-9]\d*)(?:-[0-9a-f]{12})?")
# The media types of a manifest and of an index (a list of the manifests of the platforms)
MANIFEST_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
)


class ApiError(Exception):
    """An answer of the API that is not the expected one."""


@dataclass(frozen=True)
class PackageVersion:
    id: int
    digest: str  # the name of a version of a container package is the digest of its manifest
    tags: tuple[str, ...]
    # The time of the last push of this digest (updated_at of the API); None if unknown
    pushed: datetime | None = None


class Registry(Protocol):
    def versions(self) -> list[PackageVersion]: ...

    def pull_request_state(self, number: int) -> str | None: ...

    def platform_manifests(self, digest: str) -> list[str]: ...

    def delete(self, version: PackageVersion) -> None: ...


class GitHub:
    """The REST API of GitHub and the registry ghcr.io, with the token of the workflow."""

    def __init__(self, token: str, owner: str, package: str, repository: str) -> None:
        self.token, self.owner, self.package, self.repository = token, owner, package, repository
        self._registry_token: str | None = None

    def _request(
        self, url: str, method: str = "GET", headers: dict[str, str] | None = None
    ) -> tuple[int, bytes]:
        request = urllib.request.Request(url, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(request, timeout=60) as answer:
                return int(answer.status), bytes(answer.read())
        except urllib.error.HTTPError as exc:
            return int(exc.code), bytes(exc.read())
        except (urllib.error.URLError, TimeoutError) as exc:
            raise ApiError(f"{method} {url}: {exc}") from exc

    def _api(self, path: str, method: str = "GET") -> tuple[int, Any]:
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        status, body = self._request(f"{API}{path}", method, headers)
        try:
            data = json.loads(body) if body else None
        except ValueError:
            data = body[:200].decode("utf-8", errors="replace")
        return status, data

    def _package(self) -> str:
        return (
            f"/orgs/{urllib.parse.quote(self.owner)}/packages/container/"
            f"{urllib.parse.quote(self.package, safe='')}"
        )

    def versions(self) -> list[PackageVersion]:
        found: list[PackageVersion] = []
        page = 1
        while True:
            status, data = self._api(f"{self._package()}/versions?per_page=100&page={page}")
            if status != 200 or not isinstance(data, list):
                raise ApiError(f"listing the versions of the package: {status} {data}")
            for entry in data:
                tags = entry.get("metadata", {}).get("container", {}).get("tags", [])
                pushed = entry.get("updated_at")
                found.append(
                    PackageVersion(
                        int(entry["id"]),
                        str(entry["name"]),
                        tuple(tags),
                        datetime.fromisoformat(pushed) if isinstance(pushed, str) else None,
                    )
                )
            if len(data) < 100:
                return found
            page += 1

    def pull_request_state(self, number: int) -> str | None:
        status, data = self._api(f"/repos/{self.repository}/pulls/{number}")
        if status == 404:
            return None
        if status != 200 or not isinstance(data, dict):
            raise ApiError(f"the state of pull request {number}: {status} {data}")
        return str(data.get("state"))

    def _pull_token(self) -> str:
        if self._registry_token is None:
            scope = f"repository:{self.owner}/{self.package}:pull"
            query = urllib.parse.urlencode({"service": "ghcr.io", "scope": scope})
            basic = base64.b64encode(f"token:{self.token}".encode()).decode()
            status, body = self._request(
                f"{REGISTRY}/token?{query}", headers={"Authorization": f"Basic {basic}"}
            )
            if status != 200:
                raise ApiError(f"a token of the registry: {status}")
            self._registry_token = str(json.loads(body)["token"])
        return self._registry_token

    def platform_manifests(self, digest: str) -> list[str]:
        """The digests that the manifest `digest` lists: the platform manifests of an index, none
        for the manifest of one platform."""
        headers = {
            "Accept": ", ".join(MANIFEST_TYPES),
            "Authorization": f"Bearer {self._pull_token()}",
        }
        url = f"{REGISTRY}/v2/{self.owner}/{self.package}/manifests/{digest}"
        status, body = self._request(url, headers=headers)
        if status != 200:
            raise ApiError(f"the manifest {digest}: {status}")
        manifest = json.loads(body)
        return [str(entry["digest"]) for entry in manifest.get("manifests", [])]

    def delete(self, version: PackageVersion) -> None:
        status, data = self._api(f"{self._package()}/versions/{version.id}", method="DELETE")
        if status != 204:
            raise ApiError(f"deleting the version {version.id} ({version.digest}): {status} {data}")


def pull_requests(version: PackageVersion) -> list[int] | None:
    """The numbers of the pull requests whose tags are all the tags of `version`, or None if it
    has a tag of another kind (or none)."""
    numbers = []
    for tag in version.tags:
        match = PULL_REQUEST_TAG.fullmatch(tag)
        if match is None:
            return None
        numbers.append(int(match[1]))
    return numbers or None


@dataclass(frozen=True)
class Plan:
    """What is deleted: every index with the platform manifests that go with it, and the old
    platform manifests that no index lists."""

    indexes: list[tuple[PackageVersion, list[PackageVersion]]]
    orphans: list[PackageVersion] = field(default_factory=list)
    # The digests that each of these indexes lists (by the digest of the index), shared ones too
    lists: dict[str, list[str]] = field(default_factory=dict)


def plan(registry: Registry, now: datetime | None = None) -> Plan:
    now = now or datetime.now(UTC)
    versions = registry.versions()
    untagged = {version.digest: version for version in versions if not version.tags}
    states: dict[int, str | None] = {}

    def closed(number: int) -> bool:
        if number not in states:
            states[number] = registry.pull_request_state(number)
        return states[number] == "closed"

    old = []
    for version in versions:
        numbers = pull_requests(version)
        if numbers is not None and all(closed(number) for number in numbers):
            old.append(version)
    children = {version.digest: registry.platform_manifests(version.digest) for version in old}
    listed = {digest for digests in children.values() for digest in digests}
    # What stays lists what it needs: every other version, the tagged ones first. A version
    # without a tag can be an index too (an image whose tag moved on to a newer push); a platform
    # manifest that a read index lists is known to list nothing and is not read again
    kept: set[str] = set()
    single: list[PackageVersion] = []  # read, and the manifest of one platform, not an index
    for version in sorted(versions, key=lambda version: not version.tags):
        if version in old or version.digest in listed or version.digest in kept:
            continue
        lists = registry.platform_manifests(version.digest)
        kept |= set(lists)
        if not lists and not version.tags:
            single.append(version)
    orphans = [
        version
        for version in single
        if version.digest not in kept and version.pushed is not None and now - version.pushed > AGE
    ]
    indexes = []
    taken: set[str] = set()
    for version in old:
        platforms = [
            untagged[digest]
            for digest in children[version.digest]
            if digest in untagged and digest not in kept and digest not in taken
        ]
        taken |= {platform.digest for platform in platforms}
        indexes.append((version, platforms))
    return Plan(indexes, orphans, children)


def describe(version: PackageVersion) -> str:
    tags = ", ".join(version.tags) or "no tag"
    return f"version {version.id} ({version.digest}, {tags})"


def prune(registry: Registry, apply: bool, now: datetime | None = None) -> int:
    planned = plan(registry, now)
    if not planned.indexes and not planned.orphans:
        print("prune_images: no image of a closed pull request, no image without an index")
        return 0
    errors = 0
    verb = "deleting" if apply else "would delete"
    # Every index goes first, then the platform manifests of the indexes that are gone. A platform
    # manifest left behind is no longer listed by any index, so the rule for those without an
    # index deletes it later; an index that could not be deleted keeps every manifest it lists,
    # those it shares with another index too.
    failed: set[str] = set()
    for index, _platforms in planned.indexes:
        print(f"prune_images: {verb} {describe(index)}")
        if not apply:
            continue
        try:
            registry.delete(index)
        except ApiError as exc:
            print(f"prune_images: error: {exc}", file=sys.stderr)
            errors += 1
            failed.add(index.digest)
            listed = len(planned.lists.get(index.digest, []))
            print(
                f"prune_images: kept {describe(index)} and its {listed} platform "
                "manifest(s): the index could not be deleted; it stays complete, delete it by "
                "hand in the settings of the package"
            )
    still_listed = {digest for index in failed for digest in planned.lists.get(index, [])}
    for _index, platforms in planned.indexes:
        for version in platforms:
            if version.digest in still_listed:
                continue
            print(f"prune_images: {verb} {describe(version)}")
            if not apply:
                continue
            try:
                registry.delete(version)
            except ApiError as exc:
                print(f"prune_images: error: {exc}", file=sys.stderr)
                errors += 1
                print(
                    f"prune_images: left {describe(version)} without an index: a later run "
                    f"deletes it once it is older than {AGE.days} days"
                )
    for version in planned.orphans:
        print(f"prune_images: {verb} {describe(version)}: no index lists it")
        if not apply:
            continue
        try:
            registry.delete(version)
        except ApiError as exc:
            print(f"prune_images: error: {exc}", file=sys.stderr)
            errors += 1
    if not apply:
        print("prune_images: dry run, nothing was deleted (--apply deletes)")
    if errors:
        print(f"prune_images: {errors} deletion(s) failed", file=sys.stderr)
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Delete the images of closed pull requests from the container registry."
    )
    parser.add_argument("--owner", default="manypens-hq", help="the organization of the package")
    parser.add_argument("--package", default="manypens", help="the container package")
    parser.add_argument(
        "--repository", default="manypens-hq/manypens", help="the repository of the pull requests"
    )
    parser.add_argument("--apply", action="store_true", help="delete (default: a dry run)")
    args = parser.parse_args(argv)
    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        print("prune_images: error: GITHUB_TOKEN is not set or empty", file=sys.stderr)
        return 2
    try:
        return prune(GitHub(token, args.owner, args.package, args.repository), args.apply)
    except (ApiError, KeyError, ValueError) as exc:
        print(f"prune_images: error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
