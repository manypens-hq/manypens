# Configuration

ManyPens runs without any configuration beyond what `manypens init` writes.
This page lists every setting.

## Where settings come from

Each setting is taken from the first of these places that has it:

1. an option of the command (`--host` and `--port` of `manypens serve`,
   `--data-dir` of every command),
2. an environment variable: the name of the setting in upper case with the
   prefix `MP_`, for example `MP_PORT=8200`,
3. the file `manypens.toml` in the data directory, for example `port = 8200`,
4. the default.

The server reads its settings when it starts. Restart it after a change.

A setting given as an option or as an environment variable counts for that
one command only; nothing copies it into `manypens.toml`. Settings that every
command needs, `database_url` above all, belong in `manypens.toml`, or the
variable has to be set for every command. `manypens serve` without the
database URL that `manypens init` got uses the SQLite database in the data
directory, without a warning
([Installation](installation.md#postgresql)). `manypens init` notes on stderr
when the database URL comes from `MP_DATABASE_URL` or `MP_DATABASE_URL_FILE`
and `manypens.toml` sets no `database_url`.

`manypens.toml` is a [TOML](https://toml.io/) file with one setting per line:

```toml
secret_key = "…"
port = 8200
base_url = "https://board.example.org"
trusted_proxies = ["127.0.0.1"]
```

### Secrets from files

The three settings that are secrets (`secret_key`, `database_url`,
`smtp_password`) can also come from a file whose path is in the variable
`MP_<NAME>_FILE`, for example
`MP_SECRET_KEY_FILE=/run/secrets/mp_secret_key`. The content of the file is
the value; white space around it is removed. The file is used only when the
variable `MP_<NAME>` itself is not set or empty.

### Mistakes stop the start

These mistakes in the configuration stop every command (`manypens init`,
`manypens migrate`, `manypens serve`) with a message and the exit code 2;
nothing is started with a setting that was not understood:

- a setting in `manypens.toml` that does not exist (the message lists the
  known ones),
- a value of the wrong type or outside its range, wherever it comes from
  (the message names the setting, never a secret value),
- a missing `secret_key`, one shorter than 32 characters, or one that is
  still a placeholder such as `<secret>` or `change-me`; an invalid one in
  `manypens.toml` stops the start even when `MP_SECRET_KEY` holds a valid
  one,
- an empty `MP_DATA_DIR` or `--data-dir`, an empty `database_url`, or a
  database URL ManyPens cannot use,
- `data_dir` in `manypens.toml` (the file is in the data directory; use
  `--data-dir` or `MP_DATA_DIR`).

```text
$ manypens serve
manypens serve: /var/lib/manypens/manypens.toml: unknown setting prot (known settings: …)
$ MP_PORT=99999 manypens serve
manypens serve: port (MP_PORT or in manypens.toml): Input should be less than or equal to 65535
```

## Server

| Setting | Variable | Default | Meaning |
|---|---|---|---|
| `secret_key` | `MP_SECRET_KEY` | none; `manypens init` generates one | The secret of the installation, at least 32 characters. Required. |
| `host` | `MP_HOST` | `127.0.0.1` | The address the server listens on. `127.0.0.1` is reachable from this machine only; `0.0.0.0` or `::` listen on every address. |
| `port` | `MP_PORT` | `8100` | The port, 1 to 65535. |
| `base_url` | `MP_BASE_URL` | `http://<host>:<port>` | The address people open, without a path. Used for the links in mails and in the log, for the check of the origin of the realtime channel and of MCP requests, to decide whether cookies are marked `Secure`, and for the [links to boards](mcp.md#links-to-boards) in the answers of the MCP tools: only a `base_url` that is set gives them, not the default. |
| `trusted_proxies` | `MP_TRUSTED_PROXIES` | empty | The reverse proxies whose `X-Forwarded-For` and `X-Forwarded-Proto` headers count: IP addresses or networks, a list in `manypens.toml`, separated by commas in the variable. |
| `data_dir` | `MP_DATA_DIR` | depends on the system | The data directory. Only as the variable or as `--data-dir`, never in `manypens.toml`. See [Installation](installation.md#the-data-directory). |
| `database_url` | `MP_DATABASE_URL` | the SQLite file `manypens.sqlite3` in the data directory | The database: `sqlite:///<absolute path>` or `postgresql+psycopg://user:password@host:port/database`. See [Installation](installation.md#postgresql). |
| `database_pool_size` | `MP_DATABASE_POOL_SIZE` | `40` | The connections to the database the server keeps for its requests, at least 1; when all of them are in use, it opens up to 10 more. With PostgreSQL, the server needs up to this number plus 10 connections. Below 40, one for each thread that handles requests, the server warns at its start. See [Connections to PostgreSQL](installation.md#connections-to-postgresql). |
| `session_lifetime_days` | `MP_SESSION_LIFETIME_DAYS` | `30` | How many days a sign-in lasts, 1 to 3650. After that the person signs in again. |

Notes:

- Without `base_url`, a server that listens on every address (`0.0.0.0`,
  `::`) uses the loopback address in its links (`http://127.0.0.1:<port>`).
  Set `base_url` whenever people reach ManyPens under another address than
  host and port, which is always the case behind a reverse proxy.
- If the server listens on every address and `base_url` is not an `https://`
  address, it warns at startup: passwords and sessions would cross the
  network unencrypted. It also warns when `trusted_proxies` is set and
  `base_url` is not `https://`.
- `/mcp` accepts a request only if its `Host` header is the host of
  `base_url` (or `localhost`, `127.0.0.1`, `[::1]`), and, when the client
  sends an `Origin` header, only if it is the origin of `base_url` or a local
  one. Otherwise it answers 421 or 403. A wrong `base_url` behind a proxy
  therefore shuts agents out.
- `trusted_proxies` is empty by default: then nobody's forwarding headers
  count, not even those of the local machine, and every client behind a proxy
  appears with the address of the proxy. An entry that is not an IP address
  or network (a host name, for example) stops the start. See
  [Running behind nginx](reverse-proxy.md#manypens).

## Mail

ManyPens sends two kinds of mail: invitations and links to reset a password.

| Setting | Variable | Default | Meaning |
|---|---|---|---|
| `smtp_host` | `MP_SMTP_HOST` | empty | The SMTP server. Empty: no mail is sent. |
| `smtp_tls` | `MP_SMTP_TLS` | `none` | `starttls` (STARTTLS after connecting), `tls` (TLS from the start), or `none` (no encryption). Upper and lower case and blanks around the value do not matter; any other value stops the start. |
| `smtp_port` | `MP_SMTP_PORT` | follows `smtp_tls` | The port of the SMTP server, 1 to 65535. Not set: 587 with `starttls`, 465 with `tls`, 25 with `none`. A port that is set always counts. |
| `smtp_user` | `MP_SMTP_USER` | empty | The user name for the SMTP server. Empty: no sign-in. |
| `smtp_password` | `MP_SMTP_PASSWORD` | empty | Its password. |
| `smtp_from` | `MP_SMTP_FROM` | `manypens@localhost` | The sender address of the mails. |
| `smtp_timeout_seconds` | `MP_SMTP_TIMEOUT_SECONDS` | `10` | The time one mail may take in all, 1 to 120 seconds: looking up the server, connecting, TLS, and every exchange with it. A mail that takes longer fails; an invitation then answers that its mail could not be sent. |

```toml
smtp_host = "smtp.example.org"
smtp_tls = "starttls"
smtp_user = "manypens@example.org"
smtp_password = "…"
smtp_from = "manypens@example.org"
```

With `starttls` and `tls` the certificate of the mail server is checked
against the certificate authorities of the system and against `smtp_host`.
With `none` the mail, the password of the SMTP user included, crosses the
network unencrypted; use it only for a mail server on the same machine.

Without `smtp_host` ManyPens works, but sends nothing: the links are written
to the log instead, and administrators pass them on. See
[Operations](operations.md#mail-and-links-without-a-mail-server).

## Limits

Each limit is a count within a time window in seconds. Above a limit, the
server answers 429 with the header `Retry-After`; an MCP tool call above
`mcp_rate_limit` gets a tool error that says how long to wait. All counters
live in the memory of the server process; a restart resets them.

| Setting | Variable | Default | Meaning |
|---|---|---|---|
| `login_max_failures` | `MP_LOGIN_MAX_FAILURES` | `10` | Sign-in attempts per email address and client address within the window. After that many attempts without a successful one, every further attempt is refused until the window is over, also with the correct password. A successful sign-in resets the count. Attempts to open a [read link with a password](security.md#read-links) count the same way, per link and client address. |
| `login_window_seconds` | `MP_LOGIN_WINDOW_SECONDS` | `900` | Its window (15 minutes). |
| `signin_ip_rate_limit` | `MP_SIGNIN_IP_RATE_LIMIT` | `30` | Sign-in attempts per client address within the window, whatever the email address; and, counted on its own each, requests for a password reset link and attempts to open a read link with a password per client address. |
| `signin_ip_rate_window_seconds` | `MP_SIGNIN_IP_RATE_WINDOW_SECONDS` | `60` | Its window. |
| `reset_request_max` | `MP_RESET_REQUEST_MAX` | `5` | Requests for a password reset link ("Forgot your password?") per email address within the window, whether the address has an account or not. |
| `reset_request_window_seconds` | `MP_RESET_REQUEST_WINDOW_SECONDS` | `3600` | Its window (1 hour). |
| `api_rate_limit` | `MP_API_RATE_LIMIT` | `300` | Requests of the web interface per signed-in account within the window. |
| `api_rate_window_seconds` | `MP_API_RATE_WINDOW_SECONDS` | `60` | Its window. |
| `mcp_rate_limit` | `MP_MCP_RATE_LIMIT` | `120` | MCP tool calls per access key, or per connected app, within the window. |
| `mcp_rate_window_seconds` | `MP_MCP_RATE_WINDOW_SECONDS` | `60` | Its window. |
| `invalid_key_max` | `MP_INVALID_KEY_MAX` | `10` | Requests to `/mcp` without a valid access key per client address within the window. Above it, requests without a valid key from that address get 429 until the window is over and are not counted again. A request with a valid key always works. |
| `invalid_key_window_seconds` | `MP_INVALID_KEY_WINDOW_SECONDS` | `600` | Its window (10 minutes). |
| `invalid_key_lookups` | `MP_INVALID_KEY_LOOKUPS` | `2` | How many keys of requests to `/mcp` from addresses above `invalid_key_max` are looked up at the same time; further requests from such addresses wait for their turn without taking a thread. Requests from other addresses never wait for this turn. Measured on one machine during a lasting flood of wrong keys from 200 throttled addresses, their median was about 11 ms with 2 (the slowest one in twenty about 20 ms), about 30 ms with 8, and 0.5 to 0.6 s without the limit; just after a flood starts it is somewhat higher than without the limit (about 10 ms instead of 4). Each lookup that runs takes a thread and a share of the processor: a larger value does not make a throttled, shared address faster during such a flood (measured: as fast or slower with 8) and makes the other addresses slower; a smaller value (1) leaves the other addresses a little more of the processor. A valid key from a throttled address works as well: one that was valid within the last 10 minutes is looked up at once, also while that address sends wrong keys itself (measured during such a flood: as fast as from an address that is not throttled, about 20 ms for the slowest one in twenty), another one after its turn. |
| `oauth_register_max` | `MP_OAUTH_REGISTER_MAX` | `10` | Registrations of OAuth clients per client address within the window. |
| `oauth_register_window_seconds` | `MP_OAUTH_REGISTER_WINDOW_SECONDS` | `3600` | Its window (1 hour). |
| `oauth_token_max` | `MP_OAUTH_TOKEN_MAX` | `60` | Failed requests to the token and revocation endpoints of OAuth per client address within the window; at the limit, every such request from that address gets 429 until the window is over. The same number limits the authorization requests per client address. |
| `oauth_token_window_seconds` | `MP_OAUTH_TOKEN_WINDOW_SECONDS` | `60` | Its window. |

Counts are whole numbers from 1 on; windows are numbers above 0.

What counts as one client address:

- The address is that of the connection. Behind a reverse proxy it is the
  address the proxy forwards in `X-Forwarded-For`, but only if the proxy is
  in `trusted_proxies`; otherwise every client counts as the proxy, and all
  of them share one limit.
- For `login_max_failures`, `signin_ip_rate_limit`, and `invalid_key_max`, an
  IPv4 client counts by its address and an IPv6 client by its /64 network,
  because one connection usually has a whole /64 to choose addresses from.
  Clients that reach an IPv6-only server through NAT64 all come from one /64
  (`64:ff9b::/96`) and so share these limits; raise them if that is your
  setup.

Things that follow from these limits:

- Five requests for a reset link for someone else's address use up that
  address's limit: its owner gets no further link for up to an hour.
- The limit per client address answers before anything about the account is
  looked at, so its answer does not reveal whether an account exists.
- The time an MCP tool call may compute is fixed at 180 seconds and is not a
  setting. See [MCP](mcp.md#time-limits).

## Imports

| Setting | Variable | Default | Meaning |
|---|---|---|---|
| `import_max_bytes` | `MP_IMPORT_MAX_BYTES` | `100000000` | The largest board file that can be imported, in bytes (100 MB), with its embedded images. |
| `import_document_max_bytes` | `MP_IMPORT_DOCUMENT_MAX_BYTES` | `25000000` | The largest board file without the data of its embedded images (25 MB). This part decides how much memory and time an import needs. |

A file above a limit is refused before it is read to the end, and the message
says which of the two limits it is. The same limits apply when an agent copies
a board. If you raise `import_max_bytes`, raise `client_max_body_size` of the
reverse proxy with it ([Running behind nginx](reverse-proxy.md#nginx)).
Importing large files without a reverse proxy is not supported; see
[Known limits](operations.md#known-limits).

An uploaded image is at most 10 MB; that is not a setting.

## Agents

| Setting | Variable | Default | Meaning |
|---|---|---|---|
| `agent_idle_seconds` | `MP_AGENT_IDLE_SECONDS` | `30` | An agent appears on a board as a participant with a pointer while it works there. After this many seconds without a call, it disappears from the list of participants. |

## Demo workspace

These apply only while an administrator has set up a demo workspace
([Operations](operations.md#a-demo-workspace-for-visitors)); the workspace
itself and the interval of its reset are chosen in the administration area.

| Setting | Variable | Default | Meaning |
|---|---|---|---|
| `guest_session_hours` | `MP_GUEST_SESSION_HOURS` | `24` | How long the session of a guest of the demo lasts, in hours (1 to 720). When it ends, the guest is removed by the next cleanup. |
| `guest_entry_limit` | `MP_GUEST_ENTRY_LIMIT` | `10` | New guests per client address within the window. Counted like the limits per client address above. |
| `guest_entry_window_seconds` | `MP_GUEST_ENTRY_WINDOW_SECONDS` | `3600` | Its window (1 hour). |
| `guest_api_rate_limit` | `MP_GUEST_API_RATE_LIMIT` | `300` | Requests of the web interface per guest within the window of `api_rate_limit`. |

## OAuth

MCP clients that only connect with OAuth sign in to `/mcp` with the consent
of a person instead of an access key: the person signs in in the browser and
approves the connection with a workspace and a role. See
[MCP](mcp.md#connecting-apps-with-oauth).

| Setting | Variable | Default | Meaning |
|---|---|---|---|
| `oauth` | `MP_OAUTH` | `true` | OAuth for `/mcp`. It works only with a `base_url` that is `https://` or on a loopback address; otherwise, or with `false`, `/mcp` takes access keys only and the log says why at the start. |
| `oauth_redirect_uris` | `MP_OAUTH_REDIRECT_URIS` | `https://chatgpt.com/connector_platform_oauth_redirect`, `https://claude.ai/api/mcp/auth_callback` | The redirect URIs an OAuth client may register: a list in `manypens.toml`, separated by commas in the variable. Each is compared character for character and is `https://`, or `http://` on `127.0.0.1`, `localhost`, or `[::1]`, where an entry without a port allows every port. Another entry stops the start. |

- The default allows the two MCP clients on the web whose redirect URIs it
  names. A list you set replaces the default: keep those entries in it if
  their clients should still connect.
- An entry has no fragment and no user name or password; with one, or with
  a scheme other than `https` and `http`, or with `http` on another host
  than a loopback host, every command stops with a message that names the
  entry.
- A redirect URI that a client registered and that the setting no longer
  allows is refused from the next start on, also for clients that
  registered it before.

Without OAuth (a `base_url` that is neither `https://` nor on a loopback
address, or `oauth = false`):

- the metadata under `/.well-known/` and the endpoints of OAuth
  (`/oauth/authorize`, `/oauth/token`, `/oauth/register`, `/oauth/revoke`)
  answer 404;
- the 401 of `/mcp` names no metadata, so a client does not offer to sign
  in;
- access tokens are not accepted, and the settings of the web interface show
  no connected apps;
- access keys work as always.

The limits on registrations of clients and on failed token requests are
under [Limits](#limits) (`oauth_register_max`, `oauth_token_max`, and their
windows). These are fixed, not settings: an access token lives 1 hour, a
refresh token 30 days, a connection 90 days from its approval, a code 60
seconds, and a request on the consent page 10 minutes; an account has at
most 20 connected apps.

## Extensions

These settings choose providers from installed packages. The built-in ones
need no setting. See [Extending ManyPens](extending.md#choosing-providers).

| Setting | Variable | Default | Meaning |
|---|---|---|---|
| `auth` | `MP_AUTH` | `password` | How people sign in. |
| `images` | `MP_IMAGES` | `files` | Where uploaded images are kept; `files` is the directory `images/` in the data directory. |
| `quota` | `MP_QUOTA` | `config` | The quota policy; `config` uses the limits of this page. |
| `events` | `MP_EVENTS` | empty | Receivers of events: a list in `manypens.toml`, separated by commas in the variable. |

A name is made of lower case letters, digits, underscores, and hyphens and
starts with a letter; any other name stops every command. Whether a provider
of that name is installed is checked only by `manypens serve`, which stops
with a message and the exit code 2 if it is not, before it migrates the
database; `manypens init` and `manypens migrate` do not load the providers and
run all the same.

## Development

| Setting | Variable | Default | Meaning |
|---|---|---|---|
| `web_dist` | `MP_WEB_DIST` | the web interface inside the package | The directory with the built web interface. Only for developing the web interface. |

## What is not a setting

- The database of an installation is PostgreSQL or SQLite as it is; ManyPens
  does not change how the database compares or sorts text. Names are sorted
  by the database, so the order of names with accents or mixed case can
  differ between SQLite and PostgreSQL, and in PostgreSQL it follows the
  collation of the database.
- Times are stored in UTC.
- The language of the pages before sign-in is English; each account chooses
  English or German for the web interface and its mails.
