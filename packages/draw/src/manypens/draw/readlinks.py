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
"""

import re
import secrets
import uuid
from collections.abc import Sequence
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession
from starlette.concurrency import run_in_threadpool

from manypens.core import security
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
from manypens.core.permissions import Action, Forbidden, NotFound

from .boards import check_board
from .models import Board, ReadLink

router = APIRouter(prefix="/api")
Me = Annotated[Account, Depends(require_account)]
PREFIX_LEN = 6
# Links one browser keeps open at a time: the cookie stays below 1 KB (tokens of 43 characters).
# Opening one more drops the one opened longest ago; a view of it loses access when its connection
# is opened again.
COOKIE_LINKS = 20
TOKEN_RE = re.compile(
    r"[A-Za-z0-9_-]{1,200}"
)  # security.new_token; "." separates the tokens in the cookie
SEPARATOR = "."


def cookie_name(secure: bool) -> str:
    return f"{'__Host-' if secure else ''}mp_read"


def former_cookie_name(secure: bool, board_id: uuid.UUID) -> str:
    """Name of the cookie per board that earlier versions set; read so that a view opened before an
    update keeps its access, and deleted when a link is opened."""
    return f"{'__Host-' if secure else ''}mp_read_{board_id.hex}"


FORMER_COOKIE_RE = re.compile(r"(?:__Host-)?mp_read_[0-9a-f]{32}")


def cookie_tokens(cookies, secure: bool) -> list[str]:
    """The tokens in the cookie, newest first; anything that cannot be a token is skipped."""
    raw = cookies.get(cookie_name(secure)) or ""
    tokens = [t for t in raw.split(SEPARATOR) if TOKEN_RE.fullmatch(t)]
    return list(dict.fromkeys(tokens))[:COOKIE_LINKS]


def has_cookie(cookies, secure: bool) -> bool:
    """Whether the request carries read links: the cookie with the tokens or a former cookie of one
    board."""
    return bool(cookie_tokens(cookies, secure)) or any(
        FORMER_COOKIE_RE.fullmatch(name) for name in cookies
    )


def _valid_links(db: DbSession, tokens: list[str]) -> dict[str, ReadLink]:
    """The valid links among the tokens, by token, with one query."""
    if not tokens:
        return {}
    by_hash = {security.sha256_hex(t): t for t in tokens}
    links = db.scalars(
        select(ReadLink).where(ReadLink.token_hash.in_(by_hash), ReadLink.revoked_at.is_(None))
    )
    return {by_hash[link.token_hash]: link for link in links}


def valid_link(
    db: DbSession, token: str | None, board_id: uuid.UUID | None = None
) -> ReadLink | None:
    """Valid (not revoked) read link for the token, optionally only for this board."""
    if not token or len(token) > 200:
        return None
    link = db.scalar(select(ReadLink).where(ReadLink.token_hash == security.sha256_hex(token)))
    if (
        link is None
        or link.revoked_at is not None
        or (board_id is not None and link.board_id != board_id)
    ):
        return None
    return link


def link_from_cookie(db: DbSession, cookies, secure: bool, board_id: uuid.UUID) -> ReadLink | None:
    """The valid link for this board among the tokens in the cookie (or in the cookie per board of
    earlier versions), None without one."""
    for link in _valid_links(db, cookie_tokens(cookies, secure)).values():
        if link.board_id == board_id:
            return link
    return valid_link(db, cookies.get(former_cookie_name(secure, board_id)), board_id)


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
    if link_from_cookie(db, request.cookies, secure_cookies(request), board_id) is not None:
        board = db.get(Board, board_id)
        if board is not None:
            return board
    if sess is None:
        raise error(401, "not_authenticated")
    raise error(404, "not_found")


def _owner(db: Db, me: Account, board_id: uuid.UUID) -> Board:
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
            "createdBy": creators.get(link.created_by) if link.created_by else None,
        }
        for link in links
    ]


@router.get("/boards/{board_id}/read-links")
def list_links(board_id: uuid.UUID, db: Db, me: Me) -> dict:
    _owner(db, me, board_id)
    links = db.scalars(
        select(ReadLink)
        .where(ReadLink.board_id == board_id, ReadLink.revoked_at.is_(None))
        .order_by(ReadLink.created_at)
    ).all()
    return {"links": links_json(db, links)}


@router.post("/boards/{board_id}/read-links", status_code=201, dependencies=[Depends(require_csrf)])
def create_link(board_id: uuid.UUID, db: Db, me: Me) -> dict:
    """New read link. The token is only in this response."""
    _owner(db, me, board_id)
    token = security.new_token()
    link = ReadLink(
        board_id=board_id,
        token_hash=security.sha256_hex(token),
        prefix=token[:PREFIX_LEN],
        created_by=me.id,
    )
    db.add(link)
    db.commit()
    db.refresh(link)
    return {**link_json(link, db), "token": token}


@router.delete("/boards/{board_id}/read-links/{link_id}", dependencies=[Depends(require_csrf)])
async def revoke_link(
    board_id: uuid.UUID, link_id: uuid.UUID, request: Request, db: Db, me: Me
) -> dict:
    # The database work in the thread pool (it may wait for the write lock, see manypens.core.db),
    # closing the connections in the event loop after the commit.
    def store() -> None:
        _owner(db, me, board_id)
        link = db.get(ReadLink, link_id)
        if link is None or link.board_id != board_id or link.revoked_at is not None:
            raise error(404, "not_found")
        link.revoked_at = utcnow()
        db.commit()

    await run_in_threadpool(store)
    await request.app.state.hub.disconnect_read_link(link_id)
    return {"ok": True}


class OpenIn(BaseModel):
    token: security.Token


@router.post("/read-links/open", dependencies=[Depends(require_csrf)])
def open_link(body: OpenIn, request: Request, response: Response, db: Db) -> dict:
    """Open a link (also without an account): board name and ID; cookie for realtime channel,
    images, and export."""
    link = valid_link(db, body.token)
    board = db.get(Board, link.board_id) if link else None
    if link is None or board is None:
        raise error(404, "link_invalid")
    secure = secure_cookies(request)
    # The tokens kept: this one first, then those of the cookie and of the cookies per board of
    # earlier versions that are still valid, one per board, at most COOKIE_LINKS.
    former = {
        name: value for name, value in request.cookies.items() if FORMER_COOKIE_RE.fullmatch(name)
    }
    candidates = cookie_tokens(request.cookies, secure) + [
        t for t in former.values() if TOKEN_RE.fullmatch(t)
    ]
    valid = _valid_links(db, candidates)
    kept, boards_kept = [body.token], {board.id}
    for token in dict.fromkeys(candidates):
        if len(kept) >= COOKIE_LINKS:
            break
        other = valid.get(token)
        if other is not None and other.board_id not in boards_kept:
            kept.append(token)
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
