"""Texts the server sends itself (mails), in English and German. English is the default. The web
client translates its own texts in the browser; the API returns only error codes."""

from typing import Literal

from .texts_de import MAILS_DE

Language = Literal["en", "de"]
LANGUAGES: tuple[Language, ...] = ("en", "de")
DEFAULT_LANGUAGE: Language = "en"

MAILS_EN: dict[str, str] = {
    "invitation.subject": "Invitation to ManyPens",
    "invitation.body": (
        "Hello,\n\n{inviter} has invited you to ManyPens.\n\n"
        "Use this link to create your account (valid for 14 days, can be used once):\n{link}\n\n"
        "If you did not expect this invitation, you can ignore this email.\n"
    ),
    "reset.subject": "Reset your ManyPens password",
    "reset.body": (
        "Hello,\n\nA new password was requested for your ManyPens account.\n\n"
        "Use this link to set a new password (valid for 1 hour, can be used once):\n{link}\n\n"
        "If you did not request a new password, you can ignore this email. "
        "Your current password will remain valid.\n"
    ),
}

MAILS: dict[Language, dict[str, str]] = {"en": MAILS_EN, "de": MAILS_DE}


def language_or_default(value: str | None, default: Language = DEFAULT_LANGUAGE) -> Language:
    """Return the language if it is supported, otherwise the default (English)."""
    return value if value in LANGUAGES else default  # type: ignore[return-value]


def mail_text(key: str, language: str | None, **params: str) -> str:
    """Return the mail text for the key in the given language; an unknown or missing language gives
    English."""
    return MAILS[language_or_default(language)][key].format(**params)
