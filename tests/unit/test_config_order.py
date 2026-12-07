"""Order of the configuration: values given in code or on the command line > MP_* environment variables (and
MP_*_FILE for secrets) > manypens.toml in the data directory > defaults. The data directory: given > MP_DATA_DIR >
the default of the platform. manypens.toml with unknown settings, invalid TOML, or a bad secret stops the start with
a message that names the file."""

import os
import sys
from pathlib import Path

import pytest

from conftest import platform_data_dir
from manypens.cli import database_text
from manypens.core import config
from manypens.core.config import ConfigError, default_base_url, default_data_dir, listens_everywhere, load_settings

KEYS = {level: f"{level}-secret-" + level[0] * 40 for level in ("flag", "env", "file", "toml")}


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    """No MP_* variable of the development environment, and a home directory of its own (the default data directory
    is in it)."""
    for name in list(os.environ):
        if name.startswith("MP_"):
            monkeypatch.delenv(name)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    return home


def write_toml(data_dir: Path, text: str) -> Path:
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "manypens.toml"
    path.write_text(text)
    return path


def toml_value(value) -> str:
    return str(value) if isinstance(value, int) else f'"{value}"'


# setting -> (given, environment, manypens.toml, default); None as the default: checked separately below.
LEVELS = {
    "port": (8201, "8202", 8203, 8100),
    "host": ("10.0.0.1", "10.0.0.2", "10.0.0.3", "127.0.0.1"),
    "base_url": ("https://flag.example", "https://env.example", "https://toml.example", None),
    "secret_key": (KEYS["flag"], KEYS["env"], KEYS["toml"], None),
    "database_url": ("sqlite:////tmp/flag.sqlite3", "sqlite:////tmp/env.sqlite3", "sqlite:////tmp/toml.sqlite3",
                     None),
}


@pytest.mark.parametrize("setting", sorted(LEVELS))
def test_every_level_beats_the_next(home, monkeypatch, setting):
    given, env, toml, default = LEVELS[setting]
    data_dir = home / "data"
    other = {"secret_key": KEYS["toml"]} if setting != "secret_key" else {}
    write_toml(data_dir, "\n".join(f"{k} = {toml_value(v)}" for k, v in {**other, setting: toml}.items()))
    monkeypatch.setenv("MP_DATA_DIR", str(data_dir))
    variable = f"MP_{setting.upper()}"

    def value(**kwargs):
        return str(getattr(load_settings(**kwargs), setting))

    # manypens.toml beats the default
    assert value() == str(toml)
    # the environment beats manypens.toml
    monkeypatch.setenv(variable, env)
    assert value() == str(env)
    # a given value (option of the command line) beats the environment
    assert value(**{setting: given}) == str(given)
    # without all of them: the default
    monkeypatch.delenv(variable)
    write_toml(data_dir, "\n".join(f"{k} = {toml_value(v)}" for k, v in other.items()))
    if setting == "secret_key":
        with pytest.raises(ConfigError, match="MP_SECRET_KEY is missing"):
            load_settings()
    elif setting == "database_url":
        assert value() == f"sqlite:///{data_dir / 'manypens.sqlite3'}"
    elif setting == "base_url":
        assert value() == "http://127.0.0.1:8100"
    else:
        assert value() == str(default)


def test_secret_files_come_between_the_variable_and_manypens_toml(home, monkeypatch):
    data_dir = home / "data"
    write_toml(data_dir, f'secret_key = "{KEYS["toml"]}"\ndatabase_url = "sqlite:////tmp/toml.sqlite3"')
    monkeypatch.setenv("MP_DATA_DIR", str(data_dir))
    (home / "key").write_text(KEYS["file"] + "\n")
    (home / "db").write_text("sqlite:////tmp/file.sqlite3\n")
    monkeypatch.setenv("MP_SECRET_KEY_FILE", str(home / "key"))
    monkeypatch.setenv("MP_DATABASE_URL_FILE", str(home / "db"))
    settings = load_settings()
    assert (settings.secret_key, settings.database_url) == (KEYS["file"], "sqlite:////tmp/file.sqlite3")
    monkeypatch.setenv("MP_SECRET_KEY", KEYS["env"])
    monkeypatch.setenv("MP_DATABASE_URL", "sqlite:////tmp/env.sqlite3")
    settings = load_settings()
    assert (settings.secret_key, settings.database_url) == (KEYS["env"], "sqlite:////tmp/env.sqlite3")
    settings = load_settings(secret_key=KEYS["flag"], database_url="sqlite:////tmp/flag.sqlite3")
    assert (settings.secret_key, settings.database_url) == (KEYS["flag"], "sqlite:////tmp/flag.sqlite3")


def test_the_data_directory_and_its_manypens_toml(home, monkeypatch):
    """--data-dir beats MP_DATA_DIR, which beats the default; manypens.toml is read from the data directory in use."""
    default, env, given = default_data_dir(), home / "env-data", home / "given-data"
    assert default == platform_data_dir(home)
    for directory, port in ((default, 8301), (env, 8302), (given, 8303)):
        write_toml(directory, f'secret_key = "{KEYS["toml"]}"\nport = {port}')
    settings = load_settings()
    assert (settings.data_dir, settings.port) == (default, 8301)
    assert settings.database_url == f"sqlite:///{default / 'manypens.sqlite3'}"
    monkeypatch.setenv("MP_DATA_DIR", str(env))
    settings = load_settings()
    assert (settings.data_dir, settings.port) == (env, 8302)
    settings = load_settings(data_dir=given)
    assert (settings.data_dir, settings.port) == (given, 8303)
    assert settings.database_url == f"sqlite:///{given / 'manypens.sqlite3'}"


def test_a_relative_data_directory_is_made_absolute(home, monkeypatch):
    monkeypatch.chdir(home)
    write_toml(home / "rel", f'secret_key = "{KEYS["toml"]}"')
    settings = load_settings(data_dir="rel")
    assert settings.data_dir == home / "rel"
    assert settings.database_url == f"sqlite:///{home / 'rel' / 'manypens.sqlite3'}"


@pytest.mark.parametrize(("platform", "environ", "expected"), [
    ("linux", {}, ("HOME", ".local", "share", "manypens")),
    ("linux", {"XDG_DATA_HOME": "/xdg/data"}, ("/xdg/data", "manypens")),
    ("linux", {"XDG_DATA_HOME": "relative/data"}, ("HOME", ".local", "share", "manypens")),  # invalid: ignored
    ("freebsd14", {}, ("HOME", ".local", "share", "manypens")),
    ("darwin", {"XDG_DATA_HOME": "/xdg/data"}, ("HOME", "Library", "Application Support", "manypens")),
    ("win32", {"LOCALAPPDATA": r"C:\Users\ada\AppData\Local"}, (r"C:\Users\ada\AppData\Local", "manypens")),
    ("win32", {}, ("HOME", "AppData", "Local", "manypens")),
])
def test_the_default_data_directory_of_each_platform(home, monkeypatch, platform, environ, expected):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    parts = [str(home) if part == "HOME" else part for part in expected]
    assert default_data_dir() == Path(*parts)


@pytest.mark.parametrize(("host", "port", "url"), [
    ("127.0.0.1", 8100, "http://127.0.0.1:8100"),
    ("localhost", 9000, "http://localhost:9000"),
    ("0.0.0.0", 8100, "http://127.0.0.1:8100"),
    ("", 8100, "http://127.0.0.1:8100"),
    ("::", 8100, "http://[::1]:8100"),
    ("::1", 8200, "http://[::1]:8200"),
    ("[::1]", 8200, "http://[::1]:8200"),
    ("192.168.1.20", 8100, "http://192.168.1.20:8100"),
])
def test_the_base_url_follows_host_and_port(home, host, port, url):
    assert default_base_url(host, port) == url
    assert load_settings(host=host, port=port, secret_key=KEYS["flag"]).base_url == url


@pytest.mark.parametrize(("text", "message"), [
    ('secret_key = "x"\nport = 1\nlisten = "0.0.0.0"\nsmtp = 1', "unknown settings listen, smtp"),
    ('portt = 8100', "unknown setting portt (known settings: "),
    ('data_dir = "/elsewhere"', "data_dir cannot be set in the configuration file"),
    ('[smtp]\nhost = "mail"', "unknown setting smtp"),
    ('port = ', "is not valid TOML"),
    ('secret_key = "short"', "secret_key in {path} is too short (at least 32 characters)"),
    ('secret_key = "<random value>"', "secret_key in {path} is still a placeholder"),
    ('secret_key = 12345', "secret_key in {path} is not a string"),
    ('database_url = "postgres://u:p@db/manypens"', "database_url in {path} starts with postgres://"),
    ('database_url = "   "', "database_url in {path} is empty"),
])
def test_a_bad_manypens_toml_is_named(home, monkeypatch, text, message):
    path = write_toml(home / "data", text)
    monkeypatch.setenv("MP_DATA_DIR", str(home / "data"))
    monkeypatch.setenv("MP_SECRET_KEY", KEYS["env"])  # a good secret elsewhere does not hide a bad one in the file
    with pytest.raises(ConfigError) as exc:
        load_settings()
    text = str(exc.value)
    assert message.format(path=path) in text
    assert str(path) in text
    assert "p@db" not in text  # no value of a secret


def test_a_value_of_the_wrong_type_in_manypens_toml_names_the_setting(home, monkeypatch):
    write_toml(home / "data", f'secret_key = "{KEYS["toml"]}"\nport = "eighty"')
    monkeypatch.setenv("MP_DATA_DIR", str(home / "data"))
    with pytest.raises(ConfigError, match=r"port \(MP_PORT or in manypens\.toml\): "):
        load_settings()


@pytest.mark.parametrize(("url", "message"), [
    ("postgres://manypens:really-secret@db:5432/manypens", "MP_DATABASE_URL starts with postgres://, which is not a "
     "database type SQLAlchemy knows; for PostgreSQL the URL starts with postgresql+psycopg://"),
    ("postgres+psycopg://manypens:really-secret@db/manypens", "MP_DATABASE_URL starts with postgres://"),
    ("   ", "MP_DATABASE_URL is empty"),
    ("not a url really-secret", "MP_DATABASE_URL is not a database URL"),
    ("oracle2://manypens:really-secret@db/manypens", "MP_DATABASE_URL names a database type SQLAlchemy does not "
     "know (oracle2)"),
    # A type SQLAlchemy knows, without its driver: named at the start, not a traceback when the database is opened
    ("mysql://manypens:really-secret@db/manypens", "MP_DATABASE_URL names a database type whose driver is not "
     "installed (mysql); ManyPens works with sqlite:/// and postgresql+psycopg://"),
    ("mssql://manypens:really-secret@db/manypens", "MP_DATABASE_URL names a database type whose driver is not "
     "installed (mssql)"),
    ("postgresql+pg8000://manypens:really-secret@db/manypens", "MP_DATABASE_URL names a database type whose driver "
     "is not installed (postgresql+pg8000)"),
])
def test_a_bad_database_url_is_named_without_its_value(home, monkeypatch, url, message):
    monkeypatch.setenv("MP_SECRET_KEY", KEYS["env"])
    monkeypatch.setenv("MP_DATABASE_URL", url)
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert message in str(exc.value)
    assert "really-secret" not in str(exc.value)


def test_a_bad_value_of_an_option_names_the_option(home, monkeypatch):
    """A value given on the command line (manypens serve --port 0) is named as that option, not as the environment
    variable or manypens.toml, where it does not come from."""
    monkeypatch.setenv("MP_SECRET_KEY", KEYS["env"])
    with pytest.raises(ConfigError) as exc:
        load_settings(port=0)
    assert str(exc.value) == "--port: Input should be greater than or equal to 1"
    monkeypatch.setenv("MP_PORT", "0")  # the same value from the environment is named as before
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert str(exc.value) == "port (MP_PORT or in manypens.toml): Input should be greater than or equal to 1"


def test_the_postgres_scheme_is_not_rewritten(home, monkeypatch):
    """Rewriting postgres:// silently would hide a wrong URL; the URL has to be corrected where it is set."""
    monkeypatch.setenv("MP_SECRET_KEY", KEYS["env"])
    monkeypatch.setenv("MP_DATABASE_URL", "postgres://manypens:pw@db/manypens")
    with pytest.raises(ConfigError):
        load_settings()
    assert config.database_url_problem("X", "postgresql+psycopg://manypens:pw@db/manypens") is None


@pytest.mark.parametrize(("host", "everywhere"), [
    ("", True), ("0.0.0.0", True), ("::", True), ("[::]", True), (" 0.0.0.0 ", True),
    ("127.0.0.1", False), ("::1", False), ("[::1]", False), ("localhost", False), ("192.168.1.20", False),
])
def test_hosts_that_listen_on_every_address(host, everywhere):
    assert listens_everywhere(host) is everywhere


def test_an_empty_data_directory_is_an_error(home, monkeypatch):
    """An empty MP_DATA_DIR would put the data in the current directory and read manypens.toml from the default
    data directory; it stops the start instead."""
    write_toml(default_data_dir(), f'secret_key = "{KEYS["toml"]}"')
    monkeypatch.chdir(home)
    for value in ("", "  "):
        monkeypatch.setenv("MP_DATA_DIR", value)
        with pytest.raises(ConfigError) as exc:
            load_settings()
        assert str(exc.value) == "MP_DATA_DIR is empty (leave it out for the default data directory)"
    assert not (home / "manypens.sqlite3").exists()


def test_an_unreadable_manypens_toml_is_an_error(home, monkeypatch):
    (home / "data" / "manypens.toml").mkdir(parents=True)  # a directory: cannot be read, also not by root
    monkeypatch.setenv("MP_DATA_DIR", str(home / "data"))
    monkeypatch.setenv("MP_SECRET_KEY", KEYS["env"])
    with pytest.raises(ConfigError, match=r"manypens\.toml: cannot read the configuration file \(Is a directory\)"):
        load_settings()


def test_the_shown_database_url_hides_its_password(home):
    settings = load_settings(secret_key=KEYS["flag"], database_url="postgresql+psycopg://ada:hunter2-pw@db:5432/mp")
    assert database_text(settings) == "postgresql+psycopg://ada:***@db:5432/mp"


def test_without_settings_no_smtp_server_is_configured(home, monkeypatch):
    """By default no mail is sent (manypens.core.mail): `manypens init` and `serve` work without a mail server."""
    from manypens.core.mail import smtp_configured

    monkeypatch.setenv("MP_SECRET_KEY", KEYS["env"])
    settings = load_settings()
    assert settings.smtp_host == "" and not smtp_configured(settings)
    monkeypatch.setenv("MP_SMTP_HOST", "mail.example.test")
    assert smtp_configured(load_settings())
    monkeypatch.setenv("MP_SMTP_HOST", "  ")
    assert not smtp_configured(load_settings())


@pytest.mark.parametrize(("value", "expected"), [
    ("none", "none"), ("starttls", "starttls"), ("tls", "tls"),
    ("STARTTLS", "starttls"), (" StartTLS ", "starttls"), ("TLS\n", "tls"), ("None", "none"),
])
def test_the_three_smtp_tls_values_are_accepted_in_any_case(home, monkeypatch, value, expected):
    monkeypatch.setenv("MP_SECRET_KEY", KEYS["env"])
    monkeypatch.setenv("MP_SMTP_TLS", value)
    assert load_settings().smtp_tls == expected


def test_smtp_tls_in_manypens_toml_in_any_case(home, monkeypatch):
    write_toml(home / "data", f'secret_key = "{KEYS["toml"]}"\nsmtp_tls = "STARTTLS"')
    monkeypatch.setenv("MP_DATA_DIR", str(home / "data"))
    assert load_settings().smtp_tls == "starttls"


@pytest.mark.parametrize("value", ["startls", "start tls", "ssl", "yes", "", "  "])
def test_any_other_smtp_tls_value_stops_the_start(home, monkeypatch, value):
    """A typo must not lead to unencrypted mail without notice."""
    monkeypatch.setenv("MP_SECRET_KEY", KEYS["env"])
    monkeypatch.setenv("MP_SMTP_TLS", value)
    with pytest.raises(ConfigError, match=r"smtp_tls \(MP_SMTP_TLS or in manypens\.toml\): .*'none', 'starttls' or "
                                          r"'tls'"):
        load_settings()


def test_a_wrong_smtp_tls_in_manypens_toml_stops_the_start(home, monkeypatch):
    write_toml(home / "data", f'secret_key = "{KEYS["toml"]}"\nsmtp_tls = "start-tls"')
    monkeypatch.setenv("MP_DATA_DIR", str(home / "data"))
    with pytest.raises(ConfigError, match=r"smtp_tls \(MP_SMTP_TLS or in manypens\.toml\): "):
        load_settings()


@pytest.mark.parametrize(("tls", "port"), [("none", 25), ("starttls", 587), ("tls", 465)])
def test_the_default_smtp_port_follows_smtp_tls(home, monkeypatch, tls, port):
    """Plain SMTP 25, submission with STARTTLS 587, implicit TLS 465; without smtp_tls it is plain SMTP."""
    monkeypatch.setenv("MP_SECRET_KEY", KEYS["env"])
    if tls != "none":
        monkeypatch.setenv("MP_SMTP_TLS", tls.upper())
    assert load_settings().smtp_port == port


@pytest.mark.parametrize("tls", ["none", "starttls", "tls"])
def test_a_given_smtp_port_always_applies(home, monkeypatch, tls):
    data_dir = home / "data"
    write_toml(data_dir, f'secret_key = "{KEYS["toml"]}"\nsmtp_tls = "{tls}"\nsmtp_port = 2526')
    monkeypatch.setenv("MP_DATA_DIR", str(data_dir))
    assert load_settings().smtp_port == 2526  # manypens.toml
    monkeypatch.setenv("MP_SMTP_PORT", "2525")
    assert load_settings().smtp_port == 2525  # the environment beats manypens.toml
    assert load_settings(smtp_port=2527).smtp_port == 2527  # a given value beats the environment
    monkeypatch.setenv("MP_SMTP_PORT", "25")
    assert load_settings().smtp_port == 25  # a given port that equals another default is kept as it is
