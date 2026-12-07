"""Checks of the migrations before anything changes (manypens.core.migrate, manypens.core.registry):

- The revision of every chain is checked before the first chain is migrated: a database whose
  chain of a tool has a revision this version does not know stays as it is, the chain of the
  platform included (it would otherwise be migrated before the refusal).
- The tables of a tool are those of its models module or package: the classes and the `Table`
  objects of its modules and submodules, so that the check of the names of its tables and the
  comparison of its chain (`alembic check`) see all of them.
"""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import textwrap
from pathlib import Path

from conftest import MANYPENS_COMMAND, cli_environment

SECRET_KEY = "k" * 10 + "Random-1234567890-abcdefghijklmnop"


def tables(database: Path) -> set[str]:
    with sqlite3.connect(database) as conn:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        return {r[0] for r in rows}


def test_an_unknown_revision_of_a_tool_stops_before_the_platform_is_migrated(
    tmp_path: Path,
) -> None:
    database = tmp_path / "manypens.sqlite3"
    database.touch(mode=0o600)  # for its owner only, as ManyPens creates a database file
    with sqlite3.connect(database) as conn:
        conn.execute("CREATE TABLE draw_alembic_version (version_num VARCHAR(32) NOT NULL)")
        conn.execute("INSERT INTO draw_alembic_version VALUES ('draw_9999')")
    env = {
        **cli_environment(tmp_path / "home"),
        "MP_SECRET_KEY": SECRET_KEY,
        "MP_DATABASE_URL": f"sqlite:///{database}",
    }
    proc = subprocess.run(
        [str(MANYPENS_COMMAND), "migrate", "--data-dir", str(tmp_path / "data")],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert (
        "The database has the revision draw_9999 in its table draw_alembic_version, which this "
        "version of ManyPens does not know." in proc.stderr
    )
    assert "Traceback" not in proc.stderr
    assert tables(database) == {"draw_alembic_version"}  # the platform was not migrated either


SCRIPT = """
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import gizmo

from manypens.core import migrate, registry
from manypens.core.registry import ExtensionError, Parts, Tool

found = registry.tables_of(gizmo)
assert found == {"gizmo_parts", "gizmo_extra", "gizmo_deep"}, found
chain = migrate.Chain("gizmo", Path(), "gizmo_alembic_version", "gizmo")
assert migrate.tables_of(chain) == found, migrate.tables_of(chain)
assert registry.tables_of("gizmo.parts") == {"gizmo_parts"}

import wrong

tool = Tool(name="wrong", tool_interface=1, files=Path(), start=lambda app: Parts(), models=wrong)

class Entry:
    name = "tool.wrong"
    value = "wrong:tool"

try:
    registry._checked(Entry(), tool, "wrong")
except ExtensionError as exc:
    print(exc)
else:
    raise SystemExit("not refused")
"""

GIZMO = {
    "__init__.py": "from . import parts, tables\nfrom .more import deep\n",
    "parts.py": """
        from sqlalchemy.orm import Mapped, mapped_column
        from manypens.extensions import Base

        class Part(Base):
            __tablename__ = "gizmo_parts"
            id: Mapped[int] = mapped_column(primary_key=True)
    """,
    "tables.py": """
        from sqlalchemy import Column, Integer, Table
        from manypens.extensions import Base

        extra = Table("gizmo_extra", Base.metadata, Column("id", Integer, primary_key=True))
    """,
    "more/__init__.py": "",
    "more/deep.py": """
        from sqlalchemy import Column, Integer, Table
        from manypens.extensions import Base

        deep = Table("gizmo_deep", Base.metadata, Column("id", Integer, primary_key=True))
    """,
}

WRONG = {
    "__init__.py": "from .sub import models\n",
    "sub/__init__.py": "",
    "sub/models.py": """
        from sqlalchemy import Column, Integer, Table
        from manypens.extensions import Base

        other = Table("other_things", Base.metadata, Column("id", Integer, primary_key=True))
    """,
}


def write(root: Path, files: dict[str, str]) -> None:
    for name, source in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(source))


def test_the_tables_of_a_tool_include_those_of_its_submodules_and_table_objects(
    tmp_path: Path,
) -> None:
    # In a process of its own: the tables join the metadata of the platform for good.
    write(tmp_path / "gizmo", GIZMO)
    write(tmp_path / "wrong", WRONG)
    proc = subprocess.run(
        [sys.executable, "-c", SCRIPT, str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (
        "its tables have to start with wrong_ (the name of the tool), not other_things"
        in proc.stdout
    )
