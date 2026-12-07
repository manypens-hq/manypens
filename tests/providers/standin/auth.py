"""An authentication in the shape of single sign-on: GET /api/auth/token/start sends a person to
the "identity provider", which here answers at once with a signed code for the address;
GET /api/auth/token/callback checks the code, finds the account of the address, and signs it in."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from manypens.extensions import Account, AuthProvider, Db, error, sign_in

NAME = "token"


def code_for(secret: str, email: str) -> str:
    """What the identity provider signs an address with."""
    return hmac.new(secret.encode(), email.encode(), hashlib.sha256).hexdigest()


class TokenAuth(AuthProvider):
    name = NAME

    def __init__(self, settings: Any) -> None:
        self.secret = settings.secret_key
        router = APIRouter(prefix=f"/api/auth/{NAME}")

        @router.get("/start")
        def start(email: str) -> RedirectResponse:
            query = urlencode({"email": email, "code": code_for(self.secret, email)})
            return RedirectResponse(f"/api/auth/{NAME}/callback?{query}", status_code=303)

        @router.get("/callback")
        def callback(email: str, code: str, request: Request, db: Db) -> RedirectResponse:
            if not hmac.compare_digest(code, code_for(self.secret, email)):
                raise error(403, "code_invalid")
            account = db.scalar(select(Account).where(Account.email == email.strip().lower()))
            if account is None:
                raise error(403, "no_account")
            response = RedirectResponse("/", status_code=303)
            sign_in(request, response, db, account, NAME)
            return response

        self.router = router

    def routers(self) -> Sequence[APIRouter]:
        return (self.router,)
