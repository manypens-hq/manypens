"""Going back with the tables of Projects: `manypens migrate --chain projects --to REVISION` takes
the chain back to an earlier revision or to base. Every migration says what its downgrade deletes
(downgrade_loses), so the command can name it and ask before it goes back; going back without
data loses nothing, going back over data is refused until it is accepted, and the chain goes up
again afterwards."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import Connection, inspect, text

from manypens.core import migrate
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.migrate import upgrade
from manypens.projects.models import Import
from projects.support import LiveClient
from projects.test_access import make_scene, start
from projects.test_answers import called
from projects.test_links import patch_mission, patch_task
from projects.test_reports import answer, asked, reported
from projects.test_work_items import create_mission, create_project, create_task

HEAD = "projects_0016"
CHAIN = "projects"
REVISIONS = [f"projects_{n:04d}" for n in range(1, 17)]


@contextmanager
def connected(settings: Settings) -> Iterator[Connection]:
    engine = make_engine(settings.database_url)
    try:
        with engine.begin() as conn:
            yield conn
    finally:
        engine.dispose()


def projects_tables(settings: Settings) -> set[str]:
    with connected(settings) as conn:
        return {t for t in inspect(conn).get_table_names() if t.startswith("projects_")}


def manypens(settings: Settings, *args: str) -> subprocess.CompletedProcess[str]:
    """The command `manypens` of this environment on the database of the test."""
    env = {
        **os.environ,
        "MP_DATABASE_URL": settings.database_url,
        "MP_SECRET_KEY": settings.secret_key,
    }
    command = Path(sys.executable).parent / "manypens"
    return subprocess.run(
        [str(command), *args, "--data-dir", str(settings.data_dir)],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_every_migration_says_what_its_way_back_deletes(settings: Settings) -> None:
    upgrade(settings)
    plan = migrate.plan(settings, migrate.BASE, CHAIN)
    assert [undo.revision for undo in plan.down] == list(reversed(REVISIONS))
    # Each one says it, and an empty database loses nothing.
    assert plan.unchecked == []
    assert plan.losses == []


def test_the_command_goes_back_one_step_and_to_base_and_up_again(settings: Settings) -> None:
    upgrade(settings)
    tables = projects_tables(settings)
    back = manypens(settings, "migrate", "--chain", CHAIN, "--to", "projects_0013", "--yes")
    assert back.returncode == 0, back.stderr
    assert "went back from revision projects_0016 to revision projects_0013" in back.stdout
    assert tables - projects_tables(settings) == {"projects_workspace_settings", "projects_demo"}

    down = manypens(settings, "migrate", "--chain", CHAIN, "--to", "base", "--yes")
    assert down.returncode == 0, down.stderr
    # Only the version table is left, without a revision.
    assert projects_tables(settings) == {"projects_alembic_version"}
    assert migrate.plan(settings, HEAD, CHAIN).current is None
    with connected(settings) as conn:
        # The tables of the platform stay.
        assert {"accounts", "workspaces"} <= set(inspect(conn).get_table_names())

    up = manypens(settings, "migrate")
    assert up.returncode == 0, up.stderr
    assert projects_tables(settings) == tables
    plan = migrate.plan(settings, HEAD, CHAIN)
    assert (plan.current, plan.up, plan.down) == (HEAD, [], [])


def test_the_way_back_names_what_each_migration_deletes(
    live: LiveClient, settings: Settings
) -> None:
    # Two projects with one mission and four tasks; the shared connection as the worker access and
    # a key as the manager access, with T-1, T-3, and M-1 released.
    scene = make_scene(live)
    owner = scene.owner
    for switch in ("mayPlan", "mayAnswer", "mayClose"):
        response = owner.patch(f"/api/projects/access/{scene.manager_access}", {switch: True})
        assert response.status_code == 200, response.text
    # The main session creates a mission and a task, closes the task, and releases T-2: four
    # changes to the plan, one of a kind that only the newest schema knows.
    called(scene.manager, "projects_create_mission", {"title": "Prints"})
    created = called(scene.manager, "projects_create_task", {"title": "Price the prints"})
    called(scene.manager, "projects_set_state", {"context": created["id"], "state": "done"})
    called(scene.manager, "projects_release", {"context": "T-2"})
    # A run reports, sets a branch (a change to its context), and asks; a person answers, sends a
    # message, and the run picks both up.
    first_run, token = start(scene.worker, "T-1")
    reported(scene.worker, token, "T-1", "progress", "Half way")
    result = scene.worker.call(
        "projects_report",
        {"run_token": token, "about": "T-1", "kind": "progress", "branch": "feat/start-page"},
    )
    assert not result.is_error, result.text
    question = asked(scene.worker, token, "T-1", "Which headline?")
    answer(scene, question, text="The short one")
    response = owner.post(
        f"/api/projects/tasks/{scene.tasks['T-1']['id']}/messages", {"text": "Hi"}
    )
    assert response.status_code == 201, response.text
    message = response.json()["ref"]
    picked = called(scene.worker, "projects_ack", {"run_token": token, "ids": [question, message]})
    assert {r["status"] for r in picked["results"]} == {"picked_up"}
    response = owner.put(
        f"/api/projects/workspaces/{scene.workspace.id}/quiet-hours",
        {"timezone": "Europe/Berlin", "start": "23:00", "end": "07:00"},
    )
    assert response.status_code == 200, response.text
    assert patch_task(scene, "T-2", {"pr": "https://example.com/pull/7"}).status_code == 200
    assert patch_mission(scene, {"branch": "feat/launch"}).status_code == 200
    # A run in T-3 takes over an earlier one there, reports and asks, picks up the answer and a
    # message, and is ended and taken over by the next run there, which picks up the answer to its
    # second question; later it loses its access, and one release loses it too.
    earlier, _ = start(scene.worker, "T-3")
    assert owner.post(f"/api/projects/runs/{earlier}/end", {}).status_code == 200
    lost_run, lost_token = start(scene.worker, "T-3")
    reported(scene.worker, lost_token, "T-3", "progress", "Started")
    colors = asked(scene.worker, lost_token, "T-3", "Which colors?")
    answer(scene, colors, text="Blue")
    response = owner.post(
        f"/api/projects/tasks/{scene.tasks['T-3']['id']}/messages", {"text": "Go"}
    )
    assert response.status_code == 201, response.text
    note = response.json()["ref"]
    called(scene.worker, "projects_ack", {"run_token": lost_token, "ids": [colors, note]})
    font = asked(scene.worker, lost_token, "T-3", "Which font?")
    assert owner.post(f"/api/projects/runs/{lost_run}/end", {}).status_code == 200
    answer(scene, font, text="Geist")
    _, next_token = start(scene.worker, "T-3")
    picked = called(scene.worker, "projects_ack", {"run_token": next_token, "ids": [font]})
    assert picked["results"][0]["status"] == "picked_up", picked
    # A task moves out of a mission of a project that is deleted afterwards: the history of its
    # move keeps the number of that mission only.
    old = create_project(owner, scene.workspace.id, "Old")
    leaving = create_task(owner, old, "Keep", missionId=create_mission(owner, old, "Old")["id"])
    response = owner.post(f"/api/projects/tasks/{leaving['id']}/move", {"projectId": scene.project})
    assert response.status_code == 200, response.text
    assert owner.delete(f"/api/projects/{old}").status_code in (200, 204)
    # The first run of T-1 is ended; the next one takes over what it picked up.
    assert owner.post(f"/api/projects/runs/{first_run}/end", {}).status_code == 200
    start(scene.worker, "T-1")
    # A mission run works on two tasks of its mission; later it loses its access.
    mission_run, mission_token = start(scene.worker, "M-1")
    called(scene.worker, "projects_focus", {"run_token": mission_token, "tasks": ["T-1", "T-2"]})
    # An import of a backlog that was started.
    with live.app.state.sessionmaker() as db:
        db.add(
            Import(
                workspace_id=scene.workspace.id,
                project_id=uuid.UUID(scene.project),
                file_name="tasks.md",
                sha256="0" * 64,
                size=0,
            )
        )
        db.commit()
    with connected(settings) as conn:
        ids = {"run": lost_run, "task": scene.tasks["T-3"]["id"], "mission_run": mission_run}
        if conn.dialect.name == "sqlite":
            ids = {k: v.replace("-", "") for k, v in ids.items()}
        conn.execute(
            text("UPDATE projects_runs SET access_id = NULL WHERE id IN (:run, :mission_run)"), ids
        )
        # The import created T-3.
        conn.execute(
            text(
                "UPDATE projects_tasks SET import_id = (SELECT id FROM projects_imports) "
                "WHERE id = :task"
            ),
            ids,
        )
        conn.execute(
            text("UPDATE projects_releases SET access_id = NULL WHERE task_id = :task"), ids
        )
        # M-1 done by the main session, notes for the worker of M-1 and of T-2; an answer of the
        # main session for every answer, and every question sent on to people.
        ids["mission"] = scene.mission["id"]
        ids["manager"] = scene.manager_access
        ids["notes"] = scene.tasks["T-2"]["id"]
        if conn.dialect.name == "sqlite":
            ids = {k: v.replace("-", "") for k, v in ids.items()}
        conn.execute(
            text(
                "UPDATE projects_missions SET state = 'done', worker_notes = 'Short', "
                "state_by_access = :manager WHERE id = :mission"
            ),
            ids,
        )
        conn.execute(
            text("UPDATE projects_tasks SET worker_notes = 'Short' WHERE id = :notes"), ids
        )
        conn.execute(text("UPDATE projects_answers SET answered_by_label = 'Main session'"))
        conn.execute(text("UPDATE projects_questions SET escalated_at = CURRENT_TIMESTAMP"))

    plan = migrate.plan(settings, migrate.BASE, CHAIN)
    assert plan.unchecked == []
    assert dict(plan.losses) == {
        "projects_0015": ["the agents of 2 accesses of projects"],
        "projects_0014": ["1 setting of quiet hours"],
        "projects_0013": [
            "1 change to the plan",
            "1 release without an access",
            "2 runs without an access or a context",
            "1 report of such a run",
            "2 questions of such runs",
            "2 answers to such questions",
            "3 pickups of such runs or answers",
            "2 takeovers of or by such runs",
            "2 tasks such runs worked on",
            "1 number of a deleted mission a task moved out of",
            "1 access that may close",
            "2 states set by the main session",
        ],
        "projects_0012": [
            "4 changes to a context",
            "3 missions or tasks with a branch or pull request",
        ],
        "projects_0010": ["1 mission done", "2 missions or tasks with notes for the worker"],
        "projects_0009": [
            "1 access that may answer",
            "3 answers of the main session",
            "3 questions sent on to people",
        ],
        "projects_0008": [
            "4 changes to the plan",
            "1 access that may plan",
            "3 missions, tasks, or releases made by the main session",
        ],
        "projects_0007": ["2 messages", "2 pickups of messages"],
        "projects_0006": ["5 pickups", "4 takeovers of runs"],
        "projects_0005": ["3 reports", "3 questions", "3 answers"],
        "projects_0004": [
            "2 accesses of agents",
            "4 releases",
            "6 runs",
            "2 tasks runs worked on",
        ],
        "projects_0003": ["1 import of a backlog", "1 task created by an import"],
        "projects_0002": ["2 projects", "2 missions", "6 tasks", "1 counter of readable numbers"],
    }
    # One step back names only what that step deletes.
    step = migrate.plan(settings, "projects_0013", CHAIN)
    assert step.losses == [
        ("projects_0015", ["the agents of 2 accesses of projects"]),
        ("projects_0014", ["1 setting of quiet hours"]),
    ]

    # The command refuses to lose it unless told so, and then goes back over it.
    refused = manypens(settings, "migrate", "--chain", CHAIN, "--to", "projects_0012", "--yes")
    assert refused.returncode != 0
    assert "1 setting of quiet hours" in refused.stdout + refused.stderr
    assert "2 runs without an access or a context" in refused.stdout + refused.stderr
    assert "projects_workspace_settings" in projects_tables(settings)
    back = manypens(
        settings, "migrate", "--chain", CHAIN, "--to", "projects_0012", "--yes", "--discard"
    )
    assert back.returncode == 0, back.stderr
    # After the way back, what the older schema keeps is still there: everything but what the two
    # steps back deleted (the release and the two runs without an access, with what names them:
    # the change of a new kind, one report, two questions with their answers and the pickups,
    # two takeovers, and the tasks the mission run worked on). Then the chain goes up again.
    later = migrate.plan(settings, migrate.BASE, CHAIN)
    assert later.unchecked == []
    assert dict(later.losses) == {
        "projects_0012": [
            "4 changes to a context",
            "3 missions or tasks with a branch or pull request",
        ],
        "projects_0010": ["1 mission done", "2 missions or tasks with notes for the worker"],
        "projects_0009": [
            "1 access that may answer",
            "1 answer of the main session",
            "1 question sent on to people",
        ],
        "projects_0008": [
            "3 changes to the plan",
            "1 access that may plan",
            "3 missions, tasks, or releases made by the main session",
        ],
        "projects_0007": ["2 messages", "1 pickup of a message"],
        "projects_0006": ["2 pickups", "2 takeovers of runs"],
        "projects_0005": ["2 reports", "1 question", "1 answer"],
        "projects_0004": ["2 accesses of agents", "3 releases", "4 runs"],
        "projects_0003": ["1 import of a backlog", "1 task created by an import"],
        "projects_0002": ["2 projects", "2 missions", "6 tasks", "1 counter of readable numbers"],
    }
    upgrade(settings)
    assert migrate.plan(settings, HEAD, CHAIN).current == HEAD
