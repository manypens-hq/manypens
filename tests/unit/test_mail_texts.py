"""Mail texts: English is the fallback language, and both languages offer the same texts."""

import string

from manypens.core.invitations import invitation_mail
from manypens.core.models import Account
from manypens.core.passwords import reset_mail
from manypens.core.texts import DEFAULT_LANGUAGE, LANGUAGES, MAILS, language_or_default, mail_text


def _placeholders(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def test_unknown_or_missing_language_falls_back_to_english():
    assert DEFAULT_LANGUAGE == "en" and LANGUAGES[0] == "en"
    assert language_or_default("de") == "de"
    for language in ("xx", "", "DE", None):
        assert language_or_default(language) == "en"
        assert mail_text("invitation.subject", language) == "Invitation to ManyPens"
        assert mail_text("reset.subject", language) == "Reset your ManyPens password"
    link = "https://boards.example/reset#token=abc"
    assert reset_mail(link, "xx") == reset_mail(link, "en")
    assert "Use this link to set a new password" in reset_mail(link, "xx")[1]
    inviter = Account(name="Ada")
    assert invitation_mail(inviter, link, "xx") == invitation_mail(inviter, link, "en")
    assert "Ada has invited you to ManyPens." in invitation_mail(inviter, link, "xx")[1]


def test_both_languages_offer_the_same_texts_and_placeholders():
    assert set(MAILS) == set(LANGUAGES)
    english = MAILS["en"]
    for language in LANGUAGES:
        assert set(MAILS[language]) == set(english), language
        for key, text in MAILS[language].items():
            assert text.strip(), (language, key)
            assert _placeholders(text) == _placeholders(english[key]), (language, key)
    assert MAILS["en"]["reset.subject"] != MAILS["de"]["reset.subject"]
