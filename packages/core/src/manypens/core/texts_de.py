"""German mail texts. The keys and placeholders match the English texts in `texts.py`."""

MAILS_DE: dict[str, str] = {
    "invitation.subject": "Einladung zu ManyPens",
    "invitation.body": (
        "Hallo,\n\n{inviter} lädt dich zu ManyPens ein.\n\nMit diesem Link legst du dein Konto an "
        "(gültig 14 Tage, nur einmal verwendbar):\n{link}\n\nWenn du die Einladung nicht erwartet "
        "hast, kannst du diese Mail ignorieren.\n"
    ),
    "reset.subject": "Neues Passwort für ManyPens",
    "reset.body": (
        "Hallo,\n\nfür dein Konto bei ManyPens wurde ein neues Passwort angefordert.\n\nMit diesem "
        "Link setzt du ein neues Passwort (gültig 1 Stunde, nur einmal "
        "verwendbar):\n{link}\n\nWenn du kein neues Passwort angefordert hast, kannst du diese "
        "Mail ignorieren. Dein bisheriges Passwort bleibt dann gültig.\n"
    ),
}
