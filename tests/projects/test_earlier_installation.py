"""A database of an earlier installation of Projects, when it was a package of its own, runs on:
the chain of migrations keeps its name, its version table, and its revisions, so `manypens
migrate` takes such a database further from the revision it stands at, without a step of its own,
and the projects, missions, and tasks in it stay as they were."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from alembic import command
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient

from manypens.app import create_app
from manypens.core.config import Settings
from manypens.core.migrate import alembic_config, upgrade
from projects.support import SECRET_KEY, Person, new_workspace
from projects.test_migrations import HEAD, VERSION_TABLE, database_state, projects_chain
from projects.test_work_items import create_mission, create_project, create_task

# Every revision of the chain with the one before it, as the earlier releases of Projects wrote
# them into their databases: a revision that is renamed or reordered would leave such a database
# at a revision the chain no longer knows.
REVISIONS = [
    ("projects_0001", None),
    *((f"projects_{n:04d}", f"projects_{n - 1:04d}") for n in range(2, 15)),
]
# The revision before the newest one: a database of an earlier release that is behind
EARLIER = "projects_0013"


def test_the_revisions_keep_their_names_their_order_and_their_files() -> None:
    script = ScriptDirectory.from_config(alembic_config(chain=projects_chain()))
    revisions = list(script.walk_revisions())
    assert sorted((r.revision, r.down_revision) for r in revisions) == REVISIONS
    assert REVISIONS[-1][0] == HEAD
    for revision in revisions:
        assert revision.path is not None
        assert Path(revision.path).name == f"{revision.revision}.py"
    assert projects_chain().version_table == VERSION_TABLE


def migrate(settings: Settings) -> str:
    """`manypens migrate` on the database of the settings, as an operator runs it after an update;
    its output."""
    environment = {
        **os.environ,
        "MP_DATABASE_URL": settings.database_url,
        "MP_SECRET_KEY": SECRET_KEY,
        "MP_DATA_DIR": str(settings.data_dir),
    }
    done = subprocess.run(
        [sys.executable, "-m", "manypens", "migrate"],
        env=environment,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


def work_items(person: Person, project: str) -> dict[str, Any]:
    """The missions and tasks of a project as the web interface reads them."""
    found = person.get(f"/api/projects/{project}")
    assert found.status_code == 200, found.text
    tasks = person.get(f"/api/projects/{project}/tasks")
    assert tasks.status_code == 200, tasks.text
    return {
        "missions": sorted((m["ref"], m["title"]) for m in found.json()["missions"]),
        "tasks": sorted(
            (t["ref"], t["title"], (t["mission"] or {}).get("ref")) for t in tasks.json()["tasks"]
        ),
    }


def test_a_database_of_an_earlier_installation_is_migrated_from_where_it_stands(
    settings: Settings,
) -> None:
    upgrade(settings)
    with TestClient(create_app(settings, announce_setup_key=False)) as client:
        workspace = new_workspace(client)
        owner = workspace.owner
        project = create_project(owner, workspace.id)
        tasks = [create_task(owner, project, title) for title in ("Draft", "Review", "Publish")]
        create_mission(owner, project, "First release", taskIds=[tasks[0]["id"], tasks[1]["id"]])
        before = work_items(owner, project)
    assert before == {
        "missions": [("M-1", "First release")],
        "tasks": [("T-1", "Draft", "M-1"), ("T-2", "Review", "M-1"), ("T-3", "Publish", None)],
    }

    # The database as an earlier release left it: its tables of Projects one revision behind
    command.downgrade(alembic_config(settings, projects_chain()), EARLIER)
    assert database_state(settings)[1] == [EARLIER]

    output = migrate(settings)
    assert (
        f"The tables of the tool projects were migrated from revision {EARLIER} to revision "
        f"{HEAD} (1 migration)."
    ) in output
    assert database_state(settings)[1] == [HEAD]
    # Once at the newest revision, as a database of the last release of Projects is, there is
    # nothing to do
    assert f"The tables of the tool projects are up to date (revision {HEAD})." in migrate(settings)

    with TestClient(create_app(settings, announce_setup_key=False)) as client:
        owner.client = client
        assert work_items(owner, project) == before
        # The numbers go on from where they were
        assert create_task(owner, project, "Announce")["ref"] == "T-4"
