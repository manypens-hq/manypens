"""Configuration of ManyPens.

Each setting comes from the first of these places that has it:

1. an option of `manypens serve` (`--host`, `--port`, `--data-dir`; values given to `Settings(...)`
   in code),
2. an environment variable with the prefix MP_ (for example `MP_PORT=8200`); each secret (the
   database URL with its password, the session secret, the SMTP password) can instead be in a file
   whose path is given in `<VARIABLE>_FILE` (for example
   `MP_SECRET_KEY_FILE=/run/secrets/mp_secret_key`),
3. the configuration file `manypens.toml` in the data directory (for example `port = 8200`), written
   by `manypens init` with a generated session secret,
4. the default value.

The data directory itself comes from `--data-dir`, else MP_DATA_DIR, else the default of the
platform (default_data_dir). It holds manypens.toml, the default database, and uploaded images.

If the session secret is missing, or a secret is too short or still holds a placeholder, the
application does not start and names the setting, never its value. Without a database URL the
application uses an SQLite database in the data directory (`<data_dir>/manypens.sqlite3`). A URL
that is given has to be complete: an empty one or one with a placeholder stops the start as well.
"""

import importlib.util
import os
import re
import sys
import tomllib
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import Field, PrivateAttr, ValidationError, field_validator, model_validator
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, NoDecode, PydanticBaseSettingsSource, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, NoSuchModuleError

from . import proxy
from .resources import static_dir

SECRETS = ("database_url", "secret_key", "smtp_password")
PLACEHOLDER = re.compile(r"<[^>]*>|change.?me", re.I)
SECRET_KEY_MIN = 32
DEFAULT_DATABASE_FILE = (
    "manypens.sqlite3"  # in the data directory, used when no database URL is given
)
CONFIG_FILE = "manypens.toml"  # in the data directory
EMPTY_DATA_DIR = "MP_DATA_DIR is empty (leave it out for the default data directory)"
APP_NAME = "manypens"  # name of the default data directory
# The threads that run the synchronous endpoints and `run_in_threadpool`; the application sets
# anyio's limiter of the event loop to this number at its start. The pool of the database has a
# connection for each of them by default (database_pool_size).
REQUEST_THREADS = 40
# Default port of the SMTP server for each value of smtp_tls: submission with STARTTLS, implicit
# TLS, plain SMTP.
SMTP_PORTS = {"starttls": 587, "tls": 465, "none": 25}
# The name of a provider (an authentication, image store, quota policy, or receiver of events).
PROVIDER = re.compile(r"[a-z][a-z0-9_-]{0,39}")
PROVIDER_TEXT = "lower case letters, digits, underscores, and hyphens, starting with a letter"
# The redirect URIs of the OAuth clients that may register by default (oauth_redirect_uris): those
# of two chat assistants on the web, which connect to MCP servers with OAuth.
DEFAULT_OAUTH_REDIRECT_URIS = (
    "https://chatgpt.com/connector_platform_oauth_redirect",
    "https://claude.ai/api/mcp/auth_callback",
)
# Hosts that make the server listen on every address of the machine.
ALL_ADDRESSES = frozenset({"", "0.0.0.0", "::", "[::]"})  # noqa: S104  (recognised, not bound)


class ConfigError(ValueError):
    pass


def default_data_dir() -> Path:
    """The data directory when neither --data-dir nor MP_DATA_DIR is given: Linux and other Unix
    systems `$XDG_DATA_HOME/manypens` (`~/.local/share/manypens` without it), macOS
    `~/Library/Application Support/manypens`, Windows `%LOCALAPPDATA%\\manypens`."""
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        return (Path(local) if local else Path.home() / "AppData" / "Local") / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    xdg = os.environ.get("XDG_DATA_HOME")
    # The XDG specification: a relative path is invalid and is ignored.
    return (
        Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".local" / "share"
    ) / APP_NAME


def config_file(data_dir: Path | str) -> Path:
    return Path(data_dir).expanduser().absolute() / CONFIG_FILE


def secret_problems(values: dict) -> list[str]:
    """Return one message per secret that is missing, empty, or still a placeholder; each message
    names the variable.

    A database URL that is not given at all is no problem (the default SQLite database is used
    then)."""
    out = []
    db = values.get("database_url")
    if db is not None:
        problem = database_url_problem("MP_DATABASE_URL", db)
        if problem:
            out.append(problem)
    key = values.get("secret_key") or ""
    if not key:
        where = config_file(values.get("data_dir") or default_data_dir())
        out.append(
            f"MP_SECRET_KEY is missing (or MP_SECRET_KEY_FILE, or secret_key in {where}); "
            "`manypens init` creates the data directory with a configuration file that holds a "
            "generated secret"
        )
    else:
        problem = secret_key_problem("MP_SECRET_KEY", key)
        if problem:
            out.append(problem)
    if values.get("smtp_user") and PLACEHOLDER.search(values.get("smtp_password") or ""):
        out.append("MP_SMTP_PASSWORD is still a placeholder")
    return out


def secret_key_problem(name: str, key: str) -> str | None:
    if PLACEHOLDER.search(key):
        return f"{name} is still a placeholder"
    if len(key) < SECRET_KEY_MIN:
        return f"{name} is too short (at least {SECRET_KEY_MIN} characters)"
    return None


def database_url_problem(name: str, url: str) -> str | None:
    """What is wrong with a database URL that is given, or None. The message names the setting,
    never the URL (it can hold a password)."""
    if not url.strip():
        leave_out = "MP_DATABASE_URL and MP_DATABASE_URL_FILE" if name.startswith("MP_") else "it"
        return f"{name} is empty (leave out {leave_out} for the default SQLite database)"
    if PLACEHOLDER.search(url):
        return f"{name} still contains a placeholder"
    try:
        parsed = make_url(url)
    except ArgumentError:
        return (
            f"{name} is not a database URL (examples: sqlite:///path/to/manypens.sqlite3, "
            "postgresql+psycopg://user:password@host:5432/database)"
        )
    if parsed.drivername == "postgres" or parsed.drivername.startswith("postgres+"):
        return (
            f"{name} starts with postgres://, which is not a database type SQLAlchemy knows; for "
            "PostgreSQL the URL starts with postgresql+psycopg://"
        )
    if _missing_postgresql_driver(url):
        return (
            f"{name} names a PostgreSQL database, but the PostgreSQL driver is not "
            "installed: install ManyPens "
            'with the extra "manypens[postgres]" (see PostgreSQL in the installation '
            "documentation) and use a "
            "URL that starts with postgresql+psycopg://"
        )
    try:
        dialect = parsed.get_dialect()
    except NoSuchModuleError:
        return (
            f"{name} names a database type SQLAlchemy does not know ({parsed.drivername}); "
            "ManyPens works with sqlite:/// and postgresql+psycopg://"
        )
    # A type SQLAlchemy knows, but whose driver is not installed (mysql://, mssql://, ...), would
    # fail only when the database is opened, with a traceback. SQLite and psycopg are looked for
    # above without importing them.
    if parsed.get_backend_name() != "sqlite" and parsed.drivername != "postgresql+psycopg":
        try:
            dialect.import_dbapi()
        except ImportError:
            return (
                f"{name} names a database type whose driver is not installed "
                f"({parsed.drivername}); ManyPens works with sqlite:/// and postgresql+psycopg://"
            )
    return None


def _missing_postgresql_driver(url: str) -> bool:
    """The PostgreSQL driver (psycopg) is an extra of the package; without it a PostgreSQL URL
    cannot work. Only looks for the driver, does not import it."""
    try:
        backend = make_url(url).get_backend_name()
    except ArgumentError:
        return False  # not a URL; named by database_url_problem
    return backend == "postgresql" and importlib.util.find_spec("psycopg") is None


class _SecretFiles(PydanticBaseSettingsSource):
    """`MP_<NAME>_FILE`: a secret read from a file, if the variable `MP_<NAME>` itself is not set
    (or empty)."""

    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        out = {}
        for field in SECRETS:
            env = f"MP_{field.upper()}"
            path = os.environ.get(f"{env}_FILE")
            if path and not os.environ.get(env):
                try:
                    out[field] = Path(path).read_text(encoding="utf-8").strip()
                except OSError as exc:
                    raise ConfigError(
                        f"{env}_FILE: cannot read file {path} ({exc.strerror})"
                    ) from None
        return out


class _ConfigFile(PydanticBaseSettingsSource):
    """manypens.toml in the data directory; the data directory comes from the sources before it or
    is the default."""

    def __init__(
        self, settings_cls: type[BaseSettings], *before: PydanticBaseSettingsSource
    ) -> None:
        super().__init__(settings_cls)
        self.before = before

    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        data_dir = None
        for source in self.before:
            values = source.init_kwargs if hasattr(source, "init_kwargs") else source()
            if values.get("data_dir"):
                data_dir = values["data_dir"]
                break
        return read_config_file(config_file(data_dir or default_data_dir()))


def read_config_file(path: Path) -> dict[str, Any]:
    """The settings in manypens.toml; an empty dictionary if there is no such file. Unknown
    settings, invalid TOML, and an unreadable file stop the start with a message. Secrets in the
    file are checked here, so that the message names the file."""
    try:
        with path.open("rb") as f:
            values = tomllib.load(f)
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except OSError as exc:
        raise ConfigError(f"{path}: cannot read the configuration file ({exc.strerror})") from None
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path} is not valid TOML: {exc}") from None
    if "data_dir" in values:
        raise ConfigError(
            f"{path}: data_dir cannot be set in the configuration file, which is in the data "
            "directory itself; use --data-dir or MP_DATA_DIR"
        )
    unknown = sorted(set(values) - set(Settings.model_fields))
    if unknown:
        known = ", ".join(sorted(set(Settings.model_fields) - {"data_dir"}))
        raise ConfigError(
            f"{path}: unknown setting{'s' if len(unknown) > 1 else ''} {', '.join(unknown)} "
            f"(known settings: {known})"
        )
    name = f"secret_key in {path}"
    key = values.get("secret_key")
    problem = (
        f"{name} is not a string"
        if key is not None and not isinstance(key, str)
        else secret_key_problem(name, key)
        if key is not None
        else None
    )
    url = values.get("database_url")
    if url is not None:
        problem = problem or (
            f"database_url in {path} is not a string"
            if not isinstance(url, str)
            else database_url_problem(f"database_url in {path}", url)
        )
    if problem:
        raise ConfigError(f"Configuration incomplete: {problem}")
    return values


class Settings(BaseSettings):
    # A number is finite: inf or nan (MP_*, or TOML's inf and nan) as a window or a limit stops the
    # start like any other invalid value (exit code 2), instead of a failure while serving (ceil of
    # inf) or a limit that never ends.
    model_config = SettingsConfigDict(env_prefix="MP_", extra="ignore", allow_inf_nan=False)

    # Not given: the SQLite database in data_dir (default_database_url, filled in after validation).
    database_url: str = ""
    # Connections the server keeps in the pool of its database, at least one (manypens.core.db); up
    # to POOL_OVERFLOW more while all of them are taken. The default is one for every thread of the
    # thread pool. Any smaller value is allowed, for a PostgreSQL server with a small
    # max_connections; the server warns about it at the start (manypens.cli.pool_warning).
    database_pool_size: int = Field(REQUEST_THREADS, ge=1)
    secret_key: str = ""
    # Address and port of `manypens serve`. 127.0.0.1 is reachable from this machine only; "0.0.0.0"
    # or "::" listen on every address (the log warns about that without an https base_url).
    host: str = "127.0.0.1"
    port: int = Field(8100, ge=1, le=65535)
    # The address people use to reach the application, for links in mails and the origin checks. Not
    # given: the address of host and port (default_base_url).
    base_url: str = ""
    # Whether base_url was given rather than filled in from host and port: only a given one is an
    # address the server hands out on its own, such as the links to boards in the answers of the MCP
    # tools (the address of host and port is a guess, and the loopback address for a server that
    # listens on every address).
    _base_url_given: bool = PrivateAttr(False)

    @property
    def base_url_given(self) -> bool:
        return self._base_url_given

    # Reverse proxies whose X-Forwarded-For and X-Forwarded-Proto headers count
    # (manypens.core.proxy): IP addresses or networks, in manypens.toml a list, in
    # MP_TRUSTED_PROXIES separated by commas. Empty: nobody's, not even those of this machine. An
    # entry that is neither an address nor a network stops the start.
    trusted_proxies: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # SMTP for invitations and password resets. Without smtp_host no mail is sent: the links of
    # invitations and password resets are written to the log instead, and administrators see them in
    # the administration area (manypens.core.mail). smtp_tls is "none", "starttls", or "tls" (in any
    # case, blanks around it ignored); any other value, an empty one included, stops the start.
    # Without smtp_port the port follows smtp_tls (SMTP_PORTS).
    smtp_host: str = ""
    smtp_port: int | None = Field(None, ge=1, le=65535)
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "manypens@localhost"
    smtp_tls: Literal["none", "starttls", "tls"] = "none"
    # The time one mail may take in all (lookups, connection, TLS, every exchange with the server);
    # then it fails, and an invitation answers 502 (manypens.core.mail.send_mail).
    smtp_timeout_seconds: float = Field(10, ge=1, le=120)
    # Rate limits: failed logins, HTTP API requests per account, MCP calls per access key, requests
    # with invalid access keys, and requests for a password reset link; each as a maximum count
    # within a time window.
    login_max_failures: int = Field(10, ge=1)
    login_window_seconds: float = Field(900, gt=0)
    api_rate_limit: int = Field(300, ge=1)
    api_rate_window_seconds: float = Field(60, gt=0)
    mcp_rate_limit: int = Field(120, ge=1)
    mcp_rate_window_seconds: float = Field(60, gt=0)
    invalid_key_max: int = Field(10, ge=1)
    invalid_key_window_seconds: float = Field(600, gt=0)
    # Lookups of the keys of requests from addresses throttled by invalid_key_max that run at the
    # same time; further ones wait for their turn without taking a thread. Requests from other
    # addresses never wait for them. Each lookup that runs takes a thread and a share of the
    # processor, so a small number keeps the other addresses fast during a flood from many throttled
    # addresses.
    invalid_key_lookups: int = Field(2, ge=1)
    # Requests for a password reset link per address (forgot password), whether it has an account or
    # not.
    reset_request_max: int = Field(5, ge=1)
    reset_request_window_seconds: float = Field(3600, gt=0)
    # Sign-in attempts and requests for a password reset link per client address (behind a reverse
    # proxy the address it forwards, only from trusted_proxies), each counted on its own, whatever
    # the email address.
    signin_ip_rate_limit: int = Field(30, ge=1)
    signin_ip_rate_window_seconds: float = Field(60, gt=0)
    # The guests of the demo workspace (manypens.core.demo): how long the session of a guest lasts,
    # how many guests one client address may make in the window (as the limits per client address
    # above), and how many requests to the API a guest may make in the window of the API limit
    # (api_rate_window_seconds): as many as people, since one page of the web interface asks the
    # API for up to a dozen things, and a visitor who looks around should never reach it.
    guest_session_hours: int = Field(24, ge=1, le=720)
    guest_entry_limit: int = Field(10, ge=1)
    guest_entry_window_seconds: float = Field(3600, gt=0)
    guest_api_rate_limit: int = Field(300, ge=1)
    # Size limits of an imported board file in bytes (decimal: 100 MB = 100,000,000): the whole
    # file, and the file without the data of its embedded images (that part decides the memory and
    # the time an import needs). They are the values of the built-in quota policy
    # (draw.import_bytes, draw.import_document_bytes); another policy may decide otherwise per
    # workspace or account.
    import_max_bytes: int = Field(100_000_000, ge=1)
    import_document_max_bytes: int = Field(25_000_000, ge=1)
    # How long a sign-in lasts: a session (and its cookie) ends this many days after the sign-in. At
    # most ten years, so that the end of a session stays a date. Ended sessions are deleted from the
    # database (manypens.core.cleanup).
    session_lifetime_days: int = Field(30, ge=1, le=3650)
    # An agent's pointer and its entry in the participant list disappear after this many seconds
    # without an action.
    agent_idle_seconds: float = 30.0
    # manypens.toml, the default database, and uploaded images (default_data_dir unless given).
    data_dir: Path = Field(default_factory=default_data_dir)
    # The built web interface; the one in the package unless given (manypens.core.resources).
    web_dist: Path = Field(default_factory=static_dir)
    # Providers by name (manypens.core.providers): the authentication, the image store, the quota
    # policy, and the receivers of events (in manypens.toml a list, in MP_EVENTS separated by
    # commas). The built-in ones are "password", "files", and "config"; others come from installed
    # packages.
    auth: str = "password"
    images: str = "files"
    quota: str = "config"
    events: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # OAuth 2.1 for /mcp (manypens.core.oauth): MCP clients that run in a browser session of their
    # own, such as chat assistants on the web (DEFAULT_OAUTH_REDIRECT_URIS), connect with the
    # consent of a person who signs in, instead of an access key. It only works with an https
    # base_url or one on a loopback address; with another one, or with oauth = false, there is no
    # OAuth and /mcp takes access keys only. oauth_redirect_uris are the redirect URIs a client may
    # register (in manypens.toml a list, in MP_OAUTH_REDIRECT_URIS separated by commas), compared
    # character for character: https, or http on a loopback host (127.0.0.1, localhost, [::1]),
    # where an entry without a port allows every port. An entry that is none of these, or that has a
    # fragment, stops the start. Registrations of clients and failed requests to the token and
    # revocation endpoints are limited per client address.
    oauth: bool = True
    oauth_redirect_uris: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: list(DEFAULT_OAUTH_REDIRECT_URIS)
    )
    oauth_register_max: int = Field(10, ge=1)
    oauth_register_window_seconds: float = Field(3600, gt=0)
    oauth_token_max: int = Field(60, ge=1)
    oauth_token_window_seconds: float = Field(60, gt=0)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # The secret files come before the variables, but only give a value where the variable is
        # not set (or empty).
        return (
            init_settings,
            _SecretFiles(settings_cls),
            env_settings,
            _ConfigFile(settings_cls, init_settings, env_settings),
        )

    @model_validator(mode="before")
    @classmethod
    def _secrets(cls, values):
        values = values if isinstance(values, dict) else {}
        data_dir = values.get("data_dir")
        if isinstance(data_dir, str) and not data_dir.strip():
            # Path("") would be the current directory, while manypens.toml is looked up in the
            # default one.
            raise ConfigError(EMPTY_DATA_DIR)
        problems = secret_problems(values)
        if problems:
            raise ConfigError("Configuration incomplete: " + "; ".join(problems))
        return values

    @field_validator("trusted_proxies", mode="before")
    @classmethod
    def _trusted_proxies(cls, value):
        if isinstance(value, str):
            value = value.split(",")
        if not isinstance(value, list | tuple):
            raise ValueError(f"expected a list of IP addresses or networks ({proxy.EXAMPLES})")
        for entry in value:
            if not isinstance(entry, str):
                raise ValueError(f"{entry!r} is not an IP address or network ({proxy.EXAMPLES})")
        return proxy.normalized(entry for entry in value if entry.strip())

    @field_validator("oauth_redirect_uris", mode="before")
    @classmethod
    def _oauth_redirect_uris(cls, value):
        if isinstance(value, str):
            value = value.split(",")
        if not isinstance(value, list | tuple):
            raise ValueError(f"expected a list of redirect URIs ({REDIRECT_URI_TEXT})")
        uris: list[str] = []
        for entry in value:
            if not isinstance(entry, str):
                raise ValueError(f"{entry!r} is not a redirect URI ({REDIRECT_URI_TEXT})")
            uri = entry.strip()
            if not uri:
                continue
            problem = redirect_uri_problem(uri)
            if problem:
                raise ValueError(
                    f"{uri!r} cannot be allowed as a redirect URI: {problem} ({REDIRECT_URI_TEXT})"
                )
            if uri not in uris:
                uris.append(uri)
        return uris

    @field_validator("auth", "images", "quota", mode="before")
    @classmethod
    def _provider(cls, value):
        if isinstance(value, str):
            value = value.strip()
            if not PROVIDER.fullmatch(value):
                raise ValueError(f"{value!r} is not the name of a provider ({PROVIDER_TEXT})")
        return value

    @field_validator("events", mode="before")
    @classmethod
    def _events(cls, value):
        if isinstance(value, str):
            value = [entry for entry in value.split(",") if entry.strip()]
        if not isinstance(value, list | tuple):
            raise ValueError(f"expected a list of names of receivers of events ({PROVIDER_TEXT})")
        names = []
        for entry in value:
            if not isinstance(entry, str) or not PROVIDER.fullmatch(entry.strip()):
                raise ValueError(
                    f"{entry!r} is not the name of a receiver of events ({PROVIDER_TEXT})"
                )
            if entry.strip() in names:
                raise ValueError(f"the receiver {entry.strip()} is named twice")
            names.append(entry.strip())
        return names

    @field_validator("smtp_tls", mode="before")
    @classmethod
    def _smtp_tls(cls, value):
        return value.strip().lower() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _defaults(self):
        if self.smtp_port is None:
            self.smtp_port = SMTP_PORTS[self.smtp_tls]
        self.data_dir = self.data_dir.expanduser().absolute()
        if not self.database_url:
            self.database_url = default_database_url(self.data_dir)
        self._base_url_given = bool(self.base_url)
        if not self.base_url:
            self.base_url = default_base_url(self.host, self.port)
        return self


REDIRECT_URI_TEXT = (
    "https://host/path, or http://127.0.0.1/path, http://localhost/path, or http://[::1]/path, "
    "with or without a port"
)
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def redirect_uri_problem(uri: str) -> str | None:
    """What keeps an absolute URI from being a redirect URI of an OAuth client here, or None: https
    with a host, or http on a loopback host (RFC 8252); no fragment, no user name or password, no
    white space or control characters (RFC 6749, 3.1.2)."""
    if len(uri) > 2000:
        return "longer than 2000 characters"
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in uri):
        return "white space or a control character"
    try:
        parts = urlsplit(uri)
        _ = parts.port  # a port that is not a number raises
    except ValueError:
        return "not a URI"
    if parts.scheme not in ("https", "http") or not parts.hostname:
        return "neither https nor http with a host"
    if parts.scheme == "http" and parts.hostname not in LOOPBACK_HOSTS:
        return "http is only allowed on a loopback host"
    if "#" in uri:
        return "it has a fragment"
    if "@" in parts.netloc:
        return "it has a user name or a password"
    return None


def default_database_url(data_dir: Path) -> str:
    """URL of the SQLite database that is used when no database URL is given."""
    return f"sqlite:///{data_dir / DEFAULT_DATABASE_FILE}"


def default_base_url(host: str, port: int) -> str:
    """The base URL when none is given: host and port; for a host that means every address, the
    loopback address (0.0.0.0 and :: are no address a browser can open)."""
    name = host.strip("[]")
    if host in ALL_ADDRESSES:
        name = "::1" if ":" in host else "127.0.0.1"
    return f"http://[{name}]:{port}" if ":" in name else f"http://{name}:{port}"


def listens_everywhere(host: str) -> bool:
    return host.strip() in ALL_ADDRESSES


def load_settings(**given: Any) -> Settings:
    """The settings, with `given` (options of the command line; None means not given) before the
    environment, manypens.toml, and the defaults. Raises ConfigError with a message that names the
    settings, never their values (they can be secrets)."""
    given = {k: v for k, v in given.items() if v is not None}
    try:
        return Settings(**given)
    except ValidationError as exc:
        parts = [
            e["msg"].removeprefix("Value error, ")
            if not e.get("loc")
            else f"{_source(str(e['loc'][0]), given)}: {e['msg'].removeprefix('Value error, ')}"
            for e in exc.errors()
        ]
        raise ConfigError("; ".join(parts)) from None


def _source(setting: str, given: dict[str, Any]) -> str:
    """Where a setting with a wrong value comes from, for the message: the option of the command
    line that gave it, otherwise the environment variable or manypens.toml."""
    if setting in given:
        return f"--{setting.replace('_', '-')}"
    return f"{setting} (MP_{setting.upper()} or in {CONFIG_FILE})"


@lru_cache
def get_settings() -> Settings:
    """The settings from the environment, manypens.toml, and the defaults; stops the process with a
    message if they are incomplete."""
    try:
        return load_settings()
    except ConfigError as exc:
        print(f"ManyPens cannot start. {exc}", file=sys.stderr)
        raise SystemExit(2) from None
