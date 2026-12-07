"""Database migrations without alembic.ini, for an installed package.

The platform and every tool with tables have a chain of migrations of their own, each with a start migration of its
own and a version table of its own: the platform in manypens/core/migrations/versions (table alembic_version), a tool
in the directory it names (manypens.core.registry.Tool.migrations), with the table <name>_alembic_version, so that
every table of a tool starts with its name. The chains share one Alembic environment (manypens/core/migrations/env.py),
which looks only at the tables of the chain it runs. `upgrade()` brings the chain of the platform to its newest
revision first, then those of the tools in the order of their names, so that the tables of a tool can refer to those
of the platform.

The database is the one of the given settings, without settings the one of the configuration
(manypens.core.config.get_settings). alembic.ini in the checkout is for development with the alembic command and has
a section per chain (`alembic -n core ...`, `alembic -n draw ...`) that leads to the same migrations.
"""

import logging
from dataclasses import dataclass
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from . import models, registry
from .config import ConfigError, Settings, get_settings
from .db import make_engine

SCRIPT_LOCATION = "manypens.core:migrations"
CORE = "core"
VERSION_TABLE = "alembic_version"
# Revisions of the platform that only development versions knew, and what they were from; such a database cannot be
# migrated.
FORMER_REVISIONS = {
    "0001_initial": "before the platform and its tools had migrations of their own",
    "0001_core": "before the tables of the tools and the action log got their final names",
}

log = logging.getLogger("manypens")


@dataclass(frozen=True)
class Chain:
    """A chain of migrations: its name (core or the name of a tool), the directory of its revisions, its version
    table, and the module whose models define its tables."""

    name: str
    versions: Path
    version_table: str
    models: str


def core_chain() -> Chain:
    return Chain(CORE, Path(__file__).with_name("migrations") / "versions", VERSION_TABLE, models.__name__)


def version_table(tool: str) -> str:
    """The version table of the chain of a tool: its name first, like every table of a tool."""
    return f"{tool}_{VERSION_TABLE}"


def chains(tools: tuple[registry.Tool, ...] | None = None) -> list[Chain]:
    """The chain of the platform, then those of the tools (the installed ones without `tools`) in their order."""
    tools = registry.installed() if tools is None else tools
    return [core_chain()] + [
        Chain(tool.name, Path(tool.files) / tool.migrations, version_table(tool.name),
              tool.models.__name__ if tool.models is not None else "")
        for tool in tools if tool.migrations is not None]


def chain_of(config: Config) -> Chain:
    """The chain an Alembic configuration is for: the one in its attributes (alembic_config), else the one named by
    the option `chain` of its section in alembic.ini (the platform without it)."""
    chain = config.attributes.get("chain")
    if chain is not None:
        return chain
    name = config.get_main_option("chain") or CORE
    for found in chains():
        if found.name == name:
            return found
    raise ConfigError(f"There is no chain of migrations named {name} (installed: "
                      f"{', '.join(c.name for c in chains())})")


def tables_of(chain: Chain) -> set[str]:
    """The tables of a chain: those its module or package of models defines (manypens.core.registry.tables_of: the
    classes and `Table` objects of its modules)."""
    return registry.tables_of(chain.models) if chain.models else set()


def alembic_config(settings: Settings | None = None, chain: Chain | None = None) -> Config:
    """Alembic configuration for a chain of migrations of the package (the platform without `chain`);
    core/migrations/env.py reads the chain and the database URL of `settings` from its attributes."""
    chain = chain or core_chain()
    config = Config()
    config.set_main_option("script_location", SCRIPT_LOCATION)
    config.set_main_option("version_locations", str(chain.versions))
    config.set_main_option("path_separator", "os")
    config.attributes["chain"] = chain
    if settings is not None:
        config.attributes["database_url"] = settings.database_url
    return config


def current_revision(settings: Settings, chain: Chain | None = None) -> str | None:
    """The revision of a chain (the platform without `chain`) in the database; None if it has none yet."""
    chain = chain or core_chain()
    engine = make_engine(settings.database_url, poolclass=NullPool)
    try:
        with engine.connect() as conn:
            context = MigrationContext.configure(conn, opts={"version_table": chain.version_table})
            return context.get_current_revision()
    finally:
        engine.dispose()


def check_known(settings: Settings, chain: Chain) -> str | None:
    """The revision of the chain in the database, after making sure that this version of ManyPens knows it. Raises
    ConfigError for an unknown one, before anything is changed."""
    revision = current_revision(settings, chain)
    if revision is None:
        return None
    script = ScriptDirectory.from_config(alembic_config(chain=chain))
    if revision in {r.revision for r in script.walk_revisions()}:
        return revision
    message = (f"The database has the revision {revision} in its table {chain.version_table}, which this version of "
               "ManyPens does not know.")
    if chain.name == CORE and revision in FORMER_REVISIONS:
        message += (f" It was created by a development version of ManyPens from {FORMER_REVISIONS[revision]}, and it "
                    "cannot be migrated. Start with a new database (a new data directory, or an empty database in "
                    "MP_DATABASE_URL).")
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

    def summary(self) -> str:
        count = f"{self.applied} migration{'s' if self.applied != 1 else ''}"
        if self.chain == CORE:
            if not self.applied:
                return f"The database is up to date (revision {self.after})."
            start = f"revision {self.before}" if self.before else "a new database"
            return f"The database was migrated from {start} to revision {self.after} ({count})."
        if not self.applied:
            return f"The tables of the tool {self.chain} are up to date (revision {self.after})."
        if self.before is None:
            return f"The tables of the tool {self.chain} were created at revision {self.after} ({count})."
        return (f"The tables of the tool {self.chain} were migrated from revision {self.before} to revision "
                f"{self.after} ({count}).")


@dataclass
class Migration:
    steps: list[Step]

    def lines(self) -> list[str]:
        """One line per chain: the platform first, then the tools."""
        return [step.summary() for step in self.steps]

    def summary(self) -> str:
        return "\n".join(self.lines())


def failed(settings: Settings, chain: Chain, revision: str | None, exc: Exception) -> str:
    """Message for a chain whose migrations failed although the database could be reached: which chain, from which
    revision, and the first line of the reason, without the URL and its password."""
    what = "the platform" if chain.name == CORE else f"the tool {chain.name}"
    orig = getattr(exc, "orig", None)
    lines = str(orig if orig is not None else exc).strip().splitlines()
    reason = f"{type(orig if orig is not None else exc).__name__}: {lines[0] if lines else ''}".rstrip(": .")
    for secret in (settings.database_url, make_url(settings.database_url).password):
        if secret:
            reason = reason.replace(str(secret), "***")
    start = f"revision {revision}" if revision else "no tables yet"
    earlier = " The chains before it are migrated." if chain.name != CORE else ""
    return (f"The migrations of {what} failed (chain {chain.name}, version table {chain.version_table}, at "
            f"{start}): {reason}.{earlier}")


def _upgrade(settings: Settings, chain: Chain) -> Step:
    # A database that cannot be reached fails here already (OperationalError, manypens.cli says so).
    before = check_known(settings, chain)
    try:
        command.upgrade(alembic_config(settings, chain), "head")
    except ConfigError:
        raise
    except Exception as exc:
        log.debug("The migrations of the chain %s failed", chain.name, exc_info=True)
        raise ConfigError(failed(settings, chain, before, exc)) from None
    after = current_revision(settings, chain)
    script = ScriptDirectory.from_config(alembic_config(chain=chain))
    applied = 0 if before == after else len(list(script.iterate_revisions(after, before)))
    return Step(chain=chain.name, before=before, after=after, applied=applied)


def check_all(settings: Settings, found: list[Chain]) -> None:
    """Makes sure that this version of ManyPens knows the revision of every chain in the database, before any chain is
    migrated (check_known)."""
    for chain in found:
        check_known(settings, chain)


def upgrade(settings: Settings | None = None) -> None:
    """Migrates every chain of the database to its newest revision, the platform first. A database that is up to date
    stays as it is; one with a revision this version does not know, in any chain, stays as it is as well."""
    settings = settings or get_settings()
    found = chains()
    check_all(settings, found)
    for chain in found:
        _upgrade(settings, chain)


def migrate(settings: Settings) -> Migration:
    """Runs the pending migrations of the database of `settings`, chain by chain, and says what it did. Every chain is
    checked for unknown revisions first."""
    found = chains()
    check_all(settings, found)
    return Migration([_upgrade(settings, chain) for chain in found])
