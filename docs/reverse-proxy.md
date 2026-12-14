# Running ManyPens behind nginx

ManyPens does not encrypt connections itself. In production it listens on
`127.0.0.1` only, and a reverse proxy in front of it accepts the connections of
browsers and agents, handles TLS, and passes the requests on. This page shows a
complete setup with nginx.

## https is required

Behind a proxy, people open ManyPens under a host name, and there it works
only over https, with `base_url` set to the https address:

- Browsers run the board editor only on pages that came over https (or from
  the machine itself, as `localhost` or `127.0.0.1`). Over plain http under a
  host name the boards stay empty.
- The MCP endpoint checks the `Origin` header that some agents send against
  `base_url`.
- MCP clients that connect with OAuth need it: ManyPens offers OAuth only
  under an https `base_url` ([MCP](mcp.md#connecting-apps-with-oauth)).

ManyPens warns at startup when `trusted_proxies` is set and `base_url` does
not start with `https://`.

## What the proxy has to do

- Pass every request on to ManyPens, with the address the browser asked for in
  `Host`.
- Tell ManyPens who the client is and whether it used https: set
  `X-Forwarded-For` and `X-Forwarded-Proto`, replacing whatever a client sent
  in these headers.
- Upgrade the realtime channel of the boards (`/ws/`) to a WebSocket and keep
  it open while a board is open.
- Pass the answers of the MCP endpoint (`/mcp`, Streamable HTTP) on without
  buffering them, and give a tool call time to finish.
- Accept request bodies as large as the largest one ManyPens accepts: an image
  upload has up to 10 MB, a board import up to 100 MB.
- Wait for the answer to a board import or export as long as the server
  needs to check the file: minutes for a large board.
- Pass on the addresses of OAuth for MCP clients: the metadata under
  `/.well-known/oauth-protected-resource` and
  `/.well-known/oauth-authorization-server`, and the endpoints and the
  consent page under `/oauth/`. Do not answer `/.well-known/` in the proxy
  itself; only `/.well-known/acme-challenge/` of certbot may stay there.
- Leave the header `Authorization` of requests and the header
  `WWW-Authenticate` of answers as they are: the first carries the access key
  or token of an MCP client, the second tells a client where to sign in.
- Have `base_url` set to the public https address, the one people and MCP
  clients use: every address in the metadata of OAuth is built from it.

## nginx

Save this as `/etc/nginx/conf.d/manypens.conf` (or as a site in
`/etc/nginx/sites-available/` with a link in `sites-enabled/`), replace
`board.example.org` with your domain, and reload nginx
(`sudo nginx -t && sudo systemctl reload nginx`). It assumes ManyPens listens
on `127.0.0.1:8100`, the default of `manypens serve`.

This block listens on plain http only. It is the intermediate step before
the certificate: certbot (see [TLS](#tls) below) adds https to it. Until then
the boards do not work in a browser (see above).

```nginx
# The Connection header for the realtime channel: "upgrade" for a WebSocket
# handshake, "close" otherwise.
map $http_upgrade $connection_upgrade {
    default upgrade;
    ""      close;
}

server {
    listen 80;
    listen [::]:80;
    server_name board.example.org;

    # The largest request ManyPens accepts: a board import of up to 100 MB
    # (100m in nginx is 104,857,600 bytes, which leaves room for the form
    # around the file). Raise it if a later version of ManyPens accepts more,
    # or if your quota policy allows larger imports or images: an agent sends
    # an image to /mcp as base64 text, about a third larger than the file.
    client_max_body_size 100m;

    # The web interface and the HTTP API.
    location / {
        proxy_pass http://127.0.0.1:8100;
        proxy_http_version 1.1;
        # $http_host is the address as the browser sent it, port included;
        # ManyPens compares it with base_url.
        proxy_set_header Host $http_host;
        # Replace what a client may have sent itself.
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    # Import and export of a board: the server answers when the whole file
    # is checked, which takes minutes for a large board (about 11 min at the
    # default limits of ManyPens), longer than the default of 60 s.
    location ~ ^/api/(boards/[^/]+/(import|export)|workspaces/[^/]+/boards/import)$ {
        proxy_pass http://127.0.0.1:8100;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 30m;
        proxy_send_timeout 30m;
    }

    # The realtime channel: one WebSocket per open board.
    location /ws/ {
        proxy_pass http://127.0.0.1:8100;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        # Longer than the default of 60 s, so that a quiet board is not cut off.
        proxy_read_timeout 1h;
        proxy_send_timeout 1h;
    }

    # MCP for agents (Streamable HTTP): no buffering, and time for slow tool
    # calls (rendering a PNG waits up to 60 s for a free renderer).
    location /mcp {
        proxy_pass http://127.0.0.1:8100;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 5m;
    }
}
```

nginx does not pass the headers of a `server` block on to a `location` that
sets headers of its own, so every `location` lists all of them.

`listen [::]:80;` makes nginx listen on IPv6 as well. On a machine without
IPv6, nginx does not start with that line ("Address family not supported by
protocol"); remove it there.

`client_max_body_size` has to be at least the import limit of ManyPens
(`import_max_bytes`, 100 MB by default, see
[Configuration](configuration.md#imports)). nginx answers a larger upload
itself, with 413, before ManyPens sees it. If you raise the limit in
ManyPens, raise it here too.

nginx also receives an upload completely before it passes it on. ManyPens
refuses a file above its limit before the upload is complete; through nginx
the browser still receives that answer with the message that names the
limit. Without a reverse proxy it can be lost, so importing large files
without one is not supported ([Known limits](operations.md#known-limits)).

If another proxy or a load balancer stands in front of nginx, use
`$proxy_add_x_forwarded_for` instead of `$remote_addr`, so that nginx appends
to the list it received, and add the address of that proxy to
`trusted_proxies` as well (see below). ManyPens reads the list from the right
and stops at the first address that is not a trusted proxy, so a client cannot
put an address of its choice in front.

## ManyPens

Tell ManyPens its public address and the address its proxy connects from, in
`manypens.toml` in the data directory:

```toml
# The address people open.
base_url = "https://board.example.org"

# Addresses or networks of the reverse proxies whose X-Forwarded-For and
# X-Forwarded-Proto headers count. nginx on the same machine connects from
# 127.0.0.1.
trusted_proxies = ["127.0.0.1"]

# Listen on this machine only (the default): nobody can bypass the proxy.
host = "127.0.0.1"
port = 8100
```

The same settings as environment variables:
`MP_BASE_URL=https://board.example.org`, `MP_TRUSTED_PROXIES=127.0.0.1`
(several entries separated by commas, for example
`MP_TRUSTED_PROXIES=127.0.0.1,::1,10.0.0.0/8`).

`trusted_proxies` takes IPv4 and IPv6 addresses and networks. An entry that is
neither, a host name for example, stops the start with a message. If nginx runs
on another machine or in a container, enter the address ManyPens sees its
connections come from (for a container network, its subnet, for example
`172.18.0.0/16`). For nginx in a container next to the Docker image of
ManyPens (a network of their own, a fixed address for nginx, the order in
which they start, and reloading nginx), see
[nginx in a container](installation.md#nginx-in-a-container).

With these settings ManyPens:

- uses the address of the client for the limits on failed sign-ins, on
  sign-ins and reset requests per address (`signin_ip_rate_limit`, 30 in
  `signin_ip_rate_window_seconds`, 60), on requests with an invalid access
  key, and on guests of a read link per address, for their places on the
  board and for the answers with the whole board (all of them count an IPv6
  client per /64 network, an IPv4 client per address, also as
  `::ffff:a.b.c.d`), and shows it in its access log;
- sets its cookies with `Secure` (and the `__Host-` prefix) when the base URL
  is https or the request came through a trusted proxy over https;
- accepts the realtime channel only from pages of its own address, scheme
  included.

`trusted_proxies` is empty by default. Then ManyPens ignores
`X-Forwarded-For` and `X-Forwarded-Proto` from everyone, the local machine
included, and every client appears with the address of the proxy. Do not add
addresses that clients connect from: whoever connects from a trusted address
can claim to be any client.

## TLS

[Certbot](https://certbot.eff.org/) gets a free certificate from Let's Encrypt
and adds it to the server block above:

```bash
sudo certbot --nginx -d board.example.org
```

It changes the block to listen on port 443 with the certificate, redirects
plain http to https, and renews the certificate automatically. Keep
`X-Forwarded-Proto $scheme`: it tells ManyPens that the browser uses https.

## Other proxies

Any reverse proxy works that does what the list above asks for. Whatever you
use, start ManyPens with `manypens serve` and name the proxy in
`trusted_proxies`; see [Security](security.md#what-the-operator-is-responsible-for).

## Checking the setup

- `curl -sS https://board.example.org/api/health` answers
  `{"status":"ok","database":"ok","version":"…"}`.
- After you open a board, the access log of ManyPens shows the address of your
  computer, not `127.0.0.1`.
- A board shows changes of other people without reloading (the realtime
  channel works through the proxy).
- The metadata of OAuth comes through the proxy with your public address:

  ```bash
  curl -sS https://board.example.org/.well-known/oauth-protected-resource/mcp
  curl -sS https://board.example.org/.well-known/oauth-authorization-server
  ```

  The first answer has `"resource":"https://board.example.org/mcp"`, the
  second `"issuer":"https://board.example.org"`; every other address in them
  starts with your public address as well. A 404 means there is no OAuth:
  `base_url` is not https, or `oauth` is off.
- `curl -sS -o /dev/null -D - -X POST https://board.example.org/mcp` shows
  the answer 401 with the header
  `www-authenticate: Bearer resource_metadata="https://board.example.org/.well-known/oauth-protected-resource/mcp", scope="mcp"`.
