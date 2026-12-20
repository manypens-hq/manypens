"""The guide "Moving a pip installation to Docker" (docs/installation.md) and the check that runs
its commands (scripts/check_docker_move.py) stay together.

The check runs the commands of the guide with Docker, which the tests here do not need: they make
sure that the check finds every step of the guide and runs it as written, apart from the changes
its docstring names, and that the messages the guide quotes are those of `manypens init`.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import check_docker_move as check
import pytest
import yaml

from manypens import cli

GUIDE = check.GUIDE.read_text(encoding="utf-8")


def test_the_check_finds_every_step_of_the_guide() -> None:
    steps = check.guide_steps(GUIDE)
    assert set(steps) == {"stop", "copy", "start", "back"}
    # Without the indentation of the list the blocks stand in
    assert all(line == line.lstrip() for step in steps.values() for line in step.splitlines())
    assert "sudo systemctl disable --now manypens" in steps["stop"]
    assert steps["copy"].startswith("docker compose run --rm --no-deps --user 0 ")
    assert "cp -a /from/. /data/ && chown -R 10001:10001 /data" in steps["copy"]
    assert "docker compose up -d" in steps["start"]
    assert "cp -a /data/. /to/" in steps["back"]
    assert "sudo chown -R manypens:manypens /var/lib/manypens" in steps["back"]
    assert check.version_command(steps["back"]) == (
        "docker compose run --rm --no-deps manypens --version"
    )


def test_the_step_back_installs_the_version_of_the_image() -> None:
    back = check.guide_steps(GUIDE)["back"]
    for changed in (
        back.replace('"manypens==$version"', "--upgrade manypens"),
        back.replace(' manypens --version)"', ' manypens version)"'),
    ):
        with pytest.raises(check.Failure, match="version of the image"):
            check.version_command(changed)


def test_a_copy_while_the_server_runs_takes_the_directory_of_the_backup() -> None:
    """The guide names the directory the backup of a running server writes, with the files of
    the data directory, and the volume of the step copy that it replaces."""
    running = GUIDE.split("<!-- backup: running -->", 1)[1].split("```", 2)[1]
    made = re.search(r"^mkdir (\S+)$", running, re.M)
    assert made is not None, running
    backup = made.group(1)
    # The files under the names of the data directory, as `cp -a /from/. /data/` takes them
    assert f" {backup}/manypens.sqlite3\n" in running
    assert f"/manypens.toml {backup}/\n" in running
    assert f"/images {backup}/;" in running
    text = " ".join(GUIDE.split())
    copy = check.guide_steps(GUIDE)["copy"]
    assert f"--volume {check.INSTALLED}:/from:ro" in copy
    assert f"`--volume /path/to/{backup}:/from:ro`" in text
    assert f"in place of `--volume {check.INSTALLED}:/from:ro`" in text


def test_after_a_taken_port_the_guide_creates_the_container_anew() -> None:
    """Right after the message of a start while port 8100 is taken, the guide says how to get a
    container with its port, and how to see that it has one; the check runs both."""
    assert check.after_a_taken_port(GUIDE) == (
        "docker compose up -d --force-recreate",
        "docker compose port manypens 8100",
    )
    for changed in (
        GUIDE.replace("`docker compose up -d --force-recreate`", "`docker compose up -d`"),
        GUIDE.replace("`docker compose port manypens 8100`", "`docker compose ps`"),
        GUIDE.replace("host port 127.0.0.1:8100/tcp:", "host port:"),
    ):
        with pytest.raises(check.Failure, match="guide"):
            check.after_a_taken_port(changed)


def test_a_step_missing_from_the_guide_or_a_copy_without_the_owner_is_found() -> None:
    without_back = GUIDE.replace("<!-- docker move: back -->", "")
    with pytest.raises(check.Failure, match="steps"):
        check.guide_steps(without_back)
    without_owner = GUIDE.replace(" && chown -R 10001:10001 /data", "")
    with pytest.raises(check.Failure, match="10001"):
        check.guide_steps(without_owner)


@pytest.mark.parametrize("root", [True, False])
def test_the_check_changes_only_the_paths_the_user_and_the_service(root: bool) -> None:
    steps = check.guide_steps(GUIDE)
    data = Path("/tmp/check/lib/manypens")
    image = "manypens:local"
    ids = f"{os.getuid()}:{os.getgid()}"
    copy = check.as_in_the_check(steps["copy"], data, image=image, root=root)
    assert copy == steps["copy"].replace("/var/lib/manypens", str(data))
    back = check.as_in_the_check(steps["back"], data, image=image, root=root).splitlines()
    owner = (
        f"chown -R {ids} {data}"
        if root
        else f"docker run --rm --user 0 --volume {data}:/x {image} chown -R {ids} /x"
    )
    assert back == [
        'version="$(docker compose run --rm --no-deps manypens --version)"',
        "docker compose stop",
        f"mv {data} {data}.before-docker",
        f"install -d -m 0700 {data}",
        "docker compose run --rm --no-deps --user 0 --volume "
        f"{data}:/to manypens sh -c 'cp -a /data/. /to/'",
        "docker compose down",
        owner,
    ]
    start = check.as_in_the_check(steps["start"], data, image=image, root=root)
    assert start == steps["start"]


def test_the_compose_file_of_the_check_is_the_example_with_its_image_port_and_network() -> None:
    example = yaml.safe_load(check.COMPOSE.read_text(encoding="utf-8"))
    changed = yaml.safe_load(check.compose_file("manypens:local", 18123, 199))
    service = changed["services"]["manypens"]
    assert service["image"] == "manypens:local"
    assert service["ports"] == ["127.0.0.1:18123:8100"]
    assert service["environment"]["MP_BASE_URL"] == "http://127.0.0.1:18123"
    assert service["environment"]["MP_TRUSTED_PROXIES"] == "172.30.199.1"
    assert changed["networks"]["default"]["ipam"]["config"] == [
        {"subnet": "172.30.199.0/24", "gateway": "172.30.199.1"}
    ]
    for name in ("image", "ports", "environment"):
        del service[name]
        del example["services"]["manypens"][name]
    del changed["networks"], example["networks"]
    assert changed == example
    # The guide tells what the restart policy of the example does
    assert f"| `{example['services']['manypens']['restart']}` (the example) |" in GUIDE


def test_the_messages_the_guide_quotes_are_those_of_manypens_init(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """In the container the data directory is /data; here a directory with that name."""
    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    secret = "k" * 10 + "Random-1234567890-abcdefghijklmnop"
    (data / "manypens.toml").write_text(f'secret_key = "{secret}"\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    for name in [n for n in os.environ if n.startswith("MP_")]:
        monkeypatch.delenv(name)
    monkeypatch.setattr(cli, "migrate_database", lambda settings, say: None)
    # Without the migration there are no tables for the search index to fill
    monkeypatch.setattr(cli, "rebuild_search", lambda settings, say, **options: {})
    monkeypatch.setattr(cli, "setup_done", lambda settings: True)
    assert cli.main(["init", "--data-dir", "data"]) == 0
    said = capsys.readouterr().out.splitlines()
    assert said[0] == check.KEPT.replace("/data/", f"{data}/")
    assert check.ADMIN_EXISTS in said
    assert f"`{check.KEPT}`" in GUIDE
    assert f"`{check.ADMIN_EXISTS}`" in GUIDE

    def refused(path: Path) -> bool:
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(cli, "write_config_file", refused)
    assert cli.main(["init", "--data-dir", "data"]) == 2
    message = capsys.readouterr().err
    assert message.startswith(check.NOT_OWNED.replace("/data/", f"{data}/"))
    assert f"`{check.NOT_OWNED}`" in GUIDE
