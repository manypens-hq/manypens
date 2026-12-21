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
  access log contains the addresses of clients; it shows the words of a
  search (`q=`) as `***`.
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
- For this lock, a client address is an IPv4 address or the /64 network of
  an IPv6 address, as for the limits per client address below; an
  IPv4-mapped IPv6 address (`::ffff:a.b.c.d`) counts as its IPv4 address.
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
  key, the tool, the target, and the result; refused calls too. The message
  of a refusal names an ID the call gave only if it has the form of an ID,
  so a token given in the wrong field does not end up in the log.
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
  is one indexed database query and no password hash.
- The key of a request from a throttled address is still looked up, so that
  a valid key works there, but only a few such lookups run at a time (2,
  `invalid_key_lookups`); the others wait for their turn without taking a
  thread of the server. A flood of wrong keys from many throttled addresses
  therefore cannot take the threads and the database from everyone else:
  requests from addresses that are not throttled never wait for their turn
  and only share the processor with the lookups that run. Measured on one
  machine during a lasting flood from 200 addresses, their median was about
  11 ms with 2 (the slowest one in twenty about 20 ms), against 0.5 to 0.6 s
  without the limit; just after a flood starts it is somewhat higher than
  without the limit (about 10 ms instead of 4). A key that was valid
  within the last 10 minutes skips this turn: the server keeps the SHA-256
  of the last 10,000 such keys in memory (each process its own), and only
  the holder of a key can send it. Such a key is still looked up, so a key
  revoked meanwhile is refused. An address that many people share and that
  is throttled itself during a flood from many addresses therefore serves
  their keys as fast as any other address, except for the first request of
  a key, also when wrong keys come from that address too: such a key does
  not wait for the requests of its address before it either, since nothing
  is counted for a throttled address.
  There is no limit on requests per address as such: invalid keys from
  addresses that are not throttled yet cost the server one query each, and
  a reverse proxy can limit the requests per address.
- If the database cannot be reached while a key is checked (no connection,
  a connection that broke, or no free connection in time), `/mcp` answers
  503 with `Retry-After: 5` and counts nothing; the log says so at most once
  a minute, with the number of requests answered this way. Other database
  errors stay errors of the server (500, with a traceback in the log).
- Keys are accepted only by `/mcp`. They do not sign in to the web interface
  and do not fetch images.

### Agents

- A key acts as an agent only if an owner allowed it, for named agents or
  for every agent a person created. Such a key has to act as one of them in
  every call: a call without a valid agent token is refused.
- A call as an agent has the lower of the roles of the key and the agent,
  checked on every call.
- An agent token is 256 random bits, of which the server stores only the
  SHA-256. It works only with the key that started it and ends with the key,
  when the key may no longer act as the agent, when the agent is disabled,
  and after a day without a call. It is never written to the action log, the
  admin log, an event, or the server log.
- An agent never changes itself, an agent that may manage agents, or an
  agent another agent created, and never gives a role above its own; only
  owners decide which agents may manage agents and which keys act as which
  agents.
- An agent may disable an agent it manages, but never enables a disabled
  agent again: only a person does, so an agent an owner stopped stays
  stopped.
- Agents create at most 50 agents in a workspace (the quota
  `core.agents_by_agents`; disabled ones count, as agents are never
  deleted). People are not limited by it.

### Suggestions of agents

- With the suggestion mode on, a change of an agent to the elements of a
  board (`draw_create_elements`, `draw_update_elements`,
  `draw_delete_elements`, and `draw_create_mermaid` into an existing board)
  is stored as a suggestion instead of being applied; it is checked as a
  direct change would be (role, limits, the format), and nothing of it
  reaches the board until a person accepts it. Creating, copying, renaming,
  and moving boards, creating and renaming tabs, and uploading images apply
  at once also with the mode on ([MCP](mcp.md#suggestion-mode)).
- Only owners switch the mode for a workspace, and only editors and owners
  for a board, accept, and reject. Viewers see the suggestions of the boards
  they can read; guests of read links and of the demo workspace do not, and
  the server refuses the suggestions to a guest of the demo (403).
- A board has at most 50 open suggestions, and an access key at most 200 in
  its workspace (the quotas `draw.open_suggestions_per_board` and
  `draw.open_suggestions_per_key`); a further change is refused until people
  decide some or the agent withdraws its own. A decided or withdrawn
  suggestion is deleted 30 days later; the action log keeps the decision.
- An agent lists and withdraws only its own suggestions (those of the key
  when it acts as no agent).
- Accepting checks that every element still looks as the suggestion found
  it, while the board is held: a suggestion made stale by a later change is
  never applied over it.
- Turning the mode off keeps the open suggestions; a downgrade below
  `draw_0006` names how many it would delete.

### Apps connected with OAuth

MCP clients that only speak OAuth connect through a consent page instead of
an access key ([MCP](mcp.md#connecting-apps-with-oauth)). OAuth is only there
under an https `base_url` (or a loopback address for a trial).

- **Only hashes are stored.** Of client secrets, codes, access tokens,
  refresh tokens, the handles of pending requests, and the cookie that binds
  a request to a browser, the database holds only the SHA-256. Each of these
  secrets is 256 random bits and exists in plain text only in the one answer
  that hands it out.
- **PKCE with S256** is required for every authorization; `plain` is
  refused. A code works once, for 60 seconds, only for its client, and only
  with the right verifier.
- **Fixed redirect URIs.** A client may register only redirect URIs of the
  setting `oauth_redirect_uris`, compared character for character (a
  loopback entry without a port allows every port). An authorization request
  with an unknown client or a redirect URI the client did not register gets
  a page of ManyPens and is never redirected, so the server cannot be used to
  send people to other sites. Every redirect names the server in `iss`.
- **The consent belongs to the browser that started the request.** The
  authorization request sets a cookie (`HttpOnly`, `SameSite=Lax`, `Secure`
  and bound to the host under https); only that browser can decide the
  request. Someone who passes a prepared link to another person cannot make
  them approve it. A browser keeps the value of this cookie for every
  request it starts, so several requests in the same browser stay open side
  by side, and another site that opens the authorization endpoint in it
  cannot take away a request that is being decided.
- **Consent only after sign-in, at most the own role.** Deciding needs a
  session and its CSRF token. The app gets `viewer`, or `editor` if the
  person is an editor or owner, never `owner`; the server checks the role
  again when it connects the app, and on every refresh. A request can be
  decided once, within 10 minutes. The consent page cannot be framed by
  other sites.
- **Refresh tokens rotate.** Each refresh token works once and is replaced
  by a new one. If a used refresh token or a used code comes again, someone
  else may have it, and the whole connection is revoked.
- **Revocation.** A connection ends at once when the person disconnects it,
  an owner revokes it, the app revokes it, the account is disabled or
  removed from the workspace, its role there drops below that of the
  connection, or its password is reset. Every token is checked on every
  request. An access token works only for the `/mcp` of this `base_url`.
- **Limits.** Registrations of clients are limited per client address (10
  an hour by default), and at most 1,000 registered clients that nobody
  connected are kept; unused clients are removed. Failed requests to the
  token and revocation endpoints and the authorization requests are limited
  per client address (60 a minute by default). An account has at most 20
  connected apps. Invalid access tokens at `/mcp` count like invalid keys.

### If an account is taken over

Setting a new password ends the sessions of an account and disconnects the
apps it connected with OAuth, but leaves the access keys it created valid,
because agents keep working when a person changes a password. Whoever
controlled the account may have created keys; the page after the reset says
whether the account has valid keys. Check them in the lists of access keys
of its workspaces.

If you suspect that an account was taken over, **disable the account**
(Administration → Accounts). That ends its sessions, revokes every key it
created, and disconnects its apps, at once. Then enable it again, let the
person set a new password, and create new keys. To revoke single keys, an
owner uses the list of access keys of the workspace.

### Read links

A read link lets anyone who has it view one board live and export it, without
an account, and change nothing. Only owners create read links; a board can
have several, and each is revoked on its own. Revoking a link cuts its open
connections at once. Treat a read link like the board's content: whoever gets
the link sees the board.

The link holds a random token of 256 bits in its fragment
(`/draw/r#<token>`), which browsers do not send to the server, so it stays out
of access logs; the server stores only its SHA-256 and its first six
characters, which the list of links shows to tell them apart.

When an owner creates a link, they can choose two options:

- **An expiry**: 1, 7, or 30 days, or a day up to a year ahead, which ends at
  the end of that day in the time zone of the browser. From then on the link
  acts as if it had been revoked: it no longer opens, the cookie of a browser
  that opened it no longer gives access to the board, its images, or its
  export, and views open through it end at that moment. Without an expiry a
  link is valid until it is revoked.
- **A password**, with the rules of account passwords (10 to 256
  characters). It is stored as an Argon2id hash, like account passwords, and
  shown nowhere after the link is created. Opening the link asks for it before
  the browser gets the cookie that gives access. A wrong password gets the
  same answer as a link that does not exist, so it tells nothing about the
  link. Attempts with a password count like sign-ins: per link and client
  address at most `MP_LOGIN_MAX_FAILURES` failures in
  `MP_LOGIN_WINDOW_SECONDS`, after which even the right password is refused
  until the window is over, and per client address at most
  `MP_SIGNIN_IP_RATE_LIMIT` attempts in `MP_SIGNIN_IP_RATE_WINDOW_SECONDS`.
  Give the password to people on another way than the link. A browser that
  opened the link keeps its access until the browser session ends, the link
  expires, or it is revoked.

Links created before these options have neither and stay valid as they were.
Going back to an earlier version of the database (`manypens migrate --to`)
revokes the links that have an expiry or a password, rather than opening them
to anyone who has them.

Agents create, list, and revoke read links over MCP only where an owner
allowed it: in Draw, the button **Read links** on the list of boards of a
workspace has the switch **Agents may manage read links**, off in every
workspace until an owner turns it on. With it on, agents (and access keys)
with the editor role create, list, and revoke read links for every board of
the workspace, while in the web interface only owners do; viewers never do.
Every call is in the action log of the workspace, with the link it created or
revoked; the token and a generated password are only in the answer to the
agent. Turning the switch off keeps the links agents created; the list of links
of a board names the agent that created each, and owners revoke them there.
See [MCP](mcp.md#read-links).

Guests of a read link appear on the board with a pointer, at most 20 of one
link per client address and 200 per link; further guests see the board
without a pointer until there is room. A client address is an IPv4 address
or the /64 network of an IPv6 address, as for the limits on sign-ins, so a
client cannot take more places by using more addresses of its network. The
same client address counts for the answers a guest gets when it connects
(see [Known limits](#known-limits)).

### Guests of the demo workspace

An instance can let visitors try it without an account: an administrator marks
one workspace as the demo ([Operations](operations.md#a-demo-workspace-for-visitors));
off by default. Everything in that workspace is open to anyone who finds the
instance, so put nothing there that is not meant to be public.

- The way in (the button below the sign-in form and `/demo`) exists only while
  a demo is set up. Each visitor gets a guest account of its own with a random
  address under `guest.invalid` and no password, and a session of
  `MP_GUEST_SESSION_HOURS` (24 hours by default). A guest cannot sign in with a
  password, ask for a reset link, or be added to any workspace; signing out
  deletes it, and the hourly cleanup deletes guests whose session has ended.
  Either way the boards it still has open stop taking its changes at once.
- A guest has the role `guest` in the demo workspace and in no other. It may
  view the content and edit it: draw, create, rename, copy, and move boards,
  create and rename folders, and read Projects. It may not delete boards or
  folders, see the agents or the suggestions of agents, switch the suggestion
  mode, create read links, invite people, see or change members, create
  access keys, agents, or OAuth connections, change the
  settings of the workspace or its own account, or reach the administration
  area; every such request is refused by the server (403, or 404 for what lies
  outside the demo), not only hidden in the interface. With no access key and
  no way to approve an app, a guest cannot reach MCP at all.
- Guests are not listed as members, in the administration area, or anywhere in
  other workspaces; the member list of the demo is empty for them. The runs
  of agents in Projects show them without the agent, the access key, and the
  address of the session.
- An image a guest uploads and a board file a guest imports are at most 1 MB.
  The imports of guests have a slot of their own, so a guest's import never
  holds up the imports of the members of the instance.
- New guests per client address are limited (`MP_GUEST_ENTRY_LIMIT` in
  `MP_GUEST_ENTRY_WINDOW_SECONDS`), and so are the requests of each guest
  (`MP_GUEST_API_RATE_LIMIT` in `MP_API_RATE_WINDOW_SECONDS`, 300 a minute by
  default, as for people: one page of the web interface asks for up to a
  dozen things).
- The reset puts the saved state back at its interval, so what guests leave
  behind lasts at most until then. It touches the demo workspace only.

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

### Embedding and images

- Every response carries `Cross-Origin-Resource-Policy: same-origin`. A page
  of another origin (another host, port, or scheme) cannot embed images or
  other files of the instance, so it cannot show the images of a board with
  the sign-in of the person who opens it. Requests with CORS, such as those
  for the metadata of OAuth, and links to the instance are not affected.
- The browser keeps an image of a board, but asks the server again each time
  it uses it (`Cache-Control: private, no-cache`, with the ID of the image,
  the SHA-256 of its content, as `ETag`). The permissions are checked on
  every such request; if the image is unchanged, the answer is a short 304
  without the content. Removing someone from a workspace or revoking a read
  link therefore ends their access to the images of its boards at once.
- Images that a browser fetched before 0.2.0 were sent to be kept for up to
  a year without asking again. For those, the access ends only when the
  browser drops them from its cache. The web interface does not show them
  anyway: whoever lost access cannot open the board itself.

### Names

Names of accounts, workspaces, boards, and access keys are one line of text.
Besides control characters (such as NUL, tabs, and line breaks), a new name
must not contain the line and paragraph separators (U+2028, U+2029) or the
Unicode controls that embed, override, or isolate a direction of the text
(U+202A to U+202E, U+2066 to U+2069): with them, a name could reorder the
text shown after it, in lists and in the action log, and pass for another
name. Invisible characters that belong to writing stay allowed: the marks of
the text direction LRM, RLM, and ALM, the joiners of emoji sequences,
variation selectors, tag characters (as in the flag of Scotland), the soft
hyphen, and zero width spaces. Names stored before these characters were
refused stay as they are and keep working; a board file whose name holds
them is imported with a name without them, and a board file whose name is
made only of them is imported as "Imported board".

### Local addresses at the MCP endpoint

To protect against DNS rebinding, `/mcp` checks the `Host` and, if sent, the
`Origin` header of every request. Besides the address of `base_url` it always
accepts the loopback addresses with a port, whichever port it is:
`localhost`, `127.0.0.1`, and `[::1]`, as `Host` (such as `localhost:8200`)
and as `Origin` over http (such as `http://127.0.0.1:6274` or
`http://[::1]:6274`), also when `base_url` is a public address. Without a
port, and as `Origin` with `https`, they are refused like any other address.
This is deliberate:

- `/mcp` signs in only with `Authorization: Bearer`, an access key or an
  access token of OAuth, never with a cookie. A web page cannot make a
  browser use the sign-in of the person who opens it there.
- In a DNS rebinding attack the browser sends the host name of the attacker
  in `Host` and `Origin`, not a loopback address, and the request is refused.
- The loopback addresses let you reach a public instance through an SSH
  tunnel, or check it with a local tool such as an MCP inspector.
- Without a valid key or token, such a request gets no access, as any other.

## Known limits

- **Sign-in attempts use CPU and memory** and are not queued
  ([Operations](operations.md#sign-ins-need-cpu-and-memory)).
- **Clients that share an address share the lock** after failed sign-ins:
  it counts an IPv4 client by its address and an IPv6 client by its /64
  network. Clients behind NAT64 share one /64; clients behind a proxy that
  is not in `trusted_proxies` all count as the address of the proxy (one
  address for an IPv4 proxy, its /64 for an IPv6 one). They share the 10
  attempts per account, and whoever shares the address can lock an account
  for the others there.
- **Reset requests can be used against someone**: five requests for another
  person's address stop further links to that address for an hour.
- **Guests of a read link share their limit per address.** Every new
  connection gets the whole board. The guests of one client address get
  64 MB of such answers at once, enough for a room of people behind one
  router opening a large board together. After that they get 512 KB a
  second on average, and further answers wait in turn. A guest who would
  wait longer than a minute, or who comes when 32 guests of the address
  already wait, is closed with "try again later" (1013), and the browser
  connects again by itself. Guests behind a proxy that is not in
  `trusted_proxies` share the limit of the proxy's address. Revoke the link
  if it is abused.
- **Limits are per process and in memory.** A restart clears them.
- **No two-factor authentication** in the built-in sign-in. A sign-in
  provider from an extension can bring its own
  ([Extending ManyPens](extending.md#providers)).
- **Accounts cannot be deleted**, only disabled.
- **No OAuth for clients inside a web page.** The token, registration, and
  revocation endpoints of OAuth send no CORS headers, so an MCP client that
  runs as a web page in a browser cannot use them; clients that run on a
  server or on a computer can.
- **The log of a reverse proxy names open consent requests.** The path of
  the consent page (`/oauth/consent/…`) and of its API carry the handle of a
  pending request. The access log of ManyPens shows these paths with `***`
  in place of the handle; a reverse proxy in front of it logs the paths as
  they are. The handle alone is of no use: deciding needs the cookie of the
  browser that started the request, a session of an account, and its CSRF
  token, and the request lives 10 minutes and can be decided once. Codes
  and tokens never appear in addresses of ManyPens.
