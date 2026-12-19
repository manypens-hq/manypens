"""Database migrations without alembic.ini, for an installed package.

The platform and every tool with tables have a chain of migrations of their own, each with a start
migration of its own and a version table of its own: the platform in
manypens/core/migrations/versions (table alembic_version), a tool in the directory it names
(manypens.core.registry.Tool.migrations), with the table <name>_alembic_version, so that every table
of a tool starts with its name. The chains share one Alembic environment
(manypens/core/migrations/env.py), which looks only at the tables of the chain it runs. `upgrade()`
brings the chain of the platform to its newest revision first, then those of the tools in the order
of their names, so that the tables of a tool can refer to those of the platform.

The database is the one of the given settings, without settings the one of the configuration
(manypens.core.config.get_settings). alembic.ini in the checkout is for development with the alembic
command and has a section per chain (`alembic -n core ...`, `alembic -n draw ...`) that leads to the
same migrations.
"""

import logging
from dataclasses import dataclass, field
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import func, inspect, select, table
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from . import models, registry
from .config import ConfigError, Settings, get_settings
from .db import make_engine

SCRIPT_LOCATION = "manypens.core:migrations"
CORE = "core"
VERSION_TABLE = "alembic_version"
# Revisions of the platform that only development versions knew, and what they were from; such a
# database cannot be migrated.
FORMER_REVISIONS = {
    "0001_initial": "before the platform and its tools had migrations of their own",
    "0001_core": "before the tables of the tools and the action log got their final names",
}

log = logging.getLogger("manypens")


@dataclass(frozen=True)
class Chain:
    """A chain of migrations: its name (core or the name of a tool), the directory of its revisions,
    its version table, and the module whose models define its tables."""

    name: str
    versions: Path
    version_table: str
    models: str


def core_chain() -> Chain:
    return Chain(
        CORE, Path(__file__).with_name("migrations") / "versions", VERSION_TABLE, models.__name__
    )


def version_table(tool: str) -> str:
    """The version table of the chain of a tool: its name first, like every table of a tool."""
    return f"{tool}_{VERSION_TABLE}"


def chains(tools: tuple[registry.Tool, ...] | None = None) -> list[Chain]:
    """The chain of the platform, then those of the tools (the installed ones without `tools`) in
    their order."""
    tools = registry.installed() if tools is None else tools
    return [core_chain()] + [
        Chain(
            tool.name,
            Path(tool.files) / tool.migrations,
            version_table(tool.name),
            tool.models.__name__ if tool.models is not None else "",
        )
        for tool in tools
        if tool.migrations is not None
    ]


def chain_of(config: Config) -> Chain:
    """The chain an Alembic configuration is for: the one in its attributes (alembic_config), else
    the one named by the option `chain` of its section in alembic.ini (the platform without it)."""
    chain = config.attributes.get("chain")
    if chain is not None:
        return chain
    name = config.get_main_option("chain") or CORE
    for found in chains():
        if found.name == name:
            return found
    raise ConfigError(
        f"There is no chain of migrations named {name} (installed: "
        f"{', '.join(c.name for c in chains())})"
    )


def tables_of(chain: Chain) -> set[str]:
    """The tables of a chain: those its module or package of models defines
    (manypens.core.registry.tables_of: the classes and `Table` objects of its modules)."""
    return registry.tables_of(chain.models) if chain.models else set()


def alembic_config(settings: Settings | None = None, chain: Chain | None = None) -> Config:
    """Alembic configuration for a chain of migrations of the package (the platform without
    `chain`); core/migrations/env.py reads the chain and the database URL of `settings` from its
    attributes."""
    chain = chain or core_chain()
    config = Config()
    config.set_main_option("script_location", SCRIPT_LOCATION)
    config.set_main_option("version_locations", str(chain.versions))
    config.set_main_option("path_separator", "os")
    config.attributes["chain"] = chain
    if settings is not None:
        config.attributes["database_url"] = settings.database_url
    return config


# A migration that changes data in a way the operator should know about (something ended, merged, or
# left out) says so in a line of text that it appends to the list in the attributes of the
# configuration under this name: `op.get_context().config.attributes.setdefault("notes",
# []).append("...")`. `manypens migrate` prints the lines under the line of the chain.
NOTES = "notes"


def notes_of(config: Config) -> list[str]:
    """The lines the migrations that ran with `config` said about the data (NOTES)."""
    return [str(line) for line in config.attributes.get(NOTES, [])]


def current_revision(settings: Settings, chain: Chain | None = None) -> str | None:
    """The revision of a chain (the platform without `chain`) in the database; None if it has none
    yet."""
    chain = chain or core_chain()
    engine = make_engine(settings.database_url, poolclass=NullPool)
    try:
        with engine.connect() as conn:
            context = MigrationContext.configure(conn, opts={"version_table": chain.version_table})
            return context.get_current_revision()
    finally:
        engine.dispose()


def check_known(settings: Settings, chain: Chain) -> str | None:
    """The revision of the chain in the database, after making sure that this version of ManyPens
    knows it. Raises ConfigError for an unknown one, before anything is changed."""
    revision = current_revision(settings, chain)
    if revision is None:
        return None
    script = ScriptDirectory.from_config(alembic_config(chain=chain))
    if revision in {r.revision for r in script.walk_revisions()}:
        return revision
    message = (
        f"The database has the revision {revision} in its table {chain.version_table}, which this "
        "version of ManyPens does not know."
    )
    if chain.name == CORE and revision in FORMER_REVISIONS:
        message += (
            " It was created by a development version of ManyPens from "
            f"{FORMER_REVISIONS[revision]}, and it cannot be migrated. Start with a new database "
            "(a new data directory, or an empty database in MP_DATABASE_URL)."
        )
    else:
        message += " Use the version of ManyPens that migrated it last, or a new database."
    raise ConfigError(message)


@dataclass
class Step:
    """What the migrations did to one chain."""

    chain: str
    before: str | None  # revision before, None for tables that did not exist yet
    after: str | None
    applied: int  # number of migrations that ran
    notes: list[str] = field(
        default_factory=list
    )  # what the migrations said about the data (NOTES)

    def summary(self) -> str:
        return "\n".join([self._done(), *(f"  {note}" for note in self.notes)])

    def _done(self) -> str:
        count = f"{self.applied} migration{'s' if self.applied != 1 else ''}"
        if self.chain == CORE:
            if not self.applied:
                return f"The database is up to date (revision {self.after})."
            start = f"revision {self.before}" if self.before else "a new database"
            return f"The database was migrated from {start} to revision {self.after} ({count})."
        if not self.applied:
            return f"The tables of the tool {self.chain} are up to date (revision {self.after})."
        if self.before is None:
            return (
                f"The tables of the tool {self.chain} were created at revision {self.after} "
                f"({count})."
            )
        return (
            f"The tables of the tool {self.chain} were migrated from revision {self.before} to "
            f"revision {self.after} ({count})."
        )


@dataclass
class Migration:
    steps: list[Step]

    def lines(self) -> list[str]:
        """One line per chain: the platform first, then the tools."""
        return [step.summary() for step in self.steps]

    def summary(self) -> str:
        return "\n".join(self.lines())


def reason_of(settings: Settings, exc: Exception) -> str:
    """The type and the first line of an error, without the URL of the database and its password."""
    orig = getattr(exc, "orig", None)
    lines = str(orig if orig is not None else exc).strip().splitlines()
    reason = (
        f"{type(orig if orig is not None else exc).__name__}: {lines[0] if lines else ''}".rstrip(
            ": ."
        )
    )
    for secret in (settings.database_url, make_url(settings.database_url).password):
        if secret:
            reason = reason.replace(str(secret), "***")
    return reason


def failed(
    settings: Settings, chain: Chain, revision: str | None, exc: Exception, alone: bool = False
) -> str:
    """Message for a chain whose migrations failed although the database could be reached: which
    chain, from which revision, and the first line of the reason, without the URL and its password.
    `alone`: only this chain ran."""
    what = "the platform" if chain.name == CORE else f"the tool {chain.name}"
    reason = reason_of(settings, exc)
    start = f"revision {revision}" if revision else "no tables yet"
    earlier = " The chains before it are migrated." if chain.name != CORE and not alone else ""
    return (
        f"The migrations of {what} failed (chain {chain.name}, version table "
        f"{chain.version_table}, at {start}): {reason}.{earlier}"
    )


def _upgrade(settings: Settings, chain: Chain) -> Step:
    # A database that cannot be reached fails here already (OperationalError, manypens.cli says so).
    before = check_known(settings, chain)
    config = alembic_config(settings, chain)
    try:
        command.upgrade(config, "head")
    except ConfigError:
        raise
    except Exception as exc:
        log.debug("The migrations of the chain %s failed", chain.name, exc_info=True)
        raise ConfigError(failed(settings, chain, before, exc)) from None
    after = current_revision(settings, chain)
    script = ScriptDirectory.from_config(alembic_config(chain=chain))
    applied = 0 if before == after else len(list(script.iterate_revisions(after, before)))
    return Step(
        chain=chain.name, before=before, after=after, applied=applied, notes=notes_of(config)
    )


def check_all(settings: Settings, found: list[Chain]) -> None:
    """Makes sure that this version of ManyPens knows the revision of every chain in the database,
    before any chain is migrated (check_known)."""
    for chain in found:
        check_known(settings, chain)


def upgrade(settings: Settings | None = None) -> None:
    """Migrates every chain of the database to its newest revision, the platform first. A database
    that is up to date stays as it is; one with a revision this version does not know, in any chain,
    stays as it is as well."""
    settings = settings or get_settings()
    found = chains()
    check_all(settings, found)
    for chain in found:
        _upgrade(settings, chain)


def migrate(settings: Settings) -> Migration:
    """Runs the pending migrations of the database of `settings`, chain by chain, and says what it
    did. Every chain is checked for unknown revisions first."""
    found = chains()
    check_all(settings, found)
    return Migration([_upgrade(settings, chain) for chain in found])


# --- Going to a given revision of one chain (manypens migrate --to)
# ---------------------------------------------------
#
# A chain can be taken back to an earlier revision, or to `base` (none of its tables), with the
# downgrades of its migrations. A migration says what its downgrade would delete with a function
# `downgrade_loses(connection)` in its module: a list of what the database holds that the earlier
# revision cannot keep, such as "3 boards" (empty: nothing, or only what is rebuilt by itself). A
# migration without it cannot be checked, and going back over it is refused.
#
# A migration of a tool that needs a revision of the platform (its tables refer to tables or columns
# the platform got in that revision) names it with the module variable `requires_core =
# "core_0004"`. The platform cannot go back below a revision that an applied migration of a tool
# needs, and such a migration cannot be applied while the platform is below it (`manypens migrate`
# brings the platform up first anyway; this holds for --chain ... --to).

BASE = "base"


@dataclass
class Undo:
    """A migration that going back undoes, and what its downgrade would delete (None: it does not
    say)."""

    revision: str
    loses: list[str] | None


@dataclass
class Plan:
    """What going to `target` (None: base) does to one chain, which is at `current`: the migrations
    it applies (up, oldest first) or undoes (down, newest first)."""

    chain: Chain
    current: str | None
    target: str | None
    up: list[str]
    down: list[Undo]

    @property
    def unchecked(self) -> list[str]:
        """The migrations to undo that do not say what their downgrade deletes."""
        return [undo.revision for undo in self.down if undo.loses is None]

    @property
    def losses(self) -> list[tuple[str, list[str]]]:
        """The migrations to undo whose downgrade deletes data, with what it deletes."""
        return [(undo.revision, undo.loses) for undo in self.down if undo.loses]

    def summary(self) -> str:
        """One line about what was done, once it was."""
        what = (
            "The database"
            if self.chain.name == CORE
            else f"The tables of the tool {self.chain.name}"
        )
        start = f"revision {self.current}" if self.current else "no tables"
        end = f"revision {self.target}" if self.target else "no tables (base)"
        count = len(self.up) or len(self.down)
        migrations = f"{count} migration{'s' if count != 1 else ''}"
        if self.down:
            return f"{what} went back from {start} to {end} ({migrations} undone)."
        return f"{what} went from {start} to {end} ({migrations})."


def find_chain(target: str, name: str | None, found: list[Chain]) -> Chain:
    """The chain named `name`, or without it the only chain that has the revision `target`. Raises
    ConfigError."""
    names = ", ".join(c.name for c in found)
    if name is not None:
        for chain in found:
            if chain.name == name:
                return chain
        raise ConfigError(f"There is no chain of migrations named {name} (chains: {names})")
    if target == BASE:
        raise ConfigError(
            f"--to {BASE} needs --chain with the name of the chain whose tables go (chains: "
            f"{names})"
        )
    having = [c for c in found if target in revisions_of(c)]
    if len(having) == 1:
        return having[0]
    if not having:
        raise ConfigError(
            f"No chain of migrations has the revision {target} ({revision_list(found)})"
        )
    raise ConfigError(
        f"The revision {target} is in the chains {', '.join(c.name for c in having)}: name one "
        "with --chain"
    )


def revisions_of(chain: Chain) -> list[str]:
    """The revisions of a chain, oldest first."""
    script = ScriptDirectory.from_config(alembic_config(chain=chain))
    return [r.revision for r in reversed(list(script.walk_revisions()))]


def revision_list(found: list[Chain]) -> str:
    return "; ".join(f"{c.name}: {', '.join(revisions_of(c))}" for c in found)


def downgrade_loses(
    settings: Settings, chain: Chain, revision: str, connection
) -> list[str] | None:
    """What the downgrade of a migration would delete from the database as it is, with the newest
    schema of its chain (`downgrade_loses` of its module), or None if the migration does not say.
    Raises ConfigError if the check fails."""
    script = ScriptDirectory.from_config(alembic_config(chain=chain))
    check = getattr(script.get_revision(revision).module, "downgrade_loses", None)
    if check is None:
        return None
    try:
        return [str(item) for item in check(connection)]
    except Exception as exc:
        log.debug("downgrade_loses of %s failed", revision, exc_info=True)
        raise ConfigError(
            f"The migration {revision} of the chain {chain.name} could not say what its downgrade "
            f"deletes ({reason_of(settings, exc)}). Nothing changed."
        ) from None


def requires_core(chain: Chain, revision: str) -> str | None:
    """The revision of the platform a migration of a tool needs (`requires_core` of its module), or
    None."""
    script = ScriptDirectory.from_config(alembic_config(chain=chain))
    needed = getattr(script.get_revision(revision).module, "requires_core", None)
    return needed if isinstance(needed, str) and needed else None


def _core_position(needed: str, chain: Chain, revision: str, core_order: list[str]) -> int:
    if needed not in core_order:
        raise ConfigError(
            f"The migration {revision} of the chain {chain.name} needs the revision {needed} of "
            "the platform, which this version of ManyPens does not know (revisions: "
            f"{', '.join(core_order)}). Nothing changed."
        )
    return core_order.index(needed)


def check_core_below(settings: Settings, found: list[Chain], goal: str | None) -> None:
    """Refuse to take the platform back to `goal` (None: base) while an applied migration of a tool
    needs a later revision of it; the message names the chain that has to go back first, and to
    which revision."""
    core_order = revisions_of(core_chain())
    at = core_order.index(goal) if goal is not None else -1
    for chain in found:
        if chain.name == CORE:
            continue
        current = current_revision(settings, chain)
        if current is None:
            continue
        order = revisions_of(chain)
        for position, revision in enumerate(order[: order.index(current) + 1]):
            needed = requires_core(chain, revision)
            if needed is not None and _core_position(needed, chain, revision, core_order) > at:
                before = order[position - 1] if position else BASE
                raise ConfigError(
                    f"The migration {revision} of the tool {chain.name} needs the revision "
                    f"{needed} of the platform: take the chain {chain.name} back to {before} first "
                    f"(manypens migrate --chain {chain.name} --to {before}). Nothing changed."
                )


def check_core_reached(settings: Settings, chain: Chain, up: list[str]) -> None:
    """Refuse to apply migrations of a tool while the platform is below a revision one of them
    needs."""
    core_order = revisions_of(core_chain())
    core = current_revision(settings, core_chain())
    at = core_order.index(core) if core in core_order else -1
    for revision in up:
        needed = requires_core(chain, revision)
        if needed is not None and _core_position(needed, chain, revision, core_order) > at:
            raise ConfigError(
                f"The migration {revision} of the tool {chain.name} needs the revision {needed} of "
                f"the platform, which is at {f'revision {core}' if core else 'no tables'}: migrate "
                "the platform first (manypens migrate). Nothing changed."
            )


def later_chains(settings: Settings, found: list[Chain]) -> list[str]:
    """The names of the chains other than the platform that have tables in the database, also those
    of tools that are not installed any more (found by their version tables)."""
    engine = make_engine(settings.database_url, poolclass=NullPool)
    try:
        with engine.connect() as connection:
            names = inspect(connection).get_table_names()
            tables = [n for n in names if n.endswith(f"_{VERSION_TABLE}")]
            having = [
                t
                for t in tables
                if connection.execute(select(func.count()).select_from(table(t))).scalar()
            ]
    finally:
        engine.dispose()
    known = {c.version_table: c.name for c in found}
    return sorted(known.get(t, t.removesuffix(f"_{VERSION_TABLE}")) for t in having)


def plan(settings: Settings, target: str, chain_name: str | None = None) -> Plan:
    """What going to the revision `target` (or `base`) of a chain would do, checked against the
    database, which stays as it is. Raises ConfigError for an unknown chain or revision, and for
    going back with the platform to base while a tool still has tables (they refer to those of the
    platform), below a revision that an applied migration of a tool needs (`requires_core`), and for
    migrations of a tool that need a revision the platform has not reached."""
    found = chains()
    check_all(settings, found)
    chain = find_chain(target, chain_name, found)
    order = revisions_of(chain)
    goal = None if target == BASE else target
    if goal is not None and goal not in order:
        raise ConfigError(
            f"The chain {chain.name} has no revision {target} (revisions: {', '.join(order)}, or "
            f"{BASE})"
        )
    current = current_revision(settings, chain)
    at, to = (order.index(current) if current else -1), (order.index(goal) if goal else -1)
    if to >= at:
        if to > at and chain.name != CORE and current_revision(settings, core_chain()) is None:
            raise ConfigError(
                f"The tables of the tool {chain.name} refer to those of the platform, which has "
                "none: migrate the platform first (manypens migrate). Nothing changed."
            )
        up = order[at + 1 : to + 1]
        if chain.name != CORE:
            check_core_reached(settings, chain, up)
        return Plan(chain, current, goal, up=up, down=[])
    if goal is None and chain.name == CORE:
        others = later_chains(settings, found)
        if others:
            raise ConfigError(
                f"The tables of the tools refer to those of the platform: take the chain of "
                f"{', '.join(others)} to {BASE} first. Nothing changed."
            )
    if chain.name == CORE:
        check_core_below(settings, found, goal)
    engine = make_engine(settings.database_url, poolclass=NullPool)
    try:
        with engine.connect() as connection:
            down = [
                Undo(revision, downgrade_loses(settings, chain, revision, connection))
                for revision in reversed(order[to + 1 : at + 1])
            ]
    finally:
        engine.dispose()
    return Plan(chain, current, goal, up=[], down=down)


def go(settings: Settings, chosen: Plan) -> list[str]:
    """Applies a plan (see `plan`): upgrades or downgrades its chain to the target, and returns what
    the migrations said about the data (NOTES). Raises ConfigError if a migration fails."""
    config = alembic_config(settings, chosen.chain)
    try:
        if chosen.down:
            command.downgrade(config, chosen.target or BASE)
        elif chosen.up:
            command.upgrade(config, chosen.target or BASE)
    except ConfigError:
        raise
    except Exception as exc:
        log.debug("The migrations of the chain %s failed", chosen.chain.name, exc_info=True)
        raise ConfigError(failed(settings, chosen.chain, chosen.current, exc, alone=True)) from None
    return notes_of(config)
