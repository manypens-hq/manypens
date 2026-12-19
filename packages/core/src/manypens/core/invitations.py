"""Invitations in the admin area and registration through the invitation link."""

import logging
import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel
from sqlalchemy import delete, insert, select
from sqlalchemy.orm import Session

from . import security
from .auth import (
    Db,
    account_json,
    check_account_fields,
    check_email,
    error,
    new_password,
    password_hash_of,
    require_admin,
    require_csrf,
    start_session,
)
from .mail import MailError, log_unsent_mail, send_mail, settling, smtp_configured
from .models import Account, Invitation, utcnow
from .texts import Language, mail_text

log = logging.getLogger("manypens")

INVITATION_LIFETIME = timedelta(days=14)

router = APIRouter(prefix="/api")
Admin = Annotated[Account, Depends(require_admin)]


def invitation_json(inv: Invitation) -> dict:
    if inv.used_at is not None:
        status = "used"
    elif inv.expires_at <= utcnow():
        status = "expired"
    else:
        status = "open"
    return {
        "id": str(inv.id),
        "email": inv.email,
        "createdAt": inv.created_at.isoformat(),
        "expiresAt": inv.expires_at.isoformat(),
        "usedAt": inv.used_at.isoformat() if inv.used_at else None,
        "status": status,
        "language": inv.language,
    }


def invitation_link(request: Request, token: str) -> str:
    # The token is in the fragment, so it reaches neither server logs nor proxy logs nor the Referer
    # header.
    return f"{request.app.state.settings.base_url.rstrip('/')}/register#token={token}"


def invitation_mail(inviter: Account, link: str, language: str) -> tuple[str, str]:
    return (
        mail_text("invitation.subject", language),
        mail_text("invitation.body", language, inviter=inviter.name, link=link),
    )


class InvitationIn(BaseModel):
    email: security.Email
    language: Language | None = None  # defaults to the language of the inviting admin


@router.get("/admin/invitations")
def list_invitations(db: Db, admin: Admin) -> dict:
    rows = db.scalars(select(Invitation).order_by(Invitation.created_at.desc())).all()
    return {"invitations": [invitation_json(i) for i in rows]}


@router.post("/admin/invitations", status_code=201, dependencies=[Depends(require_csrf)])
def create_invitation(body: InvitationIn, request: Request, db: Db, admin: Admin) -> dict:
    """A new invitation replaces older open ones for the same address; their links become invalid.

    The answer holds the invitation link (`link`), for administrators only, which this endpoint is
    limited to: they can pass it on themselves, for example when the mail ends up in spam.
    `mailSent` tells whether a mail went out. Without an SMTP server no mail is sent and the link is
    written to the log instead (manypens.core.mail).

    The mail is sent between two short transactions, never inside one: no writing transaction (on
    SQLite the write lock of the whole database, the realtime channel included) waits for the mail
    server.
    1. Store the new invitation and delete the older open ones, then commit. Only a stored link is
       mailed, and an older link no longer registers while the mail is on its way.
    2. Send the mail.
    3. If the mail fails: delete the new invitation and put the older ones back as they were, answer
       502. The state is then the same as before the request."""
    email = body.email.strip().lower()
    check_email(email)
    token = security.new_token()
    inv = Invitation(
        email=email,
        token_hash=security.sha256_hex(token),
        created_by=admin.id,
        expires_at=utcnow() + INVITATION_LIFETIME,
        language=body.language or admin.language,
    )
    older = db.scalars(
        select(Invitation)
        .where(Invitation.email == email, Invitation.used_at.is_(None))
        .with_for_update()
    ).all()
    # Checked under the lock: a registration that has finished in the meantime counts, no open
    # invitation is created for an existing account.
    if db.scalar(select(Account).where(Account.email == email)):
        db.rollback()
        raise error(409, "account_exists")
    replaced = [{c.key: getattr(old, c.key) for c in Invitation.__table__.columns} for old in older]
    db.execute(delete(Invitation).where(Invitation.id.in_([old.id for old in older])))
    db.add(inv)
    db.commit()
    # Read back before the mail, and end the reading transaction: no transaction stays open while
    # the mail waits, and once it waits, a stop may cancel the request and close this session in
    # another thread, so nothing after the mail uses it
    db.refresh(inv)
    db.commit()
    link = invitation_link(request, token)
    subject, text = invitation_mail(admin, link, inv.language)
    settings = request.app.state.settings
    mail_sent = smtp_configured(settings)
    if not mail_sent:
        log_unsent_mail(email, subject, link)
    else:
        new_id = inv.id
        # When the server stops, the mail is stopped and the end of the application waits until the
        # earlier state is back (manypens.core.mail.settling), also for a request it cancelled
        # already
        with settling():
            try:
                send_mail(settings, email, subject, text)
            except MailError as exc:
                log.warning("Invitation mail not sent: %s", exc)
                _put_back(request.app.state.sessionmaker, new_id, replaced)
                raise error(502, "mail_failed") from None
    log.info("Invitation created")
    return {**invitation_json(inv), "link": link, "mailSent": mail_sent}


def _put_back(
    sessionmaker: Callable[[], Session], new_id: uuid.UUID, replaced: list[dict[str, Any]]
) -> None:
    """Delete the invitation whose mail failed and put the ones it replaced back as they were, in a
    session of its own. Not in the session of the request: when the server stops, it cancels a
    request whose mail still waits, and the end of the cancelled request closes that session in
    another thread while this one may still use it."""
    with sessionmaker() as db:
        db.execute(delete(Invitation).where(Invitation.id == new_id))
        for row in replaced:
            db.execute(insert(Invitation).values(**row))
        db.commit()


def _valid_invitation(db: Db, token: str, *, lock: bool = False) -> Invitation:
    query = select(Invitation).where(Invitation.token_hash == security.sha256_hex(token))
    inv = db.scalar(query.with_for_update() if lock else query)
    if inv is None or inv.used_at is not None or inv.expires_at <= utcnow():
        raise error(403, "invitation_invalid")
    return inv


class TokenIn(BaseModel):
    token: security.Token


@router.post("/invitations/check", dependencies=[Depends(require_csrf)])
def check_invitation(body: TokenIn, db: Db) -> dict:
    """For the registration page: is the invitation still valid, and for which address?"""
    return {"email": _valid_invitation(db, body.token).email}


class RegisterIn(BaseModel):
    token: security.Token | None = None
    name: security.Name = ""
    # Required with the built-in authentication; with another one there is none (refused if given).
    # Missing, null, and empty are the same: no password (manypens.core.auth.new_password).
    password: security.Password | None = None


@router.post("/auth/register", dependencies=[Depends(require_csrf)])
def register(body: RegisterIn, request: Request, response: Response, db: Db) -> dict:
    """Registration only with a valid, unused invitation. With another authentication than the
    password the account gets no password (manypens.core.auth.new_password): the authentication
    signs it in.

    The password is hashed before the invitation is locked, so that no writing transaction (on
    SQLite the write lock of the whole database, the realtime channel included) waits for the hash.
    Under the lock everything is checked again: the invitation row stays locked until the commit, so
    two concurrent registrations with the same link result in at most one account. An invitation
    that was used, replaced by a new one for the same address, or whose address got an account while
    the password was hashed, is refused then (403 invitation_invalid)."""
    password = new_password(request, body.password)
    if not body.token:
        raise error(403, "invitation_required")
    inv = _valid_invitation(db, body.token)
    check_account_fields(inv.email, body.name, password)
    if db.scalar(select(Account).where(Account.email == inv.email)):
        raise error(403, "invitation_invalid")
    db.rollback()  # no transaction and no connection while hashing
    password_hash = password_hash_of(password)
    inv = _valid_invitation(db, body.token, lock=True)
    if db.scalar(select(Account).where(Account.email == inv.email)):
        raise error(403, "invitation_invalid")
    account = Account(
        email=inv.email, name=body.name.strip(), password_hash=password_hash, language=inv.language
    )
    db.add(account)
    db.flush()
    inv.used_at = utcnow()
    inv.account_id = account.id
    sess = start_session(request, response, db, account)
    db.commit()
    log.info("Account registered through invitation")
    return {"setupRequired": False, "account": account_json(account), "csrfToken": sess.csrf_token}
