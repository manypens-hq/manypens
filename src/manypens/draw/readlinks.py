"""Read links: read-only, live access without an account; several per board, each one revocable on its own.

- Only owners create, list, and revoke links (Action.DELETE_CONTENT).
- The token is only in the link (in the fragment `/draw/r#<token>`, so it does not end up in server logs); stored are
  its SHA-256 and the first six characters for recognizing it.
- Opening: `POST /api/read-links/open` checks the token and sets an HttpOnly cookie per board. With it guests read
  the realtime channel, the images, and the export of the board (view, follow live, export).
- Revocation: the link is invalid at once; the server closes existing connections through it with
  CLOSE_LINK_REVOKED.
"""

import secrets
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession
from starlette.concurrency import run_in_threadpool

from manypens.core import security
from manypens.core.auth import Db, _set_cookie, error, require_account, require_csrf, secure_cookies
from manypens.core.guests import GUEST_COOKIE_RE, guest_cookie_name, guest_id
from manypens.core.models import Account, utcnow
from manypens.core.permissions import Action, Forbidden, NotFound

from .boards import check_board
from .models import Board, ReadLink

router = APIRouter(prefix="/api")
Me = Annotated[Account, Depends(require_account)]
PREFIX_LEN = 6


def cookie_name(secure: bool, board_id: uuid.UUID) -> str:
    return f"{'__Host-' if secure else ''}mp_read_{board_id.hex}"


def valid_link(db: DbSession, token: str | None, board_id: uuid.UUID | None = None) -> ReadLink | None:
    """Valid (not revoked) read link for the token, optionally only for this board."""
    if not token or len(token) > 200:
        return None
    link = db.scalar(select(ReadLink).where(ReadLink.token_hash == security.sha256_hex(token)))
    if link is None or link.revoked_at is not None or (board_id is not None and link.board_id != board_id):
        return None
    return link


def link_from_cookie(db: DbSession, cookies, secure: bool, board_id: uuid.UUID) -> ReadLink | None:
    return valid_link(db, cookies.get(cookie_name(secure, board_id)), board_id)


def board_for_viewing(request: Request, db: DbSession, sess, board_id: uuid.UUID) -> Board:
    """Board for viewing (images, export): as a member with a session or as a guest with a valid read link cookie.
    Otherwise 401 (neither signed in nor a link) or 404 (account without a membership and without a link)."""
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
    creator = db.get(Account, link.created_by) if link.created_by else None
    return {"id": str(link.id), "prefix": link.prefix, "createdAt": link.created_at.isoformat(),
            "createdBy": creator.name if creator else None}


@router.get("/boards/{board_id}/read-links")
def list_links(board_id: uuid.UUID, db: Db, me: Me) -> dict:
    _owner(db, me, board_id)
    links = db.scalars(select(ReadLink).where(ReadLink.board_id == board_id, ReadLink.revoked_at.is_(None))
                       .order_by(ReadLink.created_at)).all()
    return {"links": [link_json(link, db) for link in links]}


@router.post("/boards/{board_id}/read-links", status_code=201, dependencies=[Depends(require_csrf)])
def create_link(board_id: uuid.UUID, db: Db, me: Me) -> dict:
    """New read link. The token is only in this response."""
    _owner(db, me, board_id)
    token = security.new_token()
    link = ReadLink(board_id=board_id, token_hash=security.sha256_hex(token), prefix=token[:PREFIX_LEN],
                    created_by=me.id)
    db.add(link)
    db.commit()
    db.refresh(link)
    return {**link_json(link, db), "token": token}


@router.delete("/boards/{board_id}/read-links/{link_id}", dependencies=[Depends(require_csrf)])
async def revoke_link(board_id: uuid.UUID, link_id: uuid.UUID, request: Request, db: Db, me: Me) -> dict:
    # The database work in the thread pool (it may wait for the write lock, see manypens.core.db), closing the
    # connections in the event loop after the commit.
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
    """Open a link (also without an account): board name and ID; cookie for realtime channel, images, and export."""
    link = valid_link(db, body.token)
    board = db.get(Board, link.board_id) if link else None
    if link is None or board is None:
        raise error(404, "link_invalid")
    secure = secure_cookies(request)
    _set_cookie(request, response, cookie_name(secure, board.id), body.token, None)
    # Identifier of the browser for the presence list (a guest with several tabs: one entry, one color); random,
    # not related to the person, ends with the browser session
    guest = request.cookies.get(guest_cookie_name(secure))
    if guest is None or not GUEST_COOKIE_RE.fullmatch(guest):
        guest = secrets.token_urlsafe(16)
        _set_cookie(request, response, guest_cookie_name(secure), guest, None)
    return {"boardId": str(board.id), "name": board.name,
            "guestId": guest_id(request.app.state.settings.secret_key, guest)}
