"""How people sign in: the authentication of the application (app.state.auth).

The built-in authentication (`password`) checks an email address and a password (POST
/api/auth/login). Another one comes from an entry point `auth.<name>` and is chosen with the setting
`auth` (manypens.core.providers). It brings routes of its own; for single sign-on for example one
that sends people to the identity provider and one that takes its answer. It finds the account of
the person (or creates one, `Account` in manypens.core.models) and signs it in with `sign_in`, which
starts a session as the password login does. Only the routes of the chosen authentication are there:
with another one, POST /api/auth/login is not.

The setup of the first admin account and invitations stay with the platform whatever the
authentication. With another one than the password, the platform keeps no passwords: the setup and
an invitation create the account without one, and the endpoints that set or check a password
answer 409 password_sign_in_disabled (manypens.core.auth.require_password_sign_in).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel
from sqlalchemy import select

from . import events, ratelimit, security
from .auth import BUILT_IN_SIGN_IN, Db, account_json, error, require_csrf, start_session
from .models import ACTOR_ACCOUNT, Account

if TYPE_CHECKING:
    from sqlalchemy.orm import Session as DbSession

    from .config import Settings


class AuthProvider(ABC):
    """An authentication: its name (for its own use, for example as the `method` it passes to
    sign_in; the application goes by the setting auth, which chose it) and its routes, which are
    added after those of OAuth (manypens.core.oauth), the session, and the setup (prefix them with
    /api/auth/<name>, for example). Routes under /oauth are allowed, but where OAuth defines the
    same method and path, OAuth answers."""

    name: str = ""

    @abstractmethod
    def routers(self) -> Sequence[APIRouter]: ...


def sign_in(
    request: Request, response: Response, db: DbSession, account: Account, method: str
) -> dict:
    """Sign `account` in: a new session (its cookie goes into `response`, which may also be a
    redirect), committed, and the event core.account.signed_in with `method`. Returns what the web
    client gets after a sign-in (the account and the CSRF token of the session). A disabled account
    gets 403 account_disabled (the password login turns it away before, as a wrong password)."""
    # A guest of the demo workspace has no sign-in of its own (manypens.core.demo)
    if account.disabled or account.guest:
        raise error(403, "account_disabled")
    sess = start_session(request, response, db, account)
    db.commit()
    request.app.state.events.emitter("core").emit(
        events.SIGNED_IN, actor=events.actor(ACTOR_ACCOUNT, account.id, account.name), method=method
    )
    return {"setupRequired": False, "account": account_json(account), "csrfToken": sess.csrf_token}


class LoginIn(BaseModel):
    email: security.Email
    password: security.Password


router = APIRouter(prefix="/api")


@router.post("/auth/login", dependencies=[Depends(require_csrf)])
def login(body: LoginIn, request: Request, response: Response, db: Db) -> dict:
    """Log in. After MP_LOGIN_MAX_FAILURES failed attempts per account (email) and client address
    within the time window, every further attempt is rejected with 429, even with the correct
    password, until the window is over. The client address counts as for the limit per client
    address (manypens.core.ratelimit.client_key): an IPv4 address as it is, an IPv6 address by its
    /64 network, since one connection can use any address within its /64.

    A disabled account fails like a wrong password, even with the correct one: the same answer
    (401 invalid_credentials), the attempt counts and the counter is not reset, and the password is
    checked all the same. Whoever knows an address and a password learns neither whether the
    password is correct nor that the account is disabled.

    Before all that: at most MP_SIGNIN_IP_RATE_LIMIT attempts per client address in the
    window, whatever the email address (manypens.core.ratelimit.per_client).

    An address with a control character (NUL, ...) belongs to no account (manypens.core.auth.
    check_email): it fails like an unknown address, without a query (PostgreSQL cannot compare
    a text with NUL)."""
    ratelimit.per_client(request, "signin")
    email = body.email.strip().lower()
    limiter = request.app.state.limits.login
    # The key is a hash, so every entry in the rate limiter stays small however long the input is.
    key = security.sha256_hex(f"{email}|{ratelimit.client_key(ratelimit.client_ip(request.scope))}")
    # The attempt counts immediately and atomically, before the slow password check; otherwise
    # attempts sent at the same time would all get past the limit. A successful login resets the
    # counter.
    if retry := limiter.hit(key):
        raise ratelimit.too_many(retry, limiter.rule.message)
    account = (
        None
        if security.has_control_characters(email)
        else db.scalar(select(Account).where(Account.email == email))
    )
    correct = security.verify_password(account.password_hash if account else None, body.password)
    if not correct or account is None or account.disabled:
        raise error(401, "invalid_credentials")
    limiter.reset(key)
    return sign_in(request, response, db, account, PasswordAuth.name)


class PasswordAuth(AuthProvider):
    """The built-in authentication: email address and password."""

    name = BUILT_IN_SIGN_IN

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings

    def routers(self) -> Sequence[APIRouter]:
        return (router,)
