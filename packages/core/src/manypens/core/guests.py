"""Guests: people without an account, such as the viewers of a read link of a board.

A guest gets a random cookie per browser when opening a read link; its HMAC is the identifier of the
guest in the presence list (manypens.core.presence)."""

import hashlib
import hmac
import re

GUEST_COOKIE_RE = re.compile(r"[A-Za-z0-9_-]{22}")


def guest_cookie_name(secure: bool) -> str:
    return f"{'__Host-' if secure else ''}mp_guest"


def guest_id(secret_key: str, cookie: str | None) -> str | None:
    """Identifier of a guest in the presence list: the same for one browser (cookie), and others
    cannot derive the cookie from it. Without a valid cookie None (the connection then counts on its
    own). Without the identifier a guest with two tabs would appear as two guests with two
    colors."""
    if not cookie or not GUEST_COOKIE_RE.fullmatch(cookie):
        return None
    digest = hmac.new(secret_key.encode(), b"guest:" + cookie.encode(), hashlib.sha256).hexdigest()
    return f"guest:{digest[:24]}"
