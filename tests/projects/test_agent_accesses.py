"""The accesses of Projects move to agents (projects_0015) on a database as a running installation
has it: several accesses with one label on two keys, a worker and a manager of the same label,
ended accesses, open runs, accesses without a label, a key that is gone, and agents a person
created before. Every rule of the migration is checked on it, then the way back.

The workspace, its keys, agents, projects, missions, and tasks are made through the API at the
newest revision; the tables of Projects then go back one step, where the accesses, releases, and
runs are written as that revision kept them."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text

from manypens.app import create_app
from manypens.core import migrate
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.migrate import alembic_config, upgrade
from projects.support import Person, new_workspace
from projects.test_migrations import HEAD, projects_chain
from projects.test_work_items import create_mission, create_project, create_task

BEFORE = "projects_0014"


@contextmanager
def connected(settings: Settings) -> Iterator[Connection]:
    engine = make_engine(settings.database_url)
    try:
        with engine.begin() as conn:
            yield conn
    finally:
        engine.dispose()


@dataclass
class Earlier:
    """The database before the migration: IDs by short names (as the database writes them)."""

    sqlite: bool
    ids: dict[str, str] = field(default_factory=dict)

    def id(self, value: str) -> str:
        """An ID as the database stores it: 32 hex digits on SQLite."""
        return value.replace("-", "") if self.sqlite else value

    def __getitem__(self, name: str) -> str:
        return self.id(self.ids[name])


def key(owner: Person, workspace: uuid.UUID, name: str) -> str:
    response = owner.post(
        f"/api/workspaces/{workspace}/keys", {"name": name, "role": "editor", "expiresInDays": 30}
    )
    assert response.status_code == 201, response.text
    found: str = response.json()["id"]
    return found


def agent(owner: Person, workspace: uuid.UUID, handle: str, name: str) -> str:
    response = owner.post(
        f"/api/workspaces/{workspace}/agents", {"handle": handle, "name": name, "role": "editor"}
    )
    assert response.status_code == 201, response.text
    found: str = response.json()["id"]
    return found


def insert(conn: Connection, table: str, **values: object) -> None:
    names = ", ".join(values)
    marks = ", ".join(f":{name}" for name in values)
    conn.execute(text(f"INSERT INTO {table} ({names}) VALUES ({marks})"), values)


def stamp(minute: int) -> str:
    return f"2026-12-01 10:{minute:02d}:00"


def make_earlier(settings: Settings) -> Earlier:
    upgrade(settings)
    ids: dict[str, str] = {}
    with TestClient(create_app(settings, announce_setup_key=False)) as client:
        first = new_workspace(client)
        second = new_workspace(client, "Second")
        owner = first.owner
        ids["owner"] = str(owner.id)
        ids["ws"], ids["ws2"] = str(first.id), str(second.id)
        for name in ("connection", "laptop", "main", "spare"):
            ids[f"key_{name}"] = key(owner, first.id, name.title())
        ids["key_second"] = key(second.owner, second.id, "Second key")
        ids["key_other"] = key(second.owner, second.id, "Other key")
        # Agents a person made before: lead for the manager label "Main session" (by its name),
        # ada in the second workspace (by its handle), and a disabled one that is left alone.
        ids["lead"] = agent(owner, first.id, "lead", "Main session")
        ids["ada2"] = agent(second.owner, second.id, "ada", "Ada")
        ids["old"] = agent(second.owner, second.id, "old", "Old")
        disabled = second.owner.patch(
            f"/api/workspaces/{second.id}/agents/{ids['old']}", {"disabled": True}
        )
        assert disabled.status_code == 200, disabled.text
        ids["website"] = create_project(owner, first.id, "Website")
        ids["shop"] = create_project(owner, first.id, "Shop")
        ids["third"] = create_project(second.owner, second.id, "Third")
        ids["launch"] = create_mission(owner, ids["website"], "Launch")["id"]
        for name in ("t1", "t2", "t3"):
            ids[name] = create_task(owner, ids["website"], name.upper())["id"]
    command.downgrade(alembic_config(settings, projects_chain()), BEFORE)
    earlier = Earlier(make_engine(settings.database_url).dialect.name == "sqlite", ids)
    ids["gone_key"] = str(uuid.uuid4())

    accesses = {
        # name: (project, key, role, label, minute, revoked)
        "ada": ("website", "key_connection", "worker", "Ada", 1, False),
        "ada_laptop": ("website", "key_laptop", "worker", " ada ", 2, False),
        "ada_shop": ("shop", "key_laptop", "worker", "Ada", 3, False),
        "ada_manager": ("website", "key_main", "manager", "Ada", 4, False),
        "old": ("website", "key_spare", "worker", "Old", 0, True),
        "unnamed_gone": ("shop", "gone_key", "worker", "", 5, False),
        "unnamed_spare": ("website", "key_spare", "worker", "", 6, False),
        "planner": ("shop", "key_main", "manager", "Z\u00fcrich Planer", 7, False),
        "main": ("shop", "key_connection", "manager", "Main session", 8, False),
        "third": ("third", "key_second", "worker", "Ada", 9, False),
        "third_old": ("third", "key_other", "manager", "Old", 10, False),
    }
    with connected(settings) as conn:
        # An agent that an agent created over MCP, named like a label: it takes no group.
        ids["made_by_agent"] = str(uuid.uuid4())
        insert(
            conn,
            "agents",
            id=earlier.id(ids["made_by_agent"]),
            workspace_id=earlier["ws"],
            handle="planner-bot",
            name="Z\u00fcrich Planer",
            color="#1971c2",
            role="editor",
            created_by_kind="agent",
            created_at=stamp(0),
            updated_at=stamp(0),
        )
        for name, (project, key_name, role, label, minute, revoked) in accesses.items():
            ids[f"access_{name}"] = str(uuid.uuid4())
            insert(
                conn,
                "projects_access",
                id=earlier.id(ids[f"access_{name}"]),
                workspace_id=earlier["ws2"] if project == "third" else earlier["ws"],
                project_id=earlier[project],
                key_id=earlier[key_name],
                role=role,
                label=label,
                may_answer=name == "ada_manager",
                created_by=earlier["owner"],
                created_at=stamp(minute),
                revoked_at=stamp(30) if revoked else None,
            )
        releases = {
            # name: (access, context column, context)
            "laptop_t1": ("ada_laptop", "task_id", "t1"),
            "laptop_t2": ("ada_laptop", "task_id", "t2"),
            "ada_t2": ("ada", "task_id", "t2"),
            "ada_launch": ("ada", "mission_id", "launch"),
        }
        for name, (access, column, context) in releases.items():
            ids[f"release_{name}"] = str(uuid.uuid4())
            insert(
                conn,
                "projects_releases",
                id=earlier.id(ids[f"release_{name}"]),
                workspace_id=earlier["ws"],
                access_id=earlier[f"access_{access}"],
                access_label="Ada",
                **{column: earlier[context]},
                created_by=earlier["owner"],
                created_at=stamp(11),
            )
        runs = {
            # name: (access, task, ended)
            "laptop_open": ("ada_laptop", "t1", False),
            "laptop_ended": ("ada_laptop", "t1", True),
            "ada_open": ("ada", "t2", False),
        }
        for name, (access, task, ended) in runs.items():
            ids[f"run_{name}"] = str(uuid.uuid4())
            insert(
                conn,
                "projects_runs",
                id=earlier.id(ids[f"run_{name}"]),
                workspace_id=earlier["ws"],
                access_id=earlier[f"access_{access}"],
                access_label="Ada",
                key_id=earlier["key_connection"],
                task_id=earlier[task],
                token_hash=uuid.uuid4().hex * 2,
                started_at=stamp(12),
                last_seen_at=stamp(12),
                ended_at=stamp(13) if ended else None,
            )
    return earlier


def counts(settings: Settings) -> dict[str, int]:
    with connected(settings) as conn:
        return {
            table: int(conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one())
            for table in ("projects_access", "projects_releases", "projects_runs")
        }


@pytest.fixture
def earlier(settings: Settings) -> Earlier:
    return make_earlier(settings)


def accesses(settings: Settings, earlier: Earlier) -> dict[str, dict[str, Any]]:
    """Every access by its name, with its agent (handle, name, role, color, creator) and state."""
    names = {earlier[k]: k.removeprefix("access_") for k in earlier.ids if k.startswith("access_")}
    found = {}
    with connected(settings) as conn:
        for row in conn.execute(
            text(
                "SELECT a.id, a.key_id, a.label, a.revoked_at, g.handle, g.name, g.role, g.color, "
                "g.created_by_kind, g.instructions_version FROM projects_access a "
                "LEFT JOIN agents g ON g.id = a.agent_id"
            )
        ):
            found[names[str(row.id).replace("-", "") if earlier.sqlite else str(row.id)]] = {
                "handle": row.handle,
                "name": row.name,
                "role": row.role,
                "color": row.color,
                "creator": row.created_by_kind,
                "version": row.instructions_version,
                "label": row.label,
                "active": row.revoked_at is None,
                "has_key": row.key_id is not None,
            }
    return found


def grants(settings: Settings) -> set[tuple[str, str]]:
    """Which key may act as which agent: (key name, agent handle)."""
    with connected(settings) as conn:
        return {
            (row.name, row.handle)
            for row in conn.execute(
                text(
                    "SELECT k.name, g.handle FROM agent_keys x JOIN api_keys k ON k.id = x.key_id "
                    "JOIN agents g ON g.id = x.agent_id"
                )
            )
        }


def test_each_rule_on_a_database_like_a_running_installation(
    settings: Settings, earlier: Earlier
) -> None:
    before = counts(settings)
    result = migrate.migrate(settings)
    [step] = [s for s in result.steps if s.chain == "projects"]
    assert (step.before, step.after) == (BEFORE, HEAD)
    found = accesses(settings, earlier)

    # Rule 1: one agent per label and role in a workspace, named like the label, with a handle made
    # of it (umlauts written out), the editor role, a color of the platform, and empty
    # instructions of version 1, made by a person.
    assert found["ada"] | {"color": None} == {
        "handle": "ada",
        "name": "Ada",
        "role": "editor",
        "color": None,
        "creator": "account",
        "version": 1,
        "label": "Ada",
        "active": True,
        "has_key": True,
    }
    assert found["ada"]["color"].startswith("#")
    assert found["ada_shop"]["handle"] == "ada"
    assert found["planner"]["handle"] == "zuerich-planer"
    assert found["planner"]["name"] == "Z\u00fcrich Planer"
    assert found["planner"]["creator"] == "account"
    # Accesses without a label: one agent per key and role, named like the key (or numbered when
    # the key is gone).
    assert (found["unnamed_gone"]["handle"], found["unnamed_gone"]["name"]) == (
        "agent-1",
        "Agent 1",
    )
    assert (found["unnamed_spare"]["handle"], found["unnamed_spare"]["name"]) == (
        "agent-2",
        "Spare",
    )
    # Agents a person made before take their group: lead by its name, ada of the second workspace
    # by its handle; a disabled one does not, and its handle is taken.
    assert found["main"]["handle"] == "lead"
    assert found["third"]["handle"] == "ada"
    assert found["third_old"]["handle"] == "old-2"
    # Rule 2: the same label as worker and as manager makes two agents.
    assert found["ada_manager"]["handle"] == "ada-manager"
    # Rule 3: every key of an access of the group may act as its agent, and a key that is gone is
    # left out; the switches stay with the access.
    assert grants(settings) == {
        ("Connection", "ada"),
        ("Laptop", "ada"),
        ("Main", "ada-manager"),
        ("Spare", "agent-2"),
        ("Main", "zuerich-planer"),
        ("Connection", "lead"),
        ("Second key", "ada"),
        ("Other key", "old-2"),
    }
    with connected(settings) as conn:
        may_answer = conn.execute(
            text("SELECT may_answer FROM projects_access WHERE id = :id"),
            {"id": earlier["access_ada_manager"]},
        ).scalar_one()
        assert may_answer
    # Rule 4: the younger access of ada to Website ends, with its open run; its releases end and
    # the older access gets T-1 (it had T-2 already). The access of ada to Shop stays.
    assert (found["ada"]["active"], found["ada_laptop"]["active"]) == (True, False)
    assert found["ada_laptop"]["handle"] == "ada"
    assert found["ada_shop"]["active"]
    with connected(settings) as conn:
        open_runs = {
            str(r).replace("-", "")
            for r in conn.execute(
                text("SELECT id FROM projects_runs WHERE ended_at IS NULL")
            ).scalars()
        }
        assert open_runs == {earlier["run_ada_open"].replace("-", "")}
        active = sorted(
            (str(row.access_id).replace("-", ""), row.task_id is not None)
            for row in conn.execute(
                text("SELECT access_id, task_id FROM projects_releases WHERE revoked_at IS NULL")
            )
        )
        ada = earlier["access_ada"].replace("-", "")
        assert active == [(ada, False), (ada, True), (ada, True)]
    after = counts(settings)
    assert after == {**before, "projects_releases": before["projects_releases"] + 1}
    # Rule 5: an access ended before has no agent and keeps its label.
    assert (found["old"]["handle"], found["old"]["label"], found["old"]["active"]) == (
        None,
        "Old",
        False,
    )
    # migrate says what it did, and names the access that ended.
    lines = step.summary().splitlines()
    assert lines[0].startswith("The tables of the tool projects were migrated")
    assert lines[1] == (
        "  Projects: 6 agents created and 2 existing agents taken for 10 active accesses; "
        "1 ended access kept without an agent."
    )
    assert '  Projects: the manager accesses "Main session" belong to the existing agent lead.' in (
        lines
    )
    ended = [line for line in lines if "ended: its agent has an older access" in line]
    assert ended == [
        f'  Projects: the access "ada" of the key {earlier.ids["key_laptop"]} to the project '
        '"Website" ended: its agent has an older access there (1 open run ended, 2 releases '
        "moved to the older access)."
    ]


def test_the_way_back_names_what_goes_and_keeps_every_access(
    settings: Settings, earlier: Earlier
) -> None:
    before = counts(settings)
    migrate.migrate(settings)
    plan = migrate.plan(settings, BEFORE, "projects")
    assert plan.losses == [("projects_0015", ["the agents of 10 accesses of projects"])]
    notes = migrate.go(settings, plan)
    assert notes == []
    with connected(settings) as conn:
        assert (
            conn.execute(text("SELECT count(*) FROM projects_access WHERE key_id IS NULL")).scalar()
            == 0
        )
    # The accesses and runs stay; the release the migration gave the older access stays too.
    assert counts(settings) == {**before, "projects_releases": before["projects_releases"] + 1}
    upgrade(settings)


def test_the_way_back_gives_accesses_of_agents_a_key(settings: Settings, earlier: Earlier) -> None:
    # An access made for an agent has no key: going back gives it the oldest key of its agent, and
    # ends one whose agent no key may act as, or whose key has another active access there.
    migrate.migrate(settings)
    with connected(settings) as conn:
        agents = {
            row.handle: row.id
            for row in conn.execute(
                text("SELECT handle, id FROM agents WHERE workspace_id = :ws"),
                {"ws": earlier["ws"]},
            )
        }
        lonely = str(uuid.uuid4())
        insert(
            conn,
            "agents",
            id=earlier.id(lonely),
            workspace_id=earlier["ws"],
            handle="lonely",
            name="Lonely",
            color="#1971c2",
            role="editor",
            created_by_kind="account",
            created_at=stamp(40),
            updated_at=stamp(40),
        )
        for name, agent_id, project in (
            ("keyless_lead", agents["lead"], "website"),
            ("keyless_spare", agents["agent-2"], "shop"),
            ("keyless_lonely", earlier.id(lonely), "shop"),
        ):
            earlier.ids[f"access_{name}"] = str(uuid.uuid4())
            insert(
                conn,
                "projects_access",
                id=earlier.id(earlier.ids[f"access_{name}"]),
                workspace_id=earlier["ws"],
                project_id=earlier[project],
                agent_id=agent_id,
                role="manager",
                label=name,
                created_by=earlier["owner"],
                created_at=stamp(41),
            )
    plan = migrate.plan(settings, BEFORE, "projects")
    assert plan.losses == [
        (
            "projects_0015",
            [
                "the agents of 13 accesses of projects",
                "2 active accesses of projects (they end with their releases and runs)",
            ],
        )
    ]
    migrate.go(settings, plan)
    with connected(settings) as conn:
        rows = {
            row.label: (row.key_id is not None, row.revoked_at is None)
            for row in conn.execute(
                text(
                    "SELECT label, key_id, revoked_at FROM projects_access "
                    "WHERE label LIKE 'keyless%'"
                )
            )
        }
    # The key of agent-2 (Spare) takes its access to Shop. The key of lead (Connection) has an
    # access to Website already, and the lonely agent has no key at all: both end.
    assert rows == {
        "keyless_spare": (True, True),
        "keyless_lead": (True, False),
        "keyless_lonely": (True, False),
    }
    upgrade(settings)
