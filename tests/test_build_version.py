"""scripts/build_version.py derives the version of a build and the tags of its image.

Each test builds a small repository with commits and tags in a temporary directory and asks the
script for the version of a channel: pr and edge get a development version that is higher than
the newest release and unique per commit, a tag vX.Y.ZrcN or vX.Y.Z builds exactly that version
(a release as a candidate image, whose tags X.Y.Z and latest come with promote), and everything
else is refused without a change to pyproject.toml. Every version is checked with
`packaging`, the library pip and the package index read versions with. The repository has the
packages of ManyPens (packages/*/pyproject.toml), which share the version and pin each other to
it.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import build_version
import pytest
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = """\
[build-system]
requires = ["hatchling==1.31.0"]

[project]
name = "{name}"
version = "{version}"
description = "A whiteboard."
dependencies = [{pins}]

[tool.example]
target-version = "py312"
"""
# The packages, with the packages of ManyPens they pin
PACKAGES = {
    "core": ("manypens-core", ['"fastapi>=0.1"']),
    "draw": ("manypens-draw", ['"manypens-core=={version}"', '"pillow>=1.0"']),
    "suite": (
        "manypens",
        ['"manypens-core=={version}"', '"manypens-draw=={version}"'],
    ),
}
EXTRA = '\n[project.optional-dependencies]\npostgres = ["manypens-core[postgres]=={version}"]\n'


def pyproject_of(package: str, version: str) -> str:
    name, pins = PACKAGES[package]
    text = PYPROJECT.format(name=name, version=version, pins=", ".join(pins))
    text = text.replace("{version}", version)
    return text + (EXTRA.format(version=version) if package == "suite" else "")


class Repo:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(root.parent),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_AUTHOR_NAME": "Ada Example",
            "GIT_AUTHOR_EMAIL": "ada@example.com",
            "GIT_COMMITTER_NAME": "Ada Example",
            "GIT_COMMITTER_EMAIL": "ada@example.com",
        }
        root.mkdir()
        self.git("init", "--quiet", "--initial-branch", "main")

    def git(self, *args: str) -> str:
        run = subprocess.run(
            ["git", "-C", str(self.root), *args],
            env=self.env,
            check=True,
            capture_output=True,
            text=True,
        )
        return run.stdout.strip()

    def commit(self, version: str | None = None, message: str = "change") -> str:
        if version is not None:
            for package in PACKAGES:
                file = self.root / "packages" / package / "pyproject.toml"
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(pyproject_of(package, version), encoding="utf-8")
        notes = self.root / "notes.txt"
        notes.write_text(notes.read_text() + "x" if notes.exists() else "x", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", message)
        return self.git("rev-parse", "HEAD")

    def tag(self, name: str, annotated: bool = False) -> None:
        self.git("tag", *(["-a", "-m", name] if annotated else []), name)

    def pyproject(self, package: str = "suite") -> str:
        return (self.root / "packages" / package / "pyproject.toml").read_text(encoding="utf-8")

    def pyprojects(self) -> dict[str, str]:
        return {package: self.pyproject(package) for package in PACKAGES}


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    return Repo(tmp_path / "repo")


def run(
    repo: Repo, capsys: pytest.CaptureFixture[str], *args: str
) -> tuple[int, dict[str, str], str]:
    code = build_version.main(["--root", str(repo.root), *args])
    captured = capsys.readouterr()
    values = dict(line.split("=", 1) for line in captured.out.splitlines())
    return code, values, captured.err


def derived(
    repo: Repo, channel: str, argument: str | None = None, published: tuple[str, ...] = ()
) -> build_version.Build:
    return build_version.derive(build_version.Repository(repo.root), channel, argument, published)


def refused(repo: Repo, channel: str, argument: str | None = None) -> str:
    with pytest.raises(build_version.VersionError) as error:
        derived(repo, channel, argument)
    return str(error.value)


def assert_valid(version: str) -> None:
    assert str(Version(version)) == version  # valid and in its normalized form


# --- pr and edge ---------------------------------------------------------------------------------


def test_a_development_version_and_the_tags_of_its_image(repo: Repo) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.1.0")
    repo.commit("0.2.0")
    head = repo.commit()
    edge = derived(repo, "edge")
    assert edge == build_version.Build("edge", f"0.2.0.dev2+g{head[:12]}", ("edge",))
    pr = derived(repo, "pr", "7")
    assert pr == build_version.Build(
        "pr", f"0.2.0.dev2+pr7.g{head[:12]}", ("pr-7", f"pr-7-{head[:12]}")
    )
    for build in (edge, pr):
        assert_valid(build.version)
        assert Version(build.version).is_devrelease
        assert Version(build.version).local is not None


@pytest.mark.parametrize("tags", [[], ["v0.1.0rc1"], ["v0.1", "release-0.1.0"]])
def test_without_a_release_tag_no_development_version_is_derived(
    repo: Repo, capsys: pytest.CaptureFixture[str], tags: list[str]
) -> None:
    repo.commit("0.1.0")
    for tag in tags:
        repo.tag(tag)
    repo.commit()
    for channel, argument in (("edge", None), ("pr", "7")):
        assert "git fetch --tags" in refused(repo, channel, argument)
    before = repo.pyproject()
    code, values, err = run(repo, capsys, "--write", "edge")
    assert (code, values) == (1, {})
    assert "has no release tag (vX.Y.Z)" in err
    assert repo.pyproject() == before


def test_every_push_of_a_pull_request_keeps_a_tag_of_its_own(repo: Repo) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.1.0")
    first = derived(repo, "pr", "7").docker_tags
    repo.commit()
    second = derived(repo, "pr", "7").docker_tags
    assert first[0] == second[0] == "pr-7"
    assert first[1] != second[1]
    assert all(
        tag.startswith("pr-7-") and len(tag) == len("pr-7-") + 12 for tag in (first[1], second[1])
    )


@pytest.mark.parametrize("annotated", [False, True])
def test_after_a_release_the_next_patch_counts_the_commits_since_its_tag(
    repo: Repo, annotated: bool
) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.1.0", annotated)
    repo.commit()
    head = repo.commit()
    edge = derived(repo, "edge").version
    assert edge == f"0.1.1.dev2+g{head[:12]}"
    assert Version(edge) > Version("0.1.0")
    assert derived(repo, "pr", "12").version == f"0.1.1.dev2+pr12.g{head[:12]}"


def test_a_raised_version_in_pyproject_is_the_base_of_the_development_versions(
    repo: Repo,
) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.1.0")
    head = repo.commit("0.2.0")
    assert derived(repo, "edge").version == f"0.2.0.dev1+g{head[:12]}"


def test_a_later_commit_gets_a_higher_version_and_another_commit_another_one(repo: Repo) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.1.0")
    repo.commit()
    first = derived(repo, "edge").version
    repo.commit()
    second = derived(repo, "edge").version
    assert Version(second) > Version(first)
    repo.git("checkout", "--quiet", "-b", "other", "HEAD~1")
    repo.commit(message="another change")
    third = derived(repo, "edge").version
    assert Version(third).public == Version(second).public
    assert third != second


def test_a_release_candidate_tag_does_not_reset_the_count(repo: Repo) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.1.0")
    repo.commit("0.2.0")
    repo.tag("v0.2.0rc1")
    head = repo.commit()
    assert derived(repo, "edge").version == f"0.2.0.dev2+g{head[:12]}"


def test_on_the_branch_of_a_fix_the_newest_release_of_that_line_counts(repo: Repo) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.1.0")
    repo.commit("0.2.0")
    repo.tag("v0.2.0")
    repo.git("checkout", "--quiet", "-b", "fix", "v0.1.0")
    head = repo.commit("0.1.1")
    assert derived(repo, "edge").version == f"0.1.1.dev1+g{head[:12]}"
    repo.tag("v0.1.1")
    head = repo.commit()
    assert derived(repo, "pr", "3").version == f"0.1.2.dev1+pr3.g{head[:12]}"


def test_a_version_in_pyproject_below_the_newest_release_is_refused(repo: Repo) -> None:
    repo.commit("0.2.0")
    repo.tag("v0.2.0")
    repo.commit("0.1.0")
    assert "the tag v0.2.0 is newer" in refused(repo, "edge")


@pytest.mark.parametrize("number", ["", "0", "07", "12a", "-1", "1 2"])
def test_the_number_of_a_pull_request_has_to_be_a_number(repo: Repo, number: str) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.1.0")
    assert "is not a number" in refused(repo, "pr", number)


@pytest.mark.parametrize("version", ["0.1", "0.1.0.dev1", "0.1.0a1", "0.1.0.post1", "01.1.0"])
def test_a_development_version_needs_a_release_in_pyproject(repo: Repo, version: str) -> None:
    repo.commit(version)
    assert "a development version is derived from" in refused(repo, "edge")


def test_a_candidate_in_pyproject_gives_a_development_version_of_its_release(repo: Repo) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.1.0")
    head = repo.commit("0.2.0rc1")
    assert derived(repo, "edge").version == f"0.2.0.dev1+g{head[:12]}"


# --- Tags ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("annotated", [False, True])
def test_a_release_tag_builds_the_version_of_pyproject_as_a_candidate_image(
    repo: Repo, annotated: bool
) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.1.0")
    repo.commit("0.2.0")
    repo.tag("v0.2.0", annotated)
    assert derived(repo, "tag", "v0.2.0") == build_version.Build(
        "stable", "0.2.0", ("0.2.0-candidate",)
    )
    assert derived(repo, "promote", "v0.2.0", ("v0.1.0", "v0.2.0")) == build_version.Build(
        "stable", "0.2.0", ("0.2.0", "latest")
    )


def test_a_release_of_an_older_line_is_promoted_without_latest(repo: Repo) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.1.0")
    repo.commit("0.2.0")
    repo.tag("v0.2.0")
    repo.git("checkout", "--quiet", "-b", "fix", "v0.1.0")
    repo.commit("0.1.1")
    repo.tag("v0.1.1")
    assert derived(repo, "tag", "v0.1.1").docker_tags == ("0.1.1-candidate",)
    published = ("v0.2.0", "v0.1.1", "v0.1.0")
    assert derived(repo, "promote", "v0.1.1", published) == build_version.Build(
        "stable", "0.1.1", ("0.1.1",)
    )


def test_latest_goes_by_the_published_releases_not_by_the_tags(repo: Repo) -> None:
    """A newer tag whose release is not published does not keep latest; a newer published
    release does."""
    repo.commit("0.1.0")
    repo.tag("v0.1.0")
    repo.commit("0.2.0")
    repo.tag("v0.2.0")
    repo.commit("0.3.0")
    repo.tag("v0.3.0")
    repo.git("checkout", "--quiet", "v0.2.0")
    for published in [("v0.2.0",), ("v0.1.0", "v0.2.0")]:
        assert derived(repo, "promote", "v0.2.0", published).docker_tags == ("0.2.0", "latest")
    assert derived(repo, "promote", "v0.2.0", ("v0.1.0", "v0.2.0", "v0.3.0")).docker_tags == (
        "0.2.0",
    )
    # Only release tags count, not a release candidate or another name
    others = ("v0.2.0", "v0.4.0rc1", "v0.4", "0.4.0", "release-0.4.0")
    assert derived(repo, "promote", "v0.2.0", others).docker_tags == ("0.2.0", "latest")


@pytest.mark.parametrize(
    "published",
    [
        (),
        ("v0.1.0",),
        ("v0.1.0", "v0.3.0"),
        ("v0.2.0rc1", "0.2.0", "release-v0.2.0", "v0.2.0.post1"),
    ],
)
def test_a_release_that_is_not_published_is_not_promoted(
    repo: Repo, published: tuple[str, ...]
) -> None:
    """A run of promote that is started again gets the event of its first run: by then the
    release may be a draft again, a pre-release, or deleted. Then it is not in the list of the
    published releases, and no tag is decided."""
    repo.commit("0.1.0")
    repo.tag("v0.1.0")
    repo.commit("0.2.0")
    repo.tag("v0.2.0")
    repo.commit("0.3.0")
    repo.tag("v0.3.0")
    repo.git("checkout", "--quiet", "v0.2.0")
    with pytest.raises(build_version.VersionError) as error:
        derived(repo, "promote", "v0.2.0", published)
    assert "the release of the tag v0.2.0 is not among the published releases" in str(error.value)
    assert "nothing to promote" in str(error.value)


@pytest.mark.parametrize(
    ("tag", "message"),
    [
        ("v0.2.0rc1", "is not a release (vX.Y.Z): nothing to promote"),
        ("v0.2", "is not a release (vX.Y.Z): nothing to promote"),
        ("0.2.0", "is not a tag of the repository"),
    ],
)
def test_only_a_release_tag_is_promoted(repo: Repo, tag: str, message: str) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.1.0")
    repo.commit("0.2.0")
    repo.tag(tag)
    assert message in refused(repo, "promote", tag)


def test_promote_checks_the_tag_like_a_build(
    repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.1.0")
    repo.tag("v0.1.1")
    assert "is not the version of pyproject.toml" in refused(repo, "promote", "v0.1.1")
    repo.commit()
    assert "is not the commit that is checked out" in refused(repo, "promote", "v0.1.0")
    published = repo.root.parent / "published"
    published.write_text("v0.1.0\n")
    for arguments, message in [
        (["--write", "promote", "v0.1.0", "--published", str(published)], "promote builds nothing"),
        (["promote", "v0.1.0"], "--published"),
    ]:
        with pytest.raises(SystemExit) as usage:
            build_version.main(["--root", str(repo.root), *arguments])
        assert usage.value.code == 2
        assert message in capsys.readouterr().err


def test_the_published_releases_are_read_from_a_file(
    repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.1.0")
    repo.commit("0.2.0")
    repo.tag("v0.2.0")
    repo.git("checkout", "--quiet", "v0.1.0")
    published = repo.root.parent / "published"
    published.write_text("v0.1.0\nv0.2.0\n")
    code, values, _ = run(repo, capsys, "promote", "v0.1.0", "--published", str(published))
    assert (code, values["docker_tags"]) == (0, "0.1.0")
    published.write_text("v0.1.0\n")
    code, values, _ = run(repo, capsys, "promote", "v0.1.0", "--published", str(published))
    assert (code, values["docker_tags"]) == (0, "0.1.0 latest")
    published.write_text("")
    code, values, err = run(repo, capsys, "promote", "v0.1.0", "--published", str(published))
    assert (code, values) == (1, {})
    assert "not among the published releases" in err
    missing = str(repo.root.parent / "missing")
    code, values, err = run(repo, capsys, "promote", "v0.1.0", "--published", missing)
    assert (code, values) == (1, {})
    assert "cannot be read" in err


@pytest.mark.parametrize("project", ["0.2.0", "0.2.0rc2"])
def test_a_release_candidate_tag_builds_its_version(repo: Repo, project: str) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.1.0")
    repo.commit(project)
    repo.tag("v0.2.0rc2")
    build = derived(repo, "tag", "v0.2.0rc2")
    assert build == build_version.Build("rc", "0.2.0rc2", ("0.2.0rc2",))
    assert Version(build.version).is_prerelease
    assert_valid(build.version)


def test_a_release_tag_that_is_not_the_version_of_pyproject_is_refused(repo: Repo) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.1.1")
    assert "is not the version of pyproject.toml (0.1.0)" in refused(repo, "tag", "v0.1.1")


@pytest.mark.parametrize("project", ["0.1.0", "0.3.0", "0.2.0rc1", "0.2.0.dev1"])
def test_a_release_candidate_of_another_version_is_refused(repo: Repo, project: str) -> None:
    repo.commit(project)
    repo.tag("v0.2.0rc2")
    assert "pyproject.toml says" in refused(repo, "tag", "v0.2.0rc2")


def test_a_release_candidate_of_a_release_that_is_out_is_refused(repo: Repo) -> None:
    repo.commit("0.2.0")
    repo.tag("v0.2.0")
    repo.tag("v0.2.0rc1")
    assert "is out already" in refused(repo, "tag", "v0.2.0rc1")


@pytest.mark.parametrize(
    "tag", ["v0.1", "v0.1.0a1", "v0.1.0.post1", "v0.1.0.dev1", "v0.1.0-rc1", "v01.1.0", "vX"]
)
def test_a_tag_of_another_form_is_refused(repo: Repo, tag: str) -> None:
    repo.commit("0.1.0")
    repo.tag(tag)
    assert "is neither a release" in refused(repo, "tag", tag)


def test_a_tag_that_is_not_the_commit_checked_out_or_none_at_all_is_refused(repo: Repo) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.1.0")
    repo.commit()
    assert "is not the commit that is checked out" in refused(repo, "tag", "v0.1.0")
    assert "is not a tag of the repository" in refused(repo, "tag", "v0.1.1")


# --- Writing, output, and errors -----------------------------------------------------------------


def test_write_changes_the_version_and_the_pins_of_every_package_and_nothing_else(
    repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    head = repo.commit("0.1.0")
    repo.tag("v0.0.9")
    code, values, err = run(repo, capsys, "--write", "pr", "5")
    assert code == 0
    assert set(values) == {"channel", "version", "docker_tags", "packages", "files"}
    assert values["channel"] == "pr"
    assert values["docker_tags"] == f"pr-5 pr-5-{head[:12]}"
    version = values["version"]
    assert values["packages"] == "manypens manypens-core manypens-draw"
    assert values["files"].split() == [
        f"manypens-{version}-py3-none-any.whl",
        f"manypens-{version}.tar.gz",
        f"manypens_core-{version}-py3-none-any.whl",
        f"manypens_core-{version}.tar.gz",
        f"manypens_draw-{version}-py3-none-any.whl",
        f"manypens_draw-{version}.tar.gz",
    ]
    assert repo.pyprojects() == {package: pyproject_of(package, version) for package in PACKAGES}
    assert '"manypens-core[postgres]==' + version + '"' in repo.pyproject("suite")
    assert 'target-version = "py312"' in repo.pyproject()
    for package in PACKAGES:
        assert f"packages/{package}/pyproject.toml now says {version}" in err


def test_the_packages_have_to_share_their_version(repo: Repo) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.0.9")
    (repo.root / "packages" / "core" / "pyproject.toml").write_text(
        pyproject_of("core", "0.1.1"), encoding="utf-8"
    )
    message = refused(repo, "edge")
    assert "the packages have different versions" in message
    assert "packages/core/pyproject.toml says 0.1.1" in message
    assert "packages/draw/pyproject.toml says 0.1.0" in message


def test_a_pin_to_another_version_is_refused_and_nothing_is_written(
    repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.0.9")
    suite = repo.root / "packages" / "suite" / "pyproject.toml"
    suite.write_text(
        pyproject_of("suite", "0.1.0").replace("manypens-draw==0.1.0", "manypens-draw==0.0.9"),
        encoding="utf-8",
    )
    before = repo.pyprojects()
    code, values, err = run(repo, capsys, "--write", "edge")
    assert (code, values) == (1, {})
    assert "packages/suite/pyproject.toml: pyproject.toml pins manypens-draw==0.0.9" in err
    assert repo.pyprojects() == before


def test_without_packages_no_version_is_derived(repo: Repo) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.0.9")
    repo.git("rm", "-r", "--quiet", "packages")
    repo.commit()
    assert "has no package (packages/*/pyproject.toml)" in refused(repo, "edge")


def test_without_write_and_for_a_release_nothing_is_written(
    repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.0.9")
    before = repo.pyprojects()
    assert run(repo, capsys, "edge")[0] == 0
    repo.tag("v0.1.0")
    code, values, err = run(repo, capsys, "--write", "tag", "v0.1.0")
    assert (code, values["docker_tags"], err) == (0, "0.1.0-candidate", "")
    published = repo.root.parent / "published"
    published.write_text("v0.0.9\nv0.1.0\n")
    code, values, err = run(repo, capsys, "promote", "v0.1.0", "--published", str(published))
    assert (code, values["docker_tags"], err) == (0, "0.1.0 latest", "")
    assert repo.pyprojects() == before


@pytest.mark.parametrize(
    "arguments",
    [["--write", "tag", "v0.2.0"], ["--write", "tag", "v0.1.0rc1"], ["--write", "pr", "x"]],
)
def test_an_error_writes_nothing_and_prints_no_version(
    repo: Repo, capsys: pytest.CaptureFixture[str], arguments: list[str]
) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.1.0")
    repo.tag("v0.2.0")
    repo.tag("v0.1.0rc1")
    before = repo.pyprojects()
    code, values, err = run(repo, capsys, *arguments)
    assert (code, values) == (1, {})
    assert err.startswith("build_version: error: ")
    assert repo.pyprojects() == before


def test_a_shallow_clone_is_refused(repo: Repo, tmp_path: Path) -> None:
    repo.commit("0.1.0")
    repo.commit()
    shallow = tmp_path / "shallow"
    subprocess.run(
        ["git", "clone", "--quiet", "--depth", "1", f"file://{repo.root}", str(shallow)],
        env=repo.env,
        check=True,
        capture_output=True,
    )
    with pytest.raises(build_version.VersionError, match="shallow clone"):
        build_version.derive(build_version.Repository(shallow), "edge", None)


@pytest.mark.parametrize(
    "text",
    [
        "[project]\nname = 'x'\n",
        '[project]\nversion = "1.0.0"\nversion = "1.0.1"\n',
        '[tool.example]\nversion = "1.0.0"\n[project]\nname = "x"\n',
        'version = "1.0.0"\n[project]\nname = "x"\n',
    ],
)
def test_pyproject_without_exactly_one_version_line_in_project_is_refused(text: str) -> None:
    with pytest.raises(build_version.VersionError):
        build_version.with_version(text, "2.0.0")


def test_the_packages_of_this_repository_have_their_version_line_in_project_and_pin_it() -> None:
    files = build_version.package_files(ROOT)
    assert [file.parent.name for file in files] == ["core", "draw", "projects", "suite"]
    version = build_version.project_version(ROOT)
    assert_valid(version)
    pins = 0
    for file in files:
        text = file.read_text(encoding="utf-8")
        line = build_version.version_line(text)
        assert line["version"] == version
        changed = build_version.with_version(text, "9.9.9.dev1+g0123456789ab")
        assert changed.replace("9.9.9.dev1+g0123456789ab", version) == text
        pins += len(build_version.PIN.findall(text))
    # draw and projects on core; the suite on core, on draw, on projects, and on core with its extra
    assert pins == 6


def test_the_files_are_named_and_sorted_as_the_build_and_sort_name_them() -> None:
    names = ["manypens", "manypens-core", "manypens.Draw"]
    files = build_version.distribution_files(names, "1.2.3.dev4+pr5.gabc")
    assert files == [
        "manypens-1.2.3.dev4+pr5.gabc-py3-none-any.whl",
        "manypens-1.2.3.dev4+pr5.gabc.tar.gz",
        "manypens_core-1.2.3.dev4+pr5.gabc-py3-none-any.whl",
        "manypens_core-1.2.3.dev4+pr5.gabc.tar.gz",
        "manypens_draw-1.2.3.dev4+pr5.gabc-py3-none-any.whl",
        "manypens_draw-1.2.3.dev4+pr5.gabc.tar.gz",
    ]
    sorted_by_sort = subprocess.run(
        ["sort"],
        input="\n".join(reversed(files)) + "\n",
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "LC_ALL": "C"},
    ).stdout.split()
    assert sorted_by_sort == files


def test_promote_names_no_files(repo: Repo, capsys: pytest.CaptureFixture[str]) -> None:
    repo.commit("0.1.0")
    repo.tag("v0.1.0")
    published = repo.root.parent / "published"
    published.write_text("v0.1.0\n", encoding="utf-8")
    code, values, _ = run(repo, capsys, "promote", "v0.1.0", "--published", str(published))
    assert code == 0
    assert "files" not in values
    assert "packages" not in values
