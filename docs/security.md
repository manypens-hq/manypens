# Security

ManyPens is software you run yourself. This page says what you, the operator,
are responsible for, what ManyPens does, and where its limits are. It is not
a hardening guide for servers. To report a vulnerability, see
[SECURITY.md](../SECURITY.md).

## What the operator is responsible for

- **TLS and the reverse proxy.** ManyPens speaks plain HTTP and is meant to
  listen on `127.0.0.1` behind a reverse proxy that provides https. Without
  https, passwords, sessions, and access keys cross the network unencrypted,
  and the board editor does not even run in a browser under a host name.
  [Running behind nginx](reverse-proxy.md) shows a complete setup.
- **`trusted_proxies`.** List exactly the addresses your proxy connects from,
  and nothing clients connect from. Whoever connects from a trusted address
  can claim to be any client and so evade every limit per address. Without
  the setting, every client behind the proxy counts as one address and shares
  its limits.
- **Starting the server with `manypens serve`.** `uvicorn manypens.main:app`
  without `--no-proxy-headers` lets uvicorn believe `X-Forwarded-For` from
  the local machine, bypassing `trusted_proxies`, and it has no upper bound
  for a stop.
- **The server**: its operating system, its users, its firewall, its updates,
  and updates of ManyPens.
- **The data directory.** It holds the database with the password hashes,
  the hashes of sessions and access keys, and every board, the images, and
  `manypens.toml` with the secret. ManyPens creates the directory and
  everything in it for its owner only (directories 0700, files 0600) and
  never changes the mode of what exists already. A data directory you create
  yourself needs mode 0700; otherwise other users of the machine can read
  what is in it. `manypens init`, `manypens migrate`, and `manypens serve`
  warn when the directory, `manypens.toml`, the database file, or `images/`
  is open to the group or to others; act on that warning
  ([Installation](installation.md#the-data-directory)).
- **The log.** ManyPens writes no log file: it writes its log to the standard
  error and standard output of the process, and where that ends up (the
  journal of systemd, a file you redirect it to) and who can read it there
  is yours to decide. Without a mail server the log contains invitation and
  reset links
  ([Operations](operations.md#mail-and-links-without-a-mail-server)). The
  access log contains the addresses of clients.
- **Backups**, and keeping them as protected as the data: a copy of the
  data directory or a dump of the database holds the same hashes, boards, and
  secret, and ManyPens does not set the mode of files you create
  ([Installation](installation.md#backups)).
- **The mail server**, if you configure one, and choosing `starttls` or `tls`
  for it.
- **Who is an administrator, and who owns a workspace.** Administrators see
  every workspace, account, and invitation.

## What ManyPens does

### Accounts and sign-in

- Accounts exist only through the setup key (the first one) and invitations.
  There is no open registration.
- Passwords have at least 10 characters and are stored as Argon2id hashes.
- Sign-in answers the same way, in the same time, for a wrong password, an
  unknown address, and a disabled account. "Forgot your password?" answers
  the same whether the address has an account or not, and does its work a
  few seconds later, so that timing reveals nothing either. Adding a member
  does not reveal whether an address has an account.
- After 10 attempts for one account from one client address without a
  success, further attempts from there are refused for the rest of 15
  minutes, also with the correct password.
- Sessions are cookies that scripts cannot read (`HttpOnly`,
  `SameSite=Lax`), marked `Secure` and bound to the host under https. Every
  changing request needs a CSRF token. A session lasts 30 days
  (`session_lifetime_days`).
- Of every secret that grants access (session, access key, read link,
  invitation link, reset link, setup key) the database holds only a hash.
  Links carry their token in the fragment of the URL, which browsers do not
  send to servers, so it stays out of access logs and proxy logs.
- Every response carries a strict Content-Security-Policy (no inline scripts,
  nothing from other servers) and the usual protective headers; under an
  https `base_url` also `Strict-Transport-Security`.

### Limits per client address

Sign-in attempts and requests for reset links are limited per client address,
whatever the account (30 per minute each by default;
[Configuration](configuration.md#limits)).

- An IPv4 client counts by its address, an IPv6 client by its /64 network,
  since one connection can use any address within its /64.
- Clients behind NAT64 share one /64 and therefore one limit; so do all
  clients behind a proxy that is not in `trusted_proxies`.
- The tables behind the limits are bounded. When one is full, entries that
  are below their limit make room first, never a lock or throttle someone has
  reached: nobody can lift a limit by flooding the server with addresses. If
  the table is full of entries at their limit, a new address is treated as at
  its limit until room appears. The one exception is the limit of reset
  requests per email address: there the oldest entries are dropped, with a
  warning in the log, because a limit lifted for some addresses does less
  harm than "Forgot your password?" refused for everyone.

### Access keys for agents

- A key belongs to one workspace and has one role: `editor` (read and
  change) or `viewer` (read only). It expires after 1 to 365 days, as chosen
  when it is created, and can be revoked at any time.
- Only owners of a workspace create, see, and revoke its keys. The key itself
  is shown once, when it is created.
- A key is checked on every request. Revoking it takes effect with the
  agent's next call.
- Keys are revoked automatically when the account that created them is
  disabled, is removed from the workspace, or loses the owner role there.
- Every tool call is recorded in the action log of the workspace with the
  key, the tool, the target, and the result; refused calls too.
- **Invalid keys.** Requests to `/mcp` without a valid key are counted per
  client address (an IPv4 address, or the /64 network of an IPv6 address).
  After 10 such requests within 10 minutes (`invalid_key_max`,
  `invalid_key_window_seconds`) the address is throttled: until the window
  is over, further requests without a valid key get 429 with `Retry-After`
  and are not counted again, so they do not make the window longer.
- A request with a valid key is never held back by this limit, also from a
  throttled address. The answers to refused requests are sent without
  holding up other requests of the same address. A client that sends wrong
  keys from a shared address, or does not read its answers, therefore does
  not lock out the agents behind that address.
- A request with more than one `Authorization` header counts as one request
  without a valid key: below the limit it is refused with 400
  `invalid_request` and counted, at the limit it gets 429 like the others
  and is not counted again.
- The limit slows down noise, not guessing. What protects a key is its
  length, 256 random bits, of which the server stores only the SHA-256 (and
  the first six characters, to recognize the key in lists). Checking a key
  is one indexed database query and no password hash. There is no limit on
  requests per address as such: invalid keys from many addresses cost the
  server one such query each, which a reverse proxy can limit.
- Keys are accepted only by `/mcp`. They do not sign in to the web interface
  and do not fetch images.

### If an account is taken over

Setting a new password ends the sessions of an account but leaves the access
keys it created valid, because agents keep working when a person changes a
password. Whoever controlled the account may have created keys.

If you suspect that an account was taken over, **disable the account**
(Administration → Accounts). That ends its sessions and revokes every key it
created, at once. Then enable it again, let the person set a new password,
and create new keys. To revoke single keys, an owner uses the list of access
keys of the workspace.

### Read links

A read link lets anyone who has it view one board live and export it, without
an account, and change nothing. Only owners create read links; a board can
have several, and each is revoked on its own. Revoking a link cuts its open
connections at once. Treat a read link like the board's content: whoever gets
the link sees the board.

### Uploads, imports, and images

- Images are PNG, JPEG, or WebP, at most 10 MB and 40 million pixels. The
  type is taken from the content, and every image is decoded and stored
  again without its metadata (EXIF, location).
- An image is served only as part of a board, to people who may view that
  board.
- An imported board file is checked completely against the schema of the
  format before anything is stored; unknown fields are refused, so a file
  cannot carry scripts or event handlers into a board.
- Request bodies are limited before they are read: 64 KiB for ordinary
  requests, the import limits for imports, 4 MiB for an MCP request (more
  only for an image upload by an editor key).

## Known limits

- **Sign-in attempts use CPU and memory** and are not queued
  ([Operations](operations.md#sign-ins-need-cpu-and-memory)).
- **The lock after failed sign-ins counts the exact client address**, also
  for IPv6. A client that changes its address within a /64 is held only by
  the limit per client address (30 attempts a minute for the /64), not by the
  lock of 10 per account.
- **Reset requests can be used against someone**: five requests for another
  person's address stop further links to that address for an hour.
- **A guest of a read link** can make the server send a large board again and
  again by reconnecting; the limit on that is per connection. Revoke the link
  if it is abused.
- **Limits are per process and in memory.** A restart clears them.
- **A reset link survives a change of the sign-in provider**: if you switch
  `auth` to another provider and back within the hour a reset link is valid,
  the link works again.
- **No two-factor authentication** in the built-in sign-in. A sign-in
  provider from an extension can bring its own
  ([Extending ManyPens](extending.md#providers)).
- **Accounts cannot be deleted**, only disabled.
