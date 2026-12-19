"""Forgot password: a limit per address (the quota core.reset_requests), and an answer that tells
nothing about the account, in its content and in its time.

Every request counts against the limit of its address, whether an account has it, a disabled one,
or none; above the limit every address gets the same 429. The account of an address is found by
exactly that address, so the limit of the address is the one of the account as well. With and
without an SMTP server. Neither the request nor the next one does work that depends on the
account: looking it up, storing the link, and the mail come some seconds later (checked by the
database statements, which are the same for every address; the time of the next request:
test_forgot_password_timing.py)."""

import contextlib
import os
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session as DbSession

from manypens.core import cleanup, passwords, security
from manypens.core.config import Settings
from manypens.core.db import make_engine
from manypens.core.models import Account, PasswordReset
from manypens.core.quotas import ConfiguredQuotas, Limit, Quota, Quotas
from manypens.core.ratelimit import Limits
from manypens.draw import unused
from manypens.main import create_app

PASSWORD = "a-long-password"
ACTIVE = "anna@example.test"
DISABLED = "dora@example.test"
UNKNOWN = "nobody@example.test"
REQUEST = "/api/auth/password-reset/request"


@pytest.fixture(params=["without SMTP", "with SMTP"])
def site(request, clean_db, monkeypatch) -> Iterator[dict[str, Any]]:
    """An application with Anna (active) and Dora (disabled) and a limit of 3 requests per address
    and hour; the mails (or, without SMTP, the lines in the log) of the reset links are
    collected."""
    smtp = request.param == "with SMTP"
    links: list[tuple[str, str]] = []
    if smtp:
        monkeypatch.setattr(
            passwords, "send_mail", lambda settings, to, subject, body: links.append((to, body))
        )
    else:
        monkeypatch.setattr(
            passwords, "log_unsent_mail", lambda to, subject, link: links.append((to, link))
        )
    settings = Settings(
        database_url=clean_db,
        secret_key=os.environ.get("MP_SECRET_KEY", "x" * 32),
        base_url="http://testserver",
        smtp_host="smtp.example.test" if smtp else "",
        reset_request_max=3,
    )
    engine = make_engine(clean_db)
    with DbSession(engine) as db, db.begin():
        for email, disabled in ((ACTIVE, False), (DISABLED, True)):
            db.add(
                Account(
                    email=email,
                    name=email.split("@")[0].title(),
                    password_hash=security.hash_password(PASSWORD),
                    disabled=disabled,
                )
            )
    engine.dispose()
    # Without the removal of ended data and of unused images at the start (manypens.core.cleanup,
    # manypens.draw.unused): their statements would run beside the requests whose statements a
    # test follows.
    monkeypatch.setattr(
        cleanup, "running", lambda sessionmaker, **options: contextlib.nullcontext()
    )
    monkeypatch.setattr(unused, "running", lambda app: contextlib.nullcontext())
    app = create_app(settings, announce_setup_key=False)
    with TestClient(app) as c:
        # The search index checks at the start whether it is up to date, in a thread of its own:
        # done before a test follows the statements of its requests
        assert app.state.search.wait_idle(30)
        h = {"X-CSRF-Token": c.get("/api/session").json()["csrfToken"]}
        yield {"app": app, "client": c, "headers": h, "links": links}


def ask(
    site: dict[str, Any], email: str, *, wait: bool = True
) -> tuple[int, bytes, dict[str, str]]:
    """A request; with `wait` its work for the account (a few seconds later, WORK_DELAY_S) is done
    now."""
    r = site["client"].post(REQUEST, json={"email": email}, headers=site["headers"])
    if wait:
        passwords._later.run_pending()
    headers = {k: v for k, v in r.headers.items() if k != "date"}
    return r.status_code, r.content, headers


def stored_links(app: Any) -> int:
    with app.state.sessionmaker() as db:
        return len(db.scalars(select(PasswordReset.id)).all())


def test_each_address_has_its_limit_and_the_same_answer_with_or_without_an_account(site):
    """Three requests per address: 200, and a link for the active account only. The fourth: the
    same 429 with the same headers for the active, the disabled, and the unknown address."""
    answers = {}
    for email in (ACTIVE, DISABLED, UNKNOWN):
        for _ in range(3):
            assert ask(site, email)[:2] == (200, b'{"ok":true}')
        answers[email] = ask(site, email)
    assert answers[ACTIVE] == answers[DISABLED] == answers[UNKNOWN]
    status, body, headers = answers[ACTIVE]
    assert status == 429
    assert headers["retry-after"] == "3600"
    assert body == b'{"detail":{"code":"rate_limited","retryAfter":3600}}'
    # Three links for Anna, the last one valid; none for the others, none for the fourth request
    assert [to for to, _ in site["links"]] == [ACTIVE] * 3
    assert stored_links(site["app"]) == 1
    # Another spelling of the address counts against the same limit, another address has its own
    assert ask(site, " Anna@Example.TEST ")[0] == 429
    assert ask(site, "other@example.test")[:2] == (200, b'{"ok":true}')


def test_the_limit_ends_with_its_window(site):
    """After the window the address may ask again, and Anna gets a link again."""
    now = [1000.0]
    site["app"].state.limits.reset.clock = lambda: now[0]
    for email in (ACTIVE, UNKNOWN):
        for _ in range(3):
            assert ask(site, email)[0] == 200
        assert ask(site, email)[0] == 429
    now[0] += 3599
    assert ask(site, ACTIVE)[0] == ask(site, UNKNOWN)[0] == 429
    now[0] += 1.5
    assert ask(site, ACTIVE)[:2] == ask(site, UNKNOWN)[:2] == (200, b'{"ok":true}')
    assert [to for to, _ in site["links"]] == [ACTIVE] * 4


def test_the_limit_and_its_message_come_from_the_quota_policy(site):
    class TwoAtMost(ConfiguredQuotas):
        def limit(self, quota: Quota) -> Limit:
            if quota.name == "core.reset_requests":
                assert quota.limit == 3  # the setting is the built-in value
                return Limit(2, "Two links an hour.")
            return super().limit(quota)

    app = site["app"]
    app.state.limits = Limits(app.state.settings, quotas=Quotas(TwoAtMost()))
    for email in (ACTIVE, UNKNOWN):
        assert [ask(site, email)[0] for _ in range(2)] == [200, 200]
        status, body, _ = ask(site, email)
        assert status == 429
        assert b'"message":"Two links an hour."' in body


def test_neither_the_request_nor_the_next_one_does_work_for_the_account(site, monkeypatch):
    """Every address causes the same database statements (none) up to its response and during the
    next request; the account is looked up, and the link stored, later, at a random time from
    WORK_DELAY_S (1 to 5 s) after the request."""
    app = site["app"]
    engine = app.state.engine
    trace: list[str] = []
    delays: list[tuple[float, float]] = []

    def statement(conn, cursor, text, parameters, context, executemany) -> None:
        trace.append(" ".join(text.split()).split(" WHERE ")[0])

    class Drawn:
        def uniform(self, low: float, high: float) -> float:
            delays.append((low, high))
            return 3600.0  # not before the test does it

    monkeypatch.setattr(passwords, "_RANDOM", Drawn())
    event.listen(engine, "before_cursor_execute", statement)
    seen = {}
    try:
        for email in (ACTIVE, DISABLED, UNKNOWN, f"{uuid.uuid4().hex}@example.test"):
            trace.clear()
            assert ask(site, email, wait=False)[0] == 200
            assert ask(site, f"{uuid.uuid4().hex}@example.test", wait=False)[0] == 200  # the next
            seen[email] = tuple(trace)
        assert len(set(seen.values())) == 1, seen
        assert not any("accounts" in s or "password_resets" in s for s in seen[ACTIVE]), seen
        assert delays == [(1.0, 5.0)] * 8
        trace.clear()
        passwords._later.run_pending()  # the work of the eight requests
    finally:
        event.remove(engine, "before_cursor_execute", statement)
    assert sum("FROM accounts" in s for s in trace) == 8
    assert sum(s.startswith("INSERT INTO password_resets") for s in trace) == 1
    assert [to for to, _ in site["links"]] == [ACTIVE]
