"""Sessions, CSRF protection, setup of the first admin account, logout, and the settings of the
signed-in account. How people sign in is up to the authentication of the application
(manypens.core.signin)."""

import logging
import re
import uuid
from collections.abc import Iterable, Iterator
from datetime import timedelta
from typing import Annotated

from anyio import from_thread
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.orm import sessionmaker
from starlette.requests import HTTPConnection

from . import security
from .mail import smtp_configured
from .models import Account, DemoWorkspace, Membership, Session, SetupState, utcnow
from .texts import DEFAULT_LANGUAGE, Language

log = logging.getLogger("manypens")

CSRF_HEADER = "X-CSRF-Token"
# The name of the built-in authentication (manypens.core.signin.PasswordAuth), the default of the
# setting auth.
BUILT_IN_SIGN_IN = "password"
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]+$")

router = APIRouter(prefix="/api")
# The routes after those of the authentication (manypens.core.signin), which come between the two.
account_router = APIRouter(prefix="/api")


def error(status: int, code: str) -> HTTPException:
    """Error with a machine-readable code: {"detail": {"code": "..."}}."""
    return HTTPException(status_code=status, detail={"code": code})


# --- Database and cookies -------------------------------------------------------------------------


def get_db(request: Request) -> Iterator[DbSession]:
    factory: sessionmaker[DbSession] = request.app.state.sessionmaker
    with factory() as db:
        yield db


Db = Annotated[DbSession, Depends(get_db)]


def secure_cookies(conn: HTTPConnection) -> bool:
    """Whether the cookies of this request (or realtime connection) are secure: under an https base
    URL, or when it came over https through a trusted reverse proxy (X-Forwarded-Proto,
    manypens.core.proxy). Every place that sets or reads a cookie asks this, so that name and flag
    match: a cookie set over https is read under the same name."""
    return conn.app.state.settings.base_url.startswith("https://") or conn.scope.get("scheme") in (
        "https",
        "wss",
    )


def session_cookie_name(conn: HTTPConnection) -> str:
    # The __Host- prefix requires Secure; local development over http uses the name without the
    # prefix.
    return "__Host-mp_session" if secure_cookies(conn) else "mp_session"


def csrf_cookie_name(conn: HTTPConnection) -> str:
    return "__Host-mp_csrf" if secure_cookies(conn) else "mp_csrf"


def set_cookie(
    request: Request, response: Response, name: str, value: str, max_age: int | None
) -> None:
    """Set a cookie of the application: for the whole site, not readable by scripts, Secure where
    the request allows it (secure_cookies), and sent along on top-level navigation from other sites
    (SameSite=Lax)."""
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        path="/",
        httponly=True,
        secure=secure_cookies(request),
        samesite="lax",
    )


def delete_cookie(request: Request, response: Response, name: str) -> None:
    """Delete a cookie with the attributes it was set with: a browser ignores the deletion of a
    __Host- cookie without Secure."""
    response.delete_cookie(
        name, path="/", httponly=True, secure=secure_cookies(request), samesite="lax"
    )


def current_session(request: Request, db: Db) -> Session | None:
    return session_for_token(db, request.cookies.get(session_cookie_name(request)))


def session_for_token(db: DbSession, token: str | None) -> Session | None:
    """Valid session for the cookie value. A disabled account loses all its sessions here."""
    if not token:
        return None
    sess = db.get(Session, security.sha256_hex(token))
    if sess is None or sess.expires_at <= utcnow():
        return None
    account = db.get(Account, sess.account_id)
    if account is None or account.disabled:
        db.execute(delete(Session).where(Session.account_id == sess.account_id))
        db.commit()
        return None
    return sess


CurrentSession = Annotated[Session | None, Depends(current_session)]


def forget_session(conn: HTTPConnection, token: str | None) -> None:
    """The session of the cookie ended: the API limit forgets which account it belonged to."""
    accounts = getattr(conn.app.state, "session_accounts", None)
    if accounts is not None:
        accounts.forget(token)


def forget_sessions_of(conn: HTTPConnection, account_id: object) -> None:
    """Every session of the account ended: the API limit forgets all of them."""
    accounts = getattr(conn.app.state, "session_accounts", None)
    if accounts is not None:
        accounts.forget_account(account_id)


def require_csrf(request: Request, sess: CurrentSession) -> None:
    """Every state-changing request carries the CSRF token in a header. With a session it must match
    the token of the session, without a session the CSRF cookie (double submit).

    A session that ended on the server (expired, signed out elsewhere, deleted with its account)
    leaves the browser with its session cookie and without a CSRF cookie, which a sign-in deletes
    (start_session). Such a request gets 401 not_authenticated, as it would without the check, so
    that the web interface leads to the sign-in instead of reporting a refused token. Nothing is let
    through that was refused before: the request is refused all the same, a valid session is checked
    as before, and with a CSRF cookie (the sign-in page has fetched GET /api/session) the double
    submit applies, so signing in again works with the old session cookie still in the browser. Like
    the other answers 401, it leaves the cookie as it is; the next sign-in replaces it."""
    if (
        sess is None
        and request.cookies.get(session_cookie_name(request))
        and not request.cookies.get(csrf_cookie_name(request))
    ):
        raise error(401, "not_authenticated")
    sent = request.headers.get(CSRF_HEADER, "")
    expected = sess.csrf_token if sess else request.cookies.get(csrf_cookie_name(request), "")
    if not sent or not expected or not security.constant_time_equal(sent, expected):
        raise error(403, "csrf_invalid")


def require_account(db: Db, sess: CurrentSession) -> Account:
    """The signed-in account. An account deleted or disabled after its session was looked up counts
    as signed out (as session_for_token decides on the next request)."""
    if sess is None:
        raise error(401, "not_authenticated")
    account = db.get(Account, sess.account_id)
    if account is None or account.disabled:
        raise error(401, "not_authenticated")
    return account


def sign_in_name(conn: HTTPConnection) -> str:
    """The name of the authentication of the application: the setting auth, which chose it. The web
    client learns it from GET /api/session, and the server decides by it whether a password signs in
    (password_sign_in), so that both always agree. The name an extension gives itself
    (AuthProvider.name) is not used for this: it may be empty or differ from the name it was
    installed and chosen under."""
    return conn.app.state.settings.auth


def password_sign_in(conn: HTTPConnection) -> bool:
    """Whether people sign in with a password here: the setting auth chooses the built-in
    authentication. An extension cannot take its name (manypens.core.providers)."""
    return sign_in_name(conn) == BUILT_IN_SIGN_IN


def require_password_sign_in(request: Request) -> None:
    """For the endpoints that set or check a password: with another authentication than the password
    they answer 409 password_sign_in_disabled, before anything else, without work and without a side
    effect (no link, no mail, no counter, no session ended). A password set there could never sign
    in."""
    if not password_sign_in(request):
        raise error(409, "password_sign_in_disabled")


def require_person(account: Annotated[Account, Depends(require_account)]) -> Account:
    """The signed-in account, if it is a person: a guest of the demo workspace
    (manypens.core.demo) gets 403 guest_not_allowed, for what is not part of the demo (a workspace
    of its own, the settings of an account, connecting an OAuth client)."""
    if account.guest:
        raise error(403, "guest_not_allowed")
    return account


def require_admin(account: Annotated[Account, Depends(require_account)]) -> Account:
    if not account.is_admin:
        raise error(403, "forbidden")
    return account


def session_lifetime(conn: HTTPConnection) -> timedelta:
    """How long a new session lasts (the setting session_lifetime_days)."""
    return timedelta(days=conn.app.state.settings.session_lifetime_days)


def start_session(
    request: Request,
    response: Response,
    db: DbSession,
    account: Account,
    lifetime: timedelta | None = None,
) -> Session:
    """A new session of the account with its cookie; `lifetime` instead of the setting
    session_lifetime_days (a guest, manypens.core.demo)."""
    token = security.new_token()
    lifetime = lifetime or session_lifetime(request)
    sess = Session(
        token_hash=security.sha256_hex(token),
        account_id=account.id,
        csrf_token=security.new_token(),
        expires_at=utcnow() + lifetime,
    )
    db.add(sess)
    set_cookie(
        request, response, session_cookie_name(request), token, int(lifetime.total_seconds())
    )
    delete_cookie(request, response, csrf_cookie_name(request))
    return sess


# --- Setup key ------------------------------------------------------------------------------------


def setup_required(db: DbSession) -> bool:
    state = db.get(SetupState, 1)
    return (state is None or state.used_at is None) and not db.scalar(
        select(func.count()).select_from(Account)
    )


def ensure_setup_key(engine: Engine) -> str | None:
    """On startup: as long as no account exists, create a new setup key, store only its hash, and
    print the key once. Every start replaces the previous key if it has not been used yet."""
    with DbSession(engine) as db, db.begin():
        state = db.scalar(select(SetupState).where(SetupState.id == 1).with_for_update())
        if state is None:
            state = SetupState(id=1)
            db.add(state)
        if state.used_at is not None or db.scalar(select(func.count()).select_from(Account)):
            return None
        key = security.new_setup_key()
        state.key_hash = security.setup_key_hash(key)
    print(f"Setup key (one-time, for the first admin account): {key}", flush=True)
    log.info("Setup key created, setup at /setup")
    return key


def account_names(db: DbSession, ids: Iterable[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    """The names of the accounts with these IDs (None skipped), with one query; an account that is
    gone is missing. For lists whose rows name the account that created them."""
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    return dict(db.execute(select(Account.id, Account.name).where(Account.id.in_(wanted))).all())


# --- Endpoints ------------------------------------------------------------------------------------


def account_json(account: Account) -> dict:
    return {
        "id": str(account.id),
        "email": account.email,
        "name": account.name,
        "language": account.language,
        "isAdmin": account.is_admin,
        "isGuest": account.guest,
    }


@router.get("/session")
def get_session(request: Request, response: Response, db: Db, sess: CurrentSession) -> dict:
    """State for the web client: whether setup is required, the signed-in account, the CSRF token,
    the name of the authentication of the application (`signIn`, the setting auth: "password" for
    the built-in one; with another one the sign-in page shows a message instead of the password
    form), and whether visitors can enter a demo workspace (`demo`, manypens.core.demo). An account
    deleted or disabled after its session was looked up counts as signed out."""
    sign_in = sign_in_name(request)
    demo = db.get(DemoWorkspace, 1) is not None
    account = db.get(Account, sess.account_id) if sess is not None else None
    if sess is not None and account is not None and not account.disabled:
        return {
            "setupRequired": False,
            "account": account_json(account),
            "csrfToken": sess.csrf_token,
            "signIn": sign_in,
            "demo": demo,
        }
    csrf = request.cookies.get(csrf_cookie_name(request)) or security.new_token()
    set_cookie(request, response, csrf_cookie_name(request), csrf, None)
    return {
        "setupRequired": setup_required(db),
        "account": None,
        "csrfToken": csrf,
        "signIn": sign_in,
        "demo": demo,
    }


class SetupIn(BaseModel):
    setupKey: security.Token
    email: security.Email
    name: security.Name
    # Required with the built-in authentication; with another one there is none (refused if given).
    # Missing, null, and empty are the same: no password (manypens.core.auth.new_password).
    password: security.Password | None = None
    language: Language = DEFAULT_LANGUAGE  # the web client sends its interface language


def check_email(email: str) -> None:
    """For an address that is already stripped and lower case. The length is checked again here,
    although the input is at most 254 characters long: lower case can make it longer (`İ` becomes
    two characters), and the column holds
    254. EMAIL_RE leaves out white space only; an address with another control character (NUL, DEL,
         ...) is invalid
    as well."""
    if not EMAIL_RE.match(email) or len(email) > 254 or security.has_control_characters(email):
        raise error(422, "email_invalid")


def check_account_fields(email: str, name: str, password: str | None) -> None:
    """The fields of a new account; `password` None for an account without a password (another
    authentication)."""
    check_email(email)
    if not name.strip() or len(name) > 100:
        raise error(422, "name_invalid")
    if security.has_name_control_characters(name.strip()):  # as the names of workspaces and boards
        raise error(422, "name_control_characters")
    if password is None:
        return
    if len(password) < security.PASSWORD_MIN_LENGTH:
        raise error(422, "password_too_short")
    if len(password) > security.PASSWORD_MAX_LENGTH:
        raise error(422, "password_too_long")


def new_password(request: Request, password: str | None) -> str | None:
    """The password of a new account (setup, registration): with the built-in authentication the one
    given (checked with the other fields, missing counts as empty); with another one none, and a
    password given is refused with 409 password_sign_in_disabled. The account then has no password
    hash (None, NULL in the database): no password signs it in, also not after a switch back to the
    built-in authentication, until a password is set through a reset link."""
    if password_sign_in(request):
        return password or ""
    if password:
        raise error(409, "password_sign_in_disabled")
    return None


def password_hash_of(password: str | None) -> str | None:
    """The hash of a new password; None, no hash, for an account without one. Slow (Argon2id): never
    inside a writing transaction."""
    return None if password is None else security.hash_password(password)


def _check_setup(db: DbSession, key: str, *, lock: bool = False) -> SetupState:
    """The setup row if the setup is open and `key` is its key; with `lock` the row stays locked
    until the commit."""
    query = select(SetupState).where(SetupState.id == 1)
    state = db.scalar(query.with_for_update() if lock else query)
    if (
        state is None
        or state.used_at is not None
        or db.scalar(select(func.count()).select_from(Account))
    ):
        raise error(409, "setup_closed")
    if not state.key_hash or not security.constant_time_equal(
        state.key_hash, security.setup_key_hash(key)
    ):
        raise error(403, "setup_key_invalid")
    return state


@router.post("/setup", dependencies=[Depends(require_csrf)])
def setup(body: SetupIn, request: Request, response: Response, db: Db) -> dict:
    """Create the first admin account with the setup key. The key is invalid afterward. With another
    authentication than the password the account has no password (new_password): the authentication
    signs it in.

    The password is hashed before the setup row is locked, so that no writing transaction waits for
    the hash. Under the lock the setup and the key are checked again; the row stays locked until the
    commit, so two concurrent setups are impossible."""
    password = new_password(request, body.password)
    _check_setup(db, body.setupKey)
    email = body.email.strip().lower()
    check_account_fields(email, body.name, password)
    db.rollback()  # no transaction and no connection while hashing
    password_hash = password_hash_of(password)
    state = _check_setup(db, body.setupKey, lock=True)
    account = Account(
        email=email,
        name=body.name.strip(),
        password_hash=password_hash,
        is_admin=True,
        language=body.language,
    )
    db.add(account)
    state.used_at = utcnow()
    state.key_hash = None
    db.flush()
    sess = start_session(request, response, db, account)
    db.commit()
    log.info("First admin account created")
    return {"setupRequired": False, "account": account_json(account), "csrfToken": sess.csrf_token}


@account_router.post("/auth/logout", dependencies=[Depends(require_csrf)])
def logout(request: Request, response: Response, db: Db, sess: CurrentSession) -> dict:
    """End the session of this browser. Its realtime connections end with it (a tab left open on
    another device writes no more); those of the other sessions of the account stay."""
    if sess is not None:
        account_id, session_hash = sess.account_id, sess.token_hash
        account = db.get(Account, account_id)
        db.delete(sess)
        if account is not None and account.guest:
            # A guest who leaves does not come back to this account: it goes with its session
            # (its other sessions, in other browsers, keep it until they end)
            db.flush()
            if not db.scalar(select(Session.token_hash).where(Session.account_id == account.id)):
                db.execute(delete(Membership).where(Membership.account_id == account.id))
                db.delete(account)
        db.commit()
        tools = getattr(request.app.state, "registry", None)
        if tools is not None:
            # A plain route runs in a worker thread; the connections are closed in the event loop.
            # The session is gone already: a tool that fails here does not fail the sign-out.
            try:
                from_thread.run(tools.end_session, account_id, session_hash)
            except Exception:
                log.exception("Closing the realtime connections of a session failed")
    # The API limit no longer counts requests with this cookie for the account
    # (manypens.core.ratelimit)
    forget_session(request, request.cookies.get(session_cookie_name(request)))
    delete_cookie(request, response, session_cookie_name(request))
    return {"ok": True}


class AccountPatch(BaseModel):
    language: Language


@account_router.patch("/account", dependencies=[Depends(require_csrf)])
def update_account(
    body: AccountPatch, db: Db, account: Annotated[Account, Depends(require_person)]
) -> dict:
    """Change the settings of the signed-in account: the language of the web client and of the
    mails."""
    account.language = body.language
    db.commit()
    return account_json(account)


@account_router.get("/admin/status")
def admin_status(request: Request, account: Annotated[Account, Depends(require_admin)]) -> dict:
    """For the administration area: the signed-in administrator, and whether mail is sent (an SMTP
    server is configured; no setting itself leaves the server)."""
    return {
        "admin": account_json(account),
        "mailConfigured": smtp_configured(request.app.state.settings),
    }


def install(app: FastAPI, engine: Engine) -> None:
    """The sessions of the application, and the routes of the session, the setup, the authentication
    of the application (app.state.auth, manypens.core.signin), and the account."""
    app.state.sessionmaker = sessionmaker(engine, expire_on_commit=False)
    app.include_router(router)
    for authentication in app.state.auth.routers():
        app.include_router(authentication)
    app.include_router(account_router)
