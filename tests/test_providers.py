"""The providers of an application (manypens.core.providers): its authentication, image store, quota
policy, and receivers of events.

- Without settings the built-in ones: the password login, the files in `<data_dir>/images`, the
  limits of the configuration, and no receiver besides the admin log.
- The settings choose them by name, in the order of the configuration (options, MP_*,
  manypens.toml); a provider comes from an entry point `<kind>.<name>` of the group
  manypens.extensions, and only a chosen one is loaded.
- A name that is not installed, an entry point that cannot be loaded, an object of the wrong kind,
  a provider that fails to start, and an entry point that takes a built-in name stop the start with
  a clear message (exit code 2, no traceback).
- An entry point of a kind this version does not know is left out with a warning instead of
  stopping the start (a newer package next to an older platform).
- The answers of a quota policy are checked.
"""

from __future__ import annotations

import logging
import sqlite3
import subprocess
import sys
import uuid
from importlib import metadata
from pathlib import Path
from typing import Any

import pytest
from conftest import MANYPENS_COMMAND, cli_environment
from fastapi.testclient import TestClient
from tool_site import distribution

from manypens.core import providers, registry
from manypens.core.adminlog import AdminLog
from manypens.core.config import ConfigError, Settings, load_settings
from manypens.core.images import FileImages
from manypens.core.quotas import ConfiguredQuotas, Limit, Quota, QuotaError, QuotaPolicy, Quotas
from manypens.core.ratelimit import Limits
from manypens.core.registry import ExtensionError
from manypens.core.search import SearchIndex
from manypens.core.signin import PasswordAuth
from manypens.main import create_app

SECRET_KEY = "k" * 10 + "Random-1234567890-abcdefghijklmnop"

PROVIDERS = """
from manypens.extensions import AuthProvider, EventSink, ImageStore, Limit, QuotaPolicy


class Auth(AuthProvider):
    name = "other"

    def __init__(self, settings):
        self.settings = settings

    def routers(self):
        return ()


class Images(ImageStore):
    def __init__(self, settings):
        self.kept = {}

    def save(self, name, content):
        self.kept.setdefault(name, content)

    def load(self, name):
        return self.kept.get(name)


class Quotas(QuotaPolicy):
    def __init__(self, settings):
        pass

    def limit(self, quota):
        return Limit(quota.limit)


class Sink(EventSink):
    def __init__(self, settings):
        pass

    def receive(self, event):
        pass


def failing(settings):
    raise RuntimeError("no connection to the store")


class BadAnswer(QuotaPolicy):
    def __init__(self, settings):
        pass

    def limit(self, quota):
        return 5


class Raising(QuotaPolicy):
    def __init__(self, settings):
        pass

    def limit(self, quota):
        raise RuntimeError("billing backend unreachable")


not_callable = 42
"""


def entry(name: str, value: str) -> metadata.EntryPoint:
    return metadata.EntryPoint(name=name, value=value, group=registry.GROUP)


@pytest.fixture
def module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A module with providers of every kind on sys.path; returns its (unique) name."""
    name = f"providers_{uuid.uuid4().hex[:8]}"
    (tmp_path / f"{name}.py").write_text(PROVIDERS)
    monkeypatch.syspath_prepend(str(tmp_path))
    return name


def settings(tmp_path: Path, **given: Any) -> Settings:
    return Settings(
        **{"secret_key": SECRET_KEY, "data_dir": tmp_path / "data", "database_url": "sqlite://"}
        | given
    )


def test_without_settings_the_built_in_providers_are_used(tmp_path: Path, clean_db: str) -> None:
    app = create_app(settings(tmp_path, database_url=clean_db), announce_setup_key=False)
    assert type(app.state.auth) is PasswordAuth
    assert type(app.state.images) is FileImages
    assert app.state.images.folder == tmp_path / "data" / "images"
    assert type(app.state.quotas.policy) is ConfiguredQuotas
    assert [type(s) for s in app.state.events.receivers] == [AdminLog, SearchIndex]
    with TestClient(app) as client:
        token = client.get("/api/session").json()["csrfToken"]
        body = {"email": "nobody@example.test", "password": "x" * 12}
        r = client.post("/api/auth/login", json=body, headers={"X-CSRF-Token": token})
    assert r.status_code == 401, r.text  # the password login is there


AUTH_AT_OAUTH_PATHS = """
from fastapi import APIRouter
from manypens.extensions import AuthProvider

router = APIRouter()


def ours():
    return {"from": "the sign-in extension"}


for method, path in [
    ("GET", "/oauth/authorize"),
    ("POST", "/oauth/token"),
    ("POST", "/oauth/register"),
    ("POST", "/oauth/revoke"),
    ("GET", "/api/oauth/connections"),
    ("GET", "/.well-known/oauth-authorization-server"),
    ("GET", "/.well-known/oauth-protected-resource"),
    ("GET", "/.well-known/oauth-protected-resource/mcp"),
    ("GET", "/oauth/provider/callback"),
]:
    router.add_api_route(path, ours, methods=[method])


class Auth(AuthProvider):
    name = "atoauth"

    def __init__(self, settings):
        pass

    def routers(self):
        return (router,)
"""


def test_the_routes_of_oauth_answer_before_those_of_the_authentication(
    tmp_path: Path, clean_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An authentication may serve routes under /oauth (its own callback, for example), but where
    OAuth has a route with the same method and path, OAuth answers."""
    name = f"auth_{uuid.uuid4().hex[:8]}"
    (tmp_path / f"{name}.py").write_text(AUTH_AT_OAUTH_PATHS)
    monkeypatch.syspath_prepend(str(tmp_path))
    installed = metadata.entry_points

    def entry_points(**params: Any) -> Any:
        found = installed(**params)
        if params.get("group") == registry.GROUP:
            return metadata.EntryPoints([*found, entry("auth.atoauth", f"{name}:Auth")])
        return found

    monkeypatch.setattr(metadata, "entry_points", entry_points)
    app = create_app(
        settings(
            tmp_path, database_url=clean_db, auth="atoauth", base_url="https://draw.example.com"
        ),
        announce_setup_key=False,
    )
    ours = {"from": "the sign-in extension"}
    with TestClient(app, base_url="https://draw.example.com") as client:
        answers = {
            "GET /oauth/authorize": client.get("/oauth/authorize", follow_redirects=False),
            "POST /oauth/token": client.post("/oauth/token", data={}),
            "POST /oauth/register": client.post("/oauth/register", json={}),
            "POST /oauth/revoke": client.post("/oauth/revoke", data={}),
            "GET /api/oauth/connections": client.get("/api/oauth/connections"),
        }
        for path in (
            "/oauth-authorization-server",
            "/oauth-protected-resource",
            "/oauth-protected-resource/mcp",
        ):
            answers[f"GET /.well-known{path}"] = client.get(f"/.well-known{path}")
        for request, r in answers.items():
            body = (
                r.json()
                if r.headers.get("content-type", "").startswith("application/json")
                else None
            )
            assert body != ours, request
        metadata_of_oauth = answers["GET /.well-known/oauth-authorization-server"].json()
        assert metadata_of_oauth["issuer"] == "https://draw.example.com"
        assert answers["GET /api/oauth/connections"].status_code == 401
        own = client.get("/oauth/provider/callback")
    assert (own.status_code, own.json()) == (200, ours)


def test_the_built_in_image_store_keeps_the_files_where_they_were(
    tmp_path: Path, clean_db: str
) -> None:
    """`<data_dir>/images/<imageId>.<extension>`: an upload lands there, and a file there (from an
    earlier version) is served."""
    import hashlib
    import io

    from PIL import Image
    from sqlalchemy.orm import Session as DbSession

    from manypens.core import security
    from manypens.core.db import make_engine
    from manypens.core.models import Account

    engine = make_engine(clean_db)
    with DbSession(engine) as db, db.begin():
        db.add(
            Account(
                email="ada@example.test", name="Ada", password_hash=security.hash_password("x" * 12)
            )
        )
    engine.dispose()
    app = create_app(settings(tmp_path, database_url=clean_db), announce_setup_key=False)
    out = io.BytesIO()
    Image.new("RGB", (6, 6), (10, 200, 30)).save(out, "PNG")
    with TestClient(app) as client:
        token = client.get("/api/session").json()["csrfToken"]
        body = {"email": "ada@example.test", "password": "x" * 12}
        assert client.post("/api/auth/login", json=body, headers={"X-CSRF-Token": token}).is_success
        client.headers["X-CSRF-Token"] = client.get("/api/session").json()["csrfToken"]
        ws = client.post("/api/workspaces", json={"name": "Team"}).json()["id"]
        board = client.post(f"/api/workspaces/{ws}/boards", json={"name": "Plan"}).json()["id"]
        files = {"file": ("a.png", out.getvalue(), "image/png")}
        image_id = client.post(f"/api/boards/{board}/images", files=files).json()["imageId"]
        stored = tmp_path / "data" / "images" / f"{image_id}.png"
        assert hashlib.sha256(stored.read_bytes()).hexdigest() == image_id
        assert sorted(p.name for p in stored.parent.iterdir()) == [stored.name]
        stored.write_bytes(b"as an earlier version left it")
        served = client.get(f"/api/boards/{board}/images/{image_id}")
    assert served.status_code == 200
    assert served.content == b"as an earlier version left it"


def test_the_settings_choose_the_providers_by_name(tmp_path: Path, module: str) -> None:
    found = [
        entry("auth.other", f"{module}:Auth"),
        entry("images.memory", f"{module}:Images"),
        entry("quota.plan", f"{module}:Quotas"),
        entry("events.first", f"{module}:Sink"),
        entry("events.second", f"{module}:Sink"),
    ]
    chosen = providers.select(
        settings(tmp_path, auth="other", images="memory", quota="plan", events=["second", "first"]),
        found,
    )
    assert type(chosen.auth).__name__ == "Auth"
    assert chosen.auth.settings.auth == "other"  # made with the settings
    assert type(chosen.images).__name__ == "Images"
    assert type(chosen.quota).__name__ == "Quotas"
    assert [type(s).__name__ for s in chosen.sinks] == ["Sink", "Sink"]
    # The built-in ones stay the default next to installed ones
    default = providers.select(settings(tmp_path), found)
    assert type(default.auth) is PasswordAuth
    assert default.sinks == ()


def test_the_start_names_the_chosen_providers(
    tmp_path: Path, clean_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The log at the start names every chosen provider, built in or from an extension."""
    chosen = settings(tmp_path, auth="other", images="memory", events=["second", "first"])
    assert providers.describe(chosen) == (
        "auth other (extension), images memory (extension), quota config (built in), "
        "events second (extension), first (extension)"
    )
    with caplog.at_level(logging.INFO, logger="manypens"):
        create_app(settings(tmp_path, database_url=clean_db), announce_setup_key=False)
    assert (
        "Providers: auth password (built in), images files (built in), quota config (built in), "
        "events none"
    ) in [r.getMessage() for r in caplog.records]


def test_only_the_chosen_providers_are_loaded(tmp_path: Path, module: str) -> None:
    found = [
        entry("auth.broken", "no_such_module_anywhere:Auth"),
        entry("images.broken", f"{module}:not_callable"),
        entry("events.broken", f"{module}:failing"),
    ]
    chosen = providers.select(settings(tmp_path), found)
    assert type(chosen.images) is FileImages


def test_the_configuration_names_the_providers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    (data / "manypens.toml").write_text(
        f'secret_key = "{SECRET_KEY}"\nauth = "sso"\nimages = "s3"\nevents = ["audit", "hooks"]\n'
    )
    for name in ("MP_AUTH", "MP_IMAGES", "MP_QUOTA", "MP_EVENTS", "MP_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)
    found = load_settings(data_dir=str(data))
    assert (found.auth, found.images, found.quota, found.events) == (
        "sso",
        "s3",
        "config",
        ["audit", "hooks"],
    )
    monkeypatch.setenv("MP_IMAGES", "disk")
    monkeypatch.setenv("MP_EVENTS", "one, two")
    found = load_settings(data_dir=str(data))
    assert (found.auth, found.images, found.events) == ("sso", "disk", ["one", "two"])
    monkeypatch.setenv("MP_EVENTS", "")
    assert load_settings(data_dir=str(data)).events == []


@pytest.mark.parametrize(
    ("variable", "value", "message"),
    [
        ("MP_AUTH", "Single Sign-On", "auth .*'Single Sign-On' is not the name of a provider"),
        ("MP_QUOTA", "", "quota .*'' is not the name of a provider"),
        ("MP_EVENTS", "audit,audit", "events .*the receiver audit is named twice"),
        ("MP_EVENTS", "audit,Hooks", "events .*'Hooks' is not the name of a receiver"),
    ],
)
def test_a_name_that_cannot_name_a_provider_stops_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str, value: str, message: str
) -> None:
    monkeypatch.setenv(variable, value)
    monkeypatch.setenv("MP_SECRET_KEY", SECRET_KEY)
    with pytest.raises(ConfigError, match=message):
        load_settings(data_dir=str(tmp_path))


CASES = {
    "not installed": (
        {"auth": "sso"},
        [],
        r"The setting auth \(MP_AUTH or in manypens.toml\) names 'sso', which is not installed "
        r"\(installed: password\)",
    ),
    "not installed, others are": (
        {"images": "s3"},
        [("images.disk", "{m}:Images")],
        r"names 's3', which is not installed \(installed: disk, files\)",
    ),
    "not loadable": (
        {"quota": "plan"},
        [("quota.plan", "no_such_module_anywhere:Quotas")],
        r"The extension quota\.plan \(no_such_module_anywhere:Quotas\) cannot be loaded: "
        r"ModuleNotFoundError",
    ),
    "wrong kind": (
        {"auth": "other"},
        [("auth.other", "{m}:Images")],
        r"The extension auth\.other \(.*:Images\) made a Images, not a "
        r"manypens\.extensions\.AuthProvider",
    ),
    "not callable": (
        {"images": "x"},
        [("images.x", "{m}:not_callable")],
        r"is not a class or function that makes a ImageStore",
    ),
    "fails to start": (
        {"events": ["audit"]},
        [("events.audit", "{m}:failing")],
        r"The extension events\.audit \(.*:failing\) did not start: RuntimeError: no connection",
    ),
    "built-in name": (
        {},
        [("auth.password", "{m}:Auth")],
        r"The extension auth\.password \(.*:Auth\) cannot take the name of the built-in auth "
        r"provider password",
    ),
    "twice": (
        {"quota": "plan"},
        [("quota.plan", "{m}:Quotas"), ("quota.plan", "{m}:Sink")],
        r"Two extensions are named quota\.plan",
    ),
}


@pytest.mark.parametrize("case", CASES)
def test_a_provider_that_cannot_be_used_is_refused_with_a_message(
    tmp_path: Path, module: str, case: str
) -> None:
    given, entries, message = CASES[case]
    found = [entry(name, value.format(m=module)) for name, value in entries]
    with pytest.raises(ExtensionError, match=message):
        providers.select(settings(tmp_path, **given), found)


def run(args: list[str], env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args, cwd=cwd, env=env, capture_output=True, text=True, timeout=120, check=False
    )


@pytest.mark.parametrize(
    ("given", "message"),
    [
        ({"MP_AUTH": "sso"}, "names 'sso', which is not installed"),
        ({"MP_IMAGES": "wrong"}, "made a Sink, not a manypens.extensions.ImageStore"),
        (
            {"MP_QUOTA": "badanswer"},
            "The quota policy badanswer (BadAnswer) did not start: on the quota "
            "core.login_failures: QuotaError: The quota policy BadAnswer answered 5 for the quota "
            "core.login_failures, not a Limit",
        ),
        (
            {"MP_QUOTA": "raising"},
            "The quota policy raising (Raising) did not start: on the quota core.login_failures: "
            "RuntimeError: billing backend unreachable",
        ),
    ],
)
def test_serve_and_the_application_stop_with_the_message(
    tmp_path: Path, given: dict[str, str], message: str
) -> None:
    source = {"wrongkind": PROVIDERS}
    site = distribution(
        tmp_path / "site",
        "some-providers",
        {
            "images.wrong": "wrongkind:Sink",
            "quota.badanswer": "wrongkind:BadAnswer",
            "quota.raising": "wrongkind:Raising",
        },
        modules=source,
    )
    env = {
        **cli_environment(tmp_path / "home"),
        "PYTHONPATH": str(site),
        "MP_SECRET_KEY": SECRET_KEY,
        "MP_DATABASE_URL": f"sqlite:///{tmp_path / 'manypens.sqlite3'}",
        **given,
    }
    served = run(
        [str(MANYPENS_COMMAND), "serve", "--port", "1", "--data-dir", str(tmp_path / "data")],
        env,
        tmp_path,
    )
    assert served.returncode == 2, served.stdout + served.stderr
    assert "manypens serve: " in served.stderr
    assert message in served.stderr
    assert "Traceback" not in served.stdout + served.stderr
    # The providers are checked before the database is migrated: it has no tables
    database = tmp_path / "manypens.sqlite3"
    if database.exists():
        with sqlite3.connect(database) as conn:
            assert conn.execute("SELECT name FROM sqlite_master").fetchall() == []
    assert "Database: " not in served.stdout + served.stderr
    started = run([sys.executable, "-c", "import manypens.main"], env, tmp_path)
    assert started.returncode == 2, started.stderr
    assert started.stderr.startswith("ManyPens cannot start. ")
    assert message in started.stderr
    assert "Traceback" not in started.stderr


# --- Unknown kinds -------------------------------------------------------------------------------


def test_an_extension_of_an_unknown_kind_is_left_out_with_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    found = [
        entry("gadget.thing", "no_such_module_anywhere:thing"),
        entry("tool.draw", "manypens.draw.tool:tool"),
        entry("noname", "no_such_module_anywhere:thing"),
    ]
    with caplog.at_level(logging.WARNING, logger="manypens"):
        tools = registry.load(found)
    assert [t.name for t in tools] == ["draw"]
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 2
    assert warnings[0].startswith(
        "The extension gadget.thing (no_such_module_anywhere:thing) is left out: it is of no kind "
        "this version of ManyPens knows (the name of an entry point is <kind>.<name>, with the "
        "kinds auth, events, images, quota, tool)"
    )
    assert warnings[1].startswith("The extension noname (no_such_module_anywhere:thing) is left")


def test_a_package_with_a_newer_kind_does_not_stop_the_commands(tmp_path: Path) -> None:
    site = distribution(
        tmp_path / "site", "newer-package", {"widget.clock": "no_such_module_anywhere:clock"}
    )
    env = {
        **cli_environment(tmp_path / "home"),
        "PYTHONPATH": str(site),
        "MP_SECRET_KEY": SECRET_KEY,
        "MP_DATABASE_URL": f"sqlite:///{tmp_path / 'manypens.sqlite3'}",
    }
    migrated = run(
        [str(MANYPENS_COMMAND), "migrate", "--data-dir", str(tmp_path / "data")], env, tmp_path
    )
    assert migrated.returncode == 0, migrated.stderr
    assert (
        "The extension widget.clock (no_such_module_anywhere:clock) is left out" in migrated.stderr
    )
    assert "Traceback" not in migrated.stderr
    started = run(
        [sys.executable, "-c", "import manypens.main; print(len(manypens.main.app.routes))"],
        env,
        tmp_path,
    )
    assert started.returncode == 0, started.stderr
    assert "widget.clock" in started.stderr


# --- Quotas --------------------------------------------------------------------------------------


class Answers(QuotaPolicy):
    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.asked: list[Quota] = []

    def limit(self, quota: Quota) -> Any:
        self.asked.append(quota)
        return self.answer


@pytest.mark.parametrize(
    "answer",
    [5, Limit(-1), Limit(1.5), Limit(True), Limit(3, b"bytes"), None],  # type: ignore[arg-type]
)
def test_an_answer_of_a_quota_policy_is_checked(answer: Any) -> None:
    with pytest.raises(QuotaError, match=r"answered .* for the quota draw\.image_bytes"):
        Quotas(Answers(answer)).limit("draw.image_bytes", 10)


def test_a_quota_policy_is_asked_with_the_workspace_and_the_account() -> None:
    policy = Answers(Limit(3, "Three at most."))
    workspace, account = uuid.uuid4(), uuid.uuid4()
    found = Quotas(policy).limit("draw.image_bytes", 10, workspace_id=workspace, account_id=account)
    assert found == Limit(3, "Three at most.")
    assert policy.asked == [Quota("draw.image_bytes", 10, str(workspace), str(account))]


def test_the_limits_of_the_platform_come_from_the_quota_policy(tmp_path: Path) -> None:
    given = settings(tmp_path)
    policy = Answers(Limit(4, "Four on this plan."))
    limits = Limits(given, quotas=Quotas(policy))
    assert [q.name for q in policy.asked] == [
        "core.login_failures",
        "core.api_requests",
        "core.guest_api_requests",
        "core.guest_entries",
        "core.mcp_calls",
        "core.invalid_keys",
        "core.reset_requests",
        "core.oauth_registrations",
        "core.oauth_token_requests",
    ]
    assert [q.limit for q in policy.asked] == [
        given.login_max_failures,
        given.api_rate_limit,
        given.guest_api_rate_limit,
        given.guest_entry_limit,
        given.mcp_rate_limit,
        given.invalid_key_max,
        given.reset_request_max,
        given.oauth_register_max,
        given.oauth_token_max,
    ]
    for limiter in (
        limits.login,
        limits.api,
        limits.guest_api,
        limits.guest_entry,
        limits.mcp,
        limits.invalid_key,
        limits.reset,
        limits.oauth_register,
        limits.oauth_token,
    ):
        assert limiter.rule.limit == 4
        assert limiter.rule.message == "Four on this plan."
    built_in = Limits(given, quotas=Quotas(ConfiguredQuotas()))
    assert (built_in.login.rule.limit, built_in.login.rule.message) == (10, None)
    assert built_in.login.rule.window_s == given.login_window_seconds
    with pytest.raises(ConfigError, match=r"gives the quota core\.login_failures the limit 0"):
        Limits(given, quotas=Quotas(Answers(Limit(0))))


def test_the_messages_of_the_platform_stay_without_a_message_of_the_policy() -> None:
    from manypens.core.ratelimit import too_many

    assert too_many(5).detail == {"code": "rate_limited", "retryAfter": 5}
    assert too_many(5, "Wait.").detail == {
        "code": "rate_limited",
        "retryAfter": 5,
        "message": "Wait.",
    }


STRICT = """
from manypens.extensions import Limit, QuotaPolicy


class Strict(QuotaPolicy):
    def __init__(self, settings):
        pass

    def limit(self, quota):
        if quota.name == "core.login_failures":
            return Limit(1, "One wrong password on this plan, then a pause.")
        return Limit(quota.limit)
"""


def test_the_login_throttle_answers_with_the_message_of_the_policy(
    tmp_path: Path, clean_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = f"strict_{uuid.uuid4().hex[:8]}"
    site = distribution(
        tmp_path / "site",
        "strict-quotas",
        {"quota.strict": f"{module}:Strict"},
        modules={module: STRICT},
    )
    monkeypatch.syspath_prepend(str(site))
    app = create_app(
        settings(tmp_path, database_url=clean_db, quota="strict"), announce_setup_key=False
    )
    body = {"email": "nobody@example.test", "password": "x" * 12}
    with TestClient(app) as client:
        token = client.get("/api/session").json()["csrfToken"]
        first = client.post("/api/auth/login", json=body, headers={"X-CSRF-Token": token})
        second = client.post("/api/auth/login", json=body, headers={"X-CSRF-Token": token})
    assert first.status_code == 401
    assert second.status_code == 429
    detail = second.json()["detail"]
    assert detail.pop("retryAfter") >= 1
    assert detail == {
        "code": "rate_limited",
        "message": "One wrong password on this plan, then a pause.",
    }
