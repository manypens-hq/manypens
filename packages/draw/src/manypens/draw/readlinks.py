"""Read links: read-only, live access without an account; several per board, each one revocable on
its own.

- Only owners create, list, and revoke links (Action.DELETE_CONTENT).
- The token is only in the link (in the fragment `/draw/r#<token>`, so it does not end up in server
  logs); stored are its SHA-256 and the first six characters for recognizing it.
- Opening: `POST /api/read-links/open` checks the token and puts it into one HttpOnly cookie that
  holds the tokens of the links a browser opened last (at most COOKIE_LINKS, one per board, the
  newest first), so that the cookie header stays small however many links a guest opens. With it
  guests read the realtime channel, the images, and the export of the board (view, follow live,
  export).
- Revocation: the link is invalid at once; the server closes existing connections through it with
  CLOSE_LINK_REVOKED.
- Expiry (optional, chosen when the link is created): from `expires_at` on the link is invalid as if
  it had been revoked then; connections through it close at that moment with CLOSE_LINK_REVOKED
  (manypens.draw.realtime), and its cookie no longer gives access.
- Agents (MCP, manypens.draw.mcp_readlinks) create, list, and revoke links only where an owner
  allowed it in the workspace (WorkspaceSettings.agents_read_links, off by default; GET and PUT
  /api/workspaces/{id}/read-link-settings), and then with the editor role.
- Password (optional, chosen when the link is created): stored as an Argon2id hash like the password
  of an account; opening asks for it before the cookie is set, and the cookie then holds the token
  with a proof of the server (password_proof) that the password was given: the token alone gives no
  access, however it got into the cookie. Attempts with a password count as
  sign-ins do (per link and client address, and per client address), and a wrong password gets the
  same answer as a link that does not exist.
"""

import base64
import hashlib
import hmac
import re
import secrets
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DbSession
from starlette.concurrency import run_in_threadpool

from manypens.core import ratelimit, security
from manypens.core.auth import (
    Db,
    account_names,
    delete_cookie,
    error,
    require_account,
    require_csrf,
    secure_cookies,
    set_cookie,
)
from manypens.core.guests import GUEST_COOKIE_RE, guest_cookie_name, guest_id
from manypens.core.models import Account, utcnow
from manypens.core.permissions import Action, Forbidden, NotFound, check_workspace

from .boards import check_board
from .models import Board, ReadLink, WorkspaceSettings

router = APIRouter(prefix="/api")
Me = Annotated[Account, Depends(require_account)]
PREFIX_LEN = 6
# Links one browser keeps open at a time: the cookie stays below 1.5 KB (tokens of 43 characters,
# with a proof of 22 more for a link with a password). Opening one more drops the one opened longest
# ago; a view of it loses access when its connection is opened again.
COOKIE_LINKS = 20
TOKEN_RE = re.compile(
    r"[A-Za-z0-9_-]{1,200}"
)  # security.new_token; "." separates the entries in the cookie
SEPARATOR = "."
# An entry of the cookie: the token, and for a link with a password "~" and the proof that the
# password was given (password_proof); the token alone opens no such link.
ENTRY_RE = re.compile(r"([A-Za-z0-9_-]{1,200})(?:~([A-Za-z0-9_-]{22}))?")
PROOF_MARK = "~"
# How far ahead an expiry time may lie: a year, and a day more for a date chosen as the last day
# (it ends at the end of that day in the time zone of the browser).
EXPIRY_MAX = timedelta(days=366)


def cookie_name(secure: bool) -> str:
    return f"{'__Host-' if secure else ''}mp_read"


def former_cookie_name(secure: bool, board_id: uuid.UUID) -> str:
    """Name of the cookie per board that earlier versions set; read so that a view opened before an
    update keeps its access, and deleted when a link is opened."""
    return f"{'__Host-' if secure else ''}mp_read_{board_id.hex}"


FORMER_COOKIE_RE = re.compile(r"(?:__Host-)?mp_read_[0-9a-f]{32}")


def cookie_tokens(cookies, secure: bool) -> list[str]:
    """The entries in the cookie (a token, or a token with its proof), newest first; anything that
    cannot be an entry is skipped."""
    raw = cookies.get(cookie_name(secure)) or ""
    tokens = [t for t in raw.split(SEPARATOR) if ENTRY_RE.fullmatch(t)]
    return list(dict.fromkeys(tokens))[:COOKIE_LINKS]


def password_proof(secret_key: str, link: ReadLink) -> str:
    """What the cookie holds besides the token of a link with a password once the password was
    given: an HMAC of the server over the link and the hash of its password. Only the server makes
    it, so a browser that has the link but not the password cannot."""
    message = f"read-link-password|{link.token_hash}|{link.password_hash}".encode()
    digest = hmac.new(secret_key.encode(), message, hashlib.sha256).digest()[:16]
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def cookie_entry(secret_key: str, token: str, link: ReadLink) -> str:
    """The entry of an opened link in the cookie: its token, with the proof for a link with a
    password."""
    if link.password_hash is None:
        return token
    return f"{token}{PROOF_MARK}{password_proof(secret_key, link)}"


def has_cookie(cookies, secure: bool) -> bool:
    """Whether the request carries read links: the cookie with the tokens or a former cookie of one
    board."""
    return bool(cookie_tokens(cookies, secure)) or any(
        FORMER_COOKIE_RE.fullmatch(name) for name in cookies
    )


def active() -> ColumnElement[bool]:
    """The condition of a valid link in a query: not revoked and not expired."""
    return ReadLink.revoked_at.is_(None) & or_(
        ReadLink.expires_at.is_(None), ReadLink.expires_at > utcnow()
    )


def is_active(link: ReadLink) -> bool:
    """Whether the link is valid now: not revoked and not expired."""
    return link.revoked_at is None and (link.expires_at is None or link.expires_at > utcnow())


def _valid_links(db: DbSession, entries: list[str], secret_key: str) -> dict[str, ReadLink]:
    """The valid links among the entries of a cookie, by entry, with one query. A link with a
    password counts only with the proof that its password was given."""
    by_hash: dict[str, tuple[str, str | None]] = {}
    for entry in entries:
        found = ENTRY_RE.fullmatch(entry)
        if found:
            by_hash.setdefault(security.sha256_hex(found[1]), (entry, found[2]))
    if not by_hash:
        return {}
    valid = {}
    for link in db.scalars(select(ReadLink).where(ReadLink.token_hash.in_(by_hash), active())):
        entry, proof = by_hash[link.token_hash]
        if link.password_hash is not None and not (
            proof is not None and hmac.compare_digest(proof, password_proof(secret_key, link))
        ):
            continue
        valid[entry] = link
    return valid


def valid_link(
    db: DbSession, token: str | None, board_id: uuid.UUID | None = None
) -> ReadLink | None:
    """Valid (neither revoked nor expired) read link for the token, optionally only for this
    board."""
    if not token or len(token) > 200:
        return None
    link = db.scalar(select(ReadLink).where(ReadLink.token_hash == security.sha256_hex(token)))
    if link is None or not is_active(link) or (board_id is not None and link.board_id != board_id):
        return None
    return link


def link_from_cookie(
    db: DbSession, cookies, secure: bool, board_id: uuid.UUID, secret_key: str
) -> ReadLink | None:
    """The valid link for this board among the entries in the cookie (or in the cookie per board of
    earlier versions, which never holds a link with a password), None without one."""
    for link in _valid_links(db, cookie_tokens(cookies, secure), secret_key).values():
        if link.board_id == board_id:
            return link
    former = valid_link(db, cookies.get(former_cookie_name(secure, board_id)), board_id)
    return former if former is not None and former.password_hash is None else None


def board_for_viewing(request: Request, db: DbSession, sess, board_id: uuid.UUID) -> Board:
    """Board for viewing (images, export): as a member with a session or as a guest with a valid
    read link cookie. Otherwise 401 (neither signed in nor a link) or 404 (account without a
    membership and without a link)."""
    if sess is not None:
        try:
            board, _ = check_board(db, sess.account_id, board_id, Action.VIEW)
            return board
        except (NotFound, Forbidden):
            pass
    secret_key = request.app.state.settings.secret_key
    if link_from_cookie(db, request.cookies, secure_cookies(request), board_id, secret_key):
        board = db.get(Board, board_id)
        if board is not None:
            return board
    if sess is None:
        raise error(401, "not_authenticated")
    raise error(404, "not_found")


def _owner(db: DbSession, me: Account, board_id: uuid.UUID) -> Board:
    try:
        board, _ = check_board(db, me.id, board_id, Action.DELETE_CONTENT)
        return board
    except NotFound:
        raise error(404, "not_found") from None
    except Forbidden:
        raise error(403, "forbidden") from None


def link_json(link: ReadLink, db: DbSession) -> dict:
    return links_json(db, [link])[0]


def links_json(db: DbSession, links: Sequence[ReadLink]) -> list[dict]:
    """The links as link_json gives them; the names of their creators come with one query, however
    many links there are."""
    creators = account_names(db, (link.created_by for link in links))
    return [
        {
            "id": str(link.id),
            "prefix": link.prefix,
            "createdAt": link.created_at.isoformat(),
            "createdBy": (creators.get(link.created_by) if link.created_by else None)
            or link.created_via,
            "overMcp": link.created_via is not None,
            "expiresAt": link.expires_at.isoformat() if link.expires_at else None,
            "password": link.password_hash is not None,
        }
        for link in links
    ]


def active_links(db: DbSession, board_id: uuid.UUID) -> Sequence[ReadLink]:
    """The valid links of the board, oldest first."""
    return db.scalars(
        select(ReadLink)
        .where(ReadLink.board_id == board_id, active())
        .order_by(ReadLink.created_at)
    ).all()


def check_expiry(expires_at: datetime | None) -> None:
    """An expiry time has to lie in the future and at most EXPIRY_MAX ahead: 422 otherwise."""
    if expires_at is None:
        return
    now = utcnow()
    if expires_at <= now or expires_at > now + EXPIRY_MAX:
        raise error(422, "expiry_invalid")


def check_password(password: str | None) -> None:
    """A password of a link follows the rules of the passwords of accounts: 422 otherwise."""
    if password is None:
        return
    if len(password) < security.PASSWORD_MIN_LENGTH:
        raise error(422, "password_too_short")
    if len(password) > security.PASSWORD_MAX_LENGTH:
        raise error(422, "password_too_long")


def add_link(
    db: DbSession,
    board_id: uuid.UUID,
    created_by: uuid.UUID | None,
    expires_at: datetime | None = None,
    password_hash: str | None = None,
    created_via: str | None = None,
) -> tuple[ReadLink, str]:
    """Store a new link of the board and commit; returns it and its token, which is stored nowhere.
    The hash of a password is made by the caller before, outside the writing transaction
    (security.hash_password is slow)."""
    token = security.new_token()
    link = ReadLink(
        board_id=board_id,
        token_hash=security.sha256_hex(token),
        prefix=token[:PREFIX_LEN],
        created_by=created_by,
        expires_at=expires_at,
        password_hash=password_hash,
        created_via=created_via,
    )
    db.add(link)
    db.commit()
    db.refresh(link)
    return link, token


def revoke(db: DbSession, board_id: uuid.UUID, link_id: uuid.UUID) -> bool:
    """Revoke a valid link of the board and commit; False if the board has no such link. The caller
    closes its connections afterwards (Hub.disconnect_read_link)."""
    link = db.get(ReadLink, link_id)
    if link is None or link.board_id != board_id or not is_active(link):
        return False
    link.revoked_at = utcnow()
    db.commit()
    return True


@router.get("/boards/{board_id}/read-links")
def list_links(board_id: uuid.UUID, db: Db, me: Me) -> dict:
    _owner(db, me, board_id)
    return {"links": links_json(db, active_links(db, board_id))}


class CreateIn(BaseModel):
    """The options of a new link: when it expires (none: never) and its password (none: it opens
    without one)."""

    expiresAt: AwareDatetime | None = None
    password: str | None = Field(None, max_length=security.PASSWORD_MAX_LENGTH * 4)


@router.post("/boards/{board_id}/read-links", status_code=201, dependencies=[Depends(require_csrf)])
def create_link(board_id: uuid.UUID, db: Db, me: Me, body: CreateIn | None = None) -> dict:
    """New read link, optionally with an expiry time and a password. The token is only in this
    response."""
    body = body or CreateIn()
    _owner(db, me, board_id)
    check_expiry(body.expiresAt)
    check_password(body.password)
    password_hash = None
    if body.password is not None:
        db.rollback()  # no transaction and no connection while hashing
        password_hash = security.hash_password(body.password)
    link, token = add_link(db, board_id, me.id, body.expiresAt, password_hash)
    return {**link_json(link, db), "token": token}


@router.delete("/boards/{board_id}/read-links/{link_id}", dependencies=[Depends(require_csrf)])
async def revoke_link(
    board_id: uuid.UUID, link_id: uuid.UUID, request: Request, db: Db, me: Me
) -> dict:
    # The database work in the thread pool (it may wait for the write lock, see manypens.core.db),
    # closing the connections in the event loop after the commit.
    def store() -> None:
        _owner(db, me, board_id)
        if not revoke(db, board_id, link_id):
            raise error(404, "not_found")

    await run_in_threadpool(store)
    await request.app.state.hub.disconnect_read_link(link_id)
    return {"ok": True}


class OpenIn(BaseModel):
    token: security.Token
    password: str | None = Field(None, max_length=security.PASSWORD_MAX_LENGTH * 4)


def _check_password(request: Request, body: OpenIn, link: ReadLink | None) -> None:
    """The password given with a link: counted like a sign-in, per client address and per link
    and client address, before the slow check. A wrong password and a link that does not exist (or
    no longer) get the same answer, 401 link_or_password_invalid, after the same work; only the
    right one resets the count of the link."""
    ratelimit.per_client(request, "readlink")
    limiter = request.app.state.limits.login
    address = ratelimit.client_key(ratelimit.client_ip(request.scope))
    key = security.sha256_hex(f"read-link|{body.token}|{address}")
    if retry := limiter.hit(key):
        raise ratelimit.too_many(retry, limiter.rule.message)
    password_hash = link.password_hash if link is not None else None
    correct = security.verify_password(password_hash, body.password or "")
    if link is None or (password_hash is not None and not correct):
        raise error(401, "link_or_password_invalid")
    limiter.reset(key)


@router.post("/read-links/open", dependencies=[Depends(require_csrf)])
def open_link(body: OpenIn, request: Request, response: Response, db: Db) -> dict:
    """Open a link (also without an account): board name and ID; cookie for realtime channel,
    images, and export. A link with a password needs it: without one the answer is 401
    password_required, with a wrong one 401 link_or_password_invalid, as for a link that does not
    exist."""
    link = valid_link(db, body.token)
    board = db.get(Board, link.board_id) if link else None
    if board is None:
        link = None
    if body.password is not None:
        _check_password(request, body, link)
    elif link is not None and link.password_hash is not None:
        raise error(401, "password_required")
    if link is None or board is None:
        raise error(404, "link_invalid")
    secure = secure_cookies(request)
    # The tokens kept: this one first, then those of the cookie and of the cookies per board of
    # earlier versions that are still valid, one per board, at most COOKIE_LINKS.
    former = {
        name: value for name, value in request.cookies.items() if FORMER_COOKIE_RE.fullmatch(name)
    }
    secret_key = request.app.state.settings.secret_key
    candidates = cookie_tokens(request.cookies, secure) + [
        t for t in former.values() if TOKEN_RE.fullmatch(t)
    ]
    valid = _valid_links(db, candidates, secret_key)
    kept, boards_kept = [cookie_entry(secret_key, body.token, link)], {board.id}
    for entry in dict.fromkeys(candidates):
        if len(kept) >= COOKIE_LINKS:
            break
        other = valid.get(entry)
        if other is not None and other.board_id not in boards_kept:
            kept.append(entry)
            boards_kept.add(other.board_id)
    set_cookie(request, response, cookie_name(secure), SEPARATOR.join(kept), None)
    for name in former:
        delete_cookie(request, response, name)
    # Identifier of the browser for the presence list (a guest with several tabs: one entry, one
    # color); random, not related to the person, ends with the browser session
    guest = request.cookies.get(guest_cookie_name(secure))
    if guest is None or not GUEST_COOKIE_RE.fullmatch(guest):
        guest = secrets.token_urlsafe(16)
        set_cookie(request, response, guest_cookie_name(secure), guest, None)
    return {
        "boardId": str(board.id),
        "name": board.name,
        "guestId": guest_id(request.app.state.settings.secret_key, guest),
    }


def agents_allowed(db: DbSession, workspace_id: uuid.UUID) -> bool:
    """Whether agents may manage the read links of the workspace (off without a row)."""
    found = db.get(WorkspaceSettings, workspace_id)
    return bool(found and found.agents_read_links)


def _member(db: DbSession, me: Account, workspace_id: uuid.UUID, action: Action) -> None:
    try:
        check_workspace(db, me.id, workspace_id, action)
    except NotFound:
        raise error(404, "not_found") from None
    except Forbidden:
        raise error(403, "forbidden") from None


@router.get("/workspaces/{workspace_id}/read-link-settings")
def read_settings(workspace_id: uuid.UUID, db: Db, me: Me) -> dict:
    """The settings of the read links of the workspace; every member reads them."""
    _member(db, me, workspace_id, Action.VIEW)
    return {"agents": agents_allowed(db, workspace_id)}


class SettingsIn(BaseModel):
    agents: bool


@router.put("/workspaces/{workspace_id}/read-link-settings", dependencies=[Depends(require_csrf)])
def set_settings(workspace_id: uuid.UUID, body: SettingsIn, db: Db, me: Me) -> dict:
    """Owners allow or forbid agents to manage read links over MCP. Forbidding it keeps the links
    agents created; owners revoke them in the board."""
    _member(db, me, workspace_id, Action.MANAGE)
    values = {"agents_read_links": body.agents, "updated_by": me.id, "updated_at": utcnow()}
    found = db.get(WorkspaceSettings, workspace_id)
    if found is None:
        db.add(WorkspaceSettings(workspace_id=workspace_id, **values))
        try:
            db.commit()
            return {"agents": body.agents}
        except IntegrityError:  # another owner stored the first row at the same moment
            db.rollback()
            found = db.get(WorkspaceSettings, workspace_id)
    for name, value in values.items():
        setattr(found, name, value)
    db.commit()
    return {"agents": body.agents}
