"""Stand-ins for every provider of an application, for the tests: an authentication of its own
(`auth.token`), an image store of its own (`images.vault`), a quota policy of its own
(`quota.tight`), and receivers of events (`events.recorder`, `events.broken`). They use nothing but
manypens.extensions, and they are loaded through their entry points the way an installed package
is (tests/tool_site.py writes the metadata next to them)."""
